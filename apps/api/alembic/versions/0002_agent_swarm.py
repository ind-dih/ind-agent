"""agent swarm runs/workers/events

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-14 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'b2c3d4e5f6a7'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'swarm_runs',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('goal', sa.Text(), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False, server_default='swarm'),
        sa.Column('model', sa.String(128), nullable=False, server_default='aribhumi-pro'),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('plan', sa.JSON(), nullable=False, server_default='{}'),
        sa.Column('result', sa.Text(), nullable=True),
        sa.Column('sources', sa.JSON(), nullable=False, server_default='[]'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_swarm_runs_user_id', 'swarm_runs', ['user_id'])
    op.create_index('ix_swarm_runs_status', 'swarm_runs', ['status'])

    op.create_table(
        'swarm_workers',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('run_id', sa.String(36),
                  sa.ForeignKey('swarm_runs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('key', sa.String(64), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('role', sa.String(128), nullable=False),
        sa.Column('title', sa.String(512), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False, server_default=''),
        sa.Column('expected_output', sa.Text(), nullable=False, server_default=''),
        sa.Column('kind', sa.String(16), nullable=False, server_default='model'),
        sa.Column('urls', sa.JSON(), nullable=False, server_default='[]'),
        sa.Column('depends_on', sa.JSON(), nullable=False, server_default='[]'),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('output', sa.Text(), nullable=True),
        sa.Column('sources', sa.JSON(), nullable=False, server_default='[]'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_swarm_workers_run_id', 'swarm_workers', ['run_id'])
    op.create_index('ix_swarm_workers_status', 'swarm_workers', ['status'])

    op.create_table(
        'swarm_events',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('run_id', sa.String(36),
                  sa.ForeignKey('swarm_runs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('type', sa.String(32), nullable=False),
        sa.Column('worker_key', sa.String(64), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False, server_default='{}'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index('ix_swarm_events_run_id', 'swarm_events', ['run_id'])
    op.create_index('ix_swarm_events_type', 'swarm_events', ['type'])


def downgrade() -> None:
    op.drop_table('swarm_events')
    op.drop_table('swarm_workers')
    op.drop_table('swarm_runs')
