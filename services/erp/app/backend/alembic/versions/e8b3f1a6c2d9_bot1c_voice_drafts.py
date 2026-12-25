"""BOT-1c: voice messages to CRM drafts, saved after approval in the chat (D200).

Revision ID: e8b3f1a6c2d9
Revises: d4a7c2e9b1f6
Create Date: 2026-11-26

Schema only, no data (the rule for new migrations since ID-3).
"""
from alembic import op
import sqlalchemy as sa

revision = "e8b3f1a6c2d9"
down_revision = "d4a7c2e9b1f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bot_drafts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("binding_id", sa.Integer(),
                  sa.ForeignKey("messenger_bindings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_id", sa.String(length=64), nullable=False),
        sa.Column("message_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("models", sa.JSON(), nullable=False),
        sa.Column("audio_seconds", sa.Integer(), nullable=True),
        sa.Column("language", sa.String(length=8), nullable=True),
        sa.Column("transcript", sa.String(), nullable=True),
        sa.Column("draft", sa.JSON(), nullable=True),
        sa.Column("candidates", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_action", sa.String(length=20), nullable=True),
        sa.Column("person_id", sa.Integer(), nullable=True),
        sa.Column("note_ids", sa.JSON(), nullable=False),
        sa.Column("task_ids", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
    )
    op.create_index("ix_bot_drafts_user_id", "bot_drafts", ["user_id"])
    op.create_index("ix_bot_drafts_created_at", "bot_drafts", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_bot_drafts_created_at", table_name="bot_drafts")
    op.drop_index("ix_bot_drafts_user_id", table_name="bot_drafts")
    op.drop_table("bot_drafts")
