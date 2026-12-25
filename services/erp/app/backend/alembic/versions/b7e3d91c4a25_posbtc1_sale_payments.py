"""POS-BTC-1: sale_payments — the other end of a Bitcoin sale.

Revision ID: b7e3d91c4a25
Revises: a4c8e2f1d7b9
Create Date: 2026-09-30

WHY A TABLE AND NOT COLUMNS ON `sales`
--------------------------------------
Cash is the normal case and carries none of this; a Lightning invoice, an
address, an expiry and BTCPay's status would be six NULL columns on nearly
every sale. And `sales` is a snapshot, frozen when the receipt is handed over,
while this row is rewritten by the reconcile job while the money is on its way.
`models/sale_payment.py` has the long form.

No backfill: no sale before this revision was ever paid in Bitcoin (the method
was registered but refused, D84).
"""
from alembic import op
import sqlalchemy as sa

revision = "b7e3d91c4a25"
down_revision = "a4c8e2f1d7b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sale_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("sale_id", sa.Integer(), sa.ForeignKey("sales.id"), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("invoice_id", sa.String(), nullable=True),
        sa.Column("remote_status", sa.String(), nullable=True),
        sa.Column("remote_additional_status", sa.String(), nullable=True),
        sa.Column("amount_btc", sa.Numeric(16, 8), nullable=True),
        sa.Column("amount_sats", sa.BigInteger(), nullable=True),
        sa.Column("payment_uri", sa.Text(), nullable=True),
        sa.Column("bolt11", sa.Text(), nullable=True),
        sa.Column("onchain_address", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("monitoring_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("released_at", sa.DateTime(), nullable=True),
        sa.Column("released_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("flag", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_sale_payments_tenant_id", "sale_payments", ["tenant_id"])
    op.create_index("ix_sale_payments_sale_id", "sale_payments", ["sale_id"], unique=True)
    op.create_index("ix_sale_payments_invoice_id", "sale_payments", ["invoice_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_sale_payments_invoice_id", table_name="sale_payments")
    op.drop_index("ix_sale_payments_sale_id", table_name="sale_payments")
    op.drop_index("ix_sale_payments_tenant_id", table_name="sale_payments")
    op.drop_table("sale_payments")
