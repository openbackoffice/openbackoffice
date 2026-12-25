"""Lift the two stale default tag colours over the AA floor

Revision ID: f5b31c07e2a4
Revises: e8c2f4a17b93
Create Date: 2026-07-26

Data only, no schema. The contrast audit for package (c) found exactly two
failures left in the whole CRM, and both were the same thing: a mid grey used
as a badge fill.

    #6b7280  4.43:1   the old `TagCreate.color` default ("Employee" carries it)
    #64748b  4.36:1   the old `DEFAULT_TAGS` seed for "Guest"

A mid grey sits equally far from black and from white, so `readableOn()` cannot
rescue it with either ink — the fill itself has to move. `#4b5563` is the same
neutral two steps down and measures 6.93:1 against the light ink.

Both values are ones this codebase wrote, never ones a user picked: they are
the literal old default and the literal old seed. Nobody types those hexes into
a colour picker by hand. That is why this migration is safe to run over
existing rows, and it only touches rows still carrying the exact old value — a
tag somebody has since recoloured is left alone.

The "Guest" badge is the reason this became worth fixing rather than carrying:
guests turned into a first-class filter on the contact list in the same round,
so that badge went from rare to being on every guest row.
"""
from alembic import op
import sqlalchemy as sa

revision = "f5b31c07e2a4"
down_revision = "e8c2f4a17b93"
branch_labels = None
depends_on = None

NEW_COLOR = "#4b5563"

# name → the exact stale value this migration replaces, which is also what
# downgrade puts back. Keyed by name because the two share one new colour.
STALE = {
    "Employee": "#6b7280",
    "Guest": "#64748b",
}


def upgrade() -> None:
    tags = sa.table("tags", sa.column("name", sa.String), sa.column("color", sa.String))
    for name, old in STALE.items():
        op.execute(
            tags.update().where(sa.and_(tags.c.name == name, tags.c.color == old)).values(color=NEW_COLOR)
        )


def downgrade() -> None:
    tags = sa.table("tags", sa.column("name", sa.String), sa.column("color", sa.String))
    for name, old in STALE.items():
        op.execute(
            tags.update().where(sa.and_(tags.c.name == name, tags.c.color == NEW_COLOR)).values(color=old)
        )
