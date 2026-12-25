"""POS-BTC-2: sale_payments.remote_payments — the txid / payment hash per sale.

Revision ID: c2f5a8d14e76
Revises: b7e3d91c4a25
Create Date: 2026-10-01

the operator, POS-BTC-2 scope sync: the day-end links a Bitcoin sale to its invoice
in BTCPay, and the payment ids are STORED (not asked live), so the day-end and
the CSV still show them while the the Bitcoin box is off.

No data step here. Rows from POS-BTC-1 stay NULL, which means "never read";
the reconcile job reads each settled one once and writes the list (or `[]`).
A backfill inside the migration would need BTCPay reachable during a deploy,
and a deploy must not depend on the the Bitcoin box.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "c2f5a8d14e76"
down_revision = "b7e3d91c4a25"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sale_payments",
        sa.Column("remote_payments", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("sale_payments", "remote_payments")
