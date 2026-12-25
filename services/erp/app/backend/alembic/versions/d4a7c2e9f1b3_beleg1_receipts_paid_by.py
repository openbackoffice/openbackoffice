"""BOT-BELEG-1: an intake folder can hold receipts that are already paid.

Revision ID: d4a7c2e9f1b3
Revises: c8e2a4f6d9b1
Create Date: 2026-10-29

One nullable column on `document_intake_folders`. Set, it names who paid
("tenant A card"): drafts from that folder are payment slips, and one read
without doubt is booked as paid and filed into `03_Purchase_Receipts_Slips`.
Null for every existing row, so both to-pay folders keep behaving exactly as
before.
"""
import sqlalchemy as sa
from alembic import op

revision = "d4a7c2e9f1b3"
down_revision = "c8e2a4f6d9b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_intake_folders",
        sa.Column("receipts_paid_by", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("document_intake_folders", "receipts_paid_by")
