"""23-A follow-up: the digest needs a last-sent stamp to survive the night

the operator caught this by reading the boot log: "du hast vergessen, dass das system
erst um 0800 aufwacht - wieso sendet der weekly digest um 0700?"

The the production box is off between 22:00 and 08:00 (docs/known-context.md). The first
cut fired the digest when the local hour EQUALLED 7, which on that machine means
it would never have fired — not late, never. Moving the hour alone would have
fixed today's symptom and left the mechanism just as brittle: any power cut
during the digest hour would silently cost a week.

So the job now asks "is this week's digest still owed?" and needs somewhere to
remember the answer. That is an EVENT (a mail left the building), and by the
rule this feature is built on (D150) events need rows — the rest of the feature
derives precisely because it describes states.

Backfilled to NOW rather than left NULL, deliberately: NULL means "never sent",
and every existing account would otherwise be owed the current week's digest the
moment the box next came up. Nobody has opted in yet, so nothing is lost.

Revision ID: b7d3e05a91c4
Revises: a2f8d61c94e7
Create Date: 2026-08-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7d3e05a91c4"
down_revision: Union[str, None] = "a2f8d61c94e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("notification_digest_last_sent_at", sa.DateTime(), nullable=True),
    )
    op.execute("UPDATE users SET notification_digest_last_sent_at = NOW() AT TIME ZONE 'UTC'")


def downgrade() -> None:
    op.drop_column("users", "notification_digest_last_sent_at")
