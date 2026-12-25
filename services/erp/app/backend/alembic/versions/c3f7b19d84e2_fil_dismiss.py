"""FIL-DISMISS: a failed filing can be left as is.

Revision ID: c3f7b19d84e2
Revises: a1b7d4e9c2f3
Create Date: 2026-12-12

Schema only, no data (the rule for new migrations since ID-3).

Two nullable columns rather than a fourth status: the row DID fail, and that
stays true. What is new is that somebody looked at it and decided to leave it.
the operator, 2026-12-12, on the first two real failures in production: both said
"a different file of that name is already in that folder", which no retry can
cure, so the open-filings line would have carried them forever.
"""
from alembic import op
import sqlalchemy as sa

revision = "c3f7b19d84e2"
down_revision = "a1b7d4e9c2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounting_filings", sa.Column("dismissed_at", sa.DateTime(), nullable=True))
    op.add_column(
        "accounting_filings",
        sa.Column(
            "dismissed_by_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("accounting_filings", "dismissed_by_user_id")
    op.drop_column("accounting_filings", "dismissed_at")
