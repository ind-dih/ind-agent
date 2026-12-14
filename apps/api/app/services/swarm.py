"""Agent Swarm executor: plan -> concurrent workers -> synthesis.

Runs/workers/events are persisted so a client refresh recovers progress.
Workers are bounded by the plan (they cannot spawn workers or nested
swarms) and by a configured concurrency cap. Planner, worker runner,
synthesizer, and browser fetcher are injectable seams for tests.
"""
import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import get_settings
from ..models.swarm import RUN_TERMINAL_STATUSES, SwarmEvent, SwarmRun, SwarmWorker
from .browser_agent import browse_urls


@dataclass
class PlannedTask:
    key: str
    role: str
    title: str
    instructions: str = ''
    expected_output: str = ''
    kind: str = 'model'  # model | browser
    urls: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)


@dataclass
class WorkerOutcome:
    output: str
    sources: list[dict] = field(default_factory=list)


@dataclass
class SwarmComponents:
    """Injectable seams. Defaults use the model provider + browser agent."""
    planner: object = None        # async (goal, kind, browser_urls, max_workers, model) -> list[PlannedTask]
    worker_runner: object = None  # async (task, goal, dep_outputs, model, emit) -> WorkerOutcome
    synthesizer: object = None    # async (goal, workers) -> str
    browser_fetcher: object = None  # async (url) -> BrowserPage


def validate_plan(tasks: list[PlannedTask], max_workers: int) -> list[PlannedTask]:
    if not tasks:
        raise ValueError('Plan produced no worker tasks')
    tasks = tasks[:max_workers]
    keys = [t.key for t in tasks]
    if len(set(keys)) != len(keys):
        raise ValueError('Plan has duplicate worker keys')
    known = set(keys)
    for t in tasks:
        t.depends_on = [d for d in t.depends_on if d in known and d != t.key]
        if t.kind not in ('model', 'browser'):
            t.kind = 'browser' if t.urls else 'model'
    # Cycle check (Kahn); on cycle, drop dependencies rather than deadlock.
    remaining = {t.key: set(t.depends_on) for t in tasks}
    progressed = True
    while remaining and progressed:
        progressed = False
        for key in list(remaining):
            if not remaining[key]:
                del remaining[key]
                for deps in remaining.values():
                    deps.discard(key)
                progressed = True
    if remaining:
        for t in tasks:
            if t.key in remaining:
                t.depends_on = []
    return tasks


def _provider_configured(model_id: str) -> bool:
    from .ai import MODEL_MAP
    settings = get_settings()
    provider = MODEL_MAP.get(model_id, MODEL_MAP['aribhumi-pro'])['provider']
    return bool({
        'anthropic': settings.anthropic_api_key,
        'openai': settings.openai_api_key,
        'google': settings.google_api_key,
    }.get(provider))


async def _model_text(prompt: str, model_id: str, system: str | None = None) -> str:
    from .ai import stream_chat
    parts: list[str] = []
    async for line in stream_chat(
        messages=[{'role': 'user', 'content': prompt}], model_id=model_id,
        system_prompt=system, temperature=0.3,
    ):
        if line.startswith('data: '):
            try:
                payload = json.loads(line[6:].strip())
            except Exception:
                continue
            if payload.get('type') == 'delta':
                parts.append(payload.get('text', ''))
            elif payload.get('type') == 'error':
                raise RuntimeError(payload.get('message', 'provider error'))
    return ''.join(parts).strip()


async def default_planner(goal, kind, browser_urls, max_workers, model) -> list[PlannedTask]:
    if kind == 'browser' or not _provider_configured(model):
        # Deterministic bounded plan: one browser worker per URL, else one
        # research worker (which will surface the missing-provider failure).
        if browser_urls:
            return [
                PlannedTask(
                    key=f'browser-{i + 1}', role='Browser Agent',
                    title=f'Read {url}', kind='browser', urls=[url],
                    instructions=f'Fetch and extract the public page for the goal: {goal}',
                    expected_output='Page title, key content, and source URL.',
                )
                for i, url in enumerate(browser_urls[:max_workers])
            ]
        return [PlannedTask(
            key='research-1', role='Researcher', title='Work on the goal',
            instructions=goal, expected_output='A complete answer to the goal.',
        )]
    prompt = (
        f'Goal: {goal}\n'
        f'Available public URLs for browser workers: {browser_urls or "none"}\n'
        f'Plan at most {max_workers} worker tasks. Independent tasks run '
        'concurrently; use depends_on only for real prerequisites. Workers '
        'cannot spawn other workers. Reply with ONLY a JSON array of objects: '
        '{"key","role","title","instructions","expected_output",'
        '"kind":"model"|"browser","urls":[],"depends_on":[]}'
    )
    raw = await _model_text(prompt, model, system='You are a task planner. Output JSON only.')
    match = re.search(r'\[.*\]', raw, re.DOTALL)
    if not match:
        raise ValueError('Planner did not return a JSON task list')
    items = json.loads(match.group(0))
    return [
        PlannedTask(
            key=str(it.get('key') or f'task-{i + 1}'),
            role=str(it.get('role') or 'Worker'),
            title=str(it.get('title') or f'Task {i + 1}'),
            instructions=str(it.get('instructions') or ''),
            expected_output=str(it.get('expected_output') or ''),
            kind=str(it.get('kind') or 'model'),
            urls=[str(u) for u in it.get('urls') or []],
            depends_on=[str(d) for d in it.get('depends_on') or []],
        )
        for i, it in enumerate(items)
    ]


async def default_worker_runner(task, goal, dep_outputs, model, emit, browser_fetcher=None):
    if task.kind == 'browser' or task.urls:
        async def on_event(evt):
            await emit('worker_progress', task.key, evt)
        result = await browse_urls(task.urls, fetcher=browser_fetcher, on_event=on_event)
        if not result.pages:
            errors = '; '.join(f"{f['url']}: {f['error']}" for f in result.failures)
            raise RuntimeError(f'Browser Agent could not read any page. {errors}')
        sections = []
        sources = []
        for page in result.pages:
            sections.append(f'## {page.title or page.url}\nSource: {page.url}\n\n{page.text}')
            sources.append({'title': page.title, 'url': page.url})
        for failure in result.failures:
            sections.append(f"## [Failed to load] {failure['url']}\n{failure['error']}")
        return WorkerOutcome(output='\n\n'.join(sections), sources=sources)
    if not _provider_configured(model):
        raise RuntimeError('No model provider API key configured for this model tier')
    context = '\n\n'.join(f'[{k} output]\n{v}' for k, v in dep_outputs.items())
    prompt = (
        f'Overall goal: {goal}\nYour role: {task.role}\nTask: {task.title}\n'
        f'Instructions: {task.instructions}\nExpected output: {task.expected_output}\n'
        + (f'\nPrerequisite outputs:\n{context}\n' if context else '')
        + '\nDo only your task. You cannot spawn other workers.'
    )
    text = await _model_text(prompt, model)
    if not text:
        raise RuntimeError('Model returned an empty worker output')
    return WorkerOutcome(output=text)


async def default_synthesizer(goal, workers) -> str:
    """Deterministic synthesis: preserves sources and marks failures."""
    lines = [f'# Result\n\nGoal: {goal}\n']
    sources: list[dict] = []
    for w in workers:
        if w.status == 'completed':
            lines.append(f'## {w.title} ({w.role})\n\n{w.output or ""}\n')
            sources.extend(w.sources or [])
        else:
            lines.append(
                f'## [Incomplete: {w.status}] {w.title} ({w.role})\n\n'
                f'This task did not complete. {w.error or ""}\n'
            )
    seen: set[str] = set()
    unique = [s for s in sources if s.get('url') and not (s['url'] in seen or seen.add(s['url']))]
    if unique:
        lines.append('## Sources\n' + '\n'.join(
            f"- [{s.get('title') or s['url']}]({s['url']})" for s in unique))
    return '\n'.join(lines)


# Registry of in-flight runs in this process: run_id -> (task, cancel_event)
_active: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}


def request_cancel(run_id: str) -> bool:
    entry = _active.get(run_id)
    if not entry:
        return False
    entry[1].set()
    return True


class SwarmExecutor:
    def __init__(self, session_factory: async_sessionmaker, components: SwarmComponents | None = None):
        self.session_factory = session_factory
        self.components = components or SwarmComponents()
        self.settings = get_settings()
        self._lock = asyncio.Lock()
        self._seq = 0

    async def _emit(self, run_id: str, type_: str, worker_key: str | None, data: dict):
        async with self._lock:
            self._seq += 1
            seq = self._seq
            async with self.session_factory() as db:
                db.add(SwarmEvent(
                    id=str(uuid.uuid4()), run_id=run_id, seq=seq,
                    type=type_, worker_key=worker_key, data=data,
                ))
                await db.commit()
        return seq

    async def _update_run(self, run_id: str, **fields):
        async with self._lock:
            async with self.session_factory() as db:
                run = await db.get(SwarmRun, run_id)
                if run:
                    for k, v in fields.items():
                        setattr(run, k, v)
                    await db.commit()

    async def _update_worker(self, worker_id: str, **fields):
        async with self._lock:
            async with self.session_factory() as db:
                worker = await db.get(SwarmWorker, worker_id)
                if worker:
                    for k, v in fields.items():
                        setattr(worker, k, v)
                    await db.commit()

    async def run(self, run_id: str, cancel_event: asyncio.Event):
        try:
            await asyncio.wait_for(
                self._run_inner(run_id, cancel_event),
                timeout=self.settings.swarm_run_timeout_seconds,
            )
        except asyncio.TimeoutError:
            await self._finish(run_id, 'failed', error='Run timed out')
            await self._emit(run_id, 'run_failed', None, {'error': 'Run timed out'})
        except asyncio.CancelledError:
            await self._finish(run_id, 'cancelled')
            await self._emit(run_id, 'run_cancelled', None, {})
            raise
        finally:
            _active.pop(run_id, None)

    async def _finish(self, run_id: str, status: str, **fields):
        await self._update_run(
            run_id, status=status, finished_at=datetime.now(timezone.utc), **fields)

    async def _run_inner(self, run_id: str, cancel_event: asyncio.Event):
        async with self.session_factory() as db:
            run = await db.get(SwarmRun, run_id)
            if run is None or run.status in RUN_TERMINAL_STATUSES:
                return
            goal, kind, model = run.goal, run.kind, run.model
            browser_urls = list((run.plan or {}).get('browser_urls') or [])
            max_workers = int((run.plan or {}).get('max_workers')
                              or self.settings.swarm_max_workers)
            existing = await db.execute(
                select(func.max(SwarmEvent.seq)).where(SwarmEvent.run_id == run_id))
            self._seq = existing.scalar() or 0

        await self._update_run(run_id, status='planning')
        planner = self.components.planner or default_planner
        try:
            tasks = validate_plan(
                await planner(goal, kind, browser_urls, max_workers, model), max_workers)
        except Exception as exc:
            await self._finish(run_id, 'failed', error=f'Planning failed: {exc}')
            await self._emit(run_id, 'run_failed', None, {'error': f'Planning failed: {exc}'})
            return

        plan_dict = {'tasks': [vars(t) for t in tasks], 'browser_urls': browser_urls,
                     'max_workers': max_workers}
        workers: dict[str, SwarmWorker] = {}
        async with self._lock:
            async with self.session_factory() as db:
                run = await db.get(SwarmRun, run_id)
                run.plan = plan_dict
                run.status = 'running'
                for i, t in enumerate(tasks):
                    w = SwarmWorker(
                        id=str(uuid.uuid4()), run_id=run_id, key=t.key, position=i,
                        role=t.role, title=t.title, instructions=t.instructions,
                        expected_output=t.expected_output, kind=t.kind, urls=t.urls,
                        depends_on=t.depends_on, status='pending',
                    )
                    db.add(w)
                    workers[t.key] = w
                await db.commit()
        await self._emit(run_id, 'plan_created', None, {'plan': plan_dict})

        if cancel_event.is_set():
            await self._cancel_all(run_id, workers)
            return

        semaphore = asyncio.Semaphore(max(1, self.settings.swarm_max_concurrency))
        states: dict[str, str] = {t.key: 'pending' for t in tasks}
        outputs: dict[str, str] = {}
        running: dict[str, asyncio.Task] = {}

        async def execute(task: PlannedTask):
            async with semaphore:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                worker = workers[task.key]
                await self._update_worker(
                    worker.id, status='running', started_at=datetime.now(timezone.utc))
                await self._emit(run_id, 'worker_started', task.key,
                                 {'title': task.title, 'role': task.role})

                async def emit(type_, key, data):
                    await self._emit(run_id, type_, key, data)

                runner = self.components.worker_runner
                if runner is None:
                    async def runner(t, g, deps, m, e):
                        return await default_worker_runner(
                            t, g, deps, m, e,
                            browser_fetcher=self.components.browser_fetcher)
                dep_outputs = {d: outputs[d] for d in task.depends_on if d in outputs}
                outcome = await asyncio.wait_for(
                    runner(task, goal, dep_outputs, model, emit),
                    timeout=self.settings.swarm_worker_timeout_seconds,
                )
                outputs[task.key] = outcome.output
                await self._update_worker(
                    worker.id, status='completed', output=outcome.output,
                    sources=outcome.sources, finished_at=datetime.now(timezone.utc))
                await self._emit(run_id, 'worker_completed', task.key, {
                    'output': outcome.output, 'sources': outcome.sources})

        pending = {t.key: t for t in tasks}
        while pending or running:
            if cancel_event.is_set():
                for t in running.values():
                    t.cancel()
                if running:
                    await asyncio.gather(*running.values(), return_exceptions=True)
                await self._cancel_all(run_id, workers, states)
                return
            # Skip tasks whose prerequisite failed/cancelled (visible failure).
            for key in list(pending):
                task = pending[key]
                failed_deps = [d for d in task.depends_on
                               if states.get(d) in ('failed', 'cancelled')]
                if failed_deps:
                    del pending[key]
                    states[key] = 'failed'
                    error = f"Prerequisite failed: {', '.join(failed_deps)}"
                    await self._update_worker(
                        workers[key].id, status='failed', error=error,
                        finished_at=datetime.now(timezone.utc))
                    await self._emit(run_id, 'worker_failed', key, {'error': error})
            for key in list(pending):
                task = pending[key]
                if all(states.get(d) == 'completed' for d in task.depends_on):
                    del pending[key]
                    states[key] = 'running'
                    running[key] = asyncio.create_task(execute(task))
            if not running:
                if pending:  # should not happen after validation
                    break
                continue
            done, _ = await asyncio.wait(
                running.values(), timeout=0.2, return_when=asyncio.FIRST_COMPLETED)
            for key in list(running):
                if running[key] in done:
                    exc = running[key].exception() if not running[key].cancelled() else None
                    del running[key]
                    if cancel_event.is_set():
                        states[key] = 'cancelled'
                    elif exc is None and not isinstance(exc, asyncio.CancelledError):
                        states[key] = 'completed' if key in outputs else 'failed'
                        if states[key] == 'failed':
                            await self._mark_worker_failed(run_id, workers[key], 'Worker produced no output')
                    else:
                        states[key] = 'failed'
                        await self._mark_worker_failed(run_id, workers[key], str(exc) or type(exc).__name__)

        if cancel_event.is_set():
            await self._cancel_all(run_id, workers, states)
            return

        await self._update_run(run_id, status='synthesizing')
        await self._emit(run_id, 'synthesis_started', None, {})
        async with self.session_factory() as db:
            result = await db.execute(
                select(SwarmWorker).where(SwarmWorker.run_id == run_id)
                .order_by(SwarmWorker.position))
            final_workers = list(result.scalars().all())
        synthesizer = self.components.synthesizer or default_synthesizer
        try:
            answer = await synthesizer(goal, final_workers)
        except Exception as exc:
            await self._finish(run_id, 'failed', error=f'Synthesis failed: {exc}')
            await self._emit(run_id, 'run_failed', None, {'error': f'Synthesis failed: {exc}'})
            return
        sources, seen = [], set()
        for w in final_workers:
            for s in w.sources or []:
                if s.get('url') and s['url'] not in seen:
                    seen.add(s['url'])
                    sources.append(s)
        await self._finish(run_id, 'completed', result=answer, sources=sources)
        await self._emit(run_id, 'run_completed', None,
                         {'result': answer, 'sources': sources})

    async def _mark_worker_failed(self, run_id, worker, error: str):
        await self._update_worker(
            worker.id, status='failed', error=error,
            finished_at=datetime.now(timezone.utc))
        await self._emit(run_id, 'worker_failed', worker.key, {'error': error})

    async def _cancel_all(self, run_id, workers, states=None):
        for key, worker in workers.items():
            if states is None or states.get(key) not in ('completed', 'failed'):
                await self._update_worker(
                    worker.id, status='cancelled',
                    finished_at=datetime.now(timezone.utc))
        await self._finish(run_id, 'cancelled')
        await self._emit(run_id, 'run_cancelled', None, {})


def launch_run(run_id: str, session_factory, components: SwarmComponents | None = None):
    executor = SwarmExecutor(session_factory, components)
    cancel_event = asyncio.Event()
    task = asyncio.create_task(executor.run(run_id, cancel_event))
    _active[run_id] = (task, cancel_event)
    return task
