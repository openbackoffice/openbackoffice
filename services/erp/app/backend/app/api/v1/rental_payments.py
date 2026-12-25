"""
Payments for stays (RENT-FIN-1): the list on a booking, what to chase, the
check list and the mail scan. (The one-off sheet import ran on 2026-12-02 and
was removed afterwards: a function nobody will call again.)

Routes:
  GET    /bookings/{id}/payments          what was paid, what is open, status in words
  POST   /bookings/{id}/payments          record a payment by hand (one booking)
  PATCH  /rental-payments/{id}            bank tick, fee/net, note; hand-made rows: all fields
  DELETE /rental-payments/{id}            hand-made rows only
  GET    /rental-payments/{id}/stays      the bookings an unmatched payment could belong to
  POST   /rental-payments/{id}/attach     put it on one of them
  GET    /rental-payments/review          the check list, unattached payments, unreadable mails
  PATCH  /rental-payments/review/{id}     done / dismiss / apply the sheet's value
  PATCH  /rental-payments/mail-reads/{id} set an unreadable mail aside
  POST   /rental-payments/scan            read the payment mails now
  GET    /rental-payments/todo            what needs doing: overdue, due soon, payouts late, check list

Mounted behind the rentals module (GET = view, everything else = manage).
Cross-tenant like rentals, but only across the companies the caller holds:
every list filters on them, every by-id read checks them (404 otherwise).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.bookings import _require_booking
from app.api.v1.deps import (
    Permissions,
    allowed_tenant_ids,
    assert_tenant_allowed,
    current_user,
    user_permissions,
)
from app.core.database import get_session
from app.models.booking import Booking
from app.models.mail import Mail
from app.models.rental_payment import (
    SOURCE_LABELS,
    STATE_ANNOUNCED,
    STATE_BANK_CONFIRMED,
    STATES,
    RentalMailRead,
    RentalPayment,
    RentalPaymentAllocation,
    RentalPaymentReview,
)
from app.models.user import User
from app.services import booking_bitcoin, rental_payment_mail, rental_payments as rp

router = APIRouter(tags=["rental-payments"])

#: Sources a person may type. The platform rows come from mails and the sheet,
#: where the platform's id is the key; a typed payout would be a guess at it.
MANUAL_SOURCES = ["eft", "bitcoin", "refund", "paybridge_card", "booking_payout",
                  "airbnb_payout", "nb_transfer"]


# ── Schemas ──────────────────────────────────────────────────────


class PaymentLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    source: str
    external_id: Optional[str]
    paid_on: date
    state: str
    origin: str
    #: This booking's share (gross) and its fee.
    amount: Decimal
    fee: Optional[Decimal]
    #: The whole movement.
    amount_gross: Decimal
    payment_fee: Optional[Decimal]
    amount_net: Optional[Decimal]
    counts_as_paid: bool
    shared_with_booking_ids: list[int]
    settled_by_payment_id: Optional[int]
    settled_by_external_id: Optional[str] = None
    reverses_payment_id: Optional[int]
    mail_id: Optional[int]
    note: Optional[str]
    bank_confirmed_at: Optional[datetime]
    editable: bool


class BitcoinLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    paid_on: Optional[date]
    amount: Decimal
    invoice_id: Optional[str]


class BookingMoneyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    currency: str
    collection: Optional[str]
    collection_is_default: bool
    invoice_id: Optional[int]
    invoice_number: Optional[str] = None
    invoice_paid: Optional[Decimal]
    value: Optional[Decimal]
    paid: Decimal
    open: Optional[Decimal]
    fees: Decimal
    net_received: Decimal
    status: str
    status_text: str
    due_on: Optional[date]
    payout_expected_on: Optional[date]
    link_sent_at: Optional[datetime]
    open_reviews: int
    payments: list[PaymentLineOut]
    bitcoin: list[BitcoinLineOut]


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    paid_on: date
    amount: Decimal = PydField(description="Gross; negative only for a refund")
    fee: Optional[Decimal] = PydField(default=None, ge=0)
    external_id: Optional[str] = PydField(default=None, max_length=80)
    note: Optional[str] = PydField(default=None, max_length=1000)
    bank_confirmed: bool = False


class PaymentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Optional[str] = None
    note: Optional[str] = PydField(default=None, max_length=1000)
    fee: Optional[Decimal] = PydField(default=None, ge=0)
    # Hand-made rows only:
    paid_on: Optional[date] = None
    amount: Optional[Decimal] = None
    external_id: Optional[str] = PydField(default=None, max_length=80)


class ReviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    booking_id: Optional[int]
    booking_label: Optional[str] = None
    payment_id: Optional[int]
    origin: str
    kind: str
    message: str
    erp_value: Optional[str]
    sheet_value: Optional[str]
    proposed_value: Optional[Decimal]
    status: str
    resolved_at: Optional[datetime]
    resolution_note: Optional[str]
    created_at: datetime


class UnattachedOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    source: str
    external_id: Optional[str]
    booking_ref: Optional[str]
    paid_on: date
    amount_gross: Decimal
    mail_id: Optional[int]


class MailReadOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    mail_id: Optional[int]
    subject: Optional[str]
    received_at: Optional[datetime]
    kind: str
    error: Optional[str]


class ReviewListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ReviewOut]
    unattached: list[UnattachedOut]
    unreadable: list[MailReadOut]


class ReviewPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: done = handled elsewhere; dismiss = nothing to do; apply = write the
    #: sheet's value to the booking (value_differs only); reopen = back to open.
    action: str
    note: Optional[str] = PydField(default=None, max_length=500)



# ── Helpers ──────────────────────────────────────────────────────


async def _money_out(session: AsyncSession, booking: Booking) -> BookingMoneyOut:
    from app.models.booking_payment import BOOKING_PAYMENT_SETTLED, BookingPayment
    from app.models.invoice import Invoice

    money = await rp.money_for(session, booking, booking_bitcoin.local_today())
    currency, _t, _p = await booking_bitcoin.currency_of(session, booking)
    lines = []
    for line in money.lines:
        p, a = line.payment, line.allocation
        settled_ext = None
        if p.settled_by_payment_id:
            settled = await session.get(RentalPayment, p.settled_by_payment_id)
            settled_ext = settled.external_id if settled else None
        lines.append(PaymentLineOut(
            id=p.id, source=p.source, external_id=p.external_id, paid_on=p.paid_on, state=p.state,
            origin=p.origin, amount=a.amount, fee=a.fee, amount_gross=p.amount_gross,
            payment_fee=p.fee, amount_net=p.amount_net,
            counts_as_paid=p.source in rp.GUEST_MONEY_SOURCES or p.source in rp.PAYOUT_SOURCES,
            shared_with_booking_ids=line.shared_with,
            settled_by_payment_id=p.settled_by_payment_id, settled_by_external_id=settled_ext,
            reverses_payment_id=p.reverses_payment_id, mail_id=p.mail_id, note=p.note,
            bank_confirmed_at=p.bank_confirmed_at, editable=p.origin == "manual",
        ))
    btc = (await session.exec(
        select(BookingPayment).where(BookingPayment.booking_id == booking.id,
                                     BookingPayment.status == BOOKING_PAYMENT_SETTLED)
        .order_by(BookingPayment.id)
    )).all()
    invoice_number = None
    if money.invoice_id:
        invoice = await session.get(Invoice, money.invoice_id)
        invoice_number = invoice.invoice_number if invoice else None
    return BookingMoneyOut(
        booking_id=booking.id, currency=currency, collection=money.collection,
        collection_is_default=money.collection_is_default, invoice_id=money.invoice_id,
        invoice_number=invoice_number, invoice_paid=money.invoice_paid,
        value=money.value, paid=money.paid, open=money.open, fees=money.fees,
        net_received=money.net_received, status=money.status, status_text=money.status_text,
        due_on=money.due_on, payout_expected_on=money.payout_expected_on,
        link_sent_at=money.link_sent_at, open_reviews=money.open_reviews, payments=lines,
        bitcoin=[BitcoinLineOut(
            id=b.id, paid_on=b.settled_at.date() if b.settled_at else None,
            amount=b.list_amount, invoice_id=b.invoice_id,
        ) for b in btc],
    )


async def _require_payment(session: AsyncSession, payment_id: int, perms: Permissions) -> RentalPayment:
    payment = await session.get(RentalPayment, payment_id)
    if not payment:
        raise HTTPException(404, "Payment not found")
    assert_tenant_allowed(payment.tenant_id, perms)
    return payment


def _check_amount(source: str, amount: Decimal) -> None:
    if source == "refund" and amount >= 0:
        raise HTTPException(422, "A refund is a negative amount")
    if source != "refund" and amount <= 0:
        raise HTTPException(422, "The amount must be above zero (only a refund is negative)")


# ── Booking ──────────────────────────────────────────────────────


@router.get("/bookings/{booking_id}/payments", response_model=BookingMoneyOut)
async def booking_payments(
    booking_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    return await _money_out(session, booking)


@router.post("/bookings/{booking_id}/payments", response_model=BookingMoneyOut, status_code=201)
async def add_booking_payment(
    booking_id: int,
    body: PaymentIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    if body.source not in MANUAL_SOURCES:
        raise HTTPException(422, f"source must be one of: {', '.join(MANUAL_SOURCES)}")
    _check_amount(body.source, body.amount)
    tenant_id = await rp.tenant_of(session, booking)
    external = (body.external_id or "").strip() or None
    if external and (await session.exec(
        select(RentalPayment.id).where(RentalPayment.tenant_id == tenant_id,
                                       RentalPayment.source == body.source,
                                       RentalPayment.external_id == external)
    )).first():
        raise HTTPException(409, f"A {body.source} payment with reference {external} is already recorded")
    fee = body.fee
    # A transfer from the guest's bank or a refund costs us nothing that the
    # ERP could learn later: no fee means zero, not "not known yet".
    if fee is None and body.source in ("eft", "refund", "bitcoin"):
        fee = Decimal("0.00")
    payment = RentalPayment(
        tenant_id=tenant_id, source=body.source, external_id=external, paid_on=body.paid_on,
        amount_gross=body.amount, fee=fee,
        amount_net=(body.amount - fee) if fee is not None else (body.amount if body.source in ("eft", "refund") else None),
        state=STATE_BANK_CONFIRMED if body.bank_confirmed else STATE_ANNOUNCED,
        bank_confirmed_at=datetime.utcnow() if body.bank_confirmed else None,
        bank_confirmed_by_user_id=user.id if body.bank_confirmed else None,
        origin="manual", note=body.note, created_by_user_id=user.id,
    )
    session.add(payment)
    await session.flush()
    await rp.allocate(session, payment, booking, body.amount, fee)
    await session.commit()
    return await _money_out(session, booking)


@router.patch("/rental-payments/{payment_id}", response_model=UnattachedOut)
async def patch_payment(
    payment_id: int,
    body: PaymentPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    payment = await _require_payment(session, payment_id, perms)
    changes = body.model_dump(exclude_unset=True)
    manual_only = {"paid_on", "amount", "external_id"} & set(changes)
    if manual_only and payment.origin != "manual":
        raise HTTPException(
            409, "Only a payment recorded by hand can change its date, amount or reference; "
                 "this one comes from a mail or the sheet"
        )
    if "state" in changes:
        if changes["state"] not in STATES:
            raise HTTPException(422, f"state must be one of: {', '.join(STATES)}")
        payment.state = changes["state"]
        confirmed = payment.state == STATE_BANK_CONFIRMED
        payment.bank_confirmed_at = datetime.utcnow() if confirmed else None
        payment.bank_confirmed_by_user_id = user.id if confirmed else None
    if "note" in changes:
        payment.note = changes["note"]
    if "paid_on" in changes and changes["paid_on"]:
        payment.paid_on = changes["paid_on"]
    if "external_id" in changes:
        payment.external_id = (changes["external_id"] or "").strip() or None
    allocations = (await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all()
    if "amount" in changes and changes["amount"] is not None:
        _check_amount(payment.source, changes["amount"])
        payment.amount_gross = changes["amount"]
        if len(allocations) == 1:
            allocations[0].amount = changes["amount"]
            session.add(allocations[0])
    if "fee" in changes:
        payment.fee = changes["fee"]
        if len(allocations) == 1:
            allocations[0].fee = changes["fee"]
            session.add(allocations[0])
    if ("fee" in changes or "amount" in changes) and payment.fee is not None:
        payment.amount_net = Decimal(payment.amount_gross) - Decimal(payment.fee)
    payment.updated_at = datetime.utcnow()
    session.add(payment)
    await session.commit()
    await session.refresh(payment)
    return UnattachedOut(
        id=payment.id, tenant_id=payment.tenant_id, source=payment.source,
        external_id=payment.external_id, booking_ref=payment.booking_ref,
        paid_on=payment.paid_on, amount_gross=payment.amount_gross, mail_id=payment.mail_id,
    )


class StayChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    label: str
    #: The payment mail names this guest.
    suggested: bool


class AttachIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int


async def _unattached(session: AsyncSession, payment_id: int, perms: Permissions) -> RentalPayment:
    payment = await _require_payment(session, payment_id, perms)
    if (await session.exec(
        select(RentalPaymentAllocation.id).where(RentalPaymentAllocation.payment_id == payment.id)
    )).first():
        raise HTTPException(409, "This payment already belongs to a booking")
    return payment


@router.get("/rental-payments/{payment_id}/stays", response_model=list[StayChoice])
async def stays_for_payment(
    payment_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The bookings an unmatched payment could belong to: the same company's,
    the guest named in the mail first, then the nearest stay."""
    from app.models.property import Property

    payment = await _unattached(session, payment_id, perms)
    mail = await session.get(Mail, payment.mail_id) if payment.mail_id else None
    said = " ".join((mail.body_text or mail.body_html or "").lower().split()) if mail else ""
    rows = (await session.exec(
        select(Booking, Property.name)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id == payment.tenant_id,
               Booking.check_out >= payment.paid_on - timedelta(days=90),
               Booking.check_in <= payment.paid_on + timedelta(days=400))
    )).all()

    def named(b: Booking) -> bool:
        name = " ".join((b.guest_name or "").lower().split())
        return len(name) > 4 and name in said

    def distance(b: Booking) -> int:
        if b.check_in <= payment.paid_on <= b.check_out:
            return 0
        return min(abs((b.check_in - payment.paid_on).days), abs((b.check_out - payment.paid_on).days))

    rows = sorted(rows, key=lambda r: (not named(r[0]), r[0].status == "cancelled", distance(r[0]), r[0].id))
    return [
        StayChoice(
            booking_id=b.id, suggested=named(b),
            label=f"#{b.id} {b.guest_name or 'Guest'} · {name} · {b.check_in:%d.%m.%Y}"
                  + (" · cancelled" if b.status == "cancelled" else ""),
        )
        for b, name in rows
    ]


@router.post("/rental-payments/{payment_id}/attach", response_model=BookingMoneyOut)
async def attach_payment(
    payment_id: int,
    body: AttachIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Put an unmatched payment on a booking of the same company."""
    payment = await _unattached(session, payment_id, perms)
    booking = await _require_booking(session, body.booking_id, perms)
    if not await rp.attach_by_hand(session, payment, booking):
        raise HTTPException(422, "That booking belongs to another company")
    await session.commit()
    return await _money_out(session, booking)


@router.delete("/rental-payments/{payment_id}", status_code=204)
async def delete_payment(
    payment_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    payment = await _require_payment(session, payment_id, perms)
    if payment.origin != "manual":
        raise HTTPException(
            409, "This payment comes from a mail or the sheet and would come back on the next "
                 "pass. Correct it with a note or a refund instead"
        )
    for alloc in (await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all():
        await session.delete(alloc)
    await session.flush()
    await session.delete(payment)
    await session.commit()


# ── Check list ───────────────────────────────────────────────────


@router.get("/rental-payments/review", response_model=ReviewListOut)
async def review_list(
    include_closed: bool = Query(default=False),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenants = list(allowed_tenant_ids(perms))
    q = select(RentalPaymentReview).where(RentalPaymentReview.tenant_id.in_(tenants))  # type: ignore[attr-defined]
    if not include_closed:
        q = q.where(RentalPaymentReview.status == "open")
    items = []
    for r in (await session.exec(q.order_by(RentalPaymentReview.id))).all():
        label = None
        if r.booking_id:
            b = await session.get(Booking, r.booking_id)
            if b:
                label = f"#{b.id} {b.guest_name or ''} {b.check_in:%d.%m.%Y}".strip()
        items.append(ReviewOut(**r.model_dump(exclude={"dedupe_key", "resolved_by_user_id"}),
                               booking_label=label))
    unattached = [UnattachedOut(
        id=p.id, tenant_id=p.tenant_id, source=p.source, external_id=p.external_id,
        booking_ref=p.booking_ref, paid_on=p.paid_on, amount_gross=p.amount_gross, mail_id=p.mail_id,
    ) for p in await rp.unallocated(session, tenants)]
    unreadable = []
    for read, mail in (await session.exec(
        select(RentalMailRead, Mail)
        .join(Mail, Mail.id == RentalMailRead.mail_id, isouter=True)  # type: ignore[arg-type]
        .where(RentalMailRead.tenant_id.in_(tenants),  # type: ignore[attr-defined]
               RentalMailRead.outcome == "unreadable",
               RentalMailRead.dismissed_at == None)  # noqa: E711
        .order_by(RentalMailRead.id)
    )).all():
        unreadable.append(MailReadOut(
            id=read.id, tenant_id=read.tenant_id, mail_id=read.mail_id,
            subject=mail.subject if mail else None, received_at=mail.received_at if mail else None,
            kind=read.kind, error=read.error,
        ))
    return ReviewListOut(items=items, unattached=unattached, unreadable=unreadable)


@router.patch("/rental-payments/review/{review_id}", response_model=ReviewOut)
async def patch_review(
    review_id: int,
    body: ReviewPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    review = await session.get(RentalPaymentReview, review_id)
    if not review:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(review.tenant_id, perms)
    if body.action not in ("done", "dismiss", "apply", "reopen"):
        raise HTTPException(422, "action must be done, dismiss, apply or reopen")
    if body.action == "apply":
        if review.kind != "value_differs" or review.proposed_value is None or not review.booking_id:
            raise HTTPException(422, "Only a different booking value can be applied")
        booking = await _require_booking(session, review.booking_id, perms)
        from app.models.property import Property
        from app.services import property_finance

        booking.booking_value = review.proposed_value
        booking.updated_at = datetime.utcnow()
        session.add(booking)
        prop = await session.get(Property, booking.property_id)
        if prop:
            await property_finance.recalc_derived_entries(session, booking, prop)
    if body.action == "reopen":
        review.status, review.resolved_at, review.resolved_by_user_id = "open", None, None
    else:
        review.status = "dismissed" if body.action == "dismiss" else "done"
        review.resolved_at = datetime.utcnow()
        review.resolved_by_user_id = user.id
    review.resolution_note = body.note or (
        "Sheet value applied" if body.action == "apply" else review.resolution_note
    )
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return ReviewOut(**review.model_dump(exclude={"dedupe_key", "resolved_by_user_id"}))


@router.patch("/rental-payments/mail-reads/{read_id}", response_model=MailReadOut)
async def dismiss_mail_read(
    read_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    read = await session.get(RentalMailRead, read_id)
    if not read:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(read.tenant_id, perms)
    read.dismissed_at = datetime.utcnow()
    session.add(read)
    await session.commit()
    mail = await session.get(Mail, read.mail_id) if read.mail_id else None
    return MailReadOut(id=read.id, tenant_id=read.tenant_id, mail_id=read.mail_id,
                       subject=mail.subject if mail else None,
                       received_at=mail.received_at if mail else None,
                       kind=read.kind, error=read.error)


@router.post("/rental-payments/scan")
async def scan_payment_mails(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Read the payment mails now (the ten-minute tick does it anyway)."""
    return await rental_payment_mail.ingest_pending(session)




# ── What needs doing ─────────────────────────────────────────────

#: A balance due within this many days counts as "due soon".
DUE_SOON_DAYS = 14


class TodoItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: overdue | due_soon | payout_late | check | unreadable_mail | unattached_payment
    kind: str
    tenant_id: int
    booking_id: Optional[int] = None
    label: str
    text: str
    amount: Optional[Decimal] = None
    currency: Optional[str] = None
    on: Optional[date] = None
    #: For a check-list item: its id (done / dismiss on it).
    review_id: Optional[int] = None
    mail_id: Optional[int] = None
    #: A payment without a booking: POST /rental-payments/{id}/attach.
    payment_id: Optional[int] = None


@router.get("/rental-payments/todo", response_model=list[TodoItem])
async def payments_todo(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What a person has to chase, in one list (the operator, walk-through
    2026-12-02: "offenen Zahlungen nachrennen" — and what the platforms owe):
    guest balances overdue or due soon, payouts later than expected, open
    check-list items, payment mails the ERP could not read, payments no
    booking was found for. Most urgent first."""
    from app.models.property import Property

    tenants = list(allowed_tenant_ids(perms))
    today = booking_bitcoin.local_today()
    items: list[TodoItem] = []
    rows = (await session.exec(
        select(Booking, Property)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id.in_(tenants),  # type: ignore[attr-defined]
               Booking.status.in_(["confirmed", "completed"]),  # type: ignore[attr-defined]
               Booking.check_out >= today - timedelta(days=60))
        .order_by(Booking.check_in)
    )).all()
    for booking, prop in rows:
        money = await rp.money_for(session, booking, today)
        label = f"#{booking.id} {booking.guest_name or 'Guest'} · {prop.name} · {booking.check_in:%d.%m.%Y}"
        currency, _t, _p = await booking_bitcoin.currency_of(session, booking)
        if money.status == rp.STATUS_OVERDUE and money.collection == rp.COLLECTION_PLATFORM:
            items.append(TodoItem(kind="payout_late", tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Payout expected but not in yet", amount=money.value,
                                  currency=currency, on=money.payout_expected_on))
        elif money.status == rp.STATUS_OVERDUE:
            items.append(TodoItem(kind="overdue", tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Balance overdue", amount=money.open,
                                  currency=currency, on=money.due_on))
        elif (money.status in (rp.STATUS_DEPOSIT_PAID, rp.STATUS_PAYMENT_DUE) and money.due_on
              and money.due_on <= today + timedelta(days=DUE_SOON_DAYS)):
            items.append(TodoItem(kind="due_soon", tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Balance due soon", amount=money.open,
                                  currency=currency, on=money.due_on))
    for r in (await session.exec(
        select(RentalPaymentReview).where(
            RentalPaymentReview.tenant_id.in_(tenants),  # type: ignore[attr-defined]
            RentalPaymentReview.status == "open",
        ).order_by(RentalPaymentReview.id)
    )).all():
        b = await session.get(Booking, r.booking_id) if r.booking_id else None
        items.append(TodoItem(
            kind="check", tenant_id=r.tenant_id, booking_id=r.booking_id, review_id=r.id,
            label=f"#{b.id} {b.guest_name or 'Guest'}" if b else "Payments", text=r.message,
        ))
    for read, mail in (await session.exec(
        select(RentalMailRead, Mail)
        .join(Mail, Mail.id == RentalMailRead.mail_id, isouter=True)  # type: ignore[arg-type]
        .where(RentalMailRead.tenant_id.in_(tenants),  # type: ignore[attr-defined]
               RentalMailRead.outcome == "unreadable",
               RentalMailRead.dismissed_at == None)  # noqa: E711
    )).all():
        items.append(TodoItem(
            kind="unreadable_mail", tenant_id=read.tenant_id, mail_id=read.mail_id,
            label=(mail.subject if mail else None) or "Payment mail",
            text=f"The ERP could not read it ({read.error or 'unknown form'}). Open the mail, enter the "
                 "payment on its booking under Payments, then set this aside.", review_id=read.id,
            on=mail.received_at.date() if mail else None,
        ))
    for p in await rp.unallocated(session, tenants):
        items.append(TodoItem(
            kind="unattached_payment", tenant_id=p.tenant_id, mail_id=p.mail_id, payment_id=p.id,
            label=f"{SOURCE_LABELS.get(p.source, p.source)} {p.external_id or ''}".strip(),
            text=f"No booking found for {p.booking_ref}" if p.booking_ref else "No booking found",
            amount=p.amount_gross, currency=p.currency, on=p.paid_on,
        ))
    order = {"overdue": 0, "payout_late": 1, "due_soon": 2, "check": 3,
             "unattached_payment": 4, "unreadable_mail": 5}
    items.sort(key=lambda i: (order[i.kind], i.on or date.max))
    return items
