"""NI-2 b2: time zone, currency, number format and public holidays per installation.

Revision ID: f3a8c1d6b2e4
Revises: e7b2c9d4a1f6
Create Date: 2026-09-26

WHY
---
Until b2 these were the bot's answers written into the code (Africa/Johannesburg,
ZAR, en-ZA, South African holidays). `core/regional.py` now reads them from
`app_settings`; a company may carry its own currency in the new column
`tenants.currency` (NULL = the installation's).

THE CONDITION
-------------
Same marker as `d1f4a2c7e9b3`: a tenant named `tenant B` exists. On the bot and
its dev copy this writes exactly the values the code used to hard-wire, so
every screen, PDF and job reads as before. On a fresh installation the
migrations run before any tenant exists, the condition is false by
construction, and `/setup` writes the operator's own values instead.

`tenants.currency` stays NULL on the bot: both companies use the
installation's ZAR, which is what an override is not.
"""
from alembic import op
import sqlalchemy as sa

revision = "f3a8c1d6b2e4"
down_revision = "e7b2c9d4a1f6"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

#: What the code hard-wired until b2 — the bot's values. The region row is
#: written empty: South Africa has no regional holidays in the package.
INSTANCE_A_VALUES = {
    "instance_time_zone": "Africa/Johannesburg",
    "instance_currency": "ZAR",
    "instance_locale": "en-ZA",
    "instance_holiday_country": "ZA",
    "instance_holiday_region": "",
}


def upgrade() -> None:
    op.add_column("tenants", sa.Column("currency", sa.String(length=3), nullable=True))

    conn = op.get_bind()
    for key, value in INSTANCE_A_VALUES.items():
        conn.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                f"SELECT :key, :value, now() WHERE {MARKER} "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"key": key, "value": value},
        )


def downgrade() -> None:
    conn = op.get_bind()
    for key, value in INSTANCE_A_VALUES.items():
        conn.execute(
            sa.text("DELETE FROM app_settings WHERE key = :key AND value = :value"),
            {"key": key, "value": value},
        )
    op.drop_column("tenants", "currency")
