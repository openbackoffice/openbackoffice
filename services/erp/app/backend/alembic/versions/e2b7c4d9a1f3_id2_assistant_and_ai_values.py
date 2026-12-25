"""ID-2 (identity pass 5b): the assistant's name, the AI's business sentence,
the place and the KB company folders move from the code into the database.

Revision ID: e2b7c4d9a1f3
Revises: f21w1a7c3e90
Create Date: 2026-11-18

WHY
---
The extract boundary of ID-1 (docs/identity-inventory.md §10) ships
`backend/app`. Inside it, the application still named instance A: the Streams
assistant was called after A's bot (and answered only to `@` + that name), three
AI prompts named A's two companies and town, and `kb_structure` held a folder
alias list keyed by A's two company slugs. ID-2 takes those out of the code:

    assistant_name     instance value, empty = "Assistant"
    ai_business_about  instance value, empty = the prompts say nothing about it
    place_name         instance value, empty = no place in the closing line
                       and no place among the names a translation keeps
    kb_folder_aliases  per company in `tenants.settings`; the map is otherwise
                       derived from slug, display name and legal name

This migration keeps instance A exactly where it was by writing A's values into
A's database, and only there.

THE CONDITION
-------------
The marker of d1f4a2c7e9b3: a tenant named `tenant B` exists. On a fresh
installation the migrations run before any tenant exists, so nothing is
written (`test_a_freshly_migrated_database_carries_no_installation_values`).
A value an operator already stored is never overwritten.

The business sentence is the old collaboration prompt's own words with its
dash turned into a comma (house rule for visible text: the operator reads it in
Settings -> Instance). The mail prompt, which said "a small eco-resort and
property business in the town, South Africa", now reads the same sentence.
That is the one prompt whose wording changes on A; the facts are the same.
"""
import json

from alembic import op
import sqlalchemy as sa

revision = "e2b7c4d9a1f3"
down_revision = "f21w1a7c3e90"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

#: What the code said until ID-2: instance A's values.
INSTANCE_VALUES = {
    "assistant_name": "the bot",
    "ai_business_about": (
        "tenant A (Pty) Ltd and tenant B (Pty) Ltd, a property holding and an "
        "eco-resort in the town, South Africa"
    ),
    "place_name": "the town",
}

#: `kb_structure._TENANT_FOLDERS` until ID-2, byte for byte. Most of them the
#: derivation finds on its own; the list is written whole anyway, so A's KB
#: visibility does not depend on what A's display and legal names happen to be
#: (`test_instance_a_folders_are_assigned_as_before`).
KB_FOLDER_ALIASES = {
    "tenant B": ("tenant B", "tenant B", "tenant B pty ltd", "tenant B (pty) ltd"),
    "tenant A": ("tenant A", "tenant A", "tenant A pty ltd", "tenant A (pty) ltd"),
}
ALIASES_KEY = "kb_folder_aliases"


def upgrade() -> None:
    conn = op.get_bind()
    for key, value in INSTANCE_VALUES.items():
        conn.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                f"SELECT :key, :value, now() WHERE {MARKER} "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"key": key, "value": value},
        )
    for slug, aliases in KB_FOLDER_ALIASES.items():
        conn.execute(
            sa.text(
                "UPDATE tenants SET settings = ("
                "  COALESCE(settings::jsonb, '{}'::jsonb)"
                "  || jsonb_build_object(CAST(:key AS text), CAST(:aliases AS jsonb))"
                ")::json "
                f"WHERE name = :slug AND {MARKER} "
                "AND NOT (COALESCE(settings::jsonb, '{}'::jsonb) ? CAST(:key AS text))"
            ),
            {"key": ALIASES_KEY, "aliases": json.dumps(list(aliases)), "slug": slug},
        )


def downgrade() -> None:
    conn = op.get_bind()
    # Only the values this migration wrote, unchanged since.
    for key, value in INSTANCE_VALUES.items():
        conn.execute(
            sa.text("DELETE FROM app_settings WHERE key = :key AND value = :value"),
            {"key": key, "value": value},
        )
    for slug, aliases in KB_FOLDER_ALIASES.items():
        conn.execute(
            sa.text(
                "UPDATE tenants SET settings = (settings::jsonb - CAST(:key AS text))::json "
                "WHERE name = :slug AND settings::jsonb -> CAST(:key AS text) = CAST(:aliases AS jsonb)"
            ),
            {"key": ALIASES_KEY, "aliases": json.dumps(list(aliases)), "slug": slug},
        )
