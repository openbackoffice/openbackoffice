"""RENT-FIN-5: what the ERP read in a document, and the bank line behind a payment.

Revision ID: f3c8a1d6b297
Revises: c4e9a7d2f518
Create Date: 2027-01-01

One new table and a few nullable columns, no data. Bank lines imported from a
CSV keep `line_key` NULL, which the unique constraint ignores.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f3c8a1d6b297"
down_revision = "c4e9a7d2f518"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rental_document_reads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("rule", sa.String(), nullable=False),
        sa.Column("number", sa.String(), nullable=True),
        sa.Column("property_ref", sa.String(), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("facts", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("filing_id", sa.Integer(), sa.ForeignKey("accounting_filings.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mail_id", sa.Integer(), sa.ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
        sa.Column("incoming_invoice_id", sa.Integer(),
                  sa.ForeignKey("incoming_invoices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "sha256", name="uq_rental_document_reads_tenant_sha"),
    )
    for column in ("tenant_id", "rule", "property_ref", "outcome", "filing_id"):
        op.create_index(f"ix_rental_document_reads_{column}", "rental_document_reads", [column])

    op.add_column("bank_transactions_raw", sa.Column("line_key", sa.String(), nullable=True))
    op.create_unique_constraint(
        "uq_bank_raw_tenant_account_line", "bank_transactions_raw", ["tenant_id", "bank_account", "line_key"])

    for table in ("rental_payments", "rental_payment_reviews"):
        op.add_column(table, sa.Column("bank_transaction_id", sa.Integer(), nullable=True))
        op.create_foreign_key(f"fk_{table}_bank_transaction", table, "bank_transactions_raw",
                              ["bank_transaction_id"], ["id"], ondelete="SET NULL")
        op.create_index(f"ix_{table}_bank_transaction_id", table, ["bank_transaction_id"])

    op.add_column("properties", sa.Column("booking_com_ref", sa.String(), nullable=True))
    op.create_index("ix_properties_booking_com_ref", "properties", ["booking_com_ref"])


def downgrade() -> None:
    op.drop_index("ix_properties_booking_com_ref", table_name="properties")
    op.drop_column("properties", "booking_com_ref")
    for table in ("rental_payment_reviews", "rental_payments"):
        op.drop_index(f"ix_{table}_bank_transaction_id", table_name=table)
        op.drop_constraint(f"fk_{table}_bank_transaction", table, type_="foreignkey")
        op.drop_column(table, "bank_transaction_id")
    op.drop_constraint("uq_bank_raw_tenant_account_line", "bank_transactions_raw", type_="unique")
    op.drop_column("bank_transactions_raw", "line_key")
    op.drop_table("rental_document_reads")
