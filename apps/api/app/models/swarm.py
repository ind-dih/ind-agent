"""Agent Swarm persistence: runs, workers, and ordered progress events.

A run survives client refresh: plan, worker states, events, and the final
synthesis are all stored in the database.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database import Base

# Run lifecycle: pending -> planning -> running -> synthesizing ->
# completed | failed | cancelled (cancelling is a transient state).
RUN_TERMINAL_STATUSES = ('completed', 'failed', 'cancelled')
RUN_ACTIVE_STATUSES = ('pending', 'planning', 'running', 'synthesizing', 'cancelling')

# Worker lifecycle: pending -> running -> completed | failed | cancelled.
WORKER_TERMINAL_STATUSES = ('completed', 'failed', 'cancelled')


class SwarmRun(Base):
    __tablename__ = 'swarm_runs'

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True
    )
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default='swarm', server_default='swarm')
    model: Mapped[str] = mapped_column(String(128), nullable=False, default='aribhumi-pro', server_default='aribhumi-pro')
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='pending', server_default='pending', index=True)
    plan: Mapped[dict] = mapped_column(JSON, default=dict, server_default='{}', nullable=False)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources: Mapped[list] = mapped_column(JSON, default=list, server_default='[]', nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workers: Mapped[list['SwarmWorker']] = relationship(
        'SwarmWorker', back_populates='run', cascade='all, delete-orphan',
        order_by='SwarmWorker.position',
    )
    events: Mapped[list['SwarmEvent']] = relationship(
        'SwarmEvent', back_populates='run', cascade='all, delete-orphan',
        order_by='SwarmEvent.seq',
    )


class SwarmWorker(Base):
    __tablename__ = 'swarm_workers'

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey('swarm_runs.id', ondelete='CASCADE'), nullable=False, index=True
    )
    # Stable key inside the plan (e.g. "research-1"); dependencies reference keys.
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    role: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default='', server_default='')
    expected_output: Mapped[str] = mapped_column(Text, nullable=False, default='', server_default='')
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default='model', server_default='model')
    urls: Mapped[list] = mapped_column(JSON, default=list, server_default='[]', nullable=False)
    depends_on: Mapped[list] = mapped_column(JSON, default=list, server_default='[]', nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='pending', server_default='pending', index=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources: Mapped[list] = mapped_column(JSON, default=list, server_default='[]', nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    run: Mapped['SwarmRun'] = relationship('SwarmRun', back_populates='workers')


class SwarmEvent(Base):
    __tablename__ = 'swarm_events'

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey('swarm_runs.id', ondelete='CASCADE'), nullable=False, index=True
    )
    # Monotonic per-run sequence; clients resume with ?after_seq= / Last-Event-ID.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    worker_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict, server_default='{}', nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    run: Mapped['SwarmRun'] = relationship('SwarmRun', back_populates='events')
