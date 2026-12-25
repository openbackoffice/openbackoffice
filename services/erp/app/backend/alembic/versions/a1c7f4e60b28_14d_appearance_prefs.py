"""Per-user appearance: theme and text scale

Revision ID: a1c7f4e60b28
Revises: f5b31c07e2a4
Create Date: 2026-07-27

Session 14-D. a colleague (the operator’s business partner, testing on the the production box
staging box) reported he has trouble reading the app. Two of the three answers
are per-user settings, so they need a home that follows the account rather than
the browser: a light theme, and a text scale.

Defaults are deliberately asymmetric:

    theme       'dark'   — what every existing user already sees; nobody's
                           screen changes underneath them on deploy.
    text_scale  125      — the NEW default for everyone, existing rows
                           included. the operator’s call: the readable setting is the
                           one you get without knowing the setting exists, and
                           125% is a size adjustment, not a redesign. Anyone who
                           wants the old density picks 100 in Settings → Profile.

`server_default` is set so the columns are NOT NULL from the first moment —
existing rows are filled by the default itself, no separate UPDATE pass. The
server default is then left in place (rather than dropped after the backfill)
because it is the same value the model declares: a row inserted by a path that
predates this column should still land on a readable screen.
"""
from alembic import op
import sqlalchemy as sa

revision = "a1c7f4e60b28"
down_revision = "f5b31c07e2a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("theme", sa.String(), nullable=False, server_default="dark"),
    )
    op.add_column(
        "users",
        sa.Column("text_scale", sa.Integer(), nullable=False, server_default="125"),
    )


def downgrade() -> None:
    op.drop_column("users", "text_scale")
    op.drop_column("users", "theme")
