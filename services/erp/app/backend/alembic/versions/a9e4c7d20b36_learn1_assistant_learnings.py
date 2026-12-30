"""LEARN-1: what the team taught the assistant, and the questions it could not answer (D201).

Revision ID: a9e4c7d20b36
Revises: c4d8e1a7b352
Create Date: 2026-12-26

Schema only, no data. Existing asks are questions (`kind`), and none is listed
as a gap: whether an old one was answered is not something to guess afterwards.
"""
from alembic import op
import sqlalchemy as sa

revision = "a9e4c7d20b36"
down_revision = "c4d8e1a7b352"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "assistant_learnings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("text", sa.String(length=1000), nullable=False),
        sa.Column("questions", sa.JSON(), nullable=False),
        sa.Column("names", sa.JSON(), nullable=False),
        sa.Column("target_ref", sa.String(length=500), nullable=True),
        sa.Column("modules", sa.JSON(), nullable=False),
        sa.Column("personal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_assistant_learnings_tenant_id", "assistant_learnings", ["tenant_id"])
    op.create_index("ix_assistant_learnings_user_id", "assistant_learnings", ["user_id"])
    op.add_column("bot_asks", sa.Column("kind", sa.String(length=10), nullable=False, server_default="question"))
    op.add_column("bot_asks", sa.Column("gap", sa.String(length=12), nullable=True))
    op.add_column("bot_asks", sa.Column("pending", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("bot_asks", "pending")
    op.drop_column("bot_asks", "gap")
    op.drop_column("bot_asks", "kind")
    op.drop_index("ix_assistant_learnings_user_id", table_name="assistant_learnings")
    op.drop_index("ix_assistant_learnings_tenant_id", table_name="assistant_learnings")
    op.drop_table("assistant_learnings")
