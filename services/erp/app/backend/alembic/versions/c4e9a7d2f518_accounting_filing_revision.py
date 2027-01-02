"""Accounting filings: count the attempts, so a late answer to an older one is known.

Revision ID: c4e9a7d2f518
Revises: e2b7d4c9a618
Create Date: 2027-01-01

0 for the rows that exist, which is also what a job or a result without a
revision counts as: whatever lies in the outbox during the deploy finishes.

A profit and loss sheet that lost its last version before this looks filed and
unchanged, so nothing would ever send it again. Its fingerprint is cleared once:
the half-hourly job then files it, and a sheet that was fine is filed once more.
The expense sheet needs nothing, the next expense carries everything before it.
"""
import sqlalchemy as sa
from alembic import op

revision = "c4e9a7d2f518"
down_revision = "e2b7d4c9a618"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accounting_filings",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    filings = sa.table(
        "accounting_filings",
        sa.column("kind", sa.String), sa.column("status", sa.String), sa.column("content_digest", sa.String),
    )
    op.execute(
        filings.update()
        .where(filings.c.kind == "profit_loss_sheet", filings.c.status == "filed")
        .values(content_digest=None)
    )


def downgrade() -> None:
    op.drop_column("accounting_filings", "revision")
