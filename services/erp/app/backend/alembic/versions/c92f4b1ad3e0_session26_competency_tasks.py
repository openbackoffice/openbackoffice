"""Session 26 Block B: competency_tasks

Revision ID: c92f4b1ad3e0
Revises: f1c8a4d20e77
Create Date: 2026-08-12

A second revision rather than columns on the first, because Block B is the
session's PR cut: part A can ship, be deployed and be used without a skills check
existing at all. Two revisions make that a real option instead of a plan.

NO tenant_id, deliberately — see the model docstring and the entry in
DataModels.md. Working out change from a 500 note is the same task at the resort
and at the holding company.

The table ships EMPTY. `scripts/seed_competency_tasks.py` loads a placeholder set
that the operator and a colleague replace with their own wording; seeding questions from
here would put text nobody agreed to in front of a job applicant.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "c92f4b1ad3e0"
down_revision = "f1c8a4d20e77"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "competency_tasks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(), nullable=False),
        sa.Column("prompt", sa.String(), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        # NULL for writing tasks and for free-entry tasks that are not scored.
        sa.Column("correct_answer", sa.String(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_competency_tasks_section", "competency_tasks", ["section"])


def downgrade() -> None:
    op.drop_index("ix_competency_tasks_section", table_name="competency_tasks")
    op.drop_table("competency_tasks")
