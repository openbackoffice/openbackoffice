"""Time-off credit ledger (Session 4h).

Working a public holiday (BCEA s18) or Sunday (s16) earns paid time off by
agreement — contract clause 4.1. This module owns the ledger arithmetic:

  - open balance   what is still spendable on a given day (per-credit expiry)
  - cover check    may this time_off_in_lieu request be submitted/approved
  - redemption     approval debits open credits EARLIEST EXPIRY FIRST
  - release        cancelling an approved request frees its credits again

Deliberately separate from the LeavePolicy quota engine: quotas forfeit at the
employee's cycle end, credits expire individually (12 months by clause 4.1,
never under the BCEA floor of one month). Submitted requests reserve nothing —
cover is checked at submit AND re-checked at approval, so two submissions can
compete for the same credit but only one can be approved. With three ERP users
that is a feature (the approver decides), not a race.

Expiry semantics: a credit pays for time off that STARTS on or before its
expires_on — the request's start_date is the day the paid time off is granted.
A multi-day block that starts inside the window and runs past it is fine.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional, Sequence

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.leave_request import LeaveRequest
from app.models.time_off_credit import TimeOffCredit, TimeOffRedemption
from app.services.leave_cycles import add_months

# D22: flat 1:1, part days in quarter steps, at most one day per worked day.
CREDIT_STEP = Decimal("0.25")
MAX_DAYS_PER_CREDIT = Decimal("1")

# D23: clause 4.1 agrees twelve months in writing; the Act's floor is one month.
DEFAULT_EXPIRY_MONTHS = 12
MIN_EXPIRY_MONTHS = 1


def default_expiry(worked_on: date) -> date:
    return add_months(worked_on, DEFAULT_EXPIRY_MONTHS)


def min_expiry(worked_on: date) -> date:
    return add_months(worked_on, MIN_EXPIRY_MONTHS)


def validate_days(days: Decimal) -> Optional[str]:
    """Error text or None. Fractions exist for part-day call-outs (D22), but
    never more than one day's credit per worked day."""
    if days <= 0:
        return "days must be greater than 0"
    if days > MAX_DAYS_PER_CREDIT:
        return "days cannot exceed 1 per worked day (flat 1:1 conversion, D22)"
    if days % CREDIT_STEP != 0:
        return "days must be a multiple of 0.25"
    return None


async def redeemed_by_credit(
    session: AsyncSession, credit_ids: Sequence[int]
) -> dict[int, Decimal]:
    """credit_id -> already redeemed days (missing = 0)."""
    if not credit_ids:
        return {}
    rows = (await session.exec(
        select(TimeOffRedemption.credit_id, func.coalesce(func.sum(TimeOffRedemption.days), 0))
        .where(TimeOffRedemption.credit_id.in_(credit_ids))  # type: ignore[attr-defined]
        .group_by(TimeOffRedemption.credit_id)
    )).all()
    return {credit_id: Decimal(total) for credit_id, total in rows}


@dataclass
class CreditState:
    """One credit plus its ledger position — what list/balance endpoints show."""
    credit: TimeOffCredit
    redeemed: Decimal

    @property
    def remaining(self) -> Decimal:
        return self.credit.days - self.redeemed

    def open_on(self, on: date) -> bool:
        return self.remaining > 0 and self.credit.expires_on >= on


async def credit_states(
    session: AsyncSession, employee_id: int
) -> list[CreditState]:
    """All credits of the employee, oldest worked day first, with redemption
    totals attached."""
    credits = (await session.exec(
        select(TimeOffCredit)
        .where(TimeOffCredit.employee_id == employee_id)
        .order_by(TimeOffCredit.worked_on)
    )).all()
    redeemed = await redeemed_by_credit(session, [c.id for c in credits])
    return [CreditState(credit=c, redeemed=redeemed.get(c.id, Decimal("0"))) for c in credits]


@dataclass
class CreditSummary:
    """The balance tile's derivation (4d transparency rule applied to credits):
    earned - redeemed - expired = open, plus when the next open credit dies."""
    earned: Decimal
    redeemed: Decimal
    expired: Decimal          # forfeited: expired with days still unredeemed
    open: Decimal             # spendable for time off starting `as_of` or later
    credit_count: int
    next_expiry: Optional[date]


def summarise(states: list[CreditState], as_of: date) -> CreditSummary:
    earned = sum((s.credit.days for s in states), Decimal("0"))
    redeemed = sum((s.redeemed for s in states), Decimal("0"))
    expired = sum(
        (s.remaining for s in states if s.remaining > 0 and s.credit.expires_on < as_of),
        Decimal("0"),
    )
    open_states = [s for s in states if s.open_on(as_of)]
    return CreditSummary(
        earned=earned,
        redeemed=redeemed,
        expired=expired,
        open=sum((s.remaining for s in open_states), Decimal("0")),
        credit_count=len(states),
        next_expiry=min((s.credit.expires_on for s in open_states), default=None),
    )


async def open_days(session: AsyncSession, employee_id: int, usable_on: date) -> Decimal:
    states = await credit_states(session, employee_id)
    return sum((s.remaining for s in states if s.open_on(usable_on)), Decimal("0"))


async def check_cover(
    session: AsyncSession, employee_id: int, requested: Decimal, start_date: date
) -> Optional[str]:
    """Error message if open credits don't cover the request, None if they do."""
    available = await open_days(session, employee_id, start_date)
    if requested > available:
        return (
            f"Insufficient time-off credits: {requested} day(s) requested, "
            f"{available} available (credits usable for time off starting "
            f"{start_date.isoformat()})"
        )
    return None


async def redeem(
    session: AsyncSession, request: LeaveRequest, strict: bool = True
) -> None:
    """Debit request.workdays_count from open credits, earliest expiry first
    (ties: earliest worked day). Caller commits.

    strict=True (normal approval) raises ValueError when cover ran out between
    submit and approval — the router turns that into a 400 so the approver sees
    why. strict=False is the historic-backfill path: reality happened, record
    what cover exists and leave the rest undocumented rather than blocking.
    """
    remaining = request.workdays_count
    states = await credit_states(session, request.employee_id)
    usable = sorted(
        (s for s in states if s.open_on(request.start_date)),
        key=lambda s: (s.credit.expires_on, s.credit.worked_on),
    )
    for state in usable:
        if remaining <= 0:
            break
        take = min(state.remaining, remaining)
        session.add(TimeOffRedemption(
            credit_id=state.credit.id, leave_request_id=request.id, days=take
        ))
        remaining -= take
    if remaining > 0 and strict:
        raise ValueError(
            f"Time-off credits no longer cover this request: {remaining} day(s) "
            f"short. Another request may have consumed them since submission."
        )
    await session.flush()


async def release(session: AsyncSession, leave_request_id: int) -> None:
    """Free the credits an approved request had consumed (cancellation path).
    Caller commits."""
    for row in (await session.exec(
        select(TimeOffRedemption).where(
            TimeOffRedemption.leave_request_id == leave_request_id
        )
    )).all():
        await session.delete(row)
    await session.flush()


async def redemptions_of_credit(
    session: AsyncSession, credit_id: int
) -> list[TimeOffRedemption]:
    return list((await session.exec(
        select(TimeOffRedemption).where(TimeOffRedemption.credit_id == credit_id)
    )).all())
