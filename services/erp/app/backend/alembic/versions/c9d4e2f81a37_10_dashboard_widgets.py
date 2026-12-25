"""Session 10: dashboard widgets — user_dashboard_configs table, plus the
follow-up-to-task consolidation (decision the operator 2026-07-25: follow-ups become
REAL tasks, one data source).

Revision ID: c9d4e2f81a37
Revises: b2c8e4a97d31
Create Date: 2026-07-25 12:00:00.000000

Three steps:
1. user_dashboard_configs — per-user ordered widget list (JSONB), no tenant_id
   (the dashboard is a cross-tenant aggregation surface; layout belongs to the
   user).
2. tasks.crm_note_id — back-reference to the CRM note a follow-up task came
   from. Data migration: every crm_note with a follow_up_date becomes an open
   task (title "Follow up: {contact}", the note text as description, due at
   09:00, owner = note author, tenant = note tenant, visibility company —
   follow-ups were visible to everyone before, so they stay that way).
   ALL dated notes migrate, including long-overdue ones: those showed up in the
   old follow-ups section too, so nothing new surfaces.
3. Drop crm_notes.follow_up_date — the task IS the follow-up now.

Downgrade restores the column from the open follow-up tasks and deletes the
migrated tasks (completed ones too — they only exist as follow-up carriers).

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = 'c9d4e2f81a37'
down_revision: Union[str, None] = 'b2c8e4a97d31'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Per-user dashboard layout
    op.create_table(
        'user_dashboard_configs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('widgets', JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('user_id'),
    )
    op.create_index(
        op.f('ix_user_dashboard_configs_user_id'),
        'user_dashboard_configs', ['user_id'],
    )

    # 2. Back-reference for follow-up tasks
    op.add_column('tasks', sa.Column('crm_note_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_tasks_crm_note_id', 'tasks', 'crm_notes', ['crm_note_id'], ['id'],
    )
    op.create_index(op.f('ix_tasks_crm_note_id'), 'tasks', ['crm_note_id'])

    # Data: dated notes become open tasks. COALESCE guards notes whose contact
    # was deleted (target_id has no FK); created_at is inherited so the task's
    # age reflects when the follow-up was actually set. 09:00 matches the
    # frontend's default-time convention for tasks.
    op.execute("""
        INSERT INTO tasks (
            tenant_id, owner_user_id, title, description, due_date,
            recurrence_interval, links, visibility,
            contact_id, contact_type, crm_note_id, created_at
        )
        SELECT
            n.tenant_id,
            n.author_id,
            'Follow up: ' || COALESCE(
                CASE WHEN n.target_type = 'person'
                     THEN (SELECT TRIM(p.first_name || ' ' || p.last_name)
                           FROM persons p WHERE p.id = n.target_id)
                     ELSE (SELECT c.name FROM companies c WHERE c.id = n.target_id)
                END,
                '(deleted contact)'),
            n.content,
            n.follow_up_date::timestamp + interval '9 hours',
            1,
            '[]'::jsonb,
            'company',
            n.target_id,
            n.target_type,
            n.id,
            n.created_at
        FROM crm_notes n
        WHERE n.follow_up_date IS NOT NULL
    """)

    # 3. The note column goes — the task is the single source of truth.
    op.drop_column('crm_notes', 'follow_up_date')


def downgrade() -> None:
    op.add_column('crm_notes', sa.Column('follow_up_date', sa.Date(), nullable=True))
    # Restore the date from the OPEN follow-up task (an already-completed
    # follow-up had no visible date in the pre-migration UI either).
    op.execute("""
        UPDATE crm_notes n
        SET follow_up_date = t.due_date::date
        FROM tasks t
        WHERE t.crm_note_id = n.id AND t.completed_at IS NULL
    """)
    op.execute("DELETE FROM tasks WHERE crm_note_id IS NOT NULL")
    op.drop_index(op.f('ix_tasks_crm_note_id'), table_name='tasks')
    op.drop_constraint('fk_tasks_crm_note_id', 'tasks', type_='foreignkey')
    op.drop_column('tasks', 'crm_note_id')
    op.drop_index(op.f('ix_user_dashboard_configs_user_id'), table_name='user_dashboard_configs')
    op.drop_table('user_dashboard_configs')
