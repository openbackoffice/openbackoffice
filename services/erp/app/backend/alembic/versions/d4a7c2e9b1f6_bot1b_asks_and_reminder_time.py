"""BOT-1b: free questions to the messenger assistant, and the morning-list time per user (D199).

Revision ID: d4a7c2e9b1f6
Revises: c7e2a9d41f58
Create Date: 2026-11-25

Schema only, no data (the rule for new migrations since ID-3). The new column
gets its default from the server, so every existing account keeps the 07:30 the
bot used before (blueprint E101: "the default stays 07:30").
"""
from alembic import op
import sqlalchemy as sa

revision = "d4a7c2e9b1f6"
down_revision = "c7e2a9d41f58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("messenger_reminder", sa.String(length=5), nullable=False, server_default="07:30"),
    )
    op.create_table(
        "bot_asks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("via", sa.String(length=20), nullable=False, server_default="api"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("question", sa.String(length=1000), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("models", sa.JSON(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("answer", sa.String(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
    )
    op.create_index("ix_bot_asks_user_id", "bot_asks", ["user_id"])
    op.create_index("ix_bot_asks_created_at", "bot_asks", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_bot_asks_created_at", table_name="bot_asks")
    op.drop_index("ix_bot_asks_user_id", table_name="bot_asks")
    op.drop_table("bot_asks")
    op.drop_column("users", "messenger_reminder")
