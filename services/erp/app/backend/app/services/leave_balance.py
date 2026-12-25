"""Leave quota engine (Session 4b, rebuilt onto hire-date cycles in Session 4d).

Balances are computed ON DEMAND — there is no cycle-end cron. Policy rows
materialise lazily per employee+type+CYCLE, seeded from the type's default;
entitled_days stays editable per employee (quotas are contract-negotiable).

Cycle-end rule: unused days FORFEIT by default. carry_over_from_previous is only
ever written by a completed annual review (see api/v1/staff_reviews.py).

Two BCEA rules gate availability WITHOUT touching the negotiated entitlement,
because they are about what may be taken today, not about what was agreed.
Since NI-4 they apply only where the company's jurisdiction package asks for
them (`Jurisdiction.leave_gates`, carried on the `WorkWeek`); a company without
one gets the plain pot arithmetic:

  - sick (s22): one 30-day pot per 36-month cycle (36 on a 6-day week). During
    the first 6 months of employment the pot is capped at 1 day per 26 days
    worked. The cap counts days already taken, so it is a ceiling on cumulative
    usage, not a separate allowance — after month 6 the full pot opens up minus
    whatever was already used (decision D3).
  - family responsibility (s27): nothing before 4 months of employment.

Annual deliberately has NO accrual gate: BCEA-literal means the full 21 days
exist from day 1 of the cycle. Taking days not yet "earned" is allowed and
merely flagged to the approver (decision D6, see leave_workflow).
"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.employee import Employee
from app.models.leave_policy import LeavePolicy
from app.models.leave_request import LeaveRequest
from app.models.leave_type import (
    ACCRUAL_CREDIT_BASED,
    ACCRUAL_CYCLE_12,
    ACCRUAL_CYCLE_36,
    ACCRUAL_UNTRACKED,
    LeaveType,
)
from app.services import leave_cycles
from app.services.leave_cycles import LeaveCycle
from app.utils.workdays import WorkWeek, count_workdays

# Not on the payroll, no fixed quotas — leave is recorded for documentation but
# never quota-checked (everything is priced into the daily/hourly rate).
QUOTA_EXEMPT_EMPLOYMENT_TYPES = {"casual", "contractor"}

LOW_BALANCE_THRESHOLD = Decimal("5")

# Types whose entitlement is smaller than the threshold, so a "low balance"
# warning would be lit permanently and mean nothing. Family responsibility is
# 3 days per cycle by BCEA — it is ALWAYS below 5 (the operator 2026-07-16: "low soll
# bei family einfach entfernt werden").
NO_LOW_BALANCE_WARNING_CODES = {"family_responsibility"}

# Why an employee's available days are what they are — drives the UI's
# derivation text (the transparency requirement, roadmap scope point 8).
BASIS_FULL_CYCLE = "full_cycle"
BASIS_SICK_ACCRUAL_CAP = "sick_accrual_cap"
BASIS_FAMILY_QUALIFYING = "family_qualifying"
BASIS_UNTRACKED = "untracked"
BASIS_QUOTA_EXEMPT = "quota_exempt"
# Session 4h: time_off_in_lieu — no cycle, no policy rows; the balance is the
# sum of open credits (services/time_off_credits.py builds it).
BASIS_CREDIT_BASED = "credit_based"


def is_quota_exempt(employee: Employee) -> bool:
    return employee.employment_type in QUOTA_EXEMPT_EMPLOYMENT_TYPES


def cycle_length_for(leave_type: LeaveType) -> Optional[int]:
    """Cycle length in months, or None for untracked types."""
    if leave_type.accrual_mode == ACCRUAL_CYCLE_36:
        return leave_cycles.SICK_CYCLE_MONTHS
    if leave_type.accrual_mode == ACCRUAL_CYCLE_12:
        return leave_cycles.ANNUAL_CYCLE_MONTHS
    return None


def quota_applies(employee: Employee, leave_type: LeaveType) -> bool:
    # credit_based is checked against open credits (time_off_credits.check_cover),
    # never against policy rows — it has no cycle to hang a policy on.
    return (
        not is_quota_exempt(employee)
        and leave_type.accrual_mode not in (ACCRUAL_UNTRACKED, ACCRUAL_CREDIT_BASED)
        and not leave_type.allow_negative_balance
        and employee.hire_date is not None
    )


def cycle_for(employee: Employee, leave_type: LeaveType, on: date) -> Optional[LeaveCycle]:
    """The employee's cycle of this type containing `on`, or None when the type
    is untracked or the employee has no hire date to anchor to."""
    length = cycle_length_for(leave_type)
    if length is None or employee.hire_date is None:
        return None
    return leave_cycles.cycle_for(employee.hire_date, on, length)


def _package(working_days: WorkWeek):
    if not isinstance(working_days, WorkWeek):
        raise TypeError("the leave engine needs a WorkWeek (tenant_working_days), not a plain set")
    return working_days.jurisdiction


def statutory_gates(working_days: WorkWeek) -> bool:
    package = _package(working_days)
    return bool(package and package.leave_gates)


def base_entitlement(leave_type: LeaveType, working_days: WorkWeek) -> Decimal:
    """The contractual base seeded into a fresh policy row. Where the
    jurisdiction derives sick leave from the working week (ZA, BCEA s22(2): six
    weeks' worth, assumption A3) a 36-month type does so; everything else
    carries its fixed per-cycle figure."""
    package = _package(working_days)
    if (
        leave_type.accrual_mode == ACCRUAL_CYCLE_36
        and package is not None
        and package.sick_days_per_working_day is not None
    ):
        return Decimal(package.sick_days_per_working_day * len(working_days))
    return leave_type.default_days_per_cycle or Decimal("0")


@dataclass(frozen=True)
class CycleSegment:
    """The part of a request that falls in one cycle.

    `start` is the segment's own first day, and it matters: the BCEA gates are
    evaluated as of a date, and a 36-month sick cycle can begin three years
    before the request. Judging a segment at cycle.start would test the wrong
    day — for sick, always a day inside the first-6-months accrual phase.
    """
    cycle: LeaveCycle
    start: date
    end: date
    days: int


def split_workdays_by_cycle(
    employee: Employee, leave_type: LeaveType, start: date, end: date,
    working_days: WorkWeek,
) -> list[CycleSegment]:
    """Working days of [start, end], cut at the cycles they fall in.

    Replaces 4b's split_workdays_by_year(): a request spanning a boundary must
    debit each cycle's own quota, but the boundary is now the employee's
    anniversary — and it sits in a different place for annual (12 months) than
    for sick (36), so the type decides where to cut. Untracked types and
    employees without a hire date produce no segments.
    """
    length = cycle_length_for(leave_type)
    if length is None or employee.hire_date is None:
        return []
    segments: list[CycleSegment] = []
    for cycle, seg_start, seg_end in leave_cycles.split_by_cycle(
        employee.hire_date, start, end, length
    ):
        days = count_workdays(seg_start, seg_end, working_days)
        if days:
            segments.append(CycleSegment(cycle=cycle, start=seg_start, end=seg_end, days=days))
    return segments


# ── Days actually worked (for the sick 1/26 cap) ─────────────────

async def days_worked(
    session: AsyncSession, employee: Employee, working_days: WorkWeek, on: date,
) -> int:
    """Working days between hire and `on`, minus public holidays (already
    excluded by count_workdays) and minus every approved absence.

    Decision D4. The absence deduction feeds back on itself — sick days lower the
    days worked that determine the sick cap — which is accepted rather than
    special-cased (assumption A2): the cap only exists during the first 6 months,
    so the effect is a day or two at most.
    """
    if employee.hire_date is None or on < employee.hire_date:
        return 0
    total = count_workdays(employee.hire_date, on, working_days)
    absences = (await session.exec(
        select(LeaveRequest).where(
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status == "approved",
            LeaveRequest.start_date <= on,
            LeaveRequest.end_date >= employee.hire_date,
        )
    )).all()
    for absence in absences:
        seg_start = max(absence.start_date, employee.hire_date)
        seg_end = min(absence.end_date, on)
        if seg_end >= seg_start:
            total -= count_workdays(seg_start, seg_end, working_days)
    return max(total, 0)


# ── Availability ─────────────────────────────────────────────────

@dataclass
class Availability:
    """What the employee may take right now, and how that number was reached.

    `entitled` is the negotiated base; `available` is what the BCEA gates
    actually leave of it. The UI shows both — the operator: "muss dann einfach sichtbar
    sein ... wie die resttage berechnet sind".
    """
    cycle: Optional[LeaveCycle]
    entitled: Decimal
    carry_over: Decimal
    used: Decimal
    available: Optional[Decimal]        # None = not quota-checked at all
    accrual_basis: str
    accrual_cap: Optional[Decimal] = None      # sick: the 1/26 ceiling
    days_worked: Optional[int] = None          # sick: the input to that ceiling
    available_from: Optional[date] = None      # family: start of eligibility


def pot_remaining(entitled: Decimal, carry_over: Decimal, used: Decimal) -> Decimal:
    return entitled + carry_over - used


def low_balance_warning(leave_type: LeaveType, available: Optional[Decimal]) -> bool:
    if available is None or leave_type.code in NO_LOW_BALANCE_WARNING_CODES:
        return False
    return available < LOW_BALANCE_THRESHOLD


def accrued_to_date(cycle: LeaveCycle, entitled: Decimal, on: date) -> Decimal:
    """How much of a 12-month cycle's entitlement would have been earned by `on`
    if it accrued monthly (21 days -> 1.75/month).

    Nothing in the engine enforces this — BCEA-literal grants the full cycle from
    day 1 (D6). It exists purely to tell an approver how far a request runs ahead
    of what has been earned, which matters when someone takes three weeks in
    month one and then resigns.
    """
    months = leave_cycles.months_between(cycle.start, on)
    months = max(0, min(months, leave_cycles.ANNUAL_CYCLE_MONTHS))
    return (entitled * Decimal(months) / Decimal(leave_cycles.ANNUAL_CYCLE_MONTHS)).quantize(
        Decimal("0.01")
    )


def accrual_shortfall(
    avail: Availability, requested_days: int, on: date
) -> Optional[Decimal]:
    """Days by which a request would run ahead of the accrued entitlement, or
    None if it is fully covered. Advisory only (D6)."""
    if avail.cycle is None or avail.accrual_basis != BASIS_FULL_CYCLE:
        return None
    accrued = accrued_to_date(avail.cycle, avail.entitled, on) + avail.carry_over
    shortfall = (avail.used + Decimal(requested_days)) - accrued
    return shortfall if shortfall > 0 else None


async def availability(
    session: AsyncSession,
    employee: Employee,
    leave_type: LeaveType,
    working_days: WorkWeek,
    on: date,
) -> Availability:
    """The full derivation for one leave type on one date."""
    cycle = cycle_for(employee, leave_type, on)

    if is_quota_exempt(employee):
        return Availability(
            cycle=cycle, entitled=Decimal("0"), carry_over=Decimal("0"),
            used=Decimal("0"), available=None, accrual_basis=BASIS_QUOTA_EXEMPT,
        )
    if leave_type.accrual_mode == ACCRUAL_UNTRACKED or cycle is None:
        return Availability(
            cycle=cycle, entitled=Decimal("0"), carry_over=Decimal("0"),
            used=Decimal("0"), available=None, accrual_basis=BASIS_UNTRACKED,
        )

    policy = await get_policy(session, employee.id, leave_type.id, cycle.start)
    entitled = policy.entitled_days if policy else base_entitlement(leave_type, working_days)
    carry = policy.carry_over_from_previous if policy else Decimal("0")
    used = policy.used_days if policy else Decimal("0")
    remaining = pot_remaining(entitled, carry, used)

    gates = statutory_gates(working_days)
    if gates and leave_type.code == "family_responsibility" and not leave_cycles.family_qualifies(
        employee.hire_date, on
    ):
        return Availability(
            cycle=cycle, entitled=entitled, carry_over=carry, used=used,
            available=Decimal("0"), accrual_basis=BASIS_FAMILY_QUALIFYING,
            available_from=leave_cycles.family_available_from(employee.hire_date),
        )

    if gates and leave_type.accrual_mode == ACCRUAL_CYCLE_36 and leave_cycles.in_sick_accrual_phase(
        employee.hire_date, on
    ):
        worked = await days_worked(session, employee, working_days, on)
        cap = Decimal(worked // leave_cycles.SICK_ACCRUAL_DAYS_PER_DAY_WORKED)
        # The cap ceilings CUMULATIVE usage, so already-used days come off it —
        # and it never grants more than the pot itself holds.
        capped = min(cap - used, remaining)
        return Availability(
            cycle=cycle, entitled=entitled, carry_over=carry, used=used,
            available=max(capped, Decimal("0")), accrual_basis=BASIS_SICK_ACCRUAL_CAP,
            accrual_cap=cap, days_worked=worked,
        )

    return Availability(
        cycle=cycle, entitled=entitled, carry_over=carry, used=used,
        available=remaining, accrual_basis=BASIS_FULL_CYCLE,
    )


# ── Policy rows ──────────────────────────────────────────────────

async def get_policy(
    session: AsyncSession, employee_id: int, leave_type_id: int, cycle_start: date
) -> Optional[LeavePolicy]:
    return (await session.exec(
        select(LeavePolicy).where(
            LeavePolicy.employee_id == employee_id,
            LeavePolicy.leave_type_id == leave_type_id,
            LeavePolicy.cycle_start == cycle_start,
        )
    )).first()


async def get_or_create_policy(
    session: AsyncSession, employee: Employee, leave_type: LeaveType,
    cycle: LeaveCycle, working_days: WorkWeek,
) -> LeavePolicy:
    """Lazily materialise the policy row (this IS the 'cycle reset': the new
    cycle simply starts a fresh row with carry_over 0 unless a review granted
    one). Caller commits."""
    policy = await get_policy(session, employee.id, leave_type.id, cycle.start)
    if policy:
        return policy
    policy = LeavePolicy(
        employee_id=employee.id,
        leave_type_id=leave_type.id,
        cycle_start=cycle.start,
        cycle_end=cycle.end,
        entitled_days=base_entitlement(leave_type, working_days),
    )
    session.add(policy)
    await session.flush()
    return policy


def remaining_days(policy: LeavePolicy) -> Decimal:
    """Pot arithmetic only — ignores the BCEA gates. Use availability() when the
    question is 'may this be taken', this when the question is 'what is left in
    the pot' (e.g. the review carry-over)."""
    return pot_remaining(policy.entitled_days, policy.carry_over_from_previous, policy.used_days)


# ── Usage ────────────────────────────────────────────────────────

async def apply_usage(
    session: AsyncSession, employee: Employee, leave_type: LeaveType,
    segments: list[CycleSegment], working_days: WorkWeek, sign: int,
) -> None:
    """Debit (sign=+1, approval) or credit (sign=-1, cancellation of an approved
    request) used_days, per cycle segment. Quota-exempt employees carry no policy
    rows, so usage isn't tracked for them. Caller commits."""
    if is_quota_exempt(employee) or employee.hire_date is None:
        return
    if leave_type.accrual_mode == ACCRUAL_UNTRACKED:
        return
    for segment in segments:
        policy = await get_or_create_policy(
            session, employee, leave_type, segment.cycle, working_days
        )
        policy.used_days = policy.used_days + Decimal(segment.days) * sign
        policy.updated_at = datetime.utcnow()
        session.add(policy)


async def check_quota(
    session: AsyncSession, employee: Employee, leave_type: LeaveType,
    segments: list[CycleSegment], working_days: WorkWeek,
) -> Optional[str]:
    """Returns an error message if the request would overdraw, None if it fits.
    Read-only — creates no policy rows.

    Annual is never blocked for being un-accrued (D6); what blocks is the pot
    being empty, or a BCEA gate (family before 4 months, sick beyond the 1/26
    cap) closing it.
    """
    if not quota_applies(employee, leave_type):
        return None
    for segment in segments:
        # Judge each segment on its OWN first day, not the cycle's: a request
        # straddling the 4-month or 6-month mark must be tested where its days
        # actually fall, and a sick cycle starts up to three years earlier.
        avail = await availability(session, employee, leave_type, working_days, segment.start)
        if avail.available is None:
            continue
        if avail.accrual_basis == BASIS_FAMILY_QUALIFYING:
            return (
                f"{leave_type.name_display} is only available after 4 months of "
                f"employment (from {avail.available_from.isoformat()})"
            )
        if Decimal(segment.days) > avail.available:
            if avail.accrual_basis == BASIS_SICK_ACCRUAL_CAP:
                return (
                    f"Insufficient {leave_type.name_display}: {segment.days} working "
                    f"day(s) requested, {avail.available} available. During the first "
                    f"6 months the entitlement accrues at 1 day per 26 days worked "
                    f"({avail.days_worked} days worked so far)"
                )
            return (
                f"Insufficient {leave_type.name_display} balance for the cycle "
                f"{segment.cycle.start.isoformat()} – {segment.cycle.end.isoformat()}: "
                f"{segment.days} working day(s) requested, {avail.available} remaining"
            )
    return None
