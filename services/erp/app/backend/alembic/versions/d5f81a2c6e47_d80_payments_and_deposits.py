"""D80-D82: payments as rows, deposits as due amounts, paid derived from both

Revision ID: d5f81a2c6e47
Revises: a1c7f4e60b28
Create Date: 2026-07-28

The interesting part of this migration is not the new table, it is the backfill.

"paid" stops being a value anyone writes into invoices.status: it is derived
from summing payments against the total (app/services/payments.py). Every
invoice that is paid TODAY therefore has to end up with a payment row, or the
whole finance module would come back from this migration reading "unpaid" and
the operator would be looking at a ledger claiming his customers never paid.

So each row currently sitting on status='paid' gets one payment for its full
amount, and its stored status drops back to the workflow state it was in before
settlement (sent for outgoing, approved for incoming). Reading that row
afterwards derives 'paid' again — the same word on the screen, now backed by a
number.

The payment date is the invoice's updated_at, the closest thing on record to
when it was marked paid. It is an approximation and it is labelled as one in the
note, because inventing a precise date would be worse than admitting the real
one was never captured.

No downgrade(). Same reasoning as e8c2f4a17b93 (dropping 'closed'): going back
means deciding what to do with part-paid invoices that the old schema cannot
express at all, and inventing an answer to that in a function nobody will run is
how a migration lies.
"""
from alembic import op
import sqlalchemy as sa


revision = "d5f81a2c6e47"
down_revision = "a1c7f4e60b28"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=True),
        sa.Column("incoming_invoice_id", sa.Integer(), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"]),
        sa.ForeignKeyConstraint(["incoming_invoice_id"], ["incoming_invoices.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        # Exactly one side, always. The same invariant the code asserts, written
        # where a stray script cannot get around it.
        sa.CheckConstraint(
            "(invoice_id IS NOT NULL) <> (incoming_invoice_id IS NOT NULL)",
            name="ck_payments_exactly_one_document",
        ),
    )
    op.create_index("ix_payments_tenant_id", "payments", ["tenant_id"])
    op.create_index("ix_payments_invoice_id", "payments", ["invoice_id"])
    op.create_index("ix_payments_incoming_invoice_id", "payments", ["incoming_invoice_id"])

    for table in ("invoices", "incoming_invoices"):
        op.add_column(table, sa.Column("deposit_amount", sa.Numeric(12, 2), nullable=True))
        op.add_column(table, sa.Column("deposit_due_date", sa.Date(), nullable=True))

    # ── Backfill: today's paid invoices must still read as paid ──────────
    op.execute(
        """
        INSERT INTO payments
            (tenant_id, invoice_id, amount, paid_on, note, created_by_user_id, created_at)
        SELECT tenant_id, id, total_amount, COALESCE(updated_at::date, issue_date),
               'Recorded on migration from the old paid status; the exact date was never captured.',
               created_by_user_id, NOW()
        FROM invoices
        WHERE status = 'paid'
        """
    )
    op.execute(
        """
        INSERT INTO payments
            (tenant_id, incoming_invoice_id, amount, paid_on, note, created_by_user_id, created_at)
        SELECT tenant_id, id, amount, COALESCE(updated_at::date, issue_date),
               'Recorded on migration from the old paid status; the exact date was never captured.',
               created_by_user_id, NOW()
        FROM incoming_invoices
        WHERE status = 'paid'
        """
    )

    # Stored status returns to the workflow state settlement came after, so the
    # column holds only workflow again and 'paid' comes from the arithmetic.
    op.execute("UPDATE invoices SET status = 'sent' WHERE status = 'paid'")
    op.execute("UPDATE incoming_invoices SET status = 'approved' WHERE status = 'paid'")
