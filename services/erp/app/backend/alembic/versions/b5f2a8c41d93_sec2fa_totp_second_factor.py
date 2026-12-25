"""SEC-2FA: TOTP second factor — voluntary, with recovery codes and 7-day
trusted devices

T-2 of the tunnel sequence (docs/tunnel-und-externer-zugriff.md). Goes live
while the system is still LAN-only, because the failure mode of this feature
is locking somebody out and that is cheapest to survive before the door opens.

Five nullable columns on `users` (NULL everywhere = TOTP off, which is the
state every existing account keeps — no backfill), plus two child tables:

  * `totp_recovery_codes` — one row per one-shot code, sha256 only. Used and
    superseded rows STAY (used_at / invalidated_at) as the consumption
    protocol; delete arrives only via the user CASCADE.
  * `totp_trusted_devices` — one row per browser that may skip the code for
    seven days (the operator 2026-08-08: 7, not 30), sha256 of an HttpOnly cookie
    value.

The delete rules also live in the MODELS (app/models/totp.py), not only here —
the test schema is built from the models, so a rule that existed only in this
file would never be tested.

Revision ID: b5f2a8c41d93
Revises: e8b1d4f60a72
Create Date: 2026-08-08
"""
from alembic import op
import sqlalchemy as sa

revision = "b5f2a8c41d93"
down_revision = "e8b1d4f60a72"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret_enc", sa.String(), nullable=True))
    op.add_column("users", sa.Column("totp_enabled_at", sa.DateTime(), nullable=True))
    op.add_column("users", sa.Column("totp_last_counter", sa.Integer(), nullable=True))
    op.add_column(
        "users", sa.Column("totp_pending_token_hash", sa.String(), nullable=True)
    )
    op.add_column(
        "users", sa.Column("totp_pending_expires_at", sa.DateTime(), nullable=True)
    )
    op.create_index(
        "ix_users_totp_pending_token_hash", "users", ["totp_pending_token_hash"]
    )

    op.create_table(
        "totp_recovery_codes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_totp_recovery_codes_user_id", "totp_recovery_codes", ["user_id"]
    )

    op.create_table(
        "totp_trusted_devices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("user_agent", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_totp_trusted_devices_user_id", "totp_trusted_devices", ["user_id"]
    )


def downgrade() -> None:
    op.drop_table("totp_trusted_devices")
    op.drop_table("totp_recovery_codes")
    op.drop_index("ix_users_totp_pending_token_hash", table_name="users")
    op.drop_column("users", "totp_pending_expires_at")
    op.drop_column("users", "totp_pending_token_hash")
    op.drop_column("users", "totp_last_counter")
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_secret_enc")
