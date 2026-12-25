"""EXP-1: expense categories, and what a card slip was paid with.

Revision ID: a1b7d4e9c2f3
Revises: f2a8c6e1d4b9
Create Date: 2026-12-11

Schema only, no data (the rule since ID-3). The starter categories are a
constant in `app/models/expense.py`, deliberately NOT seeded rows: a list
somebody can edit in the database would drift from the one the code validates
against, and then an expense could carry a category the sheet cannot name.
`expense_categories` therefore starts EMPTY and only ever holds what a person
added because the fixed list was missing something.
"""
from alembic import op
import sqlalchemy as sa

revision = "a1b7d4e9c2f3"
down_revision = "f2a8c6e1d4b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incoming_invoices", sa.Column("expense_category", sa.String(), nullable=True))
    op.add_column("incoming_invoices", sa.Column("expense_paid_with", sa.String(), nullable=True))
    op.add_column(
        "incoming_invoices", sa.Column("expense_paid_by_person", sa.String(), nullable=True)
    )
    op.create_index(
        "ix_incoming_invoices_expense_category", "incoming_invoices", ["expense_category"]
    )
    op.create_table(
        "expense_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.UniqueConstraint("key", name="uq_expense_categories_key"),
    )
    op.create_index("ix_expense_categories_key", "expense_categories", ["key"])


def downgrade() -> None:
    op.drop_table("expense_categories")
    op.drop_index("ix_incoming_invoices_expense_category", table_name="incoming_invoices")
    op.drop_column("incoming_invoices", "expense_paid_by_person")
    op.drop_column("incoming_invoices", "expense_paid_with")
    op.drop_column("incoming_invoices", "expense_category")
