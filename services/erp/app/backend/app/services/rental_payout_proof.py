"""Is a platform's payout late? Only a document can say so (RENT-FIN-5).

"Nothing recorded a week after the day" used to be enough for "Overdue", and on
most days that only meant nobody had fetched the month's statement yet. So a
payout is late when a document covers the whole time it could have come in and
does not show it:

* the platform's own statements of those months, or
* the bank account, as long as no line of that platform is waiting there to be
  assigned: that one may be the payout.

Until then it is expected, and what is missing is the document, which the month
on Rentals > Payments asks for.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.property import Property
from app.models.rental_document import RentalDocumentRead
from app.models.rental_payment import SOURCE_AIRBNB_PAYOUT, SOURCE_BOOKING_PAYOUT, RentalPayment
from app.services import rental_bank_match as bank, rental_doc_reader as reader, rental_payments as rp


async def is_late(session: AsyncSession, booking: Booking, expected: date) -> bool:
    """Called for a stay whose payout is past its grace and not recorded."""
    prop = await session.get(Property, booking.property_id)
    if prop is None:
        return False
    until = expected + timedelta(days=rp.PAYOUT_GRACE_DAYS)
    airbnb = (booking.channel or "").strip().lower() == "airbnb"
    months = {expected.replace(day=1), until.replace(day=1)}
    return (await _platform_says(session, prop.tenant_id, airbnb, months)
            or await _bank_says(session, prop.tenant_id, airbnb, expected, until))


async def _platform_says(session: AsyncSession, tenant_id: int, airbnb: bool, months: set[date]) -> bool:
    """The statements of those months are in, for every listing: a stay can be
    booked on another listing than the unit it is in. Filed means the month was
    over when it was fetched. A stay on one has its payout recorded from it."""
    reads = (await session.exec(
        select(RentalDocumentRead).where(
            RentalDocumentRead.tenant_id == tenant_id, RentalDocumentRead.filing_id != None,  # noqa: E711
            RentalDocumentRead.rule == (reader.KIND_AIRBNB_REPORT if airbnb else reader.KIND_PAYOUT))
    )).all()
    if not airbnb:
        listings = set((await session.exec(
            select(Property.booking_com_ref).where(Property.tenant_id == tenant_id,
                                                   Property.booking_com_ref != None)  # noqa: E711
        )).all())
        have = {(r.property_ref, r.period_start) for r in reads}
        return bool(listings) and all((ref, m) in have for ref in listings for m in months)
    # The report names no stays, only what was paid in all: if that is what is
    # recorded, this payout is not among it.
    totals = {r.period_start: (r.period_end, Decimal(r.facts["total"])) for r in reads if r.period_end}
    for month in months:
        if month not in totals:
            return False
        end, total = totals[month]
        paid = (await session.exec(
            select(RentalPayment).where(RentalPayment.tenant_id == tenant_id,
                                        RentalPayment.source == SOURCE_AIRBNB_PAYOUT,
                                        RentalPayment.paid_on >= month, RentalPayment.paid_on <= end)
        )).all()
        if abs(sum((rp.net_of(p) for p in paid), Decimal("0")) - total) > Decimal("0.05"):
            return False
    return True


async def _bank_says(session: AsyncSession, tenant_id: int, airbnb: bool, expected: date, until: date) -> bool:
    if not any(s <= expected and e >= until for s, e in await bank.covered_spans(session, tenant_id)):
        return False
    waiting = (await session.exec(
        select(BankTransactionRaw.counterparty).where(
            BankTransactionRaw.tenant_id == tenant_id, BankTransactionRaw.status == "pending",
            BankTransactionRaw.amount > 0, BankTransactionRaw.date >= expected - timedelta(days=bank.PAYOUT_BEFORE),
            BankTransactionRaw.date <= until)
    )).all()
    source = SOURCE_AIRBNB_PAYOUT if airbnb else SOURCE_BOOKING_PAYOUT
    return not any(bank.source_of(text) == source for text in waiting)
