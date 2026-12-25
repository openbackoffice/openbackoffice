"""BOT-1c, second run-through: a CRM draft can come from typed text too.

Revision ID: f2c7a9d4b1e3
Revises: e8b3f1a6c2d9
Create Date: 2026-11-27

Schema only, no data (the rule for new migrations since ID-3). Every existing
row came from a voice message, which the server default says.
"""
from alembic import op
import sqlalchemy as sa

revision = "f2c7a9d4b1e3"
down_revision = "e8b3f1a6c2d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bot_drafts", sa.Column("source", sa.String(length=8), nullable=False,
                                          server_default="voice"))


def downgrade() -> None:
    op.drop_column("bot_drafts", "source")
