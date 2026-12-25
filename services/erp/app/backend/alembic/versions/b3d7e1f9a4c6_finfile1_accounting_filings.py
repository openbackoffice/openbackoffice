"""FIN-FILE-1: documents filed into the accountants' OneDrive folders.

Revision ID: b3d7e1f9a4c6
Revises: a9e4c7b1d2f3
Create Date: 2026-10-23

One new table, `accounting_filings` (models/accounting_filing.py says why each
column exists). The per-company OneDrive root lives in `tenants.settings`
JSON like the other per-company switches, so no column on `tenants`.
"""
import sqlalchemy as sa
from alembic import op

revision = "b3d7e1f9a4c6"
down_revision = "a9e4c7b1d2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accounting_filings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=True),
        sa.Column(
            "incoming_invoice_id", sa.Integer(), sa.ForeignKey("incoming_invoices.id"), nullable=True
        ),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("done_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_accounting_filings_tenant_id", "accounting_filings", ["tenant_id"])
    op.create_index("ix_accounting_filings_invoice_id", "accounting_filings", ["invoice_id"])
    op.create_index(
        "ix_accounting_filings_incoming_invoice_id", "accounting_filings", ["incoming_invoice_id"]
    )
    op.create_index("ix_accounting_filings_payment_id", "accounting_filings", ["payment_id"])
    op.create_index("ix_accounting_filings_status", "accounting_filings", ["status"])
    op.create_index(
        "ix_accounting_filings_dedupe_key", "accounting_filings", ["dedupe_key"], unique=True
    )


def downgrade() -> None:
    op.drop_table("accounting_filings")
