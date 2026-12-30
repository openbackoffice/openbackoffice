"""End of employment (END-EMP-1).

Two dates, because they differ as soon as somebody is released from work: the
last working day, and the day the employment itself ends. Pay, the certificate
of service and the leave balance follow the SECOND one.

They live on the employee and not on the contract: a signed contract version is
frozen, and an agreement to end it is not a new version of its terms.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import AsyncSessionLocal
from app.core.timezone import business_today
from app.models.employee import Employee
from app.models.leave_request import LeaveRequest
from app.models.leave_type import LeaveType
from app.models.tenant import Tenant
from app.services import leave_balance
from app.utils.workdays import tenant_working_days

logger = logging.getLogger(__name__)

TICK_MINUTES = 60
ANNUAL_LEAVE_CODE = "annual"


def has_ended(employee: Employee, today: Optional[date] = None) -> bool:
    """The end date itself is still a day of employment."""
    end = employee.employment_end_date
    return end is not None and end < (today or business_today())


def active_with_end(employee: Employee, new_end: date, today: date) -> bool:
    """What `is_active` becomes when the end date is set or moved.

    Only an inactivity this feature caused is taken back: somebody deactivated
    by hand before their end date stays inactive when the date is corrected.
    """
    if new_end < today:
        return False
    return True if has_ended(employee, today) else employee.is_active


async def deactivate_ended(session: AsyncSession, today: Optional[date] = None) -> int:
    """Set everybody whose end date has passed to inactive. A comparison, not a
    clock reading, so a day the machine was off is caught up on the next run."""
    today = today or business_today()
    ended = (await session.exec(
        select(Employee).where(
            Employee.is_active == True,  # noqa: E712
            Employee.employment_end_date < today,  # type: ignore[operator]
        )
    )).all()
    for emp in ended:
        emp.is_active = False
        emp.updated_at = datetime.utcnow()
        session.add(emp)
    if ended:
        await session.commit()
    return len(ended)


async def run_tick() -> None:
    async with AsyncSessionLocal() as session:
        count = await deactivate_ended(session)
    if count:
        logger.info("End of employment: %d record(s) set to inactive", count)


@dataclass(frozen=True)
class FinalLeave:
    """Annual leave earned and not taken on the last day of employment."""
    cycle_start: date
    entitled: Decimal
    earned: Decimal
    carry_over: Decimal
    used: Decimal
    outstanding: Decimal          # negative = more taken than earned
    approved_after_end: int       # approved requests that reach past the end


async def final_leave(
    session: AsyncSession, employee: Employee, tenant: Tenant, end: date,
) -> Optional[FinalLeave]:
    """None when no annual quota applies (casual, contractor, no hire date).

    The leave engine grants the whole year on its first day (D6), so its
    remaining days are not what is owed to a leaver. Here the entitlement counts
    pro rata by calendar day, both ends included. Days forfeited with an earlier
    leave year are not in it.
    """
    leave_type = (await session.exec(
        select(LeaveType).where(
            LeaveType.tenant_id == tenant.id, LeaveType.code == ANNUAL_LEAVE_CODE
        )
    )).first()
    if leave_type is None or not leave_balance.quota_applies(employee, leave_type):
        return None
    if end < employee.hire_date:
        return None
    avail = await leave_balance.availability(
        session, employee, leave_type, tenant_working_days(tenant), end
    )
    if avail.cycle is None:
        return None
    cycle = avail.cycle
    share = Decimal((end - cycle.start).days + 1) / Decimal((cycle.end - cycle.start).days + 1)
    earned = (avail.entitled * share).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    past_end = (await session.exec(
        select(LeaveRequest.id).where(
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.leave_type_id == leave_type.id,
            LeaveRequest.status == "approved",
            LeaveRequest.end_date > end,
        )
    )).all()
    return FinalLeave(
        cycle_start=cycle.start, entitled=avail.entitled, earned=earned,
        carry_over=avail.carry_over, used=avail.used,
        outstanding=earned + avail.carry_over - avail.used,
        approved_after_end=len(past_end),
    )
