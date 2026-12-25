"""FB10: incoming_invoices.document_kind

Revision ID: b3d1f9a27c04
Revises: a4e71d905c33
Create Date: 2026-08-12

WHY
---
In South Africa the accepted document is often a QUOTATION (a deposit is paid
straight off the quote and a classic invoice never follows) or an EFT SLIP
(proof of a payment already made). The document scanner classifies both as
"not an invoice" and refused to file them — the operator hit this on quote QU154667.

This column is the display label that lets a human override the classifier and
still see what kind of paper the row came from:
  "invoice"      — the normal supplier bill (default, and every existing row).
  "quotation"    — a quote used as the payment document ("Read as invoice anyway").
  "payment_slip" — a slip recorded as a paid expense in one step.

It is a LABEL, not a status: draft -> approved -> paid is unchanged and nothing
branches on this value. NOT NULL with a server default of "invoice" so every
existing row reads correctly (they are all ordinary invoices) and the app never
has to handle a null kind.
"""
from alembic import op
import sqlalchemy as sa


revision = "b3d1f9a27c04"
down_revision = "a4e71d905c33"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "incoming_invoices",
        sa.Column(
            "document_kind",
            sa.String(),
            nullable=False,
            server_default="invoice",
        ),
    )


def downgrade() -> None:
    op.drop_column("incoming_invoices", "document_kind")
