"""The guest's Bitcoin pay page for a stay — UNAUTHENTICATED routes (GS-BTC).

`/pay/{token}` in the SPA reads these three endpoints. THE TOKEN IS THE
IDENTITY: no user, no session. Unlike the receipt link next door this one
WRITES — it opens BTCPay invoices — so it carries the SEC-E-03 lessons from the
kiosk, all of them:

* **The amount never comes from the request.** No endpoint takes an amount, a
  currency or a percentage; everything is read from the booking. A query
  string or a body field is refused by the schemas (`extra="forbid"`) and
  ignored by the GETs, which declare no parameters.
* **Token per booking, 256 bits, only its hash stored, with an expiry** — the
  arrival day — and revocable from the booking ("New link").
* **One opaque 404** for unknown, revoked, expired, cancelled.
* **Per-IP rate limit** on every route, plus a per-link cap on invoices per
  hour (`booking_pay_invoices_per_hour`), so a leaked link cannot fill the
  BTCPay store.
* **Listed** in docs/tunnel-und-externer-zugriff.md and measured from outside
  by bf2-host-audit.sh (unknown token → this 404, i.e. the app answered).

What the response leaves out although it sits one join away: the guest's
e-mail and phone, the booking id, the NightsBridge id, the tenant id. The
holder sees the guest's NAME, the unit, the dates and the amounts — what is on
the mail they were sent. The name was added in the operator’s Durchspiel round
(2026-10-09: "Hier müsste noch der Name der buchenden Person drauf"): a guest
paying for a group must see that this is their booking, and the name is on the
confirmation mail the link travels in anyway.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink, BookingPayment
from app.services import bitcoin_pricing, booking_bitcoin

router = APIRouter(prefix="/pay", tags=["pay-public"])

# The page polls every three seconds while the guest pays (20 a minute), and a
# reload or a second device should not lock them out.
rate_limit = FixedWindowRateLimiter(
    max_requests=60,
    window_seconds=60,
    message="Too many requests. Please wait a minute and try again",
)
# Opening an invoice costs BTCPay a Lightning invoice and an address.
invoice_rate_limit = FixedWindowRateLimiter(
    max_requests=6,
    window_seconds=60,
    message="Too many payment attempts. Please wait a minute and try again",
)

NOT_FOUND = "Payment link not found"


class PublicInvoiceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_uri: Optional[str]
    bolt11: Optional[str]
    onchain_address: Optional[str]
    amount_btc: Optional[Decimal]
    amount_sats: Optional[int]
    expires_at: Optional[datetime]
    #: Seconds left, computed by the server: the guest's phone clock is not ours.
    seconds_left: Optional[int]
    lightning: bool


class PublicPayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_name: str
    #: The name on the booking (Durchspiel 2026-10-09). None if not captured.
    guest_name: Optional[str]
    unit_name: str
    check_in: date
    check_out: date
    currency: str
    #: open | awaiting_payment | confirming | paid | nothing_due
    stage: str
    #: Card / EFT price of what is open.
    open_amount: Decimal
    bitcoin_amount: Decimal
    discount_amount: Decimal
    discount_label: Optional[str]
    #: False above the Lightning limit: the page then says "on-chain only".
    lightning: bool
    #: The last day the link works (N days from making it, never past arrival).
    valid_until: date
    paid_amount: Decimal
    paid_at: Optional[datetime]
    invoice: Optional[PublicInvoiceOut]
    available: bool


async def _resolve(session: AsyncSession, token: str) -> tuple[BookingPayLink, Booking]:
    found = await booking_bitcoin.resolve(session, token)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    return found


def _invoice_out(payment: Optional[BookingPayment]) -> Optional[PublicInvoiceOut]:
    if payment is None or payment.invoice_id is None:
        return None
    left = None
    if payment.expires_at is not None:
        left = max(0, int((payment.expires_at - datetime.utcnow()).total_seconds()))
    return PublicInvoiceOut(
        payment_uri=payment.payment_uri,
        bolt11=payment.bolt11,
        onchain_address=payment.onchain_address,
        amount_btc=payment.amount_btc,
        amount_sats=payment.amount_sats,
        expires_at=payment.expires_at,
        seconds_left=left,
        lightning="BTC-LN" in (payment.methods or ""),
    )


async def _out(session: AsyncSession, link: BookingPayLink, booking: Booking) -> PublicPayOut:
    st = await booking_bitcoin.state(session, booking)
    _currency, tenant, prop = await booking_bitcoin.currency_of(session, booking)
    link.last_opened_at = datetime.utcnow()
    booking_bitcoin.mark_shared(session, link)  # whoever opens it has it
    session.add(link)
    await session.commit()
    return PublicPayOut(
        company_name=(tenant.legal_name or tenant.display_name) if tenant else "",
        guest_name=booking.guest_name,
        unit_name=prop.name if prop else "",
        check_in=booking.check_in,
        check_out=booking.check_out,
        currency=st.currency,
        stage=st.stage,
        open_amount=st.open_amount,
        bitcoin_amount=st.price.amount,
        discount_amount=st.price.discount,
        discount_label=bitcoin_pricing.label(st.price.percent) if st.price.has_discount else None,
        lightning=st.lightning,
        valid_until=booking_bitcoin.valid_until(booking, link, await booking_bitcoin.link_valid_days(session)),
        paid_amount=st.paid_amount,
        paid_at=st.last_paid_at,
        invoice=_invoice_out(st.payment) if st.stage in (
            booking_bitcoin.STAGE_AWAITING, booking_bitcoin.STAGE_CONFIRMING
        ) else None,
        available=booking_bitcoin.bitcoin_available() is None,
    )


@router.get("/{token}", response_model=PublicPayOut, dependencies=[Depends(rate_limit)])
async def public_pay(token: str, session: AsyncSession = Depends(get_session)):
    link, booking = await _resolve(session, token)
    return await _out(session, link, booking)


@router.get("/{token}/status", response_model=PublicPayOut, dependencies=[Depends(rate_limit)])
async def public_pay_status(token: str, session: AsyncSession = Depends(get_session)):
    """Same as the page, after asking BTCPay about the running invoice."""
    link, booking = await _resolve(session, token)
    current = await booking_bitcoin.current_payment(session, booking.id)
    if current is not None:
        await booking_bitcoin.refresh(session, current.id)
        booking = await session.get(Booking, booking.id)
    return await _out(session, link, booking)


@router.post(
    "/{token}/invoice",
    response_model=PublicPayOut,
    dependencies=[Depends(rate_limit), Depends(invoice_rate_limit)],
)
async def public_pay_open_invoice(token: str, session: AsyncSession = Depends(get_session)):
    """Open (or return the running) BTCPay invoice for the open amount. No body:
    there is nothing a guest could tell this endpoint that it would believe."""
    link, booking = await _resolve(session, token)
    try:
        await booking_bitcoin.open_invoice(session, link, booking)
    except booking_bitcoin.PayUnavailable as exc:
        raise HTTPException(503, str(exc))
    except booking_bitcoin.PayRefused as exc:
        raise HTTPException(409, str(exc))
    found = await booking_bitcoin.resolve(session, token)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    return await _out(session, *found)
