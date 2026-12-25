"""D64: drop the 'closed' invoice status, settle those invoices as paid

the operator, 2026-07-26 (feedback round on package a): "'Mark as closed' fällt weg,
'paid' reicht." The finance list now shows open work by default, and 'closed'
was a second terminal state that meant the same thing as paid while costing an
extra click on every settled invoice.

Nothing is lost by the merge: 'closed' never carried its own data, no service
queried it (the dashboard's RECEIVABLE_STATUSES already excluded both), and no
report distinguished the two. What disappears is the manual acknowledgement
step between "the money arrived" and "I am done looking at this".

There is no honest downgrade. Once the two states are merged, nothing in the
row records which of the five closed invoices used to be closed rather than
paid, so the reverse would have to guess. It refuses instead of guessing.

Revision ID: e8c2f4a17b93
Revises: c4e18b7d2a95
Create Date: 2026-07-26
"""
from alembic import op

revision = "e8c2f4a17b93"
down_revision = "c4e18b7d2a95"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # status is a plain string column (no enum type, no check constraint), so
    # the merge is the whole migration — the allowed set lives in
    # app/models/invoice.py and app/api/v1/invoices.py.
    op.execute("UPDATE invoices SET status = 'paid' WHERE status = 'closed'")


def downgrade() -> None:
    raise NotImplementedError(
        "Irreversible: 'closed' was merged into 'paid' and the distinction is "
        "not recorded anywhere in the row. Restore from backup if you need the "
        "pre-merge state."
    )
