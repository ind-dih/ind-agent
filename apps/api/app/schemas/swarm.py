"""Agent Swarm request/response/event schemas (published via OpenAPI)."""
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class SwarmRunKind(str, Enum):
    swarm = 'swarm'
    browser = 'browser'


class SwarmEventType(str, Enum):
    """Ordered progress events streamed by GET /api/swarm/runs/{id}/events.

    - ``plan_created``: planner produced the bounded worker plan (data.plan).
    - ``worker_started``: a worker began executing (worker_key set).
    - ``worker_progress``: intermediate note, e.g. a browser page fetched or
      a browser navigation failure that did not fail the whole worker.
    - ``worker_completed``: worker finished; data.output / data.sources set.
    - ``worker_failed``: worker failed, timed out, or was skipped because a
      prerequisite failed; data.error explains why.
    - ``synthesis_started``: all workers settled; final answer being built.
    - ``run_completed``: terminal; data.result and data.sources are final.
    - ``run_cancelled``: terminal; cancellation stopped outstanding work.
    - ``run_failed``: terminal; planning or synthesis failed (data.error).
    """

    plan_created = 'plan_created'
    worker_started = 'worker_started'
    worker_progress = 'worker_progress'
    worker_completed = 'worker_completed'
    worker_failed = 'worker_failed'
    synthesis_started = 'synthesis_started'
    run_completed = 'run_completed'
    run_cancelled = 'run_cancelled'
    run_failed = 'run_failed'


class CreateSwarmRunRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=8000, description='User goal for the swarm.')
    kind: SwarmRunKind = Field(
        SwarmRunKind.swarm,
        description="'swarm' plans model/browser workers; 'browser' is a standalone "
                    'Browser Agent run over browser_urls (public pages only).',
    )
    model: str = Field('aribhumi-pro', description='Model tier id, same ids as chat.')
    browser_urls: list[str] = Field(
        default_factory=list, max_length=20,
        description='Public http(s) URLs workers may read. Required for kind=browser.',
    )
    max_workers: int | None = Field(
        None, ge=1, le=8,
        description='Optional tighter bound on planned workers (server cap still applies).',
    )

    @field_validator('goal')
    @classmethod
    def goal_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError('Goal cannot be empty')
        return v.strip()


class SourceOut(BaseModel):
    title: str = ''
    url: str


class SwarmWorkerOut(BaseModel):
    id: str
    key: str
    role: str
    title: str
    instructions: str
    expected_output: str
    kind: str
    urls: list[str] = []
    depends_on: list[str] = []
    status: str
    output: str | None = None
    sources: list[SourceOut] = []
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    class Config:
        from_attributes = True


class SwarmRunOut(BaseModel):
    id: str
    goal: str
    kind: str
    model: str
    status: str
    plan: dict[str, Any] = {}
    workers: list[SwarmWorkerOut] = []
    result: str | None = None
    sources: list[SourceOut] = []
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None

    class Config:
        from_attributes = True


class SwarmEventOut(BaseModel):
    """One SSE frame payload. ``seq`` is monotonic per run."""

    seq: int
    type: SwarmEventType
    run_id: str
    worker_key: str | None = None
    data: dict[str, Any] = {}
    created_at: datetime | None = None
