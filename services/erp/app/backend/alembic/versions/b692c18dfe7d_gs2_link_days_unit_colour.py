"""GS-2: Bitcoin link valid N days, calendar colour per unit.

Revision ID: b692c18dfe7d
Revises: e7b2c4f9a1d3
Create Date: 2026-10-09

Schema:
  * properties.calendar_color — one of property_tree.CALENDAR_COLORS or NULL
    (NULL = the building's colour, else automatic). No value is written: the
    three colours (Cottage green, Mountain Side red, Sea Side blue) are typed
    in the master data by the operator, not shipped from the repo (NI-1).

Data, each step guarded:
  1. Instance value `bitcoin_link_valid_days = 14` (the operator, Durchspiel
     2026-10-09: "nur 14 Tage gültig") — only where a tenant named `tenant B`
     exists and no row is there yet, the NI-1 rule.
  2. The default manual template `bitcoin_payment` says "until
     {{bitcoin_valid_until}}" instead of "until your arrival day" — but ONLY
     where a language is still byte-identical to the GS-BTC default (hash).
     A text somebody edited stays as it is; English and German separately.

Downgrade drops the column; the data of steps 1-2 stays (it is data).
"""
import hashlib

import sqlalchemy as sa
from alembic import op

revision = "b692c18dfe7d"
down_revision = "e7b2c4f9a1d3"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

#: sha256(subject + "\x1f" + body) of the GS-BTC default of `bitcoin_payment`.
_GS_BTC_HASH = {
    "en": "55ad7f2f77cd218f3677670d77c37a0de543784107d2b1d3b7882374449be78d",
    "de": "0c64fbea71a4ff7e82cdddadebe591b63dad9c6e9a8353261044bd218fa2a2ea",
}
_SENTENCE = {
    "en": ("The link works until your arrival day.", "The link works until {{bitcoin_valid_until}}."),
    "de": ("Der Link gilt bis zu Deinem Anreisetag.", "Der Link gilt bis {{bitcoin_valid_until}}."),
}


def _digest(subject, body) -> str:
    return hashlib.sha256(f"{subject or ''}\x1f{body or ''}".encode()).hexdigest()


def upgrade() -> None:
    op.add_column("properties", sa.Column("calendar_color", sa.String(), nullable=True))

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            f"SELECT 'bitcoin_link_valid_days', '14', now() WHERE {MARKER} "
            "AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'bitcoin_link_valid_days')"
        )
    )

    row = conn.execute(
        sa.text(
            "SELECT id, subject, body_html, subject_de, body_html_de FROM guest_message_templates "
            "WHERE property_id IS NULL AND touchpoint = 'bitcoin_payment'"
        )
    ).first()
    if row is None:
        return
    tpl_id, subject, body, subject_de, body_de = row
    if _digest(subject, body) == _GS_BTC_HASH["en"]:
        old, new = _SENTENCE["en"]
        conn.execute(
            sa.text("UPDATE guest_message_templates SET body_html = :b, updated_at = now() WHERE id = :id"),
            {"b": body.replace(old, new), "id": tpl_id},
        )
    if _digest(subject_de, body_de) == _GS_BTC_HASH["de"]:
        old, new = _SENTENCE["de"]
        conn.execute(
            sa.text("UPDATE guest_message_templates SET body_html_de = :b, updated_at = now() WHERE id = :id"),
            {"b": body_de.replace(old, new), "id": tpl_id},
        )


def downgrade() -> None:
    op.drop_column("properties", "calendar_color")
