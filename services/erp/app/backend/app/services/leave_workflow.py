"""Leave request workflow engine (Session 4b).

Transitions (strictly validated here, never by ad-hoc status writes):
    draft     -> submitted            any user (admin-on-behalf is the normal flow)
    submitted -> approved | rejected  admin only (router enforces the role)
    submitted -> cancelled            withdraw before decision, no balance impact
    approved  -> cancelled            credits the balance back
    rejected  -> (terminal)           a new attempt is a new draft

Submit checks, in order:
    1. peak season  -> WARNING flag only (exceptions can be approved — the operator)
    2. accrual      -> WARNING flag only (annual runs ahead of what's earned, D6)
    3. quota        -> 400 if tracked type would overdraw (per cycle segment)
    4. overlap      -> 400 on any same-employee submitted/approved date overlap

Segments are cut at the employee's own leave-cycle boundaries since Session 4d,
not at New Year — and annual and sick cut in different places for the same
person, so the leave type decides where.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.employee import Employee
from app.models.leave_request import LeaveRequest
from app.models.leave_type import ACCRUAL_CREDIT_BASED, LeaveType
from app.models.peak_season import PeakSeason
from app.services import leave_balance, time_off_credits

# status -> set of statuses it may move to
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"submitted"},
    "submitted": {"approved", "rejected", "cancelled"},
    "approved": {"cancelled"},
    "rejected": set(),
    "cancelled": set(),
}


def assert_transition(current: str, target: str) -> None:
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise HTTPException(409, f"Cannot move a {current} request to {target}")


def _date_in_window(d: date, season: PeakSeason) -> bool:
    md = (d.month, d.day)
    start = (season.start_month, season.start_day)
    end = (season.end_month, season.end_day)
    if start <= end:
        return start <= md <= end
    # window wraps the year boundary (e.g. 15.11 - 15.01)
    return md >= start or md <= end


def peak_season_hit(
    seasons: list[PeakSeason], leave_type_code: str, start: date, end: date
) -> Optional[str]:
    """Name of the first peak season the request touches (for the given leave
    type), or None. Day-by-day scan — leave ranges are short."""
    relevant = [s for s in seasons if leave_type_code in (s.block_types or [])]
    if not relevant:
        return None
    d = start
    while d <= end:
        for season in relevant:
            if _date_in_window(d, season):
                return season.name_display
        d += timedelta(days=1)
    return None


async def find_overlap(
    session: AsyncSession, employee_id: int, start: date, end: date,
    exclude_request_id: Optional[int] = None,
) -> Optional[LeaveRequest]:
    """Any submitted/approved request of the same employee sharing at least one
    day with [start, end] — regardless of leave type. Drafts don't block."""
    query = select(LeaveRequest).where(
        LeaveRequest.employee_id == employee_id,
        LeaveRequest.status.in_(["submitted", "approved"]),  # type: ignore[attr-defined]
        LeaveRequest.start_date <= end,
        LeaveRequest.end_date >= start,
    )
    if exclude_request_id is not None:
        query = query.where(LeaveRequest.id != exclude_request_id)
    return (await session.exec(query)).first()


@dataclass
class SubmitWarnings:
    """Things an approver should see but that never block a submission."""
    peak_season: bool = False
    # Days by which an annual request runs ahead of what has accrued (D6).
    # None = fully covered.
    accrual_shortfall: Optional[Decimal] = None


async def run_submit_checks(
    session: AsyncSession,
    request: LeaveRequest,
    employee: Employee,
    leave_type: LeaveType,
    working_days: set[int],
    enforce_quota: bool = True,
) -> SubmitWarnings:
    """Raises 400 on quota/overlap violations; returns the advisory flags.
    enforce_quota=False is the historic-backfill path: reality happened, it must
    be recordable even if it overdraws the quota on paper."""
    seasons = (await session.exec(
        select(PeakSeason).where(PeakSeason.tenant_id == employee.tenant_id)
    )).all()
    peak_hit = peak_season_hit(list(seasons), leave_type.code, request.start_date, request.end_date)

    segments = leave_balance.split_workdays_by_cycle(
        employee, leave_type, request.start_date, request.end_date, working_days
    )
    if enforce_quota:
        # time_off_in_lieu (4h) is covered by open credits, not by a cycle
        # quota. Nothing is reserved at submit — approval re-checks (redeem
        # runs strict there), so competing submissions surface at decision
        # time instead of racing silently.
        if leave_type.accrual_mode == ACCRUAL_CREDIT_BASED:
            error = await time_off_credits.check_cover(
                session, employee.id, request.workdays_count, request.start_date
            )
        else:
            error = await leave_balance.check_quota(
                session, employee, leave_type, segments, working_days
            )
        if error:
            raise HTTPException(400, error)

    overlap = await find_overlap(
        session, employee.id, request.start_date, request.end_date,
        exclude_request_id=request.id,
    )
    if overlap:
        raise HTTPException(
            400,
            f"Overlaps existing {overlap.status} request "
            f"{overlap.start_date.isoformat()} - {overlap.end_date.isoformat()}",
        )

    shortfall = None
    if leave_type.code == "annual" and segments:
        avail = await leave_balance.availability(
            session, employee, leave_type, working_days, request.start_date
        )
        shortfall = leave_balance.accrual_shortfall(
            avail, sum(s.days for s in segments), request.start_date
        )
    return SubmitWarnings(peak_season=peak_hit is not None, accrual_shortfall=shortfall)


async def apply_approval(
    session: AsyncSession, request: LeaveRequest, employee: Employee,
    leave_type: LeaveType, working_days: set[int],
) -> None:
    if leave_type.accrual_mode == ACCRUAL_CREDIT_BASED:
        # Historic backfill records what cover exists without blocking (reality
        # happened); a live approval must still be fully covered.
        try:
            await time_off_credits.redeem(
                session, request, strict=not request.is_historic
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return
    segments = leave_balance.split_workdays_by_cycle(
        employee, leave_type, request.start_date, request.end_date, working_days
    )
    await leave_balance.apply_usage(
        session, employee, leave_type, segments, working_days, sign=+1
    )


async def revert_approval(
    session: AsyncSession, request: LeaveRequest, employee: Employee,
    leave_type: LeaveType, working_days: set[int],
) -> None:
    if leave_type.accrual_mode == ACCRUAL_CREDIT_BASED:
        await time_off_credits.release(session, request.id)
        return
    segments = leave_balance.split_workdays_by_cycle(
        employee, leave_type, request.start_date, request.end_date, working_days
    )
    await leave_balance.apply_usage(
        session, employee, leave_type, segments, working_days, sign=-1
    )
