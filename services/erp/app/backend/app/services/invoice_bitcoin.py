"""An outgoing invoice paid in Bitcoin, from the PDF's QR to a Payment row (INV-BTC-1).

the operator, 2026-10-23: customers who like to pay in Bitcoin should be able to. The
scope-sync of that day settled four things, and each has one place here:

* **Off by default, per invoice** (`Invoice.bitcoin_enabled`). The bank details
  stay on the PDF either way, so a customer can still pay by EFT.
* **Only the company the BTCPay store belongs to** (`offer_problem`). There is
  one store, tenant B's; an tenant A customer paying into it would be one more
  intercompany debt (the accountant's README, point 8). Which company that is
  comes from the instance value `bitcoin_invoice_tenant`, never from the code
  (NI-1). An invoice to our own other company never offers Bitcoin either.
* **The invoice amount, no discount.** The stay discount is a guest price; on
  an invoice it would leave a remainder nobody owes. So the BTCPay invoice is
  for exactly what is outstanding, and the Payment row settles it to the cent.
* **The link works until the invoice is paid** — no day limit. The rate is
  fixed only when the customer clicks (BTCPay's 15 minutes), so an old link is
  no exchange-rate risk. Switching Bitcoin off on the invoice, or the invoice
  being replaced by a newer version, makes the link answer the one 404.

Everything else is the stay pay page's (services/booking_bitcoin.py): derived
HMAC token with only its hash stored, amount from the record and never from the
URL, a per-link invoice cap, `apply_snapshot` as the one mapping from BTCPay's
word to a status, and "payment wins" — money arriving on an expired invoice
still settles it.

── The money ────────────────────────────────────────────────────────────────

A settled BTCPay invoice writes ONE ordinary `Payment` row on the invoice
(`_settle_effects`), dated the local day it settled. From there nothing is
special: the invoice reads "paid" because the rows sum to its total (D80), and
`intercompany.mirror_payment` is called like the manual route calls it. The
row keeps its BTCPay invoice id in the note, so the payment list says where
the money came from.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.security import hash_reset_token
from app.models.invoice import Invoice
from app.models.invoice_bitcoin import (
    INVOICE_BTC_FAILED,
    INVOICE_BTC_PENDING,
    INVOICE_BTC_SETTLED,
    InvoiceBitcoinPayment,
    InvoicePayLink,
)
from app.models.payment import Payment
from app.models.sale_payment import PROVIDER_BTCPAY
from app.models.tenant import Tenant
from app.services import (
    bitcoin_pricing,
    booking_bitcoin,
    btcpay,
    connection_settings,
    instance_arming,
    instance_values,
    intercompany,
    payments,
    pos_bitcoin,
)

logger = logging.getLogger(__name__)

MIN_REFRESH_SECONDS = booking_bitcoin.MIN_REFRESH_SECONDS

STAGE_NOTHING_DUE = booking_bitcoin.STAGE_NOTHING_DUE
STAGE_OPEN = booking_bitcoin.STAGE_OPEN
STAGE_AWAITING = booking_bitcoin.STAGE_AWAITING
STAGE_CONFIRMING = booking_bitcoin.STAGE_CONFIRMING
STAGE_PAID = booking_bitcoin.STAGE_PAID

PayRefused = booking_bitcoin.PayRefused
PayUnavailable = booking_bitcoin.PayUnavailable


# ── Which invoices may offer Bitcoin ─────────────────────────────────────────

async def bitcoin_tenant(session: AsyncSession) -> Optional[Tenant]:
    """The company the BTCPay store belongs to, or None (nothing configured,
    or the name matches no company)."""
    name = await instance_values.get(session, instance_values.BITCOIN_INVOICE_TENANT)
    if not name:
        return None
    return (await session.exec(select(Tenant).where(Tenant.name == name))).first()


async def offer_problem(session: AsyncSession, invoice: Invoice) -> Optional[str]:
    """None when this invoice may carry Bitcoin, else why not (for the team).

    Deliberately NOT about whether BTCPay answers right now: a PDF that goes out
    today is read next week, and the pay page says so itself if it cannot open
    an invoice. This is the rule, not the weather."""
    owner = await bitcoin_tenant(session)
    if owner is None:
        return "No company is set up to take Bitcoin on invoices (Settings → Instance → Bitcoin)."
    if invoice.tenant_id != owner.id:
        return f"Bitcoin is only offered on invoices of {owner.display_name}, whose BTCPay store it is."
    if await intercompany.recipient_tenant(session, invoice) is not None:
        return "Not on an invoice to our own other company."
    return None


async def link_usable(session: AsyncSession, invoice: Invoice) -> bool:
    """Switched on, not replaced, and allowed by the rule above."""
    return (
        invoice.bitcoin_enabled
        and invoice.superseded_by_id is None
        and await offer_problem(session, invoice) is None
    )


# ── Token ────────────────────────────────────────────────────────────────────

def token_for(link: InvoicePayLink) -> str:
    mac = hmac.new(
        settings.secret_key.encode(),
        f"invoice-pay:{link.id}:{link.nonce}".encode(),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def public_url(link: InvoicePayLink) -> str:
    """Canonical external address: the customer opens it from a PDF anywhere."""
    return f"{settings.frontend_base_url}/pay/invoice/{token_for(link)}"


async def active_link(session: AsyncSession, invoice_id: int) -> Optional[InvoicePayLink]:
    return (
        await session.exec(
            select(InvoicePayLink)
            .where(InvoicePayLink.invoice_id == invoice_id, InvoicePayLink.revoked_at.is_(None))
            .order_by(InvoicePayLink.id.desc())
        )
    ).first()


async def ensure_link(
    session: AsyncSession, invoice: Invoice, user_id: Optional[int] = None
) -> InvoicePayLink:
    """The invoice's link, created on first use. Commits when it creates one:
    a link printed on a PDF must exist whether or not the caller commits."""
    link = await active_link(session, invoice.id)
    if link is None:
        link = InvoicePayLink(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.id,
            nonce=secrets.token_hex(8),
            # Placeholder until the id exists: the token is derived from it.
            token_hash=f"pending-{secrets.token_hex(16)}",
            created_by_user_id=user_id,
        )
        session.add(link)
        await session.flush()
        link.token_hash = hash_reset_token(token_for(link))
        session.add(link)
        await session.commit()
    return link


async def resolve(session: AsyncSession, token: str) -> Optional[tuple[InvoicePayLink, Invoice]]:
    """Token → (link, invoice), or None for every kind of failure."""
    if not token or len(token) > 100:
        return None
    link = (
        await session.exec(select(InvoicePayLink).where(InvoicePayLink.token_hash == hash_reset_token(token)))
    ).first()
    if link is None or link.revoked_at is not None:
        return None
    invoice = await session.get(Invoice, link.invoice_id)
    if invoice is None or not await link_usable(session, invoice):
        return None
    return link, invoice


# ── The PDF ──────────────────────────────────────────────────────────────────

@dataclass
class PdfOffer:
    url: str
    #: data: URI of an SVG QR — the PDF renderer fetches nothing else.
    qr_data_uri: str


async def pdf_offer(session: AsyncSession, invoice: Invoice) -> Optional[PdfOffer]:
    """The block under the bank details, or None: switched off, not allowed,
    or nothing left to pay. Creates (and commits) the link on first render."""
    if not await link_usable(session, invoice):
        return None
    if await open_amount(session, invoice) <= 0:
        return None
    from app.services import totp

    url = public_url(await ensure_link(session, invoice))
    svg = totp.qr_svg(url)
    return PdfOffer(
        url=url,
        qr_data_uri="data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode(),
    )


# ── Amounts ──────────────────────────────────────────────────────────────────

async def open_amount(session: AsyncSession, invoice: Invoice) -> Decimal:
    paid = await payments.paid_for(session, invoice.id)
    return payments.outstanding(Decimal(invoice.total_amount), paid).quantize(bitcoin_pricing.CENT)


def bitcoin_available() -> Optional[str]:
    """None when an invoice could be opened, else the reason (for the team)."""
    return pos_bitcoin.configuration_problem()


# ── Status ───────────────────────────────────────────────────────────────────

def is_open(payment: InvoiceBitcoinPayment, now: Optional[datetime] = None) -> bool:
    if payment.btcpay_invoice_id is None:
        return False
    if payment.status == INVOICE_BTC_PENDING:
        return True
    if payment.status == INVOICE_BTC_FAILED:
        now = now or datetime.utcnow()
        return payment.monitoring_expires_at is not None and now < payment.monitoring_expires_at
    return False


def _confirming(payment: InvoiceBitcoinPayment) -> bool:
    return payment.remote_status == "Processing" or (
        payment.remote_status == "Expired" and payment.remote_additional_status == "PaidLate"
    )


async def _settle_effects(session: AsyncSession, payment: InvoiceBitcoinPayment) -> None:
    """One Payment row on the invoice — the same row a person would type, so the
    derived status, the intercompany mirror and the filing need nothing new."""
    if payment.payment_id is not None:
        return
    settled = payment.settled_at or datetime.utcnow()
    row = Payment(
        tenant_id=payment.tenant_id,
        invoice_id=payment.invoice_id,
        amount=payment.amount,
        paid_on=booking_bitcoin._local_date(settled),
        note=f"Bitcoin, BTCPay invoice {payment.btcpay_invoice_id}",
    )
    session.add(row)
    await session.flush()
    payment.payment_id = row.id
    session.add(payment)
    await intercompany.mirror_payment(session, row)


async def _locked(session: AsyncSession, payment_id: int) -> InvoiceBitcoinPayment:
    return (
        await session.exec(
            select(InvoiceBitcoinPayment).where(InvoiceBitcoinPayment.id == payment_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()


async def refresh(
    session: AsyncSession, payment_id: int, *, force: bool = False, raise_unreachable: bool = False
) -> InvoiceBitcoinPayment:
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
    remote_id = payment.btcpay_invoice_id
    await session.commit()  # no lock across the network call

    try:
        snap = await btcpay.get_invoice(remote_id)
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
    transition = booking_bitcoin.apply_snapshot(payment, snap)
    session.add(payment)
    if transition == "settled":
        await _settle_effects(session, payment)
    await session.commit()
    if transition:
        logger.info("Invoice %s: Bitcoin payment %s (%s/%s)", payment.invoice_id, transition,
                    snap.status, snap.additional_status)
    return payment


# ── Opening an invoice from the pay page ─────────────────────────────────────

async def current_payment(session: AsyncSession, invoice_id: int) -> Optional[InvoiceBitcoinPayment]:
    """The newest BTCPay invoice that still matters to the page: pending, or
    failed while a late payment is confirming."""
    rows = (
        await session.exec(
            select(InvoiceBitcoinPayment)
            .where(
                InvoiceBitcoinPayment.invoice_id == invoice_id,
                InvoiceBitcoinPayment.btcpay_invoice_id.is_not(None),
            )
            .order_by(InvoiceBitcoinPayment.id.desc())
        )
    ).all()
    for p in rows:
        if p.status == INVOICE_BTC_PENDING or (p.status == INVOICE_BTC_FAILED and _confirming(p)):
            return p
    return None


def order_id_for(invoice: Invoice, payment_id: int) -> str:
    """What BTCPay's invoice list is searched by: our invoice number, plus the
    row so two attempts differ; prefixed outside production because dev and
    production share the store."""
    base = f"{invoice.invoice_number}-{payment_id}"
    if settings.is_production:
        return base
    return f"{settings.environment.upper()}-{base}"


async def recipient_name(session: AsyncSession, invoice: Invoice) -> Optional[str]:
    from app.models.company import Company
    from app.models.person import Person

    if invoice.recipient_company_id:
        c = await session.get(Company, invoice.recipient_company_id)
        return c.name if c else None
    if invoice.recipient_person_id:
        p = await session.get(Person, invoice.recipient_person_id)
        return f"{p.first_name} {p.last_name}" if p else None
    return None


async def open_invoice(session: AsyncSession, link: InvoicePayLink, invoice: Invoice) -> InvoiceBitcoinPayment:
    """The customer clicked "Pay with Bitcoin". Returns the BTCPay invoice to show."""
    problem = bitcoin_available()
    if problem:
        logger.warning("Invoice %s: pay page cannot open a BTCPay invoice: %s", invoice.id, problem)
        raise PayUnavailable("Bitcoin payment is not available right now. Please contact us.")

    # One click at a time per link: the link row is the lock.
    locked_link = (
        await session.exec(select(InvoicePayLink).where(InvoicePayLink.id == link.id).with_for_update())
    ).one()

    existing = await current_payment(session, invoice.id)
    now = datetime.utcnow()
    if existing is not None and (
        existing.status == INVOICE_BTC_FAILED
        or existing.expires_at is None or existing.expires_at > now + timedelta(seconds=60)
    ):
        await session.commit()
        return existing

    since = now - timedelta(hours=1)
    recent = (
        await session.exec(
            select(func.count()).select_from(InvoiceBitcoinPayment).where(
                InvoiceBitcoinPayment.link_id == locked_link.id, InvoiceBitcoinPayment.created_at > since
            )
        )
    ).one()
    if int(recent) >= settings.booking_pay_invoices_per_hour:
        await session.commit()
        raise PayRefused("Too many payment attempts. Please wait a while and try again.")

    due = await open_amount(session, invoice)
    if due <= 0:
        await session.commit()
        raise PayRefused("This invoice is already paid.")
    methods = bitcoin_pricing.methods_for(due, await bitcoin_pricing.lightning_max(session))

    payment = InvoiceBitcoinPayment(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        link_id=locked_link.id,
        provider=PROVIDER_BTCPAY,
        currency=invoice.currency,
        amount=due,
        methods=",".join(methods),
    )
    session.add(payment)
    await session.flush()
    metadata: dict = {"invoiceNumber": invoice.invoice_number, "itemDesc": f"Invoice {invoice.invoice_number}"}
    buyer = await recipient_name(session, invoice)
    if buyer:
        metadata["buyerName"] = buyer
    try:
        snap = await btcpay.create_invoice(
            amount=due, currency=invoice.currency, order_id=order_id_for(invoice, payment.id),
            metadata=metadata, payment_methods=methods,
        )
    except (btcpay.BTCPayError, instance_arming.InstanceNotArmed) as exc:
        payment.status = INVOICE_BTC_FAILED
        payment.last_error = str(exc)
        session.add(payment)
        await session.commit()
        logger.warning("Invoice %s: BTCPay invoice not created: %s", invoice.id, exc)
        raise PayUnavailable("Bitcoin payment is not available right now. Please try again later.") from exc

    payment.btcpay_invoice_id = snap.id
    payment.amount_btc = snap.amount_btc
    payment.amount_sats = snap.amount_sats
    payment.payment_uri = snap.payment_uri
    payment.bolt11 = snap.bolt11
    payment.onchain_address = snap.onchain_address
    booking_bitcoin.apply_snapshot(payment, snap)
    session.add(payment)
    await session.commit()
    return payment


# ── What the page shows ──────────────────────────────────────────────────────

@dataclass
class PayState:
    stage: str
    open_amount: Decimal
    paid_amount: Decimal          # every payment on the invoice, any method
    lightning: bool
    payment: Optional[InvoiceBitcoinPayment]
    last_paid_at: Optional[datetime]   # of the newest Bitcoin settlement


async def state(session: AsyncSession, invoice: Invoice) -> PayState:
    due = await open_amount(session, invoice)
    paid = await payments.paid_for(session, invoice.id)
    limit = await bitcoin_pricing.lightning_max(session)
    current = await current_payment(session, invoice.id)
    last_paid_at = (
        await session.exec(
            select(func.max(InvoiceBitcoinPayment.settled_at)).where(
                InvoiceBitcoinPayment.invoice_id == invoice.id,
                InvoiceBitcoinPayment.status == INVOICE_BTC_SETTLED,
            )
        )
    ).one()
    if current is not None and _confirming(current):
        stage = STAGE_CONFIRMING
    elif current is not None and current.status == INVOICE_BTC_PENDING:
        stage = STAGE_AWAITING
    elif due > 0:
        stage = STAGE_OPEN
    elif paid > 0:
        stage = STAGE_PAID
    else:
        stage = STAGE_NOTHING_DUE
    return PayState(
        stage=stage,
        open_amount=due,
        paid_amount=paid,
        lightning=btcpay.LIGHTNING in bitcoin_pricing.methods_for(due, limit),
        payment=current,
        last_paid_at=last_paid_at,
    )


async def payments_of(session: AsyncSession, invoice_id: int) -> list[InvoiceBitcoinPayment]:
    return list(
        (
            await session.exec(
                select(InvoiceBitcoinPayment)
                .where(
                    InvoiceBitcoinPayment.invoice_id == invoice_id,
                    InvoiceBitcoinPayment.btcpay_invoice_id.is_not(None),
                )
                .order_by(InvoiceBitcoinPayment.id.desc())
            )
        ).all()
    )


# ── The job ──────────────────────────────────────────────────────────────────

async def run_reconcile_tick() -> dict:
    """Every open invoice payment, once; the boot run settles what was paid
    while the box was down (same reasoning as booking_bitcoin's)."""
    if not connection_settings.btcpay().configured:
        return {"skipped": "not configured"}
    from app.core import database

    now = datetime.utcnow()
    async with database.AsyncSessionLocal() as session:
        ids = (
            await session.exec(
                select(InvoiceBitcoinPayment.id)
                .where(InvoiceBitcoinPayment.btcpay_invoice_id.is_not(None))
                .where(
                    (InvoiceBitcoinPayment.status == INVOICE_BTC_PENDING)
                    | (
                        (InvoiceBitcoinPayment.status == INVOICE_BTC_FAILED)
                        & (InvoiceBitcoinPayment.monitoring_expires_at > now)
                    )
                )
                .order_by(InvoiceBitcoinPayment.id)
            )
        ).all()

    counts = {"checked": 0, "settled": 0, "failed": 0}
    started = time.monotonic()
    for payment_id in ids:
        async with database.AsyncSessionLocal() as session:
            before = (
                await session.exec(
                    select(InvoiceBitcoinPayment.status).where(InvoiceBitcoinPayment.id == payment_id)
                )
            ).one()
            try:
                payment = await refresh(session, payment_id, force=True, raise_unreachable=True)
            except btcpay.BTCPayUnreachable as exc:
                logger.warning("Invoice Bitcoin reconcile stopped: %s", exc)
                counts["unreachable"] = 1
                break
            counts["checked"] += 1
            if payment.status != before:
                counts[payment.status] = counts.get(payment.status, 0) + 1
    if counts["settled"] or counts["failed"]:
        logger.info("Invoice Bitcoin reconcile: %s (%.1fs)", counts, time.monotonic() - started)
    return counts
