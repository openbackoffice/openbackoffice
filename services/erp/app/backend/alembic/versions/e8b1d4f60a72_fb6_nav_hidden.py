"""FB6: which menu entries a user has hidden

the operator: "ich will menupunkte ein- und ausblenden lassen können. welche module
will man im menu haben. bspw. alles was über das dashboard erreichbar ist muss
nicht zwingend ins menu, so wird es kürzer."

NULLABLE ON PURPOSE, and the null is the whole design: NULL means "follow the
default for my role preset", a list means "this person decided for themselves".
Without that distinction a later change to the defaults could never reach anyone
who had ever opened the editor, and an empty list would be indistinguishable
from "never touched it".

Stored as PATHS, exactly like `nav_order` beside it: the sidebar has entries
that are not modules (Settings, My page) and two entries sharing one module key
(Dashboard and Board, D137). And it is a per-USER column rather than anything
derived from `role_preset`, because `role_preset` is documented as a label that
is never consulted when checking a request (permissions.py) — the defaults it
implies are resolved in the frontend, for DISPLAY only. Hiding an entry is never
a permission: the route and the API both keep checking (RequireModule,
require_module), and a hidden entry stays reachable by URL.

Revision ID: e8b1d4f60a72
Revises: d3a95c07f168
Create Date: 2026-08-06
"""
from alembic import op
import sqlalchemy as sa

revision = "e8b1d4f60a72"
down_revision = "d3a95c07f168"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("nav_hidden", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "nav_hidden")
