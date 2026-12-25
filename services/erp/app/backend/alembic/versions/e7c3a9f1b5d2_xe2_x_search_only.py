"""XE-2: the X search links tweets instead of drafting replies.

Revision ID: e7c3a9f1b5d2
Revises: d8b4e2f7a5c1
Create Date: 2026-10-15

No schema change. `draft_text` / `draft_version` / `skip_reason` stay: they are
XE-1 history and nothing writes them any more.

Data:
  1. The settings row moves to the operator’s XE-2 scope-sync values, **column by
     column and only where the XE-1 default is still in place**, so a value he
     changed himself is never overwritten:

         searches_per_day      3    → 5
         proposals_per_day     5    → 10
         max_cost_per_day_usd  0.50 → 1.00
         max_age_hours         6    → 24
         card_ttl_hours        6    → 24

     The server defaults move with them, for an installation that creates the
     row later.
  2. An `ai_task_configs` row for `x_reply`, if any: the task left the registry.
     None existed on production (measured 2026-10-15); a dev database may have
     one from testing XE-1.

Downgrade puts the XE-1 values back where the XE-2 values are still in place.
A deleted `x_reply` config row is not restored — it routed a call that no
longer exists.
"""
import sqlalchemy as sa
from alembic import op

revision = "e7c3a9f1b5d2"
down_revision = "d8b4e2f7a5c1"
branch_labels = None
depends_on = None

#: (column, XE-1 value, XE-2 value)
CHANGES = (
    ("searches_per_day", "3", "5"),
    ("proposals_per_day", "5", "10"),
    ("max_cost_per_day_usd", "0.50", "1.00"),
    ("max_age_hours", "6", "24"),
    ("card_ttl_hours", "6", "24"),
)


def _move(old_index: int, new_index: int) -> None:
    for change in CHANGES:
        column, old, new = change[0], change[old_index], change[new_index]
        op.alter_column("x_engage_settings", column, server_default=new)
        op.execute(
            sa.text(
                f"UPDATE x_engage_settings SET {column} = CAST(:new AS NUMERIC) "
                f"WHERE {column} = CAST(:old AS NUMERIC)"
            ).bindparams(new=new, old=old)
        )


def upgrade() -> None:
    _move(1, 2)
    op.execute(sa.text("DELETE FROM ai_task_configs WHERE task = 'x_reply'"))


def downgrade() -> None:
    _move(2, 1)
