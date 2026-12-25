"""INV-BTC-1: Bitcoin as a payment option on outgoing invoices.

Revision ID: c4e8a2d6f1b7
Revises: b3d7e1f9a4c6
Create Date: 2026-10-23

Schema:
  * invoices.bitcoin_enabled — the per-invoice switch, default false (the operator:
    "per default off, aber anwählbar"). Existing invoices stay off.
  * invoice_pay_links, invoice_bitcoin_payments — see models/invoice_bitcoin.py.

Data, guarded like every NI-1 value:
  * Instance value `bitcoin_invoice_tenant = tenant B` — the BTCPay store is
    tenant B's — only where a tenant named `tenant B` exists and no row is there
    yet. A fresh installation starts without it, i.e. no invoice offers Bitcoin.

Downgrade drops the tables and the column; the instance value stays (it is data).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c4e8a2d6f1b7"
down_revision = "b3d7e1f9a4c6"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column("bitcoin_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    op.create_table(
        "invoice_pay_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_invoice_pay_links_tenant_id", "invoice_pay_links", ["tenant_id"])
    op.create_index("ix_invoice_pay_links_invoice_id", "invoice_pay_links", ["invoice_id"])
    op.create_index("ix_invoice_pay_links_token_hash", "invoice_pay_links", ["token_hash"], unique=True)

    op.create_table(
        "invoice_bitcoin_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("invoice_pay_links.id"), nullable=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("methods", sa.String(), nullable=False),
        sa.Column("btcpay_invoice_id", sa.String(), nullable=True),
        sa.Column("remote_status", sa.String(), nullable=True),
        sa.Column("remote_additional_status", sa.String(), nullable=True),
        sa.Column("amount_btc", sa.Numeric(16, 8), nullable=True),
        sa.Column("amount_sats", sa.BigInteger(), nullable=True),
        sa.Column("payment_uri", sa.Text(), nullable=True),
        sa.Column("bolt11", sa.Text(), nullable=True),
        sa.Column("onchain_address", sa.String(), nullable=True),
        sa.Column("remote_payments", postgresql.JSONB(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("monitoring_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("flag", sa.String(), nullable=True),
        sa.Column("settled_at", sa.DateTime(), nullable=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("payment_id", name="uq_invoice_bitcoin_payments_payment_id"),
    )
    op.create_index("ix_invoice_bitcoin_payments_tenant_id", "invoice_bitcoin_payments", ["tenant_id"])
    op.create_index("ix_invoice_bitcoin_payments_invoice_id", "invoice_bitcoin_payments", ["invoice_id"])
    op.create_index("ix_invoice_bitcoin_payments_status", "invoice_bitcoin_payments", ["status"])
    op.create_index(
        "ix_invoice_bitcoin_payments_btcpay_invoice_id", "invoice_bitcoin_payments",
        ["btcpay_invoice_id"], unique=True,
    )

    op.get_bind().execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            f"SELECT 'bitcoin_invoice_tenant', 'tenant B', now() WHERE {MARKER} "
            "AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'bitcoin_invoice_tenant')"
        )
    )


def downgrade() -> None:
    op.drop_table("invoice_bitcoin_payments")
    op.drop_table("invoice_pay_links")
    op.drop_column("invoices", "bitcoin_enabled")
