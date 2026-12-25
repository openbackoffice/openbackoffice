"""FB5: settle send-reminders whose invoice already left draft

The FB1 reminder ("Send invoice X") and the invoice status could disagree:
the operator marked INV_U2026080647 as sent on 2026-08-06 and the notification kept
saying "Send invoice … due today". The API now completes the reminder on every
transition out of draft — but rows written BEFORE that coupling existed stay
open forever, because nothing will ever transition their invoice again.

One-time catch-up for exactly those rows: every open finance task linking an
invoice that is no longer a draft gets completed now. Matched the same way the
API matches (module marker + link containment), never on the title.

Revision ID: b7e42f19c8d3
Revises: c1f74b8e2a09
Create Date: 2026-08-06
"""
from alembic import op

revision = "b7e42f19c8d3"
down_revision = "c1f74b8e2a09"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # timezone('utc', now()): tasks.completed_at is a naive UTC timestamp
    # (datetime.utcnow in the app); a bare now() would write the DB server's
    # local time and stamp these completions minutes into the future or past.
    op.execute(
        """
        UPDATE tasks t
        SET completed_at = timezone('utc', now())
        FROM invoices i
        WHERE t.module = 'finance'
          AND t.completed_at IS NULL
          AND i.status <> 'draft'
          AND t.links @> jsonb_build_array('/finance/invoices/' || i.id)
        """
    )


def downgrade() -> None:
    # Deliberately a no-op: which reminders were open before this ran is not
    # recorded anywhere, and re-opening every send-reminder would be wrong for
    # the ones completed by hand.
    pass
