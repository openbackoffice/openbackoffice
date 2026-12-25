"""Cycle arithmetic (Session 4d) — pure functions, no DB.

These tests are the foundation the whole 4d rebuild stands on: if the boundaries
are wrong here, every balance, every quota check and the migration inherit it.
"""
from datetime import date

import pytest

from app.services.leave_cycles import (
    add_months,
    annual_cycle,
    cycle_for,
    family_available_from,
    family_qualifies,
    in_sick_accrual_phase,
    previous_cycle,
    sick_accrual_end,
    sick_cycle,
    split_by_cycle,
)


# --- add_months: month-end clamping ------------------------------------------

def test_add_months_clamps_to_shorter_month():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)


def test_add_months_clamps_to_leap_day_in_leap_year():
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)


def test_add_months_leap_day_anniversary_clamps_to_28th():
    assert add_months(date(2024, 2, 29), 12) == date(2025, 2, 28)


def test_add_months_leap_day_returns_to_29th_in_next_leap_year():
    assert add_months(date(2024, 2, 29), 48) == date(2028, 2, 29)


def test_add_months_crosses_year_boundary():
    assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)


# --- annual cycle boundaries --------------------------------------------------

def test_annual_cycle_starts_on_hire_date():
    cycle = annual_cycle(date(2026, 6, 1), date(2026, 6, 1))
    assert (cycle.start, cycle.end, cycle.index) == (date(2026, 6, 1), date(2027, 5, 31), 0)


def test_annual_cycle_month_end_hire():
    """Roadmap A4 example: hire 31.05.2026 -> cycle ends 30.05.2027."""
    cycle = annual_cycle(date(2026, 5, 31), date(2026, 8, 1))
    assert (cycle.start, cycle.end) == (date(2026, 5, 31), date(2027, 5, 30))


def test_annual_cycle_leap_day_hire():
    """Roadmap A4 (corrected while building): hire 29.02.2024 -> cycle ends
    27.02.2025. The anniversary clamps to 28.02.2025, minus one day."""
    cycle = annual_cycle(date(2024, 2, 29), date(2024, 6, 1))
    assert (cycle.start, cycle.end) == (date(2024, 2, 29), date(2025, 2, 27))


def test_leap_day_hire_boundaries_do_not_drift():
    """The whole reason boundaries are derived from hire_date instead of stepped
    forward: cycle 4 must land back on 29.02, not have drifted to the 25th."""
    hire = date(2024, 2, 29)
    cycle = annual_cycle(hire, date(2028, 6, 1))
    assert (cycle.start, cycle.index) == (date(2028, 2, 29), 4)


def test_consecutive_cycles_are_contiguous_with_no_gap_or_overlap():
    hire = date(2024, 2, 29)
    for index in range(12):
        current = cycle_for(hire, add_months(hire, index * 12), 12)
        following = cycle_for(hire, add_months(hire, (index + 1) * 12), 12)
        assert current.end.toordinal() + 1 == following.start.toordinal()
        assert following.index == current.index + 1


def test_annual_cycle_on_last_day_stays_in_cycle():
    cycle = annual_cycle(date(2026, 6, 1), date(2027, 5, 31))
    assert cycle.index == 0


def test_annual_cycle_on_first_day_of_next_cycle_rolls_over():
    cycle = annual_cycle(date(2026, 6, 1), date(2027, 6, 1))
    assert (cycle.start, cycle.end, cycle.index) == (date(2027, 6, 1), date(2028, 5, 31), 1)


def test_cycle_before_hire_date_raises():
    with pytest.raises(ValueError, match="precedes hire date"):
        annual_cycle(date(2026, 6, 1), date(2026, 5, 31))


# --- sick cycle (36 months) ---------------------------------------------------

def test_sick_cycle_spans_36_months():
    cycle = sick_cycle(date(2024, 3, 1), date(2026, 7, 16))
    assert (cycle.start, cycle.end, cycle.index) == (date(2024, 3, 1), date(2027, 2, 28), 0)


def test_sick_cycle_second_cycle():
    cycle = sick_cycle(date(2024, 3, 1), date(2027, 3, 1))
    assert (cycle.start, cycle.end, cycle.index) == (date(2027, 3, 1), date(2030, 2, 28), 1)


def test_annual_and_sick_cycles_have_different_boundaries_for_same_employee():
    """The reason split_workdays_by_year() had to grow a cycle parameter: one
    date sits in two differently-bounded cycles."""
    hire, on = date(2024, 3, 1), date(2026, 7, 16)
    assert annual_cycle(hire, on).start == date(2026, 3, 1)
    assert sick_cycle(hire, on).start == date(2024, 3, 1)


# --- previous_cycle -----------------------------------------------------------

def test_previous_cycle_of_first_cycle_is_none():
    hire = date(2026, 6, 1)
    assert previous_cycle(hire, annual_cycle(hire, date(2026, 8, 1)), 12) is None


def test_previous_cycle_returns_the_outgoing_cycle():
    hire = date(2024, 3, 1)
    current = annual_cycle(hire, date(2026, 7, 16))
    prior = previous_cycle(hire, current, 12)
    assert (prior.start, prior.end, prior.index) == (date(2025, 3, 1), date(2026, 2, 28), 1)


# --- split_by_cycle -----------------------------------------------------------

def test_split_within_one_cycle_returns_single_segment():
    hire = date(2026, 6, 1)
    segments = split_by_cycle(hire, date(2026, 7, 1), date(2026, 7, 10), 12)
    assert len(segments) == 1
    cycle, seg_start, seg_end = segments[0]
    assert (cycle.index, seg_start, seg_end) == (0, date(2026, 7, 1), date(2026, 7, 10))


def test_split_across_anniversary_cuts_at_the_boundary():
    hire = date(2026, 6, 1)
    segments = split_by_cycle(hire, date(2027, 5, 28), date(2027, 6, 3), 12)
    assert [(c.index, s, e) for c, s, e in segments] == [
        (0, date(2027, 5, 28), date(2027, 5, 31)),
        (1, date(2027, 6, 1), date(2027, 6, 3)),
    ]


def test_split_uses_the_requested_cycle_length():
    """Same range, different length -> different cut. Annual crosses its
    anniversary here, sick does not."""
    hire = date(2026, 6, 1)
    span = (date(2027, 5, 28), date(2027, 6, 3))
    assert len(split_by_cycle(hire, *span, 12)) == 2
    assert len(split_by_cycle(hire, *span, 36)) == 1


def test_split_end_before_start_raises():
    with pytest.raises(ValueError, match="end date before start date"):
        split_by_cycle(date(2026, 6, 1), date(2026, 7, 10), date(2026, 7, 1), 12)


# --- sick accrual phase (first 6 months of employment) ------------------------

def test_sick_accrual_phase_ends_after_six_months():
    hire = date(2026, 6, 1)
    assert sick_accrual_end(hire) == date(2026, 11, 30)
    assert in_sick_accrual_phase(hire, date(2026, 11, 30)) is True
    assert in_sick_accrual_phase(hire, date(2026, 12, 1)) is False


def test_sick_accrual_phase_does_not_reapply_in_later_sick_cycles():
    """Assumption A1: the 1/26 cap is tied to the first 6 months of EMPLOYMENT,
    not to the start of each 36-month cycle. Sipho's second cycle starts with
    the full pot."""
    hire = date(2024, 3, 1)
    second_cycle_start = sick_cycle(hire, date(2027, 3, 1)).start
    assert in_sick_accrual_phase(hire, second_cycle_start) is False


# --- family responsibility (4-month qualifying period) ------------------------

def test_family_leave_unavailable_before_four_months():
    hire = date(2026, 6, 1)
    assert family_available_from(hire) == date(2026, 10, 1)
    assert family_qualifies(hire, date(2026, 9, 30)) is False
    assert family_qualifies(hire, date(2026, 10, 1)) is True


# --- dev seeds, spelled out (roadmap scope point 9) ---------------------------

def test_dev_seed_sipho_cycles_on_scope_sync_date():
    """Sipho, hired 01.03.2024, as of 16.07.2026: third annual cycle, still in
    his first sick cycle."""
    hire, today = date(2024, 3, 1), date(2026, 7, 16)
    annual = annual_cycle(hire, today)
    sick = sick_cycle(hire, today)
    assert (annual.start, annual.end, annual.index) == (date(2026, 3, 1), date(2027, 2, 28), 2)
    assert (sick.start, sick.end, sick.index) == (date(2024, 3, 1), date(2027, 2, 28), 0)


def test_dev_seed_nomvula_cycles_on_scope_sync_date():
    """Nomvula, hired 01.05.2026: first cycle, and past neither the sick accrual
    phase nor the family qualifying period as of 16.07.2026."""
    hire, today = date(2026, 5, 1), date(2026, 7, 16)
    annual = annual_cycle(hire, today)
    assert (annual.start, annual.end, annual.index) == (date(2026, 5, 1), date(2027, 4, 30), 0)
    assert in_sick_accrual_phase(hire, today) is True
    assert family_qualifies(hire, today) is False
