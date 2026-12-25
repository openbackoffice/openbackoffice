"""FB10 Teil 2b: users.auto_logout_minutes + module='staff' on the auto-tasks

Revision ID: d8f5c2a71b64
Revises: c7e4a1b93d52
Create Date: 2026-08-13

WHY — auto_logout_minutes (IMP8)
--------------------------------
There is no inactivity logout today: the keep-alive stops EXTENDING after 20
minutes, but the 30-day refresh token in localStorage revives the session on the
next click. A phone put down in a restaurant stays signed in.

NULL means off, and off is the default, so every existing account keeps exactly
today's behaviour. The setting is PRIVATE (the operator’s decision): it protects the
person holding the device, and an admin column would turn it into a policy
nobody agreed to.

WHY — module='staff' on the onboarding tasks (IMP6)
---------------------------------------------------
`create_onboarding_tasks` produced 1-5 tasks with no foreign key and no module
marker; `Task.contact_id` is deliberately not an FK, so deleting an employee
left its tasks behind with nothing pointing at them. The factory now stamps
`module='staff'`, and this backfills the rows already out there so the new
delete path can find them.

CONSERVATIVE ON PURPOSE: matched on the contact link to a CURRENT employee AND
on the title shapes of both generators — the four onboarding titles and the
work-permit renewal. Where a task cannot be identified it is LEFT ALONE. A
lingering auto-task is a nuisance; a hand-written task swept up by a delete is
lost work, and only one of those is recoverable.
"""
from alembic import op
import sqlalchemy as sa


revision = "d8f5c2a71b64"
down_revision = "c7e4a1b93d52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("auto_logout_minutes", sa.Integer(), nullable=True),
    )

    # The title forms are the ones staff_onboarding.py builds. They are matched
    # with LIKE because each ends in the employee's name.
    op.execute(
        """
        UPDATE tasks t
           SET module = 'staff'
         WHERE t.module IS NULL
           AND t.contact_type = 'person'
           AND t.contact_id IN (
                 SELECT e.crm_person_id FROM employees e
                  WHERE e.crm_person_id IS NOT NULL
               )
           AND (
                 t.title LIKE 'Annual review — %'
              OR t.title LIKE 'Probation review — %'
              OR t.title LIKE 'Contract signed + filed in OneDrive — %'
              OR t.title LIKE 'UIF registration — %'
              OR t.title LIKE 'Work permit expires %'
           )
        """
    )


def downgrade() -> None:
    # The module marker is not unset: it is TRUE of these tasks either way, and
    # a downgrade that re-hid them would leave the delete path half-blind if the
    # migration were ever re-applied.
    op.drop_column("users", "auto_logout_minutes")
