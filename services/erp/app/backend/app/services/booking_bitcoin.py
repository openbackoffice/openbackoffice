"""A stay paid in Bitcoin, from link to settled (GS-BTC, 2026-10-08).

The guest gets a link `/pay/{token}` — in the confirmation mail, the one-week
mail or by WhatsApp from the copy button on the booking. The page shows the open
amount at card/EFT price and the Bitcoin price next to it; one click opens a
BTCPay invoice for the Bitcoin price, and the page polls until it is paid.

Why this shape, and not BTCPay on the internet or a button on the website: see
docs/konzept-gs-btc.md (way A). The short form — BTCPay stays in the LAN, the
website holds no credential, and the amount comes from the booking, never from
the URL, so a forwarded or edited link cannot change what is asked for.

── What is open ─────────────────────────────────────────────────────────────

    open = booking_value − paid by the guest − Σ list_amount of settled payments

"Paid by the guest" (until RENT-FIN-1 the field `amount_prepaid`) is now
derived from the payment rows: the PayBridge card payments, EFTs and refunds,
or everything on a stay the platform collects (rental_payments.paid_by_guest).
No booking value → no link: there is nothing to ask for.

── The token ────────────────────────────────────────────────────────────────

Derived, not stored: HMAC-SHA256(secret_key, "booking-pay:<link id>:<nonce>"),
base64url, 256 bits. The table keeps only its sha256 for the lookup (the
receipt-link rule), yet the same link can be shown again in the next mail —
which a random token whose plaintext is thrown away could not. "New link" on
the booking revokes the row; rotating SECRET_KEY invalidates every link, the
same as every session.

Valid for `bitcoin_link_valid_days` from the day the link was made (GS-2,
the operator 2026-10-09: "sie müssen ja im Voraus bezahlen", 14 on the bot), and
never past the end of the ARRIVAL day in the installation's time zone (GS-BTC:
at check-in we make sure in person that it is paid). Without the instance value
the arrival day alone is the limit. Only while the booking is confirmed. Every
failure is the same 404.

A link that ran out unpaid does NOT cancel the stay. The bell says so
(`expired_unpaid`, notifications_feed) and a person decides: cancel and free
the calendar, or "New link", which starts a fresh window (D32: the system
reminds, a human acts).

── When a link is made (BTC-PHANTOM-1, 2026-10-24) ──────────────────────────

Only when it is about to reach the guest: a mail whose template carries
{{bitcoin_pay_url}} or {{bitcoin_offer}} is sent (`prepare_link`), the text is
copied for the chat, or a person presses the button on the booking. The status
screen and the preview make nothing; they show `SAMPLE_LINK` in its place.
Until then every render made one and committed it, so ordinary platform stays
that never saw a Bitcoin mail rang "expired, unpaid" 14 days later, with the
advice to cancel them (#33, #47, #48 on the bot).

`shared_at` records that it went out, and only such a link rings the bell. A
link that never went out and has run out is replaced by the next mail that
needs one: the guest never had its window, so a fresh one hands out nothing
behind the team's back.

── The money ────────────────────────────────────────────────────────────────

`apply_snapshot` is the only function that moves `BookingPayment.status`, with
the till's mapping (services/pos_bitcoin.py) minus the parts that only a sale
has (a void, a receipt):

    New / Processing                       pending
    Settled                                settled
    Expired + PaidLate, all payments in    settled   (flag paid_after_expiry)
    Expired + None                         failed    (watched until monitoring ends)
    Expired + PaidPartial                  failed    + flag partial_payment (refund)
    Invalid                                failed

Failed is not final (D2, "Zahlung gewinnt"): money that arrives on an expired
invoice still settles it. Settled is final.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_lib
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.config import settings
from app.core.security import hash_reset_token
from app.models.booking import Booking
from app.models.booking_payment import (
    BOOKING_PAYMENT_FAILED,
    BOOKING_PAYMENT_PENDING,
    BOOKING_PAYMENT_SETTLED,
    BookingPayLink,
    BookingPayment,
)
from app.models.property import Property
from app.models.sale_payment import (
    FLAG_MARKED_IN_BTCPAY,
    FLAG_OVERPAID,
    FLAG_PAID_AFTER_EXPIRY,
    FLAG_PARTIAL_PAYMENT,
    PROVIDER_BTCPAY,
)
from app.models.tenant import Tenant
from app.services import (
    bitcoin_pricing, btcpay, connection_settings, instance_arming, instance_values, pos_bitcoin,
)

logger = logging.getLogger(__name__)

#: Same rule as the till: two tabs polling must not become four reads a second.
MIN_REFRESH_SECONDS = 1.5

STAGE_NOTHING_DUE = "nothing_due"
STAGE_OPEN = "open"            # amount due, no invoice running
STAGE_AWAITING = "awaiting_payment"
STAGE_CONFIRMING = "confirming"
STAGE_PAID = "paid"


class PayRefused(Exception):
    """The page cannot open an invoice now; the message is for the guest."""


class PayUnavailable(PayRefused):
    """Bitcoin is not set up or BTCPay does not answer."""


# ── Token ────────────────────────────────────────────────────────────────────

def token_for(link: BookingPayLink) -> str:
    mac = hmac.new(
        settings.secret_key.encode(),
        f"booking-pay:{link.id}:{link.nonce}".encode(),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def public_url(link: BookingPayLink) -> str:
    """Canonical external address, like receipt links: the guest is on mobile
    data, and a link built from the request host would carry the LAN name."""
    return f"{settings.frontend_base_url}/pay/{token_for(link)}"


def local_today() -> date:
    return datetime.now(regional.current().tz).date()


def _local_date(moment: datetime) -> date:
    """A stored naive-UTC timestamp as the installation's calendar day."""
    return moment.replace(tzinfo=timezone.utc).astimezone(regional.current().tz).date()


#: Upper bound for `bitcoin_link_valid_days`: a typo like 1400 must not read as
#: four years. A value outside 1..MAX_VALID_DAYS is refused on write.
MAX_VALID_DAYS = 365


def parse_valid_days(raw: str) -> Optional[int]:
    """The stored text as whole days; None = no day limit (empty or unreadable)."""
    try:
        value = int((raw or "").strip())
    except ValueError:
        return None
    return value if 0 < value <= MAX_VALID_DAYS else None


async def link_valid_days(session: AsyncSession) -> Optional[int]:
    return parse_valid_days(await instance_values.get(session, instance_values.BITCOIN_LINK_VALID_DAYS))


def valid_until(
    booking: Booking,
    link: Optional[BookingPayLink] = None,
    days: Optional[int] = None,
    today: Optional[date] = None,
) -> date:
    """The last day a link opens: `days` after the day it was made, but never
    after the arrival day. Without a link, the window a link made today gets."""
    last = booking.check_in
    if days:
        start = _local_date(link.created_at) if link is not None else (today or local_today())
        last = min(last, start + timedelta(days=days))
    return last


def _link_usable(booking: Booking, today: Optional[date] = None) -> bool:
    """May this booking have a live link at all: confirmed, arrival not past."""
    return booking.status == "confirmed" and (today or local_today()) <= booking.check_in


def link_alive(
    booking: Booking, link: BookingPayLink, days: Optional[int], today: Optional[date] = None
) -> bool:
    today = today or local_today()
    return _link_usable(booking, today) and today <= valid_until(booking, link, days)


async def active_link(session: AsyncSession, booking_id: int) -> Optional[BookingPayLink]:
    return (
        await session.exec(
            select(BookingPayLink)
            .where(BookingPayLink.booking_id == booking_id, BookingPayLink.revoked_at.is_(None))
            .order_by(BookingPayLink.id.desc())
        )
    ).first()


async def _create_link(
    session: AsyncSession, booking: Booking, tenant_id: int, user_id: Optional[int]
) -> BookingPayLink:
    now = datetime.utcnow()
    link = BookingPayLink(
        tenant_id=tenant_id,
        booking_id=booking.id,
        nonce=secrets.token_hex(8),
        # Placeholder until the id exists: the token is derived from it.
        token_hash=f"pending-{secrets.token_hex(16)}",
        created_at=now,
        created_by_user_id=user_id,
        # A person makes a link to hand it out (the copy button, WhatsApp).
        shared_at=now if user_id is not None else None,
    )
    session.add(link)
    await session.flush()
    link.token_hash = hash_reset_token(token_for(link))
    session.add(link)
    await session.flush()
    return link


def mark_shared(session: AsyncSession, link: BookingPayLink) -> None:
    """The link went to the guest. The first time counts; caller commits."""
    if link.shared_at is None:
        link.shared_at = datetime.utcnow()
        session.add(link)


async def ensure_link(
    session: AsyncSession, booking: Booking, tenant_id: int, user_id: int
) -> BookingPayLink:
    """A person asked for the booking's link on the booking card: the current
    one, else a new one. Either way it is now handed out. Commits."""
    link = await active_link(session, booking.id)
    if link is None:
        link = await _create_link(session, booking, tenant_id, user_id)
    mark_shared(session, link)
    await session.commit()
    return link


async def prepare_link(session: AsyncSession, booking: Booking, tenant_id: int) -> Optional[BookingPayLink]:
    """The link a guest message is about to carry, made now if it has to be.
    None when the message gets no link (the same rules as `placeholder_values`).
    Commits when it makes one, so the token in the sent mail exists afterwards
    whatever the send does next. The caller marks it shared once it went out.

    Called ONLY where the text goes to the guest (send, chat copy) and only for
    a template that uses a link placeholder, see the module docstring."""
    if not _link_usable(booking) or bitcoin_available():
        return None
    if not await open_amount(session, booking):
        return None
    link = await active_link(session, booking.id)
    if link is not None and link_alive(booking, link, await link_valid_days(session)):
        return link
    if link is not None and link.shared_at is not None:
        return None  # the guest had it and it ran out: "New link" is a person's call (GS-2)
    if link is not None:
        link = await renew_link(session, booking, tenant_id, None)
    else:
        link = await _create_link(session, booking, tenant_id, None)
    await session.commit()
    return link


async def renew_link(
    session: AsyncSession, booking: Booking, tenant_id: int, user_id: Optional[int]
) -> BookingPayLink:
    """'New link': the old one is dead from now on. Caller commits. `user_id`
    None only from `prepare_link`, for a link that never went out."""
    now = datetime.utcnow()
    for old in (
        await session.exec(
            select(BookingPayLink).where(
                BookingPayLink.booking_id == booking.id, BookingPayLink.revoked_at.is_(None)
            )
        )
    ).all():
        old.revoked_at = now
        session.add(old)
    return await _create_link(session, booking, tenant_id, user_id)


async def resolve(session: AsyncSession, token: str) -> Optional[tuple[BookingPayLink, Booking]]:
    """Token → (link, booking), or None for every kind of failure."""
    if not token or len(token) > 100:
        return None
    link = (
        await session.exec(select(BookingPayLink).where(BookingPayLink.token_hash == hash_reset_token(token)))
    ).first()
    if link is None or link.revoked_at is not None:
        return None
    booking = await session.get(Booking, link.booking_id)
    if booking is None or not link_alive(booking, link, await link_valid_days(session)):
        return None
    return link, booking


# ── Amounts ──────────────────────────────────────────────────────────────────

async def settled_list_amount(session: AsyncSession, booking_id: int) -> Decimal:
    total = (
        await session.exec(
            select(func.coalesce(func.sum(BookingPayment.list_amount), 0)).where(
                BookingPayment.booking_id == booking_id,
                BookingPayment.status == BOOKING_PAYMENT_SETTLED,
            )
        )
    ).one()
    return Decimal(total or 0)


async def settled_discount(session: AsyncSession, booking_id: int) -> Decimal:
    """What Bitcoin knocked off this stay — the ledger income is lower by it."""
    total = (
        await session.exec(
            select(func.coalesce(func.sum(BookingPayment.discount_amount), 0)).where(
                BookingPayment.booking_id == booking_id,
                BookingPayment.status == BOOKING_PAYMENT_SETTLED,
            )
        )
    ).one()
    return Decimal(total or 0)


async def open_amount(session: AsyncSession, booking: Booking) -> Optional[Decimal]:
    """None without a booking value; never below zero."""
    if booking.booking_value is None or booking.booking_value <= 0:
        return None
    # RENT-FIN-1: what the guest paid outside BTCPay comes from the payment
    # rows (card, EFT, refunds; a platform-collected stay counts as paid).
    from app.services import rental_payments
    paid = await rental_payments.paid_by_guest(session, booking) + await settled_list_amount(session, booking.id)
    return max(Decimal("0.00"), (Decimal(booking.booking_value) - paid).quantize(bitcoin_pricing.CENT))


async def currency_of(session: AsyncSession, booking: Booking) -> tuple[str, Optional[Tenant], Optional[Property]]:
    prop = await session.get(Property, booking.property_id)
    tenant = await session.get(Tenant, prop.tenant_id) if prop else None
    currency = regional.effective_currency(tenant) if tenant else regional.current().currency
    return currency, tenant, prop


def bitcoin_available() -> Optional[str]:
    """None when an invoice could be opened, else the reason (for the team)."""
    return pos_bitcoin.configuration_problem()


# ── The one function that moves the status ───────────────────────────────────

def apply_snapshot(
    payment: BookingPayment, snap: btcpay.InvoiceSnapshot, now: Optional[datetime] = None
) -> Optional[str]:
    """Apply what BTCPay says. Returns "settled", "failed" or None. Pure.

    INV-BTC-1 calls this for `InvoiceBitcoinPayment` too: same column names,
    same three status words, so there is one mapping and not two."""
    now = now or datetime.utcnow()
    s, extra = snap.status, snap.additional_status or "None"
    payment.remote_status = s
    payment.remote_additional_status = extra
    payment.last_checked_at = now
    payment.last_error = None
    payment.expires_at = snap.expires_at or payment.expires_at
    payment.monitoring_expires_at = snap.monitoring_expires_at or payment.monitoring_expires_at
    payment.remote_payments = pos_bitcoin.merge_payments(payment.remote_payments, snap.payment_records)
    payment.updated_at = now

    if payment.status == BOOKING_PAYMENT_SETTLED:
        return None

    paid = s == "Settled" or (
        s == "Expired" and extra == "PaidLate" and pos_bitcoin._all_payments_settled(snap)
    )
    if paid:
        if payment.status == BOOKING_PAYMENT_FAILED or s == "Expired":
            flag = FLAG_PAID_AFTER_EXPIRY
        elif extra == "PaidOver":
            flag = FLAG_OVERPAID
        elif extra == "Marked":
            flag = FLAG_MARKED_IN_BTCPAY
        else:
            flag = None
        payment.status = BOOKING_PAYMENT_SETTLED
        payment.settled_at = now
        payment.flag = flag or payment.flag
        return "settled"

    if payment.status == BOOKING_PAYMENT_FAILED:
        if extra == "PaidPartial" and payment.flag is None:
            payment.flag = FLAG_PARTIAL_PAYMENT
        return None

    if s == "Expired" and extra == "PaidLate":
        return None
    if s == "Expired":
        if extra == "PaidPartial":
            payment.flag = FLAG_PARTIAL_PAYMENT
        payment.status = BOOKING_PAYMENT_FAILED
        return "failed"
    if s == "Invalid":
        payment.status = BOOKING_PAYMENT_FAILED
        return "failed"
    return None


def _confirming(payment: BookingPayment) -> bool:
    return payment.remote_status == "Processing" or (
        payment.remote_status == "Expired" and payment.remote_additional_status == "PaidLate"
    )


def is_open(payment: BookingPayment, now: Optional[datetime] = None) -> bool:
    if payment.invoice_id is None:
        return False
    if payment.status == BOOKING_PAYMENT_PENDING:
        return True
    if payment.status == BOOKING_PAYMENT_FAILED:
        now = now or datetime.utcnow()
        return payment.monitoring_expires_at is not None and now < payment.monitoring_expires_at
    return False


async def _settle_effects(session: AsyncSession, payment: BookingPayment) -> None:
    """A settled payment lowers the stay's ledger income by its discount."""
    from app.services import property_finance

    booking = await session.get(Booking, payment.booking_id)
    prop = await session.get(Property, booking.property_id) if booking else None
    if booking and prop:
        await property_finance.recalc_derived_entries(session, booking, prop)


async def _locked(session: AsyncSession, payment_id: int) -> BookingPayment:
    return (
        await session.exec(
            select(BookingPayment).where(BookingPayment.id == payment_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()


async def refresh(
    session: AsyncSession, payment_id: int, *, force: bool = False, raise_unreachable: bool = False
) -> BookingPayment:
    """Ask BTCPay about one invoice and apply the answer. An unreachable BTCPay
    is recorded and is never evidence either way."""
    payment = await _locked(session, payment_id)
    now = datetime.utcnow()
    recent = (
        payment.last_checked_at is not None
        and (now - payment.last_checked_at).total_seconds() < MIN_REFRESH_SECONDS
    )
    if not is_open(payment, now) or (recent and not force):
        await session.commit()
        return payment
    invoice_id = payment.invoice_id
    await session.commit()  # no lock across the network call

    try:
        snap = await btcpay.get_invoice(invoice_id)
    except (btcpay.BTCPayError, instance_arming.InstanceNotArmed) as exc:
        payment = await _locked(session, payment_id)
        payment.last_error = str(exc)
        payment.updated_at = datetime.utcnow()
        session.add(payment)
        await session.commit()
        if raise_unreachable and isinstance(exc, btcpay.BTCPayUnreachable):
            raise
        return payment

    payment = await _locked(session, payment_id)
    transition = apply_snapshot(payment, snap)
    session.add(payment)
    if transition == "settled":
        await _settle_effects(session, payment)
    await session.commit()
    if transition:
        logger.info("Booking %s: Bitcoin payment %s (%s/%s)", payment.booking_id, transition,
                    snap.status, snap.additional_status)
    return payment


# ── Opening an invoice from the pay page ─────────────────────────────────────

async def current_payment(session: AsyncSession, booking_id: int) -> Optional[BookingPayment]:
    """The newest invoice that still matters to the page: pending, or failed
    while a late payment is confirming."""
    rows = (
        await session.exec(
            select(BookingPayment)
            .where(BookingPayment.booking_id == booking_id, BookingPayment.invoice_id.is_not(None))
            .order_by(BookingPayment.id.desc())
        )
    ).all()
    for p in rows:
        if p.status == BOOKING_PAYMENT_PENDING or (p.status == BOOKING_PAYMENT_FAILED and _confirming(p)):
            return p
    return None


def order_id_for(booking: Booking, payment_id: int) -> str:
    """What BTCPay's invoice list is searched by. The NightsBridge id when
    there is one (it is what the team sees in NightsBridge), plus the row so
    two invoices of one stay differ; prefixed outside production like the
    till's dev invoices, because dev and production share the store."""
    base = f"{booking.platform_ref or f'BOOKING-{booking.id}'}-{payment_id}"
    if settings.is_production:
        return base
    return f"{settings.environment.upper()}-{base}"


def invoice_metadata(booking: Booking, prop: Optional[Property]) -> dict:
    """What BTCPay shows on the invoice (the operator, Durchspiel 2026-10-09: "Name
    der Gäste müssen auf die Invoice"). `buyerName` and `itemDesc` are BTCPay's
    own metadata fields, listed in its invoice view; nothing here is a secret
    the store would not already need to match the payment to a stay."""
    unit = prop.name if prop else "Stay"
    meta: dict = {
        "bookingId": booking.id,
        "itemDesc": (
            f"{unit}, {booking.check_in.strftime('%d.%m.%Y')} → "
            f"{booking.check_out.strftime('%d.%m.%Y')}"
        ),
    }
    if booking.guest_name:
        meta["buyerName"] = booking.guest_name
    return meta


async def open_invoice(session: AsyncSession, link: BookingPayLink, booking: Booking) -> BookingPayment:
    """The guest clicked "Pay with Bitcoin". Returns the invoice to show."""
    problem = bitcoin_available()
    if problem:
        logger.warning("Booking %s: pay page cannot open an invoice: %s", booking.id, problem)
        raise PayUnavailable("Bitcoin payment is not available right now. Please contact us.")

    # One click at a time per link: the link row is the lock.
    locked_link = (
        await session.exec(
            select(BookingPayLink).where(BookingPayLink.id == link.id).with_for_update()
        )
    ).one()

    existing = await current_payment(session, booking.id)
    now = datetime.utcnow()
    if existing is not None and (
        existing.status == BOOKING_PAYMENT_FAILED
        or existing.expires_at is None or existing.expires_at > now + timedelta(seconds=60)
    ):
        await session.commit()
        return existing

    since = now - timedelta(hours=1)
    recent = (
        await session.exec(
            select(func.count()).select_from(BookingPayment).where(
                BookingPayment.link_id == locked_link.id, BookingPayment.created_at > since
            )
        )
    ).one()
    if int(recent) >= settings.booking_pay_invoices_per_hour:
        await session.commit()
        raise PayRefused("Too many payment attempts. Please wait a while and try again.")

    due = await open_amount(session, booking)
    if not due:
        await session.commit()
        raise PayRefused("There is nothing to pay on this booking.")
    currency, _tenant, prop = await currency_of(session, booking)
    quote = await bitcoin_pricing.price_for(session, due)
    methods = bitcoin_pricing.methods_for(quote.amount, await bitcoin_pricing.lightning_max(session))

    payment = BookingPayment(
        tenant_id=locked_link.tenant_id,
        booking_id=booking.id,
        link_id=locked_link.id,
        provider=PROVIDER_BTCPAY,
        currency=currency,
        list_amount=quote.list_amount,
        discount_percent=quote.percent,
        discount_amount=quote.discount,
        amount=quote.amount,
        methods=",".join(methods),
    )
    session.add(payment)
    await session.flush()
    order_id = order_id_for(booking, payment.id)
    try:
        snap = await btcpay.create_invoice(
            amount=quote.amount, currency=currency, order_id=order_id,
            metadata=invoice_metadata(booking, prop), payment_methods=methods,
        )
    except (btcpay.BTCPayError, instance_arming.InstanceNotArmed) as exc:
        payment.status = BOOKING_PAYMENT_FAILED
        payment.last_error = str(exc)
        session.add(payment)
        await session.commit()
        logger.warning("Booking %s: BTCPay invoice not created: %s", booking.id, exc)
        raise PayUnavailable("Bitcoin payment is not available right now. Please try again later.") from exc

    payment.invoice_id = snap.id
    payment.amount_btc = snap.amount_btc
    payment.amount_sats = snap.amount_sats
    payment.payment_uri = snap.payment_uri
    payment.bolt11 = snap.bolt11
    payment.onchain_address = snap.onchain_address
    apply_snapshot(payment, snap)
    session.add(payment)
    await session.commit()
    return payment


# ── What the page and the booking card show ──────────────────────────────────

@dataclass
class PayState:
    stage: str
    currency: str
    open_amount: Decimal
    price: bitcoin_pricing.BitcoinPrice
    lightning: bool
    payment: Optional[BookingPayment]
    paid_amount: Decimal          # Σ list_amount settled by Bitcoin
    last_paid_at: Optional[datetime]


async def state(session: AsyncSession, booking: Booking) -> PayState:
    currency, _t, _p = await currency_of(session, booking)
    due = await open_amount(session, booking) or Decimal("0.00")
    quote = await bitcoin_pricing.price_for(session, due)
    limit = await bitcoin_pricing.lightning_max(session)
    current = await current_payment(session, booking.id)
    paid = await settled_list_amount(session, booking.id)
    last_paid_at = (
        await session.exec(
            select(func.max(BookingPayment.settled_at)).where(
                BookingPayment.booking_id == booking.id,
                BookingPayment.status == BOOKING_PAYMENT_SETTLED,
            )
        )
    ).one()
    if current is not None and _confirming(current):
        stage = STAGE_CONFIRMING
    elif current is not None and current.status == BOOKING_PAYMENT_PENDING:
        stage = STAGE_AWAITING
    elif due > 0:
        stage = STAGE_OPEN
    elif paid > 0:
        stage = STAGE_PAID
    else:
        stage = STAGE_NOTHING_DUE
    return PayState(
        stage=stage,
        currency=currency,
        open_amount=due,
        price=quote,
        lightning=bitcoin_pricing.btcpay.LIGHTNING in bitcoin_pricing.methods_for(quote.amount, limit),
        payment=current,
        paid_amount=paid,
        last_paid_at=last_paid_at,
    )


async def payments_of(session: AsyncSession, booking_id: int) -> list[BookingPayment]:
    return list(
        (
            await session.exec(
                select(BookingPayment)
                .where(BookingPayment.booking_id == booking_id, BookingPayment.invoice_id.is_not(None))
                .order_by(BookingPayment.id.desc())
            )
        ).all()
    )


# ── Guest mail placeholders ──────────────────────────────────────────────────

def _money(currency: str, amount: Decimal) -> str:
    symbol = regional.currency_symbol(currency)
    whole = amount == amount.to_integral_value()
    return f"{symbol} {amount:,.0f}" if whole else f"{symbol} {amount:,.2f}"


#: The same format for other guest texts (RENT-FIN-3: the payment reminder), so
#: the guest reads one amount format across our mails.
format_money = _money


_OFFER = {
    "en": (
        '<p>Prefer Bitcoin? <a href="{url}">Pay {btc} with Bitcoin</a> instead of '
        "{full}, that is {pct} off. The link works until {until}.</p>"
    ),
    "de": (
        '<p>Lieber mit Bitcoin? <a href="{url}">Zahlen Sie {btc} mit Bitcoin</a> statt '
        "{full}, also {pct} günstiger. Der Link gilt bis {until}.</p>"
    ),
}


#: The placeholders that carry the link itself. Only a template using one of
#: these makes a link when it is sent; {{bitcoin_amount}} alone does not.
LINK_PLACEHOLDERS = frozenset({"bitcoin_pay_url", "bitcoin_offer"})

#: Stands in for the token where no link exists yet (status screen, preview).
#: Readable on purpose: whoever sees it in a preview knows it is not the link.
#: The sender refuses a text that still contains it.
SAMPLE_LINK = "SAMPLE-link-is-made-when-the-message-is-sent"


async def placeholder_values(
    session: AsyncSession, booking: Booking, prop: Property, language: str
) -> dict[str, str]:
    """{{bitcoin_pay_url}}, {{bitcoin_amount}}, {{bitcoin_valid_until}} and the
    ready paragraph {{bitcoin_offer}} — all empty when nothing is open, the stay
    is not confirmed, the link has run out after reaching the guest, or Bitcoin
    is not set up. Never writes (BTC-PHANTOM-1): without a live link the URL is
    the sample, and the date the one a link made today would get. A send makes
    the link first, through `prepare_link`, and then renders the real one here.

    A link that ran out after reaching the guest is NOT replaced (GS-2): that
    would hand the guest a fresh window behind the team's back. "New link" on
    the booking does that, and until then the mail warns that the link is empty."""
    empty = {"bitcoin_pay_url": "", "bitcoin_amount": "", "bitcoin_offer": "", "bitcoin_valid_until": ""}
    if not _link_usable(booking) or bitcoin_available():
        return empty
    due = await open_amount(session, booking)
    if not due:
        return empty
    days = await link_valid_days(session)
    link = await active_link(session, booking.id)
    if link is not None and not link_alive(booking, link, days):
        if link.shared_at is not None:
            return empty
        link = None  # never went out: the next send replaces it
    currency, _t, _p = await currency_of(session, booking)
    quote = await bitcoin_pricing.price_for(session, due)
    url = public_url(link) if link is not None else f"{settings.frontend_base_url}/pay/{SAMPLE_LINK}"
    btc = _money(currency, quote.amount)
    from app.services.guest_automation import format_guest_date

    until = format_guest_date(valid_until(booking, link, days), language)
    offer = ""
    if quote.has_discount:
        template = _OFFER["de" if language == "de" else "en"]
        offer = template.format(
            url=html_lib.escape(url, quote=True), btc=html_lib.escape(btc),
            full=html_lib.escape(_money(currency, quote.list_amount)),
            pct=html_lib.escape(bitcoin_pricing.label(quote.percent)),
            until=html_lib.escape(until),
        )
    return {"bitcoin_pay_url": url, "bitcoin_amount": btc, "bitcoin_offer": offer, "bitcoin_valid_until": until}


@dataclass
class ExpiredLink:
    booking: Booking
    prop: Property
    #: The last day the link worked.
    last_day: date


async def expired_unpaid(
    session: AsyncSession, bookings: list[tuple[Booking, Property]], today: Optional[date] = None
) -> list[ExpiredLink]:
    """Of these bookings, the ones whose link reached the guest and ran out
    before arrival with money still open and no invoice running (GS-2: the bell,
    then a person cancels or sends a new link). A link that never went out
    proves nothing about the guest, so it never rings (BTC-PHANTOM-1). The
    caller scopes `bookings` by tenant."""
    today = today or local_today()
    days = await link_valid_days(session)
    if not days:
        return []  # without a day limit a link only ends with the arrival day
    out: list[ExpiredLink] = []
    for booking, prop in bookings:
        if booking.status != "confirmed" or booking.check_in < today:
            continue
        link = await active_link(session, booking.id)
        if link is None or link.shared_at is None:
            continue
        last = valid_until(booking, link, days)
        if last >= today:
            continue
        if not await open_amount(session, booking):
            continue
        current = await current_payment(session, booking.id)
        if current is not None and current.status == BOOKING_PAYMENT_PENDING:
            continue
        out.append(ExpiredLink(booking, prop, last))
    return out


# ── The job ──────────────────────────────────────────────────────────────────

async def run_reconcile_tick() -> dict:
    """Every open booking invoice, once; a boot run settles what was paid while
    the box was down (same reasoning as pos_bitcoin.run_reconcile_tick)."""
    if not connection_settings.btcpay().configured:
        return {"skipped": "not configured"}
    from app.core import database

    now = datetime.utcnow()
    async with database.AsyncSessionLocal() as session:
        ids = (
            await session.exec(
                select(BookingPayment.id)
                .where(BookingPayment.invoice_id.is_not(None))
                .where(
                    (BookingPayment.status == BOOKING_PAYMENT_PENDING)
                    | (
                        (BookingPayment.status == BOOKING_PAYMENT_FAILED)
                        & (BookingPayment.monitoring_expires_at > now)
                    )
                )
                .order_by(BookingPayment.id)
            )
        ).all()

    counts = {"checked": 0, "settled": 0, "failed": 0}
    started = time.monotonic()
    for payment_id in ids:
        async with database.AsyncSessionLocal() as session:
            before = (await session.exec(select(BookingPayment.status).where(BookingPayment.id == payment_id))).one()
            try:
                payment = await refresh(session, payment_id, force=True, raise_unreachable=True)
            except btcpay.BTCPayUnreachable as exc:
                logger.warning("Booking Bitcoin reconcile stopped: %s", exc)
                counts["unreachable"] = 1
                break
            counts["checked"] += 1
            if payment.status != before:
                counts[payment.status] = counts.get(payment.status, 0) + 1
    if counts["settled"] or counts["failed"]:
        logger.info("Booking Bitcoin reconcile: %s (%.1fs)", counts, time.monotonic() - started)
    return counts
