"""Agent Swarm endpoints.

UI/Claude consumption guide:
1. POST /api/swarm/runs -> run id (status pending/planning).
2. GET /api/swarm/runs/{id}/events -> SSE stream. Each frame is
   ``id: <seq>`` + ``event: <type>`` + ``data: <SwarmEventOut JSON>``.
   Event types: plan_created, worker_started, worker_progress,
   worker_completed, worker_failed, synthesis_started, run_completed,
   run_cancelled, run_failed (see SwarmEventType). The stream replays
   persisted events first, then live events, and closes after a terminal
   event (run_completed / run_cancelled / run_failed).
3. On refresh/reconnect, GET /api/swarm/runs/{id} for plan + worker states
   + final result, and resume the stream with ?after_seq=<last seq> or the
   Last-Event-ID header so no event is missed or duplicated.
4. POST /api/swarm/runs/{id}/cancel stops outstanding workers and yields a
   terminal run_cancelled event.
"""
import asyncio
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..config import get_settings
from ..database import AsyncSessionLocal, get_db
from ..models.swarm import RUN_ACTIVE_STATUSES, RUN_TERMINAL_STATUSES, SwarmEvent, SwarmRun
from ..models.user import User
from ..schemas.swarm import CreateSwarmRunRequest, SwarmEventOut, SwarmRunOut
from ..services.swarm import SwarmComponents, launch_run, request_cancel
from ..utils.auth import get_current_user

router = APIRouter(prefix='/api/swarm', tags=['swarm'])


def get_session_factory():
    """Seam: tests override with their SQLite session factory."""
    return AsyncSessionLocal


def get_swarm_components() -> SwarmComponents:
    """Seam: tests override with fake planner/runner/synthesizer/fetcher."""
    return SwarmComponents()


async def _own_run(db: AsyncSession, run_id: str, user: User) -> SwarmRun:
    result = await db.execute(
        select(SwarmRun)
        .options(selectinload(SwarmRun.workers))
        .where(SwarmRun.id == run_id, SwarmRun.user_id == user.id)
    )
    run = result.scalar_one_or_none()
    if not run:
        # 404 (not 403) so other users' runs are indistinguishable.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Swarm run not found')
    return run


@router.post('/runs', response_model=SwarmRunOut, status_code=status.HTTP_201_CREATED)
async def create_run(
    payload: CreateSwarmRunRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_factory=Depends(get_session_factory),
    components: SwarmComponents = Depends(get_swarm_components),
):
    """Create and start a persistent swarm (or standalone browser) run."""
    settings = get_settings()
    if payload.kind.value == 'browser' and not payload.browser_urls:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='browser_urls is required for kind=browser',
        )
    active = await db.execute(
        select(func.count()).select_from(SwarmRun).where(
            SwarmRun.user_id == current_user.id,
            SwarmRun.status.in_(RUN_ACTIVE_STATUSES),
        )
    )
    if (active.scalar() or 0) >= settings.swarm_max_active_runs_per_user:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail='Too many active swarm runs; wait for one to finish or cancel it',
        )
    max_workers = min(payload.max_workers or settings.swarm_max_workers,
                      settings.swarm_max_workers)
    run = SwarmRun(
        id=str(uuid.uuid4()),
        user_id=current_user.id,
        goal=payload.goal,
        kind=payload.kind.value,
        model=payload.model,
        status='pending',
        plan={'browser_urls': payload.browser_urls, 'max_workers': max_workers},
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    launch_run(run.id, session_factory, components)
    run.__dict__['workers'] = []
    return SwarmRunOut.model_validate(run)


@router.get('/runs', response_model=list[SwarmRunOut])
async def list_runs(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(SwarmRun)
        .options(selectinload(SwarmRun.workers))
        .where(SwarmRun.user_id == current_user.id)
        .order_by(SwarmRun.created_at.desc())
        .limit(50)
    )
    return [SwarmRunOut.model_validate(r) for r in result.scalars().all()]


@router.get('/runs/{run_id}', response_model=SwarmRunOut)
async def get_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Recover plan, worker states, and final result after a refresh."""
    run = await _own_run(db, run_id, current_user)
    return SwarmRunOut.model_validate(run)


@router.post('/runs/{run_id}/cancel', response_model=SwarmRunOut)
async def cancel_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Cancel a run: outstanding workers stop, terminal run_cancelled event."""
    run = await _own_run(db, run_id, current_user)
    if run.status in RUN_TERMINAL_STATUSES:
        return SwarmRunOut.model_validate(run)
    if not request_cancel(run_id):
        # Not executing in this process (e.g. after restart): settle directly.
        from datetime import datetime, timezone
        run.status = 'cancelled'
        run.finished_at = datetime.now(timezone.utc)
        for worker in run.workers:
            if worker.status in ('pending', 'running'):
                worker.status = 'cancelled'
                worker.finished_at = run.finished_at
        max_seq = await db.execute(
            select(func.max(SwarmEvent.seq)).where(SwarmEvent.run_id == run_id))
        db.add(SwarmEvent(
            id=str(uuid.uuid4()), run_id=run_id, seq=(max_seq.scalar() or 0) + 1,
            type='run_cancelled', data={},
        ))
        await db.commit()
        await db.refresh(run)
    else:
        run.status = 'cancelling'
        await db.commit()
    run = await _own_run(db, run_id, current_user)
    return SwarmRunOut.model_validate(run)


@router.get(
    '/runs/{run_id}/events',
    responses={200: {'model': SwarmEventOut,
                     'description': 'SSE stream of SwarmEventOut frames; '
                                    'replays persisted events, then live events, '
                                    'closing after a terminal event.'}},
)
async def stream_events(
    run_id: str,
    request: Request,
    after_seq: int = 0,
    last_event_id: str | None = Header(default=None, alias='Last-Event-ID'),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_factory=Depends(get_session_factory),
):
    """Stream ordered progress events (SSE). Resume via after_seq/Last-Event-ID."""
    await _own_run(db, run_id, current_user)
    if last_event_id and last_event_id.isdigit():
        after_seq = max(after_seq, int(last_event_id))

    async def generate():
        seq = after_seq
        while True:
            if await request.is_disconnected():
                return
            async with session_factory() as session:
                result = await session.execute(
                    select(SwarmEvent)
                    .where(SwarmEvent.run_id == run_id, SwarmEvent.seq > seq)
                    .order_by(SwarmEvent.seq.asc())
                )
                events = list(result.scalars().all())
                run = await session.get(SwarmRun, run_id)
                run_status = run.status if run else 'failed'
            terminal_seen = False
            for event in events:
                seq = event.seq
                payload = SwarmEventOut(
                    seq=event.seq, type=event.type, run_id=run_id,
                    worker_key=event.worker_key, data=event.data or {},
                    created_at=event.created_at,
                )
                yield (f'id: {event.seq}\nevent: {event.type}\n'
                       f'data: {json.dumps(payload.model_dump(mode="json"))}\n\n')
                if event.type in ('run_completed', 'run_cancelled', 'run_failed'):
                    terminal_seen = True
            if terminal_seen:
                return
            if run_status in RUN_TERMINAL_STATUSES and not events:
                return
            await asyncio.sleep(0.2)

    return StreamingResponse(
        generate(),
        media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )
