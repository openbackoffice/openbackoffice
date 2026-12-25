"""crm_notes.document_url — optional source-document link on notes

Revision ID: a3c8e91d4b72
Revises: f1263900553f
Create Date: 2026-07-10

Optimierungsrunde CRM (Test-Protokoll the operator, Zeile 7): notes can carry a link
to a source document (OneDrive/email/KB). Deliberately a URL column, not file
storage — same pattern as incoming_invoices.document_link.
"""
from alembic import op
import sqlalchemy as sa

revision = "a3c8e91d4b72"
down_revision = "f1263900553f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("crm_notes", sa.Column("document_url", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("crm_notes", "document_url")
