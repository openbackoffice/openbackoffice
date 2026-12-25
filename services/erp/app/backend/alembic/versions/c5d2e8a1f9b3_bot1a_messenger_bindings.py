"""BOT-1a: messenger pairing codes and bindings (D198).

Revision ID: c5d2e8a1f9b3
Revises: b3e8d1f5a2c7
Create Date: 2026-11-22

Schema only, no data (the rule for new migrations since ID-3): a fresh
installation and an existing one both start with no binding at all. The token a
binding names is an ordinary `api_tokens` row with scope `bot`; `scope` is a
free text column, so the new value needs no change there.
"""
from alembic import op
import sqlalchemy as sa

revision = "c5d2e8a1f9b3"
down_revision = "b3e8d1f5a2c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "messenger_pairing_codes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("messenger", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_messenger_pairing_codes_code_hash", "messenger_pairing_codes", ["code_hash"], unique=True
    )
    op.create_index("ix_messenger_pairing_codes_user_id", "messenger_pairing_codes", ["user_id"])

    op.create_table(
        "messenger_bindings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("messenger", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("chat_id", sa.String(), nullable=False),
        sa.Column("display", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("api_token_id", sa.Integer(), sa.ForeignKey("api_tokens.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_reason", sa.String(), nullable=True),
    )
    op.create_index("ix_messenger_bindings_user_id", "messenger_bindings", ["user_id"])
    op.create_index("ix_messenger_bindings_api_token_id", "messenger_bindings", ["api_token_id"])
    # At most one ACTIVE binding per messenger account (models/messenger.py).
    op.create_index(
        "uq_messenger_bindings_active_account",
        "messenger_bindings",
        ["messenger", "account_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_messenger_bindings_active_account", table_name="messenger_bindings")
    op.drop_index("ix_messenger_bindings_api_token_id", table_name="messenger_bindings")
    op.drop_index("ix_messenger_bindings_user_id", table_name="messenger_bindings")
    op.drop_table("messenger_bindings")
    op.drop_index("ix_messenger_pairing_codes_user_id", table_name="messenger_pairing_codes")
    op.drop_index("ix_messenger_pairing_codes_code_hash", table_name="messenger_pairing_codes")
    op.drop_table("messenger_pairing_codes")
