"""END-EMP-1: the end of an employment is a fact on the personnel record.

Revision ID: e2b7d4c9a618
Revises: a9e4c7d20b36
Create Date: 2026-12-29

Three nullable columns, no data. Nobody who is already inactive gets a date:
when they left is not something to guess afterwards.
"""
import sqlalchemy as sa
from alembic import op

revision = "e2b7d4c9a618"
down_revision = "a9e4c7d20b36"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("last_working_day", sa.Date(), nullable=True))
    op.add_column("employees", sa.Column("employment_end_date", sa.Date(), nullable=True))
    op.add_column("employees", sa.Column("termination_reason", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "termination_reason")
    op.drop_column("employees", "employment_end_date")
    op.drop_column("employees", "last_working_day")
