"""RENT-FIN-2: the documents the accountants need for the rentals' money.

Revision ID: e5c9a2f4b7d1
Revises: d3a7f2c9e5b1
Create Date: 2026-12-03

Schema only, no data (the rule for new migrations since ID-3). The rows are
planned at runtime by `rental_documents.reconcile`, from the month the feature
first ran (`tenants.settings["rental_docs_from"]`), so a deploy never invents
tasks for the past.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "e5c9a2f4b7d1"
down_revision = "d3a7f2c9e5b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rental_expected_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("rule", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("doc_ref", sa.String(), nullable=True),
        sa.Column("property_id", sa.Integer(),
                  sa.ForeignKey("properties.id", ondelete="SET NULL"), nullable=True),
        sa.Column("booking_ids", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("file_day", sa.Date(), nullable=False),
        sa.Column("available_from", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("owner_role", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("filing_id", sa.Integer(),
                  sa.ForeignKey("accounting_filings.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mail_id", sa.Integer(), sa.ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_made", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("closed_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_rental_docs_tenant_key"),
    )
    for col in ("tenant_id", "rule", "doc_ref", "status", "filing_id", "task_id"):
        op.create_index(f"ix_rental_expected_documents_{col}", "rental_expected_documents", [col])


def downgrade() -> None:
    op.drop_table("rental_expected_documents")
