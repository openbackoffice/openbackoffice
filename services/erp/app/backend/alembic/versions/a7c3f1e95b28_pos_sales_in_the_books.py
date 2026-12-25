"""POS: which sales belong in the books.

Revision ID: a7c3f1e95b28
Revises: e5a1c8d3f702
Create Date: 2026-12-19

FIN-PL-1, walk-through. A sale counts once its receipt reached the guest or
somebody recorded it by hand (services/sale_books.py). Every sale from before
that rule is set aside as `before_rule`: its receipt was printed and opened
without anybody meaning anything by it, so a late scan must not count it. It
can still be recorded by hand on the day-end list.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3f1e95b28"
down_revision: Union[str, None] = "e5a1c8d3f702"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("sales", sa.Column("recorded_at", sa.DateTime(), nullable=True))
    op.add_column("sales", sa.Column("recorded_via", sa.String(), nullable=True))
    sales = sa.table("sales", sa.column("recorded_via", sa.String()))
    op.execute(sales.update().values(recorded_via="before_rule"))


def downgrade() -> None:
    op.drop_column("sales", "recorded_via")
    op.drop_column("sales", "recorded_at")
