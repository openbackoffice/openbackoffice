"""Leave cycle arithmetic (Session 4d).

BCEA anchors leave entitlement to the employee's own hire date, not the calendar
year: "21 working days per leave cycle (12 months)" for annual, "30 days over a
36-month cycle" for sick. Session 4c had modelled calendar years, which
contradicted the operator’s own contract template — this module is the replacement
anchor (Scope-Sync 2026-07-16, decisions D1/D3/D7, docs/ROADMAP-STAFF-PHASE2.md).

Pure date arithmetic, no DB access: everything here is a function of hire_date +
a reference date, so it is cheap to call per request and trivial to test.

Cycle boundaries are ALWAYS derived from the original hire_date, never stepped
forward from the previous cycle — stepping accumulates the month-end clamp and
makes the boundary drift a day earlier every leap year. Derived from the origin,
a 29 February hire returns to 29 February in every leap year.
"""
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta

ANNUAL_CYCLE_MONTHS = 12
SICK_CYCLE_MONTHS = 36

# BCEA s22(4): during the first 6 months of EMPLOYMENT (not of each sick cycle —
# see assumption A1), sick leave is capped at 1 day per 26 days worked.
SICK_ACCRUAL_MONTHS = 6
SICK_ACCRUAL_DAYS_PER_DAY_WORKED = 26

# BCEA s27(2): family responsibility leave becomes available after 4 months.
FAMILY_QUALIFYING_MONTHS = 4


def add_months(d: date, months: int) -> date:
    """Shift by whole months, clamping the day to the target month's last day.

    31.01 + 1 month -> 28.02 (29.02 in a leap year). 29.02 + 12 months -> 28.02.
    """
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    return date(year, month, min(d.day, monthrange(year, month)[1]))


@dataclass(frozen=True)
class LeaveCycle:
    """One [start, end] window, both inclusive. index is 0-based: cycle 0 starts
    on the hire date itself."""
    start: date
    end: date
    index: int

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


def _cycle_at(hire_date: date, index: int, length_months: int) -> LeaveCycle:
    start = add_months(hire_date, index * length_months)
    next_start = add_months(hire_date, (index + 1) * length_months)
    return LeaveCycle(start=start, end=next_start - timedelta(days=1), index=index)


def months_between(start: date, on: date) -> int:
    """Whole months from `start` to `on`, clamp-aware. Negative if `on` is
    earlier."""
    months = (on.year - start.year) * 12 + (on.month - start.month)
    if add_months(start, months) > on:
        months -= 1
    return months


def _months_elapsed(hire_date: date, on: date) -> int:
    return months_between(hire_date, on)


def cycle_for(hire_date: date, on: date, length_months: int) -> LeaveCycle:
    """The cycle of the given length containing `on`.

    Raises ValueError before the hire date: an employee has no leave cycle
    before they were employed, and silently returning cycle 0 would hand out a
    full entitlement to someone who has not started yet.
    """
    if on < hire_date:
        raise ValueError(f"date {on.isoformat()} precedes hire date {hire_date.isoformat()}")
    index = _months_elapsed(hire_date, on) // length_months
    cycle = _cycle_at(hire_date, index, length_months)
    # The estimate can land one cycle short around a clamped month end; correct
    # rather than trust the division.
    while on > cycle.end:
        cycle = _cycle_at(hire_date, cycle.index + 1, length_months)
    while on < cycle.start:
        cycle = _cycle_at(hire_date, cycle.index - 1, length_months)
    return cycle


def annual_cycle(hire_date: date, on: date) -> LeaveCycle:
    """The 12-month cycle containing `on`. Used by annual, family, personal and
    other — every tracked type except sick (decision D7)."""
    return cycle_for(hire_date, on, ANNUAL_CYCLE_MONTHS)


def sick_cycle(hire_date: date, on: date) -> LeaveCycle:
    """The 36-month sick cycle containing `on` (BCEA s22)."""
    return cycle_for(hire_date, on, SICK_CYCLE_MONTHS)


def previous_cycle(hire_date: date, cycle: LeaveCycle, length_months: int) -> LeaveCycle | None:
    """The cycle immediately before `cycle`, or None if it is the first.

    The annual review's carry-over reads the outgoing cycle's leftover through
    this (assumption A5)."""
    if cycle.index == 0:
        return None
    return _cycle_at(hire_date, cycle.index - 1, length_months)


def split_by_cycle(
    hire_date: date, start: date, end: date, length_months: int,
) -> list[tuple[LeaveCycle, date, date]]:
    """Cut [start, end] at cycle boundaries.

    Returns (cycle, segment_start, segment_end) per touched cycle. A request
    spanning an anniversary must debit each cycle's own quota — the same reason
    split_workdays_by_year() cut at New Year in the calendar-year model, except
    annual (12 months) and sick (36 months) now cut at different boundaries, so
    the caller passes the length it cares about.
    """
    if end < start:
        raise ValueError("end date before start date")
    segments: list[tuple[LeaveCycle, date, date]] = []
    seg_start = start
    while seg_start <= end:
        cycle = cycle_for(hire_date, seg_start, length_months)
        seg_end = min(end, cycle.end)
        segments.append((cycle, seg_start, seg_end))
        seg_start = seg_end + timedelta(days=1)
    return segments


def sick_accrual_end(hire_date: date) -> date:
    """Last day on which the 1-day-per-26-days-worked cap applies (inclusive)."""
    return add_months(hire_date, SICK_ACCRUAL_MONTHS) - timedelta(days=1)


def in_sick_accrual_phase(hire_date: date, on: date) -> bool:
    """True during the first 6 months of employment — the phase where sick leave
    is capped by days actually worked (A1: employment, not per sick cycle)."""
    return hire_date <= on <= sick_accrual_end(hire_date)


def family_available_from(hire_date: date) -> date:
    """First day family responsibility leave may be taken (BCEA s27(2))."""
    return add_months(hire_date, FAMILY_QUALIFYING_MONTHS)


def family_qualifies(hire_date: date, on: date) -> bool:
    return on >= family_available_from(hire_date)
