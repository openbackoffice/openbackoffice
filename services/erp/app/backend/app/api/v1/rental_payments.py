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
  PATCH  /rental-payments/review/{id}     done / keep / apply the proposed value
  GET    /rental-payments/review/{id}/stays    stays a bank line could belong to
  POST   /rental-payments/review/{id}/assign   put a bank line on a stay
  PATCH  /rental-payments/mail-reads/{id} set an unreadable mail aside
  POST   /rental-payments/scan            read the payment mails now
  GET    /rental-payments/todo            what needs doing: overdue, due soon, payouts late, check list

Mounted behind the rentals module (GET = view, everything else = manage).
Cross-tenant like rentals, but only across the companies the caller holds:
every list filters on them, every by-id read checks them (404 otherwise).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable, Optional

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
from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.mail import Mail
from app.models.rental_payment import (
    SOURCE_EFT,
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
from app.services import booking_bitcoin, rental_bank_match, rental_doc_inbox, rental_payment_mail
from app.services import rental_payments as rp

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
    #: The line of the bank statement behind the tick: its day and amount. A
    #: tick without one was set by a person.
    bank_line_on: Optional[date] = None
    bank_line_amount: Optional[Decimal] = None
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
    #: The transfer that can take what is open as bank charges:
    #: PUT /rental-payments/{id}/bank-charges.
    charges_payment_id: Optional[int] = None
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


class BankChargesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: What the banks kept on the way; 0 takes it back.
    amount: Decimal = PydField(ge=0, max_digits=12, decimal_places=2)


class ReviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    booking_id: Optional[int]
    booking_label: Optional[str] = None
    payment_id: Optional[int]
    bank_transaction_id: Optional[int]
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
    #: done = handled elsewhere; keep (or dismiss) = it is right as it is, and
    #: the same question does not come back; apply = write the proposed value
    #: (value_differs, bank_amount_differs); reopen = back to open.
    action: str
    note: Optional[str] = PydField(default=None, max_length=500)



# ── Helpers ──────────────────────────────────────────────────────


async def _money_out(session: AsyncSession, booking: Booking) -> BookingMoneyOut:
    from app.models.booking_payment import BOOKING_PAYMENT_SETTLED, BookingPayment
    from app.models.invoice import Invoice

    money = await rp.money_for(session, booking, booking_bitcoin.local_today())
    charges = rp.charges_payment(money)
    currency, _t, _p = await booking_bitcoin.currency_of(session, booking)
    lines = []
    for line in money.lines:
        p, a = line.payment, line.allocation
        settled_ext = None
        if p.settled_by_payment_id:
            settled = await session.get(RentalPayment, p.settled_by_payment_id)
            settled_ext = settled.external_id if settled else None
        tx = await session.get(BankTransactionRaw, p.bank_transaction_id) if p.bank_transaction_id else None
        lines.append(PaymentLineOut(
            id=p.id, source=p.source, external_id=p.external_id, paid_on=p.paid_on, state=p.state,
            origin=p.origin, amount=a.amount, fee=a.fee, amount_gross=p.amount_gross,
            payment_fee=p.fee, amount_net=p.amount_net,
            counts_as_paid=p.source in rp.GUEST_MONEY_SOURCES or p.source in rp.PAYOUT_SOURCES,
            shared_with_booking_ids=line.shared_with,
            settled_by_payment_id=p.settled_by_payment_id, settled_by_external_id=settled_ext,
            reverses_payment_id=p.reverses_payment_id, mail_id=p.mail_id, note=p.note,
            bank_confirmed_at=p.bank_confirmed_at,
            bank_line_on=tx.date if tx else None, bank_line_amount=tx.amount if tx else None,
            editable=p.origin == "manual",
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
        link_sent_at=money.link_sent_at, open_reviews=money.open_reviews,
        charges_payment_id=charges.id if charges else None, payments=lines,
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
        if payment.bank_transaction_id is not None and changes["state"] != STATE_BANK_CONFIRMED:
            raise HTTPException(409, "The bank statement shows this payment, so its tick stays.")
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


@router.put("/rental-payments/{payment_id}/bank-charges", response_model=BookingMoneyOut)
async def set_bank_charges(
    payment_id: int,
    body: BankChargesIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The guest sent the full amount and banks on the way kept a part: book that
    part as a fee of this transfer, so nothing is open any more."""
    payment = await _require_payment(session, payment_id, perms)
    stays = (await session.exec(
        select(RentalPaymentAllocation.booking_id).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all()
    if payment.source != SOURCE_EFT or len(stays) != 1:
        raise HTTPException(409, "Bank charges belong to a transfer that pays one stay.")
    booking = await _require_booking(session, stays[0], perms)
    if body.amount > 0:
        if payment.state != STATE_BANK_CONFIRMED:
            raise HTTPException(409, "The bank has not confirmed this transfer yet, so what arrived is not known.")
        money = await rp.money_for(session, booking, booking_bitcoin.local_today())
        missing = (money.open or Decimal("0")) + Decimal(payment.fee or 0)
        if body.amount > missing:
            raise HTTPException(409, f"Only {missing:,.2f} is missing on this stay.")
        if body.amount > (money.value or Decimal("0")) * rp.MAX_CHARGES_SHARE:
            raise HTTPException(409, "That is too much for bank charges. The guest still owes it.")
    await rp.set_bank_charges(session, payment, body.amount)
    await session.commit()
    return await _money_out(session, booking)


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
    payment = await _unattached(session, payment_id, perms)
    mail = await session.get(Mail, payment.mail_id) if payment.mail_id else None
    said = " ".join((mail.body_text or mail.body_html or "").lower().split()) if mail else ""

    def named(b: Booking) -> bool:
        name = " ".join((b.guest_name or "").lower().split())
        return len(name) > 4 and name in said

    return await _stay_choices(session, payment.tenant_id, payment.paid_on, named)


async def _stay_choices(
    session: AsyncSession, tenant_id: int, day: date, named: Callable[[Booking], bool],
) -> list[StayChoice]:
    from app.models.property import Property

    rows = (await session.exec(
        select(Booking, Property.name)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id == tenant_id,
               Booking.check_out >= day - timedelta(days=90),
               Booking.check_in <= day + timedelta(days=400))
    )).all()

    def distance(b: Booking) -> int:
        if b.check_in <= day <= b.check_out:
            return 0
        return min(abs((b.check_in - day).days), abs((b.check_out - day).days))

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
    if payment.bank_transaction_id is not None:
        tx = await session.get(BankTransactionRaw, payment.bank_transaction_id)
        if tx is not None:  # the line is there to be explained again
            tx.status = "pending"
            session.add(tx)
    await session.flush()
    await session.delete(payment)
    await session.commit()


# ── Check list ───────────────────────────────────────────────────


def _may_see(review: RentalPaymentReview, perms: Permissions) -> bool:
    """A bank line nothing explains may be a salary or a loan: `rentals` is not
    enough to read it."""
    return review.kind != "bank_in_unknown" or perms.has("finance")


async def _require_review(session: AsyncSession, review_id: int, perms: Permissions) -> RentalPaymentReview:
    review = await session.get(RentalPaymentReview, review_id)
    if not review or not _may_see(review, perms):
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(review.tenant_id, perms)
    return review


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
        if not _may_see(r, perms):
            continue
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
    review = await _require_review(session, review_id, perms)
    if body.action not in ("done", "dismiss", "keep", "apply", "reopen"):
        raise HTTPException(422, "action must be done, keep, dismiss, apply or reopen")
    keep = body.action in ("dismiss", "keep")
    if review.kind == "bank_amount_differs" and (keep or body.action == "apply"):
        # Either way this line is this payment; the question is only which
        # figure stands.
        payment = await session.get(RentalPayment, review.payment_id) if review.payment_id else None
        tx = await session.get(BankTransactionRaw, review.bank_transaction_id) if review.bank_transaction_id else None
        if payment is None or tx is None:
            raise HTTPException(409, "The payment or the bank line is gone. Close this item instead.")
        if payment.bank_transaction_id not in (None, tx.id):
            raise HTTPException(409, "This payment is already proven by another bank line.")
        if keep:
            rental_bank_match.prove(session, payment, tx)
        else:
            await rental_bank_match.use_bank_amount(session, payment, tx)
    elif body.action == "apply":
        if review.kind != "value_differs" or review.proposed_value is None or not review.booking_id:
            raise HTTPException(422, "Only a different value can be applied")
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
        review.status = "dismissed" if keep else "done"
        review.resolved_at = datetime.utcnow()
        review.resolved_by_user_id = user.id
    review.resolution_note = body.note or (
        "Proposed value applied" if body.action == "apply" else
        "Kept as is" if keep else review.resolution_note
    )
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return ReviewOut(**review.model_dump(exclude={"dedupe_key", "resolved_by_user_id"}))


async def _bank_line(session: AsyncSession, review_id: int, perms: Permissions) -> tuple[RentalPaymentReview, BankTransactionRaw]:
    review = await _require_review(session, review_id, perms)
    tx = await session.get(BankTransactionRaw, review.bank_transaction_id) if review.bank_transaction_id else None
    if review.kind != "bank_in_unknown" or tx is None:
        raise HTTPException(422, "Only a bank line nothing explains can be assigned")
    if review.status != "open" or tx.status == "matched":
        raise HTTPException(409, "This bank line is already settled")
    return review, tx


@router.get("/rental-payments/review/{review_id}/stays", response_model=list[StayChoice])
async def stays_for_bank_line(
    review_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The bookings a bank line could belong to, a guest it names first."""
    _review, tx = await _bank_line(session, review_id, perms)
    return await _stay_choices(session, tx.tenant_id, tx.date,
                               lambda b: rental_bank_match.names_guest(tx.counterparty, b.guest_name))


@router.post("/rental-payments/review/{review_id}/assign", response_model=BookingMoneyOut)
async def assign_bank_line(
    review_id: int,
    body: AttachIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """This money is for that stay: the line becomes its payment, proven."""
    review, tx = await _bank_line(session, review_id, perms)
    booking = await _require_booking(session, body.booking_id, perms)
    from app.models.property import Property

    prop = await session.get(Property, booking.property_id)
    if prop is None or prop.tenant_id != tx.tenant_id:
        raise HTTPException(422, "That booking belongs to another company")
    payment = await rental_bank_match.assign(session, tx, booking, user.id)
    review.status, review.resolved_at, review.resolved_by_user_id = "done", datetime.utcnow(), user.id
    review.payment_id, review.booking_id = payment.id, booking.id
    review.resolution_note = f"Assigned to #{booking.id}"
    session.add(review)
    await session.commit()
    return await _money_out(session, booking)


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

#: What is due, or a payout expected, within this many days is listed as waiting.
DUE_SOON_DAYS = 14


class TodoItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: overdue | payout_late | check | unreadable_mail | unattached_payment | inbox_file
    #: (a person has to act), and due_soon | payout_expected (`waiting`)
    kind: str
    #: Nothing to do yet: the money is not due, or no document covers the day.
    waiting: bool = False
    tenant_id: int
    booking_id: Optional[int] = None
    label: str
    text: str
    amount: Optional[Decimal] = None
    currency: Optional[str] = None
    on: Optional[date] = None
    #: For a check-list item: its id, what it is about, and the value "apply"
    #: would write.
    review_id: Optional[int] = None
    check_kind: Optional[str] = None
    proposed_value: Optional[Decimal] = None
    mail_id: Optional[int] = None
    #: A payment without a booking: POST /rental-payments/{id}/attach.
    payment_id: Optional[int] = None
    #: A balance that may be bank charges: PUT /rental-payments/{id}/bank-charges.
    charges_payment_id: Optional[int] = None
    #: A file in the accounting folder's inbox: POST /rental-documents/inbox/{id}.
    inbox_file_id: Optional[int] = None


@router.get("/rental-payments/todo", response_model=list[TodoItem])
async def payments_todo(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What a person has to chase, in one list (the operator, walk-through
    2026-12-02: "offenen Zahlungen nachrennen" — and what the platforms owe):
    guest balances overdue, payouts a document proves late, open check-list
    items, payment mails the ERP could not read, payments no booking was found
    for. Most urgent first, and after them what only waits for its day."""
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
        transfer = rp.charges_payment(money)
        charges = transfer.id if transfer else None
        if money.status == rp.STATUS_OVERDUE and money.collection == rp.COLLECTION_PLATFORM:
            items.append(TodoItem(kind="payout_late", tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Payout is late: the documents of its days do not show it", amount=money.value,
                                  currency=currency, on=money.payout_expected_on))
        elif money.status == rp.STATUS_OVERDUE:
            items.append(TodoItem(kind="overdue", tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Balance overdue", amount=money.open,
                                  currency=currency, on=money.due_on, charges_payment_id=charges))
        elif (money.status in (rp.STATUS_DEPOSIT_PAID, rp.STATUS_PAYMENT_DUE) and money.due_on
              and money.due_on <= today + timedelta(days=DUE_SOON_DAYS)):
            items.append(TodoItem(kind="due_soon", waiting=True, tenant_id=prop.tenant_id, booking_id=booking.id,
                                  label=label, text="Balance due", amount=money.open,
                                  currency=currency, on=money.due_on, charges_payment_id=charges))
        elif (money.status == rp.STATUS_PAYOUT_EXPECTED and money.payout_expected_on
              and money.payout_expected_on <= today + timedelta(days=DUE_SOON_DAYS)):
            items.append(TodoItem(kind="payout_expected", waiting=True, tenant_id=prop.tenant_id,
                                  booking_id=booking.id, label=label, text="Payout expected", amount=money.value,
                                  currency=currency, on=money.payout_expected_on))
    hidden: dict[int, int] = {}
    for r in (await session.exec(
        select(RentalPaymentReview).where(
            RentalPaymentReview.tenant_id.in_(tenants),  # type: ignore[attr-defined]
            RentalPaymentReview.status == "open",
        ).order_by(RentalPaymentReview.id)
    )).all():
        if not _may_see(r, perms):
            hidden[r.tenant_id] = hidden.get(r.tenant_id, 0) + 1
            continue
        b = await session.get(Booking, r.booking_id) if r.booking_id else None
        items.append(TodoItem(
            kind="check", tenant_id=r.tenant_id, booking_id=r.booking_id, review_id=r.id,
            label=f"#{b.id} {b.guest_name or 'Guest'}" if b else
                  "Bank account" if r.origin == "bank" else "Payments",
            text=r.message, check_kind=r.kind, proposed_value=r.proposed_value,
        ))
    for tenant_id, n in hidden.items():
        items.append(TodoItem(
            kind="check", tenant_id=tenant_id, label="Bank account", check_kind="bank_in_unknown",
            text=f"{n} bank {'line needs' if n == 1 else 'lines need'} somebody with access to Finance",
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
    for f in await rental_doc_inbox.waiting_for_a_person(session, tenants):
        items.append(TodoItem(
            kind="inbox_file", tenant_id=f.tenant_id, inbox_file_id=f.id, label=f.file_name,
            text=f"{f.error or rental_doc_inbox.NOT_RECOGNISED} It lies in the inbox of the accounting folder.",
            on=f.first_seen_at.date(),
        ))
    order = {"overdue": 0, "payout_late": 1, "check": 2, "inbox_file": 3, "unattached_payment": 4,
             "unreadable_mail": 5}
    items.sort(key=lambda i: (i.waiting, order.get(i.kind, 0), i.on or date.max))
    return items
