"""NI-1 follow-up: the GS-1 guest-site values move out of the code.

Revision ID: a9e3f5c1b7d2
Revises: c4e8a1f2d6b9
Create Date: 2026-10-10

GS-1 (2026-10-07) shipped two of the bot's answers as code defaults in
`app/core/config.py`: the guest website (`guest_site_base_url`) and the
address its indemnity form mails from (`indemnity_sender`). That broke the
NI-1 rule — a fresh installation would have built guest links into tenant B's
website and read tenant B's sender as its own indemnity form. It went unnoticed
because `test_instance_neutrality` needs the repo root, which the dev
container did not mount.

Both are instance values now (services/instance_values.py), with an empty
default = off. This migration gives the bot the two rows with exactly the
values the code defaults carried, so its guest mails, booking cards and
indemnity intake are unchanged — ONLY where a tenant named `tenant B` exists and
no row is there yet (the d1f4a2c7e9b3 rule). A fresh database gets nothing.

Downgrade leaves the rows (they are data, and the older code ignores them).
"""
import sqlalchemy as sa
from alembic import op

revision = "a9e3f5c1b7d2"
down_revision = "c4e8a1f2d6b9"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

#: What `config.py` defaulted to from GS-1 until here — the bot's live values.
VALUES = {
    "guest_site_base_url": "https://guest-site.example",
    "indemnity_sender": "someone@example.com",
}


def upgrade() -> None:
    conn = op.get_bind()
    for key, value in VALUES.items():
        conn.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                f"SELECT CAST(:key AS VARCHAR), CAST(:value AS VARCHAR), now() WHERE {MARKER} "
                "AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = CAST(:key AS VARCHAR))"
            ),
            {"key": key, "value": value},
        )


def downgrade() -> None:
    pass
