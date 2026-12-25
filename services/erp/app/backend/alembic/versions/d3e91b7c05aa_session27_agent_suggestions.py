"""Session 27: agent_suggestions — the bot proposes, a person accepts

Revision ID: d3e91b7c05aa
Revises: a7c31f9e05b2
Create Date: 2026-08-10

WHAT THIS ADDS
--------------
One new table. No existing table is touched, no data is written, nothing is
backfilled — the whole point of Session 27 was to give the bot a place to write
that is NOT a domain table, so that the three gates keeping it out of the CRM
(D116 method cap, D49 service cap, the token scope list) could stay where they
are.

`tenant_id` IS NULLABLE, and that is a decision rather than laziness: it follows
the D138 shape shared with `tasks`, `projects` and `channels`. Anything reading
this table must use `tenant_scope_or_global`, because the plain scope drops NULL
rows (`IN` is never true for NULL) and would hide exactly the rows nobody writes
a test for.

THERE IS NO STATUS COLUMN, also deliberate. "Still open" is `resolved_at IS
NULL`, asked in the query — the D80/D135 shape. The four resolution columns are
set together by one conditional UPDATE, which is what makes accepting twice
impossible rather than merely unlikely.

The downgrade drops the table, which is honest here: nothing else references it,
and an unaccepted suggestion has produced no domain row by definition. An
ACCEPTED one already lives on as a normal CRM note; only the record of where
that note came from would be lost.
"""
from alembic import op
import sqlalchemy as sa


revision = "d3e91b7c05aa"
down_revision = "a7c31f9e05b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_suggestions",
        sa.Column("id", sa.Integer(), nullable=False),
        # The HUMAN the token names (D115), not the bot. Also the only person
        # who sees this row: the queue is personal.
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False, server_default="bridge"),
        # Which credential filed it — NULL for a browser session. The daily cap
        # counts on this, so the ceiling belongs to the thing that can loop.
        sa.Column("created_by_token_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False, server_default="note"),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_by_user_id", sa.Integer(), nullable=True),
        sa.Column("resolved_action", sa.String(), nullable=True),
        sa.Column("resolved_via", sa.String(), nullable=True),
        sa.Column("resulting_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["created_by_token_id"], ["api_tokens.id"]),
        sa.ForeignKeyConstraint(["resolved_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_agent_suggestions_created_by_user_id",
        "agent_suggestions",
        ["created_by_user_id"],
    )
    op.create_index(
        "ix_agent_suggestions_created_by_token_id",
        "agent_suggestions",
        ["created_by_token_id"],
    )
    op.create_index("ix_agent_suggestions_target_id", "agent_suggestions", ["target_id"])
    op.create_index("ix_agent_suggestions_tenant_id", "agent_suggestions", ["tenant_id"])
    op.create_index("ix_agent_suggestions_created_at", "agent_suggestions", ["created_at"])
    # The open queue and the bell both ask "resolved_at IS NULL" on every read.
    op.create_index("ix_agent_suggestions_resolved_at", "agent_suggestions", ["resolved_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_suggestions_resolved_at", table_name="agent_suggestions")
    op.drop_index("ix_agent_suggestions_created_at", table_name="agent_suggestions")
    op.drop_index("ix_agent_suggestions_tenant_id", table_name="agent_suggestions")
    op.drop_index("ix_agent_suggestions_target_id", table_name="agent_suggestions")
    op.drop_index("ix_agent_suggestions_created_by_token_id", table_name="agent_suggestions")
    op.drop_index("ix_agent_suggestions_created_by_user_id", table_name="agent_suggestions")
    op.drop_table("agent_suggestions")
