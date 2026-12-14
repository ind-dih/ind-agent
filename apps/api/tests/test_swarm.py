"""Agent Swarm acceptance tests. No real network/provider: seams are faked."""
import asyncio
import json
import time

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.routers.swarm import get_session_factory, get_swarm_components
from app.services.browser_agent import BrowserFetchError, BrowserPage, fetch_page
from app.services.swarm import PlannedTask, SwarmComponents, WorkerOutcome


@pytest.fixture
def swarm_client(client, engine):
    from app.main import app
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    app.dependency_overrides[get_session_factory] = lambda: Session
    yield client, app
    app.dependency_overrides.pop(get_swarm_components, None)
    app.dependency_overrides.pop(get_session_factory, None)


async def _register(client, email):
    resp = await client.post('/api/auth/register', json={
        'name': 'Swarm User', 'email': email, 'password': 'password123',
    })
    assert resp.status_code == 201, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


async def _wait_terminal(client, headers, run_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = await client.get(f'/api/swarm/runs/{run_id}', headers=headers)
        assert resp.status_code == 200, resp.text
        if resp.json()['status'] in ('completed', 'failed', 'cancelled'):
            return resp.json()
        await asyncio.sleep(0.05)
    raise AssertionError('run did not reach a terminal state')


def _set_components(app, **kwargs):
    app.dependency_overrides[get_swarm_components] = lambda: SwarmComponents(**kwargs)


async def test_independent_workers_run_concurrently_within_cap(swarm_client):
    client, app = swarm_client
    headers = await _register(client, 'cap@example.com')
    state = {'active': 0, 'max': 0}

    async def planner(goal, kind, urls, max_workers, model):
        return [PlannedTask(key=f't{i}', role='Worker', title=f'Task {i}')
                for i in range(6)]

    async def runner(task, goal, deps, model, emit):
        state['active'] += 1
        state['max'] = max(state['max'], state['active'])
        await asyncio.sleep(0.1)
        state['active'] -= 1
        return WorkerOutcome(output=f'done {task.key}')

    _set_components(app, planner=planner, worker_runner=runner)
    resp = await client.post('/api/swarm/runs', headers=headers,
                             json={'goal': 'six things', 'max_workers': 6})
    assert resp.status_code == 201, resp.text
    run = await _wait_terminal(client, headers, resp.json()['id'])
    assert run['status'] == 'completed'
    assert state['max'] <= 4  # configured cap
    assert state['max'] > 1   # actually concurrent
    assert all(w['status'] == 'completed' for w in run['workers'])


async def test_dependent_waits_and_failed_worker_visible(swarm_client):
    client, app = swarm_client
    headers = await _register(client, 'deps@example.com')
    order = []

    async def planner(goal, kind, urls, max_workers, model):
        return [
            PlannedTask(key='a', role='Researcher', title='First'),
            PlannedTask(key='b', role='Writer', title='Depends on A', depends_on=['a']),
            PlannedTask(key='c', role='Writer', title='Depends on failed', depends_on=['bad']),
            PlannedTask(key='bad', role='Researcher', title='Will fail'),
        ]

    async def runner(task, goal, deps, model, emit):
        order.append(('start', task.key, time.monotonic()))
        await asyncio.sleep(0.05)
        if task.key == 'bad':
            raise RuntimeError('boom')
        order.append(('end', task.key, time.monotonic()))
        return WorkerOutcome(output=f'out {task.key} deps={sorted(deps)}')

    _set_components(app, planner=planner, worker_runner=runner)
    resp = await client.post('/api/swarm/runs', headers=headers, json={'goal': 'deps'})
    run = await _wait_terminal(client, headers, resp.json()['id'])
    assert run['status'] == 'completed'
    starts = {k: t for kind, k, t in order if kind == 'start'}
    ends = {k: t for kind, k, t in order if kind == 'end'}
    assert starts['b'] >= ends['a']  # dependent waited
    workers = {w['key']: w for w in run['workers']}
    assert workers['bad']['status'] == 'failed'
    assert workers['c']['status'] == 'failed'
    assert 'Prerequisite failed' in workers['c']['error']
    assert '[Incomplete: failed] Will fail' in run['result']
    assert 'boom' in run['result']


async def test_browser_sources_and_failures_visible(swarm_client):
    client, app = swarm_client
    headers = await _register(client, 'browser@example.com')

    async def fetcher(url):
        if 'bad' in url:
            raise BrowserFetchError(f'HTTP 404 for {url}')
        return BrowserPage(url=url, title='Example Title', text='useful content')

    # Standalone browser run uses the default planner + browser runner.
    _set_components(app, browser_fetcher=fetcher)
    resp = await client.post('/api/swarm/runs', headers=headers, json={
        'goal': 'read these', 'kind': 'browser',
        'browser_urls': ['https://example.com/good', 'https://example.com/bad'],
    })
    assert resp.status_code == 201, resp.text
    run_id = resp.json()['id']
    run = await _wait_terminal(client, headers, run_id)
    assert run['status'] == 'completed'
    assert run['sources'] == [{'title': 'Example Title', 'url': 'https://example.com/good'}]
    assert 'https://example.com/good' in run['result']
    assert '[Incomplete: failed]' in run['result']  # bad page worker marked

    events_resp = await client.get(f'/api/swarm/runs/{run_id}/events', headers=headers)
    assert events_resp.status_code == 200
    frames = [json.loads(line[6:]) for line in events_resp.text.splitlines()
              if line.startswith('data: ')]
    types = [f['type'] for f in frames]
    assert types[0] == 'plan_created'
    assert 'worker_failed' in types
    assert 'synthesis_started' in types
    assert types[-1] == 'run_completed'
    assert [f['seq'] for f in frames] == sorted(f['seq'] for f in frames)
    progress = [f for f in frames if f['type'] == 'worker_progress']
    assert any(f['data'].get('status') == 'failed' for f in progress)


async def test_refresh_recovery_and_event_resume(swarm_client):
    client, app = swarm_client
    headers = await _register(client, 'refresh@example.com')

    async def planner(goal, kind, urls, max_workers, model):
        return [PlannedTask(key='only', role='Worker', title='Only task')]

    async def runner(task, goal, deps, model, emit):
        return WorkerOutcome(output='final answer')

    _set_components(app, planner=planner, worker_runner=runner)
    resp = await client.post('/api/swarm/runs', headers=headers, json={'goal': 'remember me'})
    run_id = resp.json()['id']
    run = await _wait_terminal(client, headers, run_id)
    # Simulated refresh: fresh GET recovers plan, workers, result.
    again = (await client.get(f'/api/swarm/runs/{run_id}', headers=headers)).json()
    assert again['plan']['tasks'][0]['key'] == 'only'
    assert again['workers'][0]['output'] == 'final answer'
    assert 'final answer' in again['result']
    # Resume stream after seq 2: only later events, still terminal.
    resumed = await client.get(
        f'/api/swarm/runs/{run_id}/events?after_seq=2', headers=headers)
    seqs = [json.loads(line[6:])['seq'] for line in resumed.text.splitlines()
            if line.startswith('data: ')]
    assert seqs and min(seqs) > 2


async def test_cancellation_stops_work_and_emits_terminal(swarm_client):
    client, app = swarm_client
    headers = await _register(client, 'cancel@example.com')
    started = asyncio.Event()

    async def planner(goal, kind, urls, max_workers, model):
        return [PlannedTask(key='slow', role='Worker', title='Slow task')]

    async def runner(task, goal, deps, model, emit):
        started.set()
        await asyncio.sleep(30)
        return WorkerOutcome(output='never')

    _set_components(app, planner=planner, worker_runner=runner)
    resp = await client.post('/api/swarm/runs', headers=headers, json={'goal': 'slow'})
    run_id = resp.json()['id']
    await asyncio.wait_for(started.wait(), timeout=5)
    cancel = await client.post(f'/api/swarm/runs/{run_id}/cancel', headers=headers)
    assert cancel.status_code == 200, cancel.text
    run = await _wait_terminal(client, headers, run_id, timeout=5)
    assert run['status'] == 'cancelled'
    assert run['workers'][0]['status'] == 'cancelled'
    events = await client.get(f'/api/swarm/runs/{run_id}/events', headers=headers)
    types = [json.loads(line[6:])['type'] for line in events.text.splitlines()
             if line.startswith('data: ')]
    assert types[-1] == 'run_cancelled'


async def test_auth_isolation_between_users(swarm_client):
    client, app = swarm_client
    owner = await _register(client, 'owner@example.com')
    other = await _register(client, 'other@example.com')

    async def planner(goal, kind, urls, max_workers, model):
        return [PlannedTask(key='t', role='Worker', title='Task')]

    async def runner(task, goal, deps, model, emit):
        return WorkerOutcome(output='secret-ish')

    _set_components(app, planner=planner, worker_runner=runner)
    resp = await client.post('/api/swarm/runs', headers=owner, json={'goal': 'mine'})
    run_id = resp.json()['id']
    await _wait_terminal(client, owner, run_id)
    for method, path in [('GET', f'/api/swarm/runs/{run_id}'),
                         ('POST', f'/api/swarm/runs/{run_id}/cancel'),
                         ('GET', f'/api/swarm/runs/{run_id}/events')]:
        denied = await client.request(method, path, headers=other)
        assert denied.status_code == 404, (method, path, denied.text)
    unauth = await client.get(f'/api/swarm/runs/{run_id}')
    assert unauth.status_code == 401


async def test_browser_ssrf_guard_blocks_loopback():
    with pytest.raises(BrowserFetchError):
        await fetch_page('http://127.0.0.1:8000/admin')
    with pytest.raises(BrowserFetchError):
        await fetch_page('file:///etc/passwd')
