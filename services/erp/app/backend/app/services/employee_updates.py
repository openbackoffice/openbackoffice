"""
The one place a personnel record is written (Session 26).

Until now this lived inline in `PUT /staff/employees/{id}`. Session 26 added a
second writer — HR transferring an onboarding submission field by field — and a
second copy of these four steps would have been a second place to forget one of
them. The shape is the one `leave_workflow.run_submit_checks` already has: the
admin path and the token path share the checks rather than each having their own.

WHAT IS IN HERE, AND WHY EXACTLY THIS
-------------------------------------
Everything that must happen for ANY change to a personnel field, no matter who
made it:

1. the change log, recorded BEFORE the values move (24-PRE-2: the recorder reads
   the old values off the object and has exactly one chance to see them);
2. the values themselves;
3. `updated_at`;
4. the mirror onto the CRM card, scoped to the keys this write actually carried;
5. a fresh work-permit renewal task when the expiry moved.

WHAT IS DELIBERATELY NOT IN HERE
--------------------------------
The PUT handler keeps its own validation: the `employment_type` vocabulary, the
hire-date rule, the admin gate on `user_account_id`, and `_validate_links`. All
four are about fields the onboarding whitelist does not contain — an employment
type or a login link is never something a new hire proposes about themselves.
Pulling them in would mean the transfer path runs an admin role check on a route
where no admin verb happens, which is how a rule ends up being weakened later
because it fires in a place it does not belong.

The function does NOT commit. The caller owns the transaction, and the change-log
line must roll back with the write it describes.
"""
from datetime import datetime
from typing import Any, Mapping

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.employee import Employee
from app.models.tenant import Tenant
from app.models.user import User
from app.services import change_log, identity_sync, staff_onboarding


async def apply_employee_updates(
    session: AsyncSession,
    emp: Employee,
    updates: Mapping[str, Any],
    actor: User,
) -> None:
    """Write `updates` onto `emp`, with the log, the mirror and the follow-up task.

    `updates` must contain ONLY keys that are columns of Employee. The onboarding
    transfer path filters its one non-column key (`banking_on_paper`) out before
    calling: passing it through would not reliably raise — depending on the
    SQLModel version it sets an attribute that is never persisted, and HR would
    consider transferred what is written nowhere.
    """
    previous_permit_expiry = emp.work_permit_expires

    # Before the setattr loop — see the module docstring. Shares this session on
    # purpose: if the write below rolls back, the change did not happen and
    # neither should its log line.
    change_log.record_employee_changes(session, employee=emp, updates=updates, actor=actor)
    for field, value in updates.items():
        setattr(emp, field, value)
    emp.updated_at = datetime.utcnow()
    session.add(emp)

    # Shared contact fields go straight back to the card (2026-08-07). Scoped to
    # the keys this write actually carried, so a save from a screen that never
    # shows `address` cannot blank it on the card.
    await identity_sync.push_from_employee(session, emp, updates.keys())

    # A renewed permit means a new expiry date — which means the NEXT renewal
    # needs its own task (the permit task is one-off, not recurring, precisely
    # because the next due date is unknowable until the new permit arrives).
    if (
        "work_permit_expires" in updates
        and emp.work_permit_expires is not None
        and emp.work_permit_expires != previous_permit_expiry
    ):
        tenant = await session.get(Tenant, emp.tenant_id)
        owner_id = await staff_onboarding.resolve_task_owner(session, tenant, actor.id)
        session.add(staff_onboarding.work_permit_renewal_task(emp, owner_id))
