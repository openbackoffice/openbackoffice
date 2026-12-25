"""RENT-MAIL-1: NightsBridge room aliases and the needs-you alert log.

Revision ID: e7a1c4b9d2f6
Revises: b3f6d2a8c419
Create Date: 2026-10-14

Two NightsBridge mails (Paul Heyn NB-123203721, Helene Aucamp-Bosch
NB-123228715) waited in the review list because the mail says "Double Storey
Cottage" and the unit was renamed in GS-1. The mail carries no room id
(measured on mails 286, 296, 321, 328), so the fix is a remembered name per
unit: `property_room_aliases`. And nobody was told: `attention_alerts` records
the one mail per case that now goes out (services/attention.py).

Data:
  * Every mail a human already gave a unit (resolved_manually, a unit set,
    the unit's own name different) becomes a learned alias, so the choice made
    on 2026-10-12 for Aucamp-Bosch already settles the next "Double Storey
    Cottage" mail. Normalisation is a copy of `nightsbridge_mail.unit_key` as of
    this revision; a migration must not import the code it outlives.
  * The two alert addresses, as instance values, ONLY where the tenants they
    belong to exist and no row is there yet (the NI-1 rule of a9e3f5c1b7d2). A
    fresh database gets none and sends no alert mail until somebody sets one.

Downgrade drops both tables and leaves the two settings rows (data; older code
ignores them).
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "e7a1c4b9d2f6"
down_revision = "b3f6d2a8c419"
branch_labels = None
depends_on = None

#: key -> (value, the tenant that must exist for the row to be written)
VALUES = {
    "attention_email": ("someone@example.com", "tenant B"),
    "ops_alert_email": ("someone@example.com", "tenant A"),
}


def _unit_key(name: str) -> str:
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name or "")
    name = re.sub(r"[\W_]+", " ", name.lower().replace("&", " and "))
    return re.sub(r"\s+", " ", name).strip()


def upgrade() -> None:
    op.create_table(
        "property_room_aliases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "property_id", sa.Integer(),
            sa.ForeignKey("properties.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("name_key", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False, server_default="manual"),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name_key", name="uq_property_room_alias_key"),
    )
    op.create_index("ix_property_room_aliases_tenant_id", "property_room_aliases", ["tenant_id"])
    op.create_index("ix_property_room_aliases_property_id", "property_room_aliases", ["property_id"])

    op.create_table(
        "attention_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("case_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=False),
        sa.Column("mailed_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_attention_alerts_case_key", "attention_alerts", ["case_key"], unique=True)
    op.create_index("ix_attention_alerts_tenant_id", "attention_alerts", ["tenant_id"])
    op.create_index("ix_attention_alerts_resolved_at", "attention_alerts", ["resolved_at"])

    conn = op.get_bind()
    learned = conn.execute(sa.text(
        "SELECT i.room_name, p.id, p.tenant_id, p.name FROM booking_mail_imports i "
        "JOIN properties p ON p.id = i.property_id "
        "WHERE i.resolved_manually AND i.kind = 'new' AND i.room_name IS NOT NULL "
        "AND i.status IN ('created', 'merged', 'updated') ORDER BY i.id"
    )).all()
    seen: set[tuple[int, str]] = set()
    for room_name, property_id, tenant_id, unit_name in learned:
        key = _unit_key(room_name)
        if not key or key == _unit_key(unit_name) or (tenant_id, key) in seen:
            continue
        seen.add((tenant_id, key))
        conn.execute(
            sa.text(
                "INSERT INTO property_room_aliases (tenant_id, property_id, name, name_key, origin, created_at) "
                "VALUES (:t, :p, :n, :k, 'learned', now())"
            ),
            {"t": tenant_id, "p": property_id, "n": room_name.strip(), "k": key},
        )

    for key, (value, tenant) in VALUES.items():
        conn.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                "SELECT CAST(:key AS VARCHAR), CAST(:value AS VARCHAR), now() "
                "WHERE EXISTS (SELECT 1 FROM tenants WHERE name = CAST(:tenant AS VARCHAR)) "
                "AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = CAST(:key AS VARCHAR))"
            ),
            {"key": key, "value": value, "tenant": tenant},
        )


def downgrade() -> None:
    op.drop_table("attention_alerts")
    op.drop_table("property_room_aliases")
