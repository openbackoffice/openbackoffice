"""FIN-PAY-1: a payment on an intercompany invoice is recorded on both sides.

Revision ID: a9e4c7b1d2f3
Revises: f3a8c1d6e9b2
Create Date: 2026-10-23

`payments.mirror_of_payment_id` points from the copy on the other company's
document back to the payment a person entered (models/payment.py says why).
Existing rows keep NULL: no backfill here. Whether production has intercompany
invoices paid on one side only is measured and handled separately, because a
side that recorded its own payment by hand must not receive a second one.
"""
import sqlalchemy as sa
from alembic import op

revision = "a9e4c7b1d2f3"
down_revision = "f3a8c1d6e9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column("mirror_of_payment_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_payments_mirror_of_payment_id",
        "payments", "payments",
        ["mirror_of_payment_id"], ["id"],
    )
    op.create_index(
        "ix_payments_mirror_of_payment_id", "payments", ["mirror_of_payment_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_payments_mirror_of_payment_id", table_name="payments")
    op.drop_constraint("fk_payments_mirror_of_payment_id", "payments", type_="foreignkey")
    op.drop_column("payments", "mirror_of_payment_id")
