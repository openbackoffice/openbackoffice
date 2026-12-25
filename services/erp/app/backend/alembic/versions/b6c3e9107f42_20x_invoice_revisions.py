"""Extra round: the edit trail behind correcting a sent invoice in place.

the operator’s extra round (2026-07-29) replaced "reopen as a new draft" — which minted
a second invoice with a second number and left both in the list — with editing
the invoice itself. Every correction of a non-draft invoice now writes the state
it replaced into this table first.

No data migration. The existing `version` / `superseded_by_id` chains stay
exactly as they are and stay readable on the detail page; they simply stop
growing, because the endpoint that created them is gone. The finance list hides
superseded rows from now on, which is what makes the old data look the way the
new rule reads.

Revision ID: b6c3e9107f42
Revises: f1a92c47b3d8
Create Date: 2026-07-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b6c3e9107f42"
down_revision: Union[str, None] = "f1a92c47b3d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "invoice_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(), nullable=False),
        sa.Column("changed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("recipient_person_id", sa.Integer(), nullable=True),
        sa.Column("recipient_company_id", sa.Integer(), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("customer_reference", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("subtotal_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("vat_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("total_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column(
            "line_items",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"]),
        sa.ForeignKeyConstraint(["changed_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        # One row per correction, and the number is what orders the trail. The
        # unique constraint is what stops two concurrent saves from both
        # claiming revision 3 and rendering as one entry that lost an edit.
        sa.UniqueConstraint("invoice_id", "revision", name="uq_invoice_revision"),
    )
    op.create_index(
        op.f("ix_invoice_revisions_invoice_id"), "invoice_revisions", ["invoice_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_invoice_revisions_invoice_id"), table_name="invoice_revisions")
    op.drop_table("invoice_revisions")
