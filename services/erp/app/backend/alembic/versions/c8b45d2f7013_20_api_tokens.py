"""Session 20: personal, read-only API tokens for the the bot bridge.

The Telegram bot has to answer "meine Tasks" with the tasks of the person who
typed the command (the operator’s scope-sync answer, 2026-07-29). A single service
account cannot do that — it sees only `visibility == "company"` rows — so a
token names a USER and inherits that user's rights, minus every write.

No data migration and nothing to backfill: this table is empty until an admin
issues the first token in Settings -> Integrations. `users.service_token_hash`
stays where it is, unread by any code path before or after this change; it is
the Session-1 sketch that this table supersedes, and dropping a column is not
worth a second migration on a system that goes live in a few weeks.

Revision ID: c8b45d2f7013
Revises: b6c3e9107f42
Create Date: 2026-07-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c8b45d2f7013"
down_revision: Union[str, None] = "b6c3e9107f42"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="read"),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_api_tokens_user_id"), "api_tokens", ["user_id"])
    # Unique: the hash IS the credential, and the lookup on every bot request is
    # a plain WHERE on it. A duplicate would mean two rows answer one token.
    op.create_index(
        op.f("ix_api_tokens_token_hash"), "api_tokens", ["token_hash"], unique=True
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_api_tokens_token_hash"), table_name="api_tokens")
    op.drop_index(op.f("ix_api_tokens_user_id"), table_name="api_tokens")
    op.drop_table("api_tokens")
