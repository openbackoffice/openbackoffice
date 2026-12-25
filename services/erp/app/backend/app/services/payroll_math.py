"""Deriving hourly / daily rates from a monthly salary.

The formula is not ours — it is the one printed on the Employee Information Form
("Est. Monthly (formula)"), and it must stay the same in both directions, or the
contract and the form would state different rates for the same person:

    monthly = hourly x hours/day x days/week x 52 weeks / 12 months

so, read backwards:

    hourly  = monthly x 12 / (hours/day x days/week x 52)
    daily   = hourly x hours/day

Cross-check against Elton's actual form: 35.00/hr x 7 hrs x 5 days x 52 / 12 =
5 308.33/month — and back: 5 308.33 x 12 / (7 x 5 x 52) = 35.00. The round trip is
exact at two decimals, which is what makes deriving safe rather than approximate.

No payroll calculation happens here and none should: PAYE, UIF deductions and the
payslip stay with the accountant (see docs/ROADMAP-STAFF-PHASE2.md, section 0).
This is arithmetic for a contract's rate lines, nothing more.
"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

# tenant A/tenant B standard: 7 hours a day over a 5-day week = 35 hours (the operator,
# 2026-07-16; matches Elton's form). Used only when the employee record carries no
# working_hours_per_day of its own — a rate derived from a guess is still better
# stated explicitly here than hidden in a magic number at the call site.
DEFAULT_WORKING_HOURS_PER_DAY = Decimal("7")
DEFAULT_WORKING_DAYS_PER_WEEK = 5

# Above this, a "hours per day" value is almost certainly a WEEK's hours typed into the
# per-day field — the exact mistake that made an hourly rate of 13.19 sit next to a
# daily rate of 461.54 (a "day" of 35 hours). The calculator flags it rather than
# silently producing a nonsense hourly rate. Not an error: someone could genuinely
# work a long shift, so it warns, it does not block.
SUSPICIOUS_HOURS_PER_DAY = Decimal("16")

WEEKS_PER_YEAR = Decimal("52")
MONTHS_PER_YEAR = Decimal("12")


def _round(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def trim_decimal(value: Decimal) -> str:
    """35.00 -> "35", 35.50 -> "35.5" — how a printed document writes a number.

    Via float, not Decimal's own :g (which keeps the trailing zeros: format(
    Decimal("35.00"), "g") is "35.00") and not .normalize() (which flips whole
    hundreds into exponent form: Decimal("100").normalize() is Decimal("1E+2")).

    Lives here because it started as the information form's formula line, but it is
    the general rule for every printed figure that comes out of a Numeric column —
    the leave-day tables on the review sheet use it too.
    """
    return f"{float(value):g}"


def derive_rates(
    monthly_salary: Decimal,
    hours_per_day: Optional[Decimal],
    days_per_week: int,
) -> tuple[Optional[Decimal], Optional[Decimal]]:
    """(hourly, daily) for a monthly salary. Returns (None, None) if it cannot be
    computed sensibly — a zero-hour week or a non-positive salary yields no rate
    rather than a division-by-zero or a nonsense figure.
    """
    # `is not None`, not `or`: Decimal("0") is falsy, so `or` would quietly turn an
    # explicit zero-hour day into the 7-hour default and derive a rate from it.
    hours = hours_per_day if hours_per_day is not None else DEFAULT_WORKING_HOURS_PER_DAY
    if monthly_salary is None or monthly_salary <= 0 or hours <= 0 or days_per_week <= 0:
        return None, None
    hours_per_year = hours * Decimal(days_per_week) * WEEKS_PER_YEAR
    hourly = (Decimal(monthly_salary) * MONTHS_PER_YEAR) / hours_per_year
    return _round(hourly), _round(hourly * hours)


def monthly_from_hourly(
    hourly_rate: Decimal,
    hours_per_day: Optional[Decimal],
    days_per_week: int,
) -> Optional[Decimal]:
    """The forward direction — what the Employee Information Form prints as
    "Est. Monthly (formula)"."""
    # `is not None`, not `or`: Decimal("0") is falsy, so `or` would quietly turn an
    # explicit zero-hour day into the 7-hour default and derive a rate from it.
    hours = hours_per_day if hours_per_day is not None else DEFAULT_WORKING_HOURS_PER_DAY
    if hourly_rate is None or hourly_rate <= 0 or hours <= 0 or days_per_week <= 0:
        return None
    monthly = (Decimal(hourly_rate) * hours * Decimal(days_per_week) * WEEKS_PER_YEAR) / MONTHS_PER_YEAR
    return _round(monthly)


def compute_rates(
    *,
    basis: str,
    amount: Decimal,
    hours_per_day: Optional[Decimal],
    days_per_week: int,
    currency: str,
) -> Optional[dict]:
    """Given ONE rate — `basis` is "monthly" | "hourly" | "daily", `amount` its value —
    compute all three, so the contract form can offer "enter any one, get the others".

    Everything is anchored on the hourly rate:

        hourly = amount                              (basis "hourly")
               = amount / hours_per_day              (basis "daily")
               = amount x 12 / (hours x days x 52)   (basis "monthly")
        daily   = hourly x hours_per_day
        monthly = hourly x hours_per_day x days_per_week x 52 / 12

    Returns None for nonsense input (non-positive amount, zero hours or days) rather
    than a divide-by-zero or a fabricated figure. On success returns the three rounded
    rates plus the inputs used and the formula string, so the caller never re-derives
    any of it.
    """
    hours = hours_per_day if hours_per_day is not None else DEFAULT_WORKING_HOURS_PER_DAY
    if basis not in ("monthly", "hourly", "daily"):
        return None
    if amount is None or amount <= 0 or hours <= 0 or days_per_week <= 0:
        return None

    amount = Decimal(amount)
    if basis == "hourly":
        hourly = amount
    elif basis == "daily":
        hourly = amount / hours
    else:  # monthly
        hourly = (amount * MONTHS_PER_YEAR) / (hours * Decimal(days_per_week) * WEEKS_PER_YEAR)

    daily = hourly * hours
    monthly = hourly * hours * Decimal(days_per_week) * WEEKS_PER_YEAR / MONTHS_PER_YEAR
    return {
        "hourly": _round(hourly),
        "daily": _round(daily),
        "monthly": _round(monthly),
        "hours_per_day": hours,
        "days_per_week": days_per_week,
        "formula": formula_text(_round(hourly), hours, days_per_week, currency),
        "hours_look_like_weekly": hours >= SUSPICIOUS_HOURS_PER_DAY,
    }


def formula_text(
    hourly_rate: Decimal, hours_per_day: Optional[Decimal], days_per_week: int, currency: str,
) -> str:
    """The formula line as the original form prints it, e.g.
    "35 ZAR/hr x 7 hrs/day x 5 days x 52 weeks / 12 months" — in the company's
    currency code (NI-4; the bot: ZAR).

    Elton's scan renders the last operator as "+ 12 months", which is a typo in the
    old generator — the figure next to it is a division. We print the division.
    """
    # `is not None`, not `or`: Decimal("0") is falsy, so `or` would quietly turn an
    # explicit zero-hour day into the 7-hour default and derive a rate from it.
    hours = hours_per_day if hours_per_day is not None else DEFAULT_WORKING_HOURS_PER_DAY
    return (
        f"{trim_decimal(hourly_rate)} {currency}/hr × {trim_decimal(hours)} hrs/day × {days_per_week} days "
        f"× 52 weeks ÷ 12 months"
    )
