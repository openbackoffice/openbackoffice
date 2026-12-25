"""Finance: how a document counts in profit and loss, and the sheet's digest.

Revision ID: e5a1c8d3f702
Revises: b7d4e2c8a916
Create Date: 2026-12-19

FIN-PL-1. Three nullable columns, no data change:
  - invoices.profit_loss_treatment, incoming_invoices.profit_loss_treatment:
    NULL = the normal case, the document counts.
  - accounting_filings.content_digest: what the filed profit and loss sheet
    was built from, so an unchanged year is not uploaded again every hour.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5a1c8d3f702"
down_revision: Union[str, None] = "b7d4e2c8a916"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("profit_loss_treatment", sa.String(), nullable=True))
    op.add_column("incoming_invoices", sa.Column("profit_loss_treatment", sa.String(), nullable=True))
    op.add_column("accounting_filings", sa.Column("content_digest", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("accounting_filings", "content_digest")
    op.drop_column("incoming_invoices", "profit_loss_treatment")
    op.drop_column("invoices", "profit_loss_treatment")
