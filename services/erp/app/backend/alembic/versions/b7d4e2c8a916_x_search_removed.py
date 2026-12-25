"""The X search is removed: its seven tables and its AI config row go.

Revision ID: b7d4e2c8a916
Revises: c3f7b19d84e2
Create Date: 2026-12-16

the operator’s decision in the scope sync of 2026-12-16: searching X for
conversations worth joining goes away altogether, data included. Measured
before XE-3 was built: of 50 cards he discarded 40 and answered 5. XE-3 made
the cards fewer and better, and the answer stayed the same — the reading and
the model calls were never worth what came back.

What goes:
  1. All seven tables of the feature, children first (`x_engage_candidates`
     and `x_engage_searches` point at `x_engage_topics`, which points at
     `x_engage_settings`; `x_engage_blocks`, `x_engage_notices` and
     `x_engage_snapshots` hang off the settings row).
  2. The `x_relevance` row in `ai_task_configs`, if one exists. Its rows in
     `ai_usage_log` stay: the cost panel shows a key it no longer knows under
     its raw name, and deleting measured spend to tidy up would be the wrong
     trade.

What stays, deliberately:
  - The X credentials (`CONTENT_X_API_KEY` / `_SECRET`) and the OAuth header in
    `content_import`. Posting to X and reading our own timeline are a different
    feature and are untouched.
  - `ai_usage_log` as above.

Downgrade recreates nothing. The tables held proposals, and a proposal that is
a month old is worth nothing; a downgrade that silently returns empty tables
would look like a restore and be none. Downgrading past this revision and
wanting the feature back means the code too, and that is a restore from backup.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b7d4e2c8a916"
down_revision: Union[str, None] = "c3f7b19d84e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Children before parents: every one of these has a foreign key into the one
# that follows it, so this order is the only one that works.
_TABLES = (
    "x_engage_candidates",
    "x_engage_searches",
    "x_engage_blocks",
    "x_engage_notices",
    "x_engage_snapshots",
    "x_engage_topics",
    "x_engage_settings",
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())
    for table in _TABLES:
        # `if_exists` is not portable enough across the versions this project
        # has run; asking the inspector is, and a box that never had the
        # feature set up still has the tables (they came with the migration,
        # not with the first click).
        if table in existing:
            op.drop_table(table)
    # Same column and spelling as XE-2's delete of `x_reply` (e7c3a9f1b5d2).
    op.execute(sa.text("DELETE FROM ai_task_configs WHERE task = 'x_relevance'"))


def downgrade() -> None:
    # See the module docstring: nothing is recreated, on purpose.
    pass
