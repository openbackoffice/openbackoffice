"""What a stay was paid, what is open, and the status in words (RENT-FIN-1).

The rows are `rental_payments` (models/rental_payment.py). Here is what they
MEAN for one booking, and the few writes that keep them consistent.

── Paid ─────────────────────────────────────────────────────────────────────

Depends on who collects (`Booking.collection`, scope sync 2026-12-02):

  we_collect         Σ allocations of guest money (card, EFT, Bitcoin outside
                     BTCPay, refunds, legacy) + settled BTCPay payments of the
                     guest page (GS-BTC, `booking_payments`, not copied here).
                     A NightsBridge transfer does NOT count: it settles card
                     payments already counted, and only brings their fee and
                     the bank's net ("die Karte zählt, der Transfer rechnet ab").
  platform_collects  The guest paid the platform at booking; for us the stay is
                     paid once the payout arrived. Until then nothing is open
                     for the GUEST, but a payout is expected.
  own_invoice        The payments of the linked Finance invoice. Not copied:
                     Finance stays the truth for an invoice.

`paid_by_guest` (the API's `amount_prepaid`, which GS-BTC's open amount used)
is what the guest has paid outside BTCPay, so the Bitcoin page keeps asking
for exactly the rest.

── Status in words ──────────────────────────────────────────────────────────

  Cancelled                           the booking is cancelled
  To clarify                          an open check-list item, no value, no
                                      collection, more paid than the value,
                                      own_invoice without an invoice
  Paid                                nothing open (we/invoice); payout in
                                      (platform)
  Deposit paid, balance due dd.mm     we collect, part paid, due not passed
  Payment due dd.mm                   we collect, nothing paid, due not passed
  Payout expected dd.mm               the platform collects, no payout yet
  Overdue                             the due day (or the expected payout
                                      plus a week) has passed

Due day for we_collect (scope sync: "Link + 3 Tage"): the newest NightsBridge
card link + 3 days (the link lives three days); without a link 30 days before
arrival — NightsBridge's send day, measured — but never earlier than 3 days
after the booking was made, and never after arrival.

Expected payout (read off the Cowork sheet's history, 2026-04 to 2026-07):
Booking.com pays on the first Thursday AFTER check-out; Airbnb the day after
check-in. Both are guesses shown as guesses ("expected"), never a fact.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import Booking
from app.models.booking_mail import BookingMailImport
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.property import Property
from app.models.rental_payment import (
    COLLECTION_INVOICE,
    COLLECTION_PLATFORM,
    COLLECTION_WE,
    COLLECTIONS,
    GUEST_MONEY_SOURCES,
    PAYOUT_SOURCES,
    SOURCE_EFT,
    SOURCE_LEGACY,
    SOURCE_NB_TRANSFER,
    STATE_ANNOUNCED,
    STATE_BANK_CONFIRMED,
    RentalPayment,
    RentalPaymentAllocation,
    RentalPaymentLink,
    RentalPaymentReview,
)

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
#: Rounding slack when comparing paid with the value (card amounts are exact,
#: sheet values were typed).
TOLERANCE = Decimal("1.00")
LINK_VALID_DAYS = 3
NB_LINK_DAYS_BEFORE_ARRIVAL = 30
MIN_DAYS_AFTER_BOOKING = 3
PAYOUT_GRACE_DAYS = 7
#: What is missing may be called bank charges up to this share of the stay's
#: value. More than that is money the guest still owes.
MAX_CHARGES_SHARE = Decimal("0.05")

#: Movements that reach the bank account themselves. A card payment does not —
#: its money comes with the NightsBridge transfer; Bitcoin goes to the wallet;
#: a legacy amount's way is unknown.
BANK_SOURCES = PAYOUT_SOURCES + [SOURCE_NB_TRANSFER, "eft", "refund"]

STATUS_PAID = "paid"
STATUS_DEPOSIT_PAID = "deposit_paid"
STATUS_PAYMENT_DUE = "payment_due"
STATUS_PAYOUT_EXPECTED = "payout_expected"
STATUS_OVERDUE = "overdue"
STATUS_TO_CLARIFY = "to_clarify"
STATUS_CANCELLED = "cancelled"


def _q(value) -> Decimal:
    return Decimal(value or 0).quantize(CENT)


def _ddmm(d: date) -> str:
    return d.strftime("%d.%m")


# ── Collection ───────────────────────────────────────────────────


def default_collection(booking: Booking, payment_info: Optional[str] = None) -> Optional[str]:
    """What the booking's own facts say, or None when they say nothing.

    `payment_info` is the NightsBridge mail's (GS-BTC): "platform_prepaid"
    means Booking.com Payments collects; "card_deposit" means the guest paid
    us by card. Without it the channel decides only where it is unambiguous:
    Airbnb always collects; a direct booking is always ours. A Booking.com
    stay without the line can be either (we collect some by card), so it
    stays unknown and shows as "To clarify"."""
    if payment_info == "platform_prepaid":
        return COLLECTION_PLATFORM
    if payment_info == "card_deposit":
        return COLLECTION_WE
    channel = (booking.channel or "").strip().lower()
    if channel == "airbnb":
        return COLLECTION_PLATFORM
    if channel == "direct":
        return COLLECTION_WE
    return None


async def fill_collections(session: AsyncSession) -> int:
    """Give bookings without a collection the one their facts name. Fill-only:
    a collection a person chose stays. Caller commits."""
    filled = 0
    rows = (await session.exec(
        select(Booking).where(Booking.collection == None, Booking.status != "blocked")  # noqa: E711
    )).all()
    for booking in rows:
        info = (await session.exec(
            select(BookingMailImport.payment_info)
            .where(BookingMailImport.booking_id == booking.id,
                   BookingMailImport.payment_info != None)  # noqa: E711
            .order_by(BookingMailImport.id)
        )).first()
        value = default_collection(booking, info)
        if value:
            booking.collection = value
            session.add(booking)
            filled += 1
    if filled:
        await session.flush()
    return filled


# ── Finding a booking by the number a mail or sheet names ────────


def normalise_ref(ref: str) -> str:
    return re.sub(r"\s+", "", ref or "").upper()


async def booking_by_ref(session: AsyncSession, tenant_id: int, ref: str) -> Optional[Booking]:
    """The one booking of this company carrying `ref` — NightsBridge's
    ("NB-123…" or the bare digits a PayBridge mail prints), the Booking.com
    number or the Airbnb code. Two matches are no match, except that a stay
    beats its own cancelled version: a guest who changes the dates keeps the
    code, and the old booking stays in the list as cancelled."""
    ref = normalise_ref(ref)
    if not ref:
        return None
    nb = ref if ref.startswith("NB-") else f"NB-{ref}"
    conds = [Booking.platform_ref == nb, func.upper(Booking.channel_ref) == ref]
    rows = (await session.exec(
        select(Booking)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id == tenant_id, or_(*conds))
        .order_by(Booking.id)
    )).all()
    if len(rows) > 1:
        rows = [b for b in rows if b.status != "cancelled"]
    return rows[0] if len(rows) == 1 else None


async def tenant_of(session: AsyncSession, booking: Booking) -> Optional[int]:
    prop = await session.get(Property, booking.property_id)
    return prop.tenant_id if prop else None


async def allocate(
    session: AsyncSession, payment: RentalPayment, booking: Booking,
    amount: Optional[Decimal] = None, fee: Optional[Decimal] = None,
) -> Optional[RentalPaymentAllocation]:
    """Attach (a share of) a movement to a booking of the SAME company. A
    booking of another company is refused, not attached: the payment's
    company is the mailbox's, and crossing it is the leak the tenant axis
    exists against. Returns None when refused or already attached."""
    if await tenant_of(session, booking) != payment.tenant_id:
        logger.warning("Payment %s not attached to booking %s: other company",
                       payment.id, booking.id)
        return None
    existing = (await session.exec(
        select(RentalPaymentAllocation).where(
            RentalPaymentAllocation.payment_id == payment.id,
            RentalPaymentAllocation.booking_id == booking.id,
        )
    )).first()
    if existing:
        return None
    row = RentalPaymentAllocation(
        tenant_id=payment.tenant_id, payment_id=payment.id, booking_id=booking.id,
        amount=_q(payment.amount_gross if amount is None else amount),
        fee=None if fee is None else _q(fee),
    )
    session.add(row)
    await session.flush()
    return row


@dataclass(frozen=True)
class RefShare:
    ref: str
    net: Optional[Decimal] = None
    #: Only when a document states it (RENT-FIN-5); a payout mail does not.
    fee: Optional[Decimal] = None


def write_refs(shares: list[RefShare]) -> str:
    """The inverse of `refs_of`."""
    return ",".join(
        s.ref + ("" if s.net is None else f"={s.net}") + ("" if s.fee is None else f"/{s.fee}")
        for s in shares
    )


def refs_of(payment: RentalPayment) -> list[RefShare]:
    """`booking_ref` as the readers write it: "NB-123" or, for a payout that
    covers several stays, "HMAAAA=1200.00,HMBBBB=800.00" (ref = net share),
    with "/<fee>" behind the share where a document stated it."""
    out = []
    for part in (payment.booking_ref or "").split(","):
        part = part.strip()
        if not part:
            continue
        ref, _, amount = part.partition("=")
        net, _, fee = amount.partition("/")
        out.append(RefShare(ref, Decimal(net) if net else None, Decimal(fee) if fee else None))
    return out


def _share(
    payment: RentalPayment, booking: Booking, net: Optional[Decimal], fee: Optional[Decimal] = None,
) -> tuple[Optional[Decimal], Optional[Decimal]]:
    """(amount, fee) of a movement on one stay: a payout as its document says,
    else at the stay's value with the platform's cut as fee; anything else as
    it came."""
    if net is not None and fee is not None:
        return net + fee, fee
    if payment.source in PAYOUT_SOURCES and net is not None:
        value = booking.booking_value
        if value is not None and Decimal(value) >= net:
            return Decimal(value), Decimal(value) - net
    return net, None


def net_of(payment: RentalPayment) -> Decimal:
    """What reaches the bank, as far as it is known."""
    return Decimal(payment.amount_gross if payment.amount_net is None else payment.amount_net)


async def attach_by_hand(session: AsyncSession, payment: RentalPayment, booking: Booking) -> bool:
    """A person says which stay an unmatched movement belongs to."""
    net = net_of(payment) if payment.source in PAYOUT_SOURCES else None
    amount, fee = _share(payment, booking, net, payment.fee)
    return await allocate(
        session, payment, booking, amount, payment.fee if fee is None else fee,
    ) is not None


async def attach_refs(session: AsyncSession, payment: RentalPayment) -> int:
    """Attach the movement to every booking its refs name that is not attached
    yet. A payout share is booked at the stay's value (gross) with the
    platform's cut as fee, when the value is known and not below the net."""
    attached = 0
    rows = (await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all()
    have = {r.booking_id for r in rows}
    cut = payment.source in PAYOUT_SOURCES  # its shares are the stays' values, fee included
    placed = sum((Decimal(r.amount) - Decimal(r.fee or 0 if cut else 0) for r in rows), Decimal("0"))
    if rows and abs(placed) >= abs(net_of(payment) if cut else Decimal(payment.amount_gross)):
        # All of it has its stays, possibly because a person said so. A booking
        # that turns up later under the mail's number must not get it again.
        return 0
    for part in refs_of(payment):
        booking = await booking_by_ref(session, payment.tenant_id, part.ref)
        if booking is None or booking.id in have:
            continue
        amount, fee = _share(payment, booking, part.net, part.fee)
        if await allocate(session, payment, booking, amount, fee):
            attached += 1
            have.add(booking.id)
    return attached


async def match_pending(session: AsyncSession) -> dict:
    """Attach movements and links that named a booking not yet in the ERP.
    Runs every pass: the booking mail may come after the payment mail. A
    NightsBridge transfer is attached by the sheet import, never by ref."""
    report = {"payments": 0, "links": 0}
    for payment in (await session.exec(
        select(RentalPayment).where(
            RentalPayment.booking_ref != None,  # noqa: E711
            RentalPayment.source != SOURCE_NB_TRANSFER,
        )
    )).all():
        report["payments"] += await attach_refs(session, payment)
    for link in (await session.exec(
        select(RentalPaymentLink).where(RentalPaymentLink.booking_id == None)  # noqa: E711
    )).all():
        booking = await booking_by_ref(session, link.tenant_id, link.booking_ref)
        if booking:
            link.booking_id = booking.id
            session.add(link)
            report["links"] += 1
    if report["payments"] or report["links"]:
        await session.flush()
    return report


# ── Reading what a booking was paid ──────────────────────────────


@dataclass
class PaymentLine:
    payment: RentalPayment
    allocation: RentalPaymentAllocation
    #: Other bookings the same movement covers (a transfer, a payout).
    shared_with: list[int] = field(default_factory=list)


@dataclass
class BookingMoney:
    collection: Optional[str]
    collection_is_default: bool
    value: Optional[Decimal]
    paid: Decimal                    # toward the value, see module docstring
    paid_by_guest: Decimal           # outside BTCPay; the API's amount_prepaid
    bitcoin_settled: Decimal
    open: Optional[Decimal]          # what the guest still owes (None: unknown)
    fees: Decimal
    net_received: Decimal
    status: str
    status_text: str
    due_on: Optional[date] = None
    payout_expected_on: Optional[date] = None
    link_sent_at: Optional[datetime] = None
    open_reviews: int = 0
    lines: list[PaymentLine] = field(default_factory=list)
    invoice_id: Optional[int] = None
    invoice_paid: Optional[Decimal] = None


async def lines_for(session: AsyncSession, booking_id: int) -> list[PaymentLine]:
    rows = (await session.exec(
        select(RentalPaymentAllocation, RentalPayment)
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.booking_id == booking_id)
        .order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all()
    out = []
    for alloc, payment in rows:
        others = (await session.exec(
            select(RentalPaymentAllocation.booking_id).where(
                RentalPaymentAllocation.payment_id == payment.id,
                RentalPaymentAllocation.booking_id != booking_id,
            )
        )).all()
        out.append(PaymentLine(payment=payment, allocation=alloc, shared_with=list(others)))
    return out


async def _invoice_paid(session: AsyncSession, invoice_id: int) -> Decimal:
    total = (await session.exec(
        select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.invoice_id == invoice_id)
    )).one()
    return _q(total)


async def invoice_share(session: AsyncSession, booking: Booking) -> Decimal:
    """This stay's share of what was paid on its invoice. One invoice can
    cover several stays (one group in two units, one invoice): the payments
    are shared in proportion to the stays' values, so neither stay reads as
    paid twice over. Cancelled stays take no share."""
    if not booking.invoice_id:
        return Decimal("0.00")
    paid = await _invoice_paid(session, booking.invoice_id)
    values = (await session.exec(
        select(Booking.id, Booking.booking_value).where(
            Booking.invoice_id == booking.invoice_id, Booking.status != "cancelled")
    )).all()
    total = sum((Decimal(v or 0) for _, v in values), Decimal("0"))
    if len(values) <= 1 or total <= 0:
        return paid
    return _q(paid * Decimal(booking.booking_value or 0) / total)


def expected_payout(booking: Booking, today: date) -> Optional[date]:
    channel = (booking.channel or "").strip().lower()
    if channel == "airbnb":
        return booking.check_in + timedelta(days=1)
    if channel in ("booking_com", "booking.com"):
        # First Thursday strictly after check-out (weekday 3).
        days = (3 - booking.check_out.weekday()) % 7 or 7
        return booking.check_out + timedelta(days=days)
    return None


def due_date(booking: Booking, link_sent_at: Optional[datetime]) -> date:
    if link_sent_at is not None:
        due = link_sent_at.date() + timedelta(days=LINK_VALID_DAYS)
    else:
        due = booking.check_in - timedelta(days=NB_LINK_DAYS_BEFORE_ARRIVAL)
        made = (booking.created_at or datetime.utcnow()).date()
        due = max(due, made + timedelta(days=MIN_DAYS_AFTER_BOOKING))
    return min(due, booking.check_in)


async def money_for(session: AsyncSession, booking: Booking, today: date) -> BookingMoney:
    from app.services import booking_bitcoin  # import cycle: it asks us for paid

    lines = await lines_for(session, booking.id)
    collection = booking.collection
    is_default = False
    if collection is None:
        collection = default_collection(booking)
        is_default = collection is not None

    guest = sum((l.allocation.amount for l in lines if l.payment.source in GUEST_MONEY_SOURCES),
                Decimal("0"))
    payouts = [l for l in lines if l.payment.source in PAYOUT_SOURCES]
    payout_total = sum((l.allocation.amount for l in payouts), Decimal("0"))
    fees = sum((l.allocation.fee or Decimal("0") for l in lines), Decimal("0"))
    net = sum(
        (l.allocation.amount - (l.allocation.fee or Decimal("0"))
         for l in lines if l.payment.source in BANK_SOURCES),
        Decimal("0"),
    )
    btc = _q(await booking_bitcoin.settled_list_amount(session, booking.id))
    value = _q(booking.booking_value) if booking.booking_value is not None else None

    invoice_paid = None
    if collection == COLLECTION_INVOICE and booking.invoice_id:
        invoice_paid = await invoice_share(session, booking)

    if collection == COLLECTION_PLATFORM:
        paid = _q(payout_total) if payouts else Decimal("0.00")
    elif collection == COLLECTION_INVOICE:
        paid = invoice_paid or Decimal("0.00")
    else:
        paid = _q(guest) + btc

    link = (await session.exec(
        select(RentalPaymentLink.sent_at)
        .where(RentalPaymentLink.booking_id == booking.id)
        .order_by(RentalPaymentLink.sent_at.desc())  # type: ignore[attr-defined]
    )).first()
    open_reviews = (await session.exec(
        select(func.count()).select_from(RentalPaymentReview).where(
            RentalPaymentReview.booking_id == booking.id, RentalPaymentReview.status == "open",
        )
    )).one()

    open_amount: Optional[Decimal] = None
    if value is not None:
        # A cancelled stay owes nothing, whatever was paid or refunded: what
        # is left is what was kept (the operator, walk-through 2026-12-02: "Open
        # 25'415.99" on a refunded cancellation made no sense).
        if collection == COLLECTION_PLATFORM or booking.status == "cancelled":
            open_amount = Decimal("0.00")
        else:
            open_amount = max(Decimal("0.00"), value - paid)

    money = BookingMoney(
        collection=collection, collection_is_default=is_default, value=value,
        paid=paid, paid_by_guest=_q(guest), bitcoin_settled=btc, open=open_amount,
        fees=_q(fees), net_received=_q(net), status="", status_text="",
        link_sent_at=link, open_reviews=int(open_reviews or 0), lines=lines,
        invoice_id=booking.invoice_id, invoice_paid=invoice_paid,
    )
    _status(money, booking, today)
    if money.status == STATUS_OVERDUE and money.payout_expected_on is not None:
        # Nothing recorded is not the same as not paid: as long as no document
        # covers the day, what is missing is the document.
        from app.services import rental_payout_proof

        if not await rental_payout_proof.is_late(session, booking, money.payout_expected_on):
            money.status = STATUS_PAYOUT_EXPECTED
            money.status_text = f"Payout expected {_ddmm(money.payout_expected_on)}"
    return money


def _status(m: BookingMoney, booking: Booking, today: date) -> None:
    def say(code: str, text: str) -> None:
        m.status, m.status_text = code, text

    if booking.status == "cancelled":
        refunded = any(l.payment.source == "refund" for l in m.lines)
        return say(STATUS_CANCELLED, "Cancelled, refunded" if refunded else "Cancelled")
    if booking.status == "blocked":
        return say("", "")
    if m.open_reviews:
        return say(STATUS_TO_CLARIFY, "To clarify")
    if m.value is None or m.value <= 0:
        return say(STATUS_TO_CLARIFY, "To clarify")
    if m.collection not in COLLECTIONS:
        return say(STATUS_TO_CLARIFY, "To clarify")

    if m.collection == COLLECTION_PLATFORM:
        if any(l.payment.source in PAYOUT_SOURCES for l in m.lines):
            return say(STATUS_PAID, "Paid")
        expected = expected_payout(booking, today)
        m.payout_expected_on = expected
        if expected is None:
            return say(STATUS_TO_CLARIFY, "To clarify")
        if today > expected + timedelta(days=PAYOUT_GRACE_DAYS):
            return say(STATUS_OVERDUE, "Overdue")
        return say(STATUS_PAYOUT_EXPECTED, f"Payout expected {_ddmm(expected)}")

    if m.collection == COLLECTION_INVOICE and not m.invoice_id:
        return say(STATUS_TO_CLARIFY, "To clarify")
    if m.paid > m.value + TOLERANCE:
        return say(STATUS_TO_CLARIFY, "To clarify")
    if m.paid >= m.value - TOLERANCE:
        return say(STATUS_PAID, "Paid")
    due = due_date(booking, m.link_sent_at if m.collection == COLLECTION_WE else None)
    m.due_on = due
    if today > due:
        return say(STATUS_OVERDUE, "Overdue")
    if m.paid > 0:
        return say(STATUS_DEPOSIT_PAID, f"Deposit paid, balance due {_ddmm(due)}")
    return say(STATUS_PAYMENT_DUE, f"Payment due {_ddmm(due)}")


def charges_payment(m: BookingMoney) -> Optional[RentalPayment]:
    """The transfer that can take the open rest as charges of the banks on the
    way: the newest one the bank has confirmed (before that nobody knows what
    arrived), paying this stay alone. None when the rest is no such thing."""
    if (m.collection != COLLECTION_WE or m.status not in (STATUS_OVERDUE, STATUS_DEPOSIT_PAID)
            or not m.open or not m.value or m.open > m.value * MAX_CHARGES_SHARE):
        return None
    return next((l.payment for l in reversed(m.lines)
                 if l.payment.source == SOURCE_EFT and l.payment.state == STATE_BANK_CONFIRMED
                 and not l.shared_with), None)


async def set_bank_charges(session: AsyncSession, payment: RentalPayment, amount: Decimal) -> None:
    """The guest sent `amount` more than arrived, the banks kept it. What the
    bank shows does not change; 0 takes the charges back."""
    net = net_of(payment)
    payment.amount_gross, payment.fee, payment.amount_net = net + amount, amount, net
    payment.updated_at = datetime.utcnow()
    session.add(payment)
    for row in (await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all():
        row.amount, row.fee = payment.amount_gross, amount
        session.add(row)
    await session.flush()


async def paid_by_guest(session: AsyncSession, booking: Booking) -> Decimal:
    """What the guest paid outside BTCPay toward this stay — GS-BTC's
    `amount_prepaid`. A platform-collected stay counts as fully paid (the guest
    owes us nothing); an invoiced one as its invoice's payments."""
    collection = booking.collection or default_collection(booking)
    if collection == COLLECTION_PLATFORM:
        return _q(booking.booking_value)
    if collection == COLLECTION_INVOICE:
        return await invoice_share(session, booking)
    total = (await session.exec(
        select(func.coalesce(func.sum(RentalPaymentAllocation.amount), 0))
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.booking_id == booking.id,
               RentalPayment.source.in_(GUEST_MONEY_SOURCES))  # type: ignore[attr-defined]
    )).one()
    return _q(total)


async def _money_in(session: AsyncSession, booking: Booking) -> Decimal:
    """Σ guest money that came in (card, EFT, Bitcoin outside BTCPay) —
    without refunds and without legacy rows."""
    total = (await session.exec(
        select(func.coalesce(func.sum(RentalPaymentAllocation.amount), 0))
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.booking_id == booking.id,
               RentalPayment.source.in_(["paybridge_card", "eft", "bitcoin"]))  # type: ignore[attr-defined]
    )).one()
    return _q(total)


async def paid_by_guest_map(session: AsyncSession, bookings: list[Booking]) -> dict[int, Decimal]:
    return {b.id: await paid_by_guest(session, b) for b in bookings}


# ── The old field ────────────────────────────────────────────────


async def convert_prepaid(session: AsyncSession) -> dict:
    """Turn what `amount_prepaid` still holds into rows, once per booking.

    Runs AFTER the payment mails were read, so a card deposit that has its
    PayBridge mail is that mail's row already. Per booking:
      * the platform collects → the old value meant "the platform has it";
        nothing to write, the field is cleared. Same for an invoiced stay:
        Finance's payments are its truth, a second copy here would count twice;
      * else the rows already explain it → cleared;
      * else the unexplained rest becomes ONE row `legacy` (origin
        "conversion") and a check-list item asks where it came from.
    Idempotent: a cleared field is not read again. Caller commits."""
    report = {"cleared": 0, "legacy": 0}
    rows = (await session.exec(
        select(Booking, Property.tenant_id)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Booking.amount_prepaid != None)  # noqa: E711
        .order_by(Booking.id)
    )).all()
    for booking, tenant_id in rows:
        old = _q(booking.amount_prepaid)
        collection = booking.collection or default_collection(booking)
        if collection not in (COLLECTION_PLATFORM, COLLECTION_INVOICE):
            # Compared with what CAME IN only. The old field held the deposit;
            # a later reversal does not make that deposit unexplained (found
            # on the first production pass: a cancelled stay got its refund
            # back as a "legacy" payment).
            rest = old - await _money_in(session, booking)
            if rest > TOLERANCE:
                payment = RentalPayment(
                    tenant_id=tenant_id, source=SOURCE_LEGACY,
                    external_id=f"legacy-booking-{booking.id}",
                    paid_on=(booking.updated_at or booking.created_at or datetime.utcnow()).date(),
                    amount_gross=rest, state=STATE_ANNOUNCED, origin="conversion",
                    note="Was in the old field 'Paid elsewhere'; no payment mail explains it.",
                )
                session.add(payment)
                await session.flush()
                await allocate(session, payment, booking)
                await add_review(
                    session, tenant_id=tenant_id, booking_id=booking.id, payment_id=payment.id,
                    origin="conversion", kind="legacy_amount",
                    dedupe_key=f"legacy-booking-{booking.id}",
                    message=(f"{rest:,.2f} was recorded as paid elsewhere, but no payment mail "
                             "explains it. Check where it came from and correct the payment."),
                    erp_value=f"{old:,.2f}",
                )
                report["legacy"] += 1
        booking.amount_prepaid = None
        session.add(booking)
        report["cleared"] += 1
    if report["cleared"]:
        await session.flush()
    return report


async def repair_refund_legacy(session: AsyncSession) -> int:
    """Undo what the first version of `convert_prepaid` wrote wrongly: it
    subtracted a card reversal from the old value, so a cancelled stay whose
    deposit was refunded got a "legacy" row of exactly the refund. Such a row
    (origin conversion, its booking has a refund of exactly that amount, and
    the money that came in is at least as much) goes, with its check-list
    item while that is still open. Idempotent. Caller commits."""
    removed = 0
    for payment, alloc in (await session.exec(
        select(RentalPayment, RentalPaymentAllocation)
        .join(RentalPaymentAllocation, RentalPaymentAllocation.payment_id == RentalPayment.id)  # type: ignore[arg-type]
        .where(RentalPayment.source == SOURCE_LEGACY, RentalPayment.origin == "conversion")
    )).all():
        booking = await session.get(Booking, alloc.booking_id)
        if booking is None:
            continue
        refund = (await session.exec(
            select(RentalPayment.id)
            .join(RentalPaymentAllocation, RentalPaymentAllocation.payment_id == RentalPayment.id)  # type: ignore[arg-type]
            .where(RentalPaymentAllocation.booking_id == booking.id,
                   RentalPayment.source == "refund",
                   RentalPayment.amount_gross == -Decimal(payment.amount_gross))
        )).first()
        if refund is None or await _money_in(session, booking) < Decimal(payment.amount_gross):
            continue
        review = (await session.exec(
            select(RentalPaymentReview).where(
                RentalPaymentReview.payment_id == payment.id,
                RentalPaymentReview.kind == "legacy_amount",
                RentalPaymentReview.status == "open")
        )).first()
        if review is not None:
            await session.delete(review)
        await session.delete(alloc)
        await session.flush()
        await session.delete(payment)
        removed += 1
    if removed:
        await session.flush()
        logger.info("Removed %d legacy row(s) that were a refund counted twice", removed)
    return removed


async def add_review(session: AsyncSession, *, tenant_id: int, dedupe_key: str, **fields) -> RentalPaymentReview:
    """One check-list item per key: a second run finds the first, and an item
    a person closed stays closed."""
    existing = (await session.exec(
        select(RentalPaymentReview).where(
            RentalPaymentReview.tenant_id == tenant_id,
            RentalPaymentReview.dedupe_key == dedupe_key,
        )
    )).first()
    if existing:
        return existing
    row = RentalPaymentReview(tenant_id=tenant_id, dedupe_key=dedupe_key, **fields)
    session.add(row)
    await session.flush()
    return row


async def settle_review(session: AsyncSession, tenant_id: int, dedupe_key: str, note: str) -> None:
    """Close an item the ERP could settle after all. One a person closed stays
    as the person left it."""
    row = (await session.exec(
        select(RentalPaymentReview).where(
            RentalPaymentReview.tenant_id == tenant_id,
            RentalPaymentReview.dedupe_key == dedupe_key,
            RentalPaymentReview.status == "open",
        )
    )).first()
    if row is not None:
        row.status, row.resolved_at, row.resolution_note = "done", datetime.utcnow(), note
        session.add(row)


async def unallocated(session: AsyncSession, tenant_ids: list[int]) -> list[RentalPayment]:
    allocated = select(RentalPaymentAllocation.payment_id)
    return list((await session.exec(
        select(RentalPayment).where(
            RentalPayment.tenant_id.in_(tenant_ids),  # type: ignore[attr-defined]
            RentalPayment.id.not_in(allocated),  # type: ignore[union-attr]
        ).order_by(RentalPayment.paid_on.desc())  # type: ignore[attr-defined]
    )).all())


async def invoice_of_tenant(session: AsyncSession, invoice_id: int, tenant_id: int) -> Optional[Invoice]:
    invoice = await session.get(Invoice, invoice_id)
    return invoice if invoice and invoice.tenant_id == tenant_id else None
