"""
The two derived layers over the property ledger (Session 5, prompt points 8+9):

1. Utility costs per guest — meter readings live on the booking; when start,
   end and the property's fixed unit price are all present, the cost becomes an
   auto ledger expense with booking_id. Never typed by hand: a correction goes
   through the meter values and recalculates the entry in place (the partial
   unique index on is_auto rows makes the upsert race-safe).

2. ROI — net = Σ income − Σ expense over the capital base Σ investment.
   Annualized MVP-style: linear division by years since the first investment
   entry (CAGR/IRR deliberately out of scope). All raw sums are returned so
   the UI can show the derivation (transparency duty, 4d precedent).
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Sequence

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import Booking
from app.models.property import Property
from app.models.property_ledger import PropertyLedgerEntry
from app.utils.workdays import sast_today

logger = logging.getLogger(__name__)

TWO_PLACES = Decimal("0.01")


# ── 1 · Auto-derived utility entries ─────────────────────────────

def _utility_specs(booking: Booking, prop: Property) -> list[dict]:
    # Electricity only since finetuning round 1 (2026-07-21) — water costs are
    # recorded manually in the ledger when needed.
    return [
        {
            "category": "utilities_electricity",
            "start": booking.electricity_meter_start,
            "end": booking.electricity_meter_end,
            "price": prop.electricity_price_per_kwh,
            "unit": "kWh",
        },
    ]


async def _get_auto_entry(
    session: AsyncSession, booking_id: int, category: str
) -> Optional[PropertyLedgerEntry]:
    return (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.booking_id == booking_id,
            PropertyLedgerEntry.category == category,
            PropertyLedgerEntry.is_auto == True,  # noqa: E712
        )
    )).first()


# Business channel → income category; anything else (free text, unset) = other.
CHANNEL_TO_INCOME_CATEGORY = {
    "airbnb": "airbnb",
    "booking_com": "booking_com",
    "direct": "direct",
}


async def _get_auto_income_entry(
    session: AsyncSession, booking_id: int
) -> Optional[PropertyLedgerEntry]:
    """Looked up by TYPE, not category: changing the booking's channel moves
    the auto income to another category — the row is updated in place instead
    of duplicating (the partial unique index is per (booking, category))."""
    return (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.booking_id == booking_id,
            PropertyLedgerEntry.entry_type == "income",
            PropertyLedgerEntry.is_auto == True,  # noqa: E712
        )
    )).first()


async def recalc_derived_entries(
    session: AsyncSession, booking: Booking, prop: Property
) -> None:
    """Upsert/remove the auto ledger entries derived from the booking:
    the PREPAID electricity cost (consumption = start − end, the meter counts
    DOWN — remaining credit) and the booking-value income (category from the
    channel). Manual entries live alongside untouched. Callers validate
    end <= start before getting here; the ValueError is only the safety net.
    Adds to the session; caller commits."""
    for spec in _utility_specs(booking, prop):
        existing = await _get_auto_entry(session, booking.id, spec["category"])
        complete = (
            spec["start"] is not None
            and spec["end"] is not None
            and spec["price"] is not None
        )
        if not complete:
            # Readings incomplete (or price removed): a previously derived cost
            # no longer has a basis.
            if existing:
                await session.delete(existing)
            continue

        consumption = spec["start"] - spec["end"]
        if consumption < 0:
            raise ValueError(
                f"{spec['category']}: end reading above start reading (prepaid counts down)"
            )
        cost = (consumption * spec["price"]).quantize(TWO_PLACES)
        note = (
            f"Auto-derived: {consumption} {spec['unit']} × R{spec['price']} "
            f"(prepaid meter {spec['start']} → {spec['end']})"
        )
        # Billed on departure day — the moment the end reading exists.
        if existing:
            existing.amount = cost
            existing.note = note
            existing.entry_date = booking.check_out
            existing.updated_at = datetime.utcnow()
            session.add(existing)
        else:
            session.add(PropertyLedgerEntry(
                property_id=booking.property_id,
                booking_id=booking.id,
                entry_type="expense",
                category=spec["category"],
                amount=cost,
                entry_date=booking.check_out,
                note=note,
                is_auto=True,
                created_by_user_id=None,
            ))

    # Booking value → auto income (the operator’s test round: "Value der Buchung
    # eintragen, ist ja wichtig für den ROI").
    income = await _get_auto_income_entry(session, booking.id)
    if booking.booking_value is None or booking.booking_value <= 0:
        if income:
            await session.delete(income)
        return
    category = CHANNEL_TO_INCOME_CATEGORY.get(booking.channel or "", "other")
    amount = Decimal(booking.booking_value).quantize(TWO_PLACES)
    note = f"Auto-derived: booking value ({booking.channel or 'no channel'})"
    # GS-BTC: a part paid in Bitcoin came in 2 % lower; the income is what
    # actually arrived, so the settled discount comes off here.
    from app.services import booking_bitcoin

    discount = await booking_bitcoin.settled_discount(session, booking.id)
    if discount > 0:
        amount = (amount - discount).quantize(TWO_PLACES)
        note += f", less Bitcoin discount {discount:.2f}"
    if income:
        income.category = category
        income.amount = amount
        income.note = note
        income.entry_date = booking.check_out
        income.updated_at = datetime.utcnow()
        session.add(income)
    else:
        session.add(PropertyLedgerEntry(
            property_id=booking.property_id,
            booking_id=booking.id,
            entry_type="income",
            category=category,
            amount=amount,
            entry_date=booking.check_out,
            note=note,
            is_auto=True,
            created_by_user_id=None,
        ))


async def remove_auto_entries(session: AsyncSession, booking_id: int) -> int:
    """Cancelled/deleted booking: the stay never happened (or never existed),
    so its derived costs go too. Manual entries are the caller's problem."""
    rows = (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.booking_id == booking_id,
            PropertyLedgerEntry.is_auto == True,  # noqa: E712
        )
    )).all()
    for row in rows:
        await session.delete(row)
    return len(rows)


# ── 2 · ROI ──────────────────────────────────────────────────────

#: Below one full year, the annualized figure is not reported at all (FB3).
#
# the operator’s Riverbend numbers are the argument: R200 000 invested on 2026-07-22,
# 66,4 % returned, read on 2026-08-04. Thirteen days is 0,04 years, so dividing
# by it produced **1 659 %** — a number nobody would act on, sitting in the same
# type and the same font as figures people do act on.
#
# Linear annualization asks "what if this rate continued for a year". Over
# thirteen days that question has no answer worth printing: one more booking
# would swing it by hundreds of points. The division is not wrong, the PERIOD
# is too short for the question, and no smarter formula (CAGR, IRR) fixes that
# — they all divide by the same tiny number.
#
# One year is the conventional floor for reporting an annualized return, and it
# is the honest one here: at 365 days the divisor is 1,00 and the annualized
# figure equals the plain ROI, so the number enters the screen at exactly the
# point where it stops distorting. Below it the UI says how long the property
# has been held instead, which is the fact the reader actually needs.
ANNUALIZE_MIN_DAYS = 365


@dataclass
class RoiSummary:
    total_investment: Decimal
    total_income: Decimal
    total_expense: Decimal
    net_result: Decimal
    roi_pct: Optional[Decimal]               # None while no investment is recorded
    first_investment_date: Optional[date]
    years_elapsed: Optional[Decimal]         # since first investment, 2 decimals
    annualized_roi_pct: Optional[Decimal]    # None when years_elapsed rounds to 0


async def _roi_over(
    session: AsyncSession, property_ids: Sequence[int]
) -> RoiSummary:
    zero = Decimal("0.00")
    if not property_ids:
        return RoiSummary(zero, zero, zero, zero, None, None, None, None)

    sums = dict((await session.exec(
        select(PropertyLedgerEntry.entry_type, func.sum(PropertyLedgerEntry.amount))
        .where(PropertyLedgerEntry.property_id.in_(property_ids))  # type: ignore[attr-defined]
        .group_by(PropertyLedgerEntry.entry_type)
    )).all())
    investment = sums.get("investment") or zero
    income = sums.get("income") or zero
    expense = sums.get("expense") or zero
    net = income - expense

    first_investment = (await session.exec(
        select(func.min(PropertyLedgerEntry.entry_date)).where(
            PropertyLedgerEntry.property_id.in_(property_ids),  # type: ignore[attr-defined]
            PropertyLedgerEntry.entry_type == "investment",
        )
    )).one()

    roi_pct = None
    if investment > 0:
        roi_pct = (net / investment * 100).quantize(TWO_PLACES)

    years = None
    annualized = None
    if first_investment is not None:
        days = (sast_today() - first_investment).days
        years = (Decimal(days) / Decimal("365.25")).quantize(TWO_PLACES)
        if roi_pct is not None and days >= ANNUALIZE_MIN_DAYS:
            annualized = (roi_pct / years).quantize(TWO_PLACES)

    return RoiSummary(
        total_investment=investment,
        total_income=income,
        total_expense=expense,
        net_result=net,
        roi_pct=roi_pct,
        first_investment_date=first_investment,
        years_elapsed=years,
        annualized_roi_pct=annualized,
    )


async def aggregate_roi(session: AsyncSession, property_ids: Sequence[int]) -> RoiSummary:
    """The ONE entry point. There used to be a `property_roi(session, id)`
    beside it; Session RS removed it after the last caller went away.

    Keeping it would have been the trap, not the convenience: since ROI is
    reported per BUILDING, a helper named "property_roi" reads like the
    canonical way to ask — and it would silently answer without the units,
    which for a building means without practically all of its income
    (`recalc_derived_entries` writes automatic rows with `booking.property_id`,
    and bookings only sit on leaves). Callers get their id list from
    `property_tree.finance_scope`.
    """
    return await _roi_over(session, property_ids)
