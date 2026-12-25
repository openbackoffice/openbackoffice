"""A Bitcoin sale from invoice to settled — or to why not (POS-BTC-1).

The till writes the sale as `pending` and calls `open_invoice`; from then on the
sale's `payment_status` is moved by exactly one function, `apply_snapshot`, fed
from BTCPay by two callers: the till polling `GET /pos/sales/{id}/payment` every
two seconds while the guest pays, and `run_reconcile_tick` every minute and once
at boot. The browser never tells the server that something was paid.

Why a poll and no webhook in phase 1: the box's certificate is self-signed, so
BTCPay could not deliver a webhook by default, and the box is down now and
then (the 04:30 reboot since HOST-24, every deploy) — a webhook sent then is
lost. A poll picks up whatever happened meanwhile, at boot. (POS-BTC-1 wrote
"off from 23:00 to 08:00"; that schedule ended on 2026-08-17.)

── The mapping, and the two places it is not BTCPay's word for word ─────────

    BTCPay status / additionalStatus      sale.payment_status
    New                                   pending   (awaiting / partially paid)
    Processing                            pending   (seen, confirming — D3)
    Settled                               settled   (counts in the day-end)
    Expired  + None                       failed    (voided: "invoice expired")
    Expired  + PaidPartial                failed    + flag partial_payment (refund)
    Expired  + PaidLate                   settled once every payment is settled
    Invalid                               failed

1. **Expired is not "failed" when money arrived.** BTCPay v2.4.4 leaves a
   late-paid invoice at `Expired` and only sets `PaidLate` (InvoiceWatcher.cs),
   so "Expired → failed" would void a paid sale.
2. **Failed is not final (D2, the operator: "Zahlung gewinnt").** A sale cancelled at
   the till or expired can still be paid — the ERP's key cannot invalidate an
   invoice, and an on-chain address stays watched for BTCPay's monitoring
   window. When that money settles, the sale is reinstated: the void is lifted,
   it counts, and it carries a flag so a person decides about a refund. The
   job therefore keeps watching failed sales until the monitoring window ends.

Transitions are monotonic: pending → settled | failed, failed → settled, and
settled is final. A stale snapshot can arrive after a newer one has been
applied (the job and the till poll the same invoice); it may refresh the
remote fields, it can never walk the status backwards.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Optional

from sqlalchemy import and_, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.sale import PAYMENT_FAILED, PAYMENT_PENDING, PAYMENT_SETTLED, Sale
from app.models.sale_payment import (
    FLAG_MARKED_IN_BTCPAY,
    FLAG_OVERPAID,
    FLAG_PAID_AFTER_CANCEL,
    FLAG_PAID_AFTER_EXPIRY,
    FLAG_PARTIAL_PAYMENT,
    PROVIDER_BTCPAY,
    SalePayment,
)
from app.models.user import User
from app.services import btcpay, connection_settings, instance_arming
from app.services.pos_payments import PaymentOutcome, PaymentRequestFailed

logger = logging.getLogger(__name__)

CHANNEL = btcpay.ARMING_CHANNEL

# What the till shows. Derived, never stored: it is a reading of the sale and
# the remote status together, and storing it would be a third copy to drift.
STAGE_AWAITING = "awaiting_payment"
STAGE_PARTIAL = "partially_paid"
STAGE_CONFIRMING = "confirming"
STAGE_PAID = "paid"
STAGE_EXPIRED = "expired"
STAGE_CANCELLED = "cancelled"
STAGE_INVALID = "invalid"
STAGE_LATE_CONFIRMING = "late_payment_confirming"
STAGE_NOT_STARTED = "not_started"

VOID_EXPIRED = "Bitcoin invoice expired"
VOID_PARTIAL = "Bitcoin invoice expired with a partial payment. Refund it in BTCPay"
VOID_CANCELLED = "Bitcoin payment cancelled at the till"
VOID_INVALID = "Bitcoin payment was not confirmed in time"
VOID_MARKED_INVALID = "Bitcoin invoice marked invalid in BTCPay"
VOID_NOT_STARTED = "Bitcoin invoice could not be created"

#: The till polls every two seconds; two browser tabs or a double render must
#: not turn that into four requests a second at BTCPay.
MIN_REFRESH_SECONDS = 1.5


# ── Is Bitcoin usable at all? ────────────────────────────────────────────────

def configuration_problem() -> Optional[str]:
    """Why Bitcoin cannot be offered, in the seller's words — or None.

    Local facts only (settings, CA file, arming). Reachability is a network
    call and lives in `reachability()`.
    """
    if not connection_settings.btcpay().configured:
        return "Bitcoin is not set up on this till yet. An admin adds the BTCPay settings."
    try:
        btcpay.tls_context()
    except btcpay.BTCPayNotConfigured as exc:
        return str(exc)
    if not instance_arming.allow(CHANNEL, "till: offer Bitcoin"):
        return "This instance is not armed for BTCPay. An admin arms it in Settings → Instance."
    return None


_reach_cache: tuple[float, Optional[str]] = (0.0, None)
REACH_OK_SECONDS = 30.0
REACH_FAIL_SECONDS = 10.0


def reset_reachability() -> None:
    global _reach_cache
    _reach_cache = (0.0, None)


async def reachability() -> Optional[str]:
    """None when BTCPay answers with a valid key, else the reason.

    Cached briefly: the till loads its payment methods on every visit, and a
    BTCPay that is down must not add a timeout to each one. The failure is
    cached SHORTER than success so a recovered server shows up quickly.
    """
    global _reach_cache
    checked_at, problem = _reach_cache
    ttl = REACH_OK_SECONDS if problem is None else REACH_FAIL_SECONDS
    if checked_at and time.monotonic() - checked_at < ttl:
        return problem
    try:
        result = await btcpay.check_key()
        problem = None if result.ok else _key_problem(result)
    except btcpay.BTCPayError as exc:
        problem = f"{exc} Take cash for now."
    except instance_arming.InstanceNotArmed as exc:
        problem = str(exc)
    _reach_cache = (time.monotonic(), problem)
    return problem


def _key_problem(result: btcpay.KeyCheck) -> str:
    if result.excess:
        return (
            "The BTCPay API key has more rights than the till needs "
            f"({', '.join(result.excess)}). Issue one with only create and view invoices."
        )
    return f"The BTCPay API key is missing: {', '.join(result.missing)}."


# ── Stage: what the till says ────────────────────────────────────────────────

def _late_payment_on_the_way(payment: SalePayment) -> bool:
    return payment.remote_status == "Processing" or (
        payment.remote_status == "Expired" and payment.remote_additional_status == "PaidLate"
    )


def stage_of(sale: Sale, payment: Optional[SalePayment]) -> Optional[str]:
    if payment is None:
        return None
    if payment.invoice_id is None:
        return STAGE_NOT_STARTED
    if sale.payment_status == PAYMENT_SETTLED:
        return STAGE_PAID
    if sale.payment_status == PAYMENT_FAILED:
        if _late_payment_on_the_way(payment):
            return STAGE_LATE_CONFIRMING
        if payment.cancelled_at is not None:
            return STAGE_CANCELLED
        if payment.remote_status == "Invalid":
            return STAGE_INVALID
        return STAGE_EXPIRED
    if _late_payment_on_the_way(payment):
        return STAGE_CONFIRMING
    if payment.remote_additional_status == "PaidPartial":
        return STAGE_PARTIAL
    return STAGE_AWAITING


def is_open(sale: Sale, payment: SalePayment, now: Optional[datetime] = None) -> bool:
    """Still worth asking BTCPay about.

    Pending always. Failed only while BTCPay is still watching the invoice —
    that is where a late payment can still turn up (D2). Settled only once,
    if it was settled before its payment ids were stored (POS-BTC-2); the read
    writes a list, possibly empty, and the sale is closed for good.
    """
    if payment.invoice_id is None:
        return False
    if sale.payment_status == PAYMENT_PENDING:
        return True
    if sale.payment_status == PAYMENT_FAILED:
        now = now or datetime.utcnow()
        return payment.monitoring_expires_at is not None and now < payment.monitoring_expires_at
    return payment.remote_payments is None


# ── The one function that moves the money status ─────────────────────────────

def _all_payments_settled(snap: btcpay.InvoiceSnapshot) -> bool:
    counted = [p for prompt in snap.prompts for p in prompt.payments if p.status != "Invalid"]
    return bool(counted) and all(p.status == "Settled" for p in counted)


def merge_payments(stored: Optional[list], seen: list[dict[str, str]]) -> list[dict[str, str]]:
    """Stored payment ids plus what this snapshot shows, keyed by id.

    A merge, never a replace: the till's poll and the job read the same
    invoice, and a snapshot taken a second earlier can be applied a second
    later. BTCPay never drops a payment from an invoice (it marks it Invalid),
    so an id that has been seen stays; only its status follows the newest read.
    """
    merged = {p["id"]: dict(p) for p in (stored or []) if isinstance(p, dict) and p.get("id")}
    for p in seen:
        merged[p["id"]] = dict(p)
    return list(merged.values())


def _fail(sale: Sale, reason: str, now: datetime, by_user_id: Optional[int] = None) -> None:
    sale.payment_status = PAYMENT_FAILED
    if sale.voided_at is None:
        # The receipt number was handed out the moment the invoice was: voided,
        # never deleted, same rule as a mis-punch (Sale.voided_at).
        sale.voided_at = now
        sale.void_reason = reason
        sale.voided_by_user_id = by_user_id


def apply_snapshot(
    sale: Sale, payment: SalePayment, snap: btcpay.InvoiceSnapshot, now: Optional[datetime] = None
) -> Optional[str]:
    """Apply what BTCPay says. Returns "settled", "failed" or None (no transition).

    Pure: no I/O, so every row of the mapping table in the module docstring has
    a test that needs neither a server nor a database.
    """
    now = now or datetime.utcnow()
    s, extra = snap.status, snap.additional_status or "None"
    payment.remote_status = s
    payment.remote_additional_status = extra
    payment.last_checked_at = now
    payment.last_error = None
    payment.expires_at = snap.expires_at or payment.expires_at
    payment.monitoring_expires_at = snap.monitoring_expires_at or payment.monitoring_expires_at
    payment.remote_payments = merge_payments(payment.remote_payments, snap.payment_records)
    payment.updated_at = now

    if sale.payment_status == PAYMENT_SETTLED:
        return None  # final — a stale snapshot must not walk it back

    paid = s == "Settled" or (s == "Expired" and extra == "PaidLate" and _all_payments_settled(snap))
    if paid:
        was_given_up = sale.payment_status == PAYMENT_FAILED or sale.voided_at is not None
        if was_given_up and payment.cancelled_at is not None:
            flag = FLAG_PAID_AFTER_CANCEL
        elif was_given_up or s == "Expired":
            flag = FLAG_PAID_AFTER_EXPIRY
        elif extra == "PaidOver":
            flag = FLAG_OVERPAID
        elif extra == "Marked":
            flag = FLAG_MARKED_IN_BTCPAY
        else:
            flag = None
        sale.payment_status = PAYMENT_SETTLED
        sale.paid_at = now
        # D2: the payment wins. The void this sale carries was the ERP giving
        # up on the money, and the money came — so it is lifted, and the flag
        # says so instead.
        sale.voided_at = None
        sale.void_reason = None
        sale.voided_by_user_id = None
        payment.flag = flag or payment.flag
        return "settled"

    if sale.payment_status == PAYMENT_FAILED:
        # Given up already. A partial payment arriving afterwards still needs a
        # refund, so it is marked; everything else waits for a full payment.
        if extra == "PaidPartial" and payment.flag is None:
            payment.flag = FLAG_PARTIAL_PAYMENT
        return None

    # pending
    if s == "Expired" and extra == "PaidLate":
        return None  # paid after expiry, still confirming: wait
    if s == "Expired":
        if extra == "PaidPartial":
            payment.flag = FLAG_PARTIAL_PAYMENT
            _fail(sale, VOID_PARTIAL, now)
        else:
            _fail(sale, VOID_EXPIRED, now)
        return "failed"
    if s == "Invalid":
        _fail(sale, VOID_MARKED_INVALID if extra == "Marked" else VOID_INVALID, now)
        return "failed"
    return None  # New, Processing


# ── Opening an invoice ───────────────────────────────────────────────────────

def order_id_for(receipt_number: str) -> str:
    """The receipt number, which is what BTCPay's invoice list is searched by —
    except outside production. A dev copy numbers its receipts exactly like the
    till (RCP_F20260930-001) but against its own database, so the same number
    can name two different sales. In the one store they share, a dev invoice
    carries its environment in front and cannot be mistaken for a real one."""
    if settings.is_production:
        return receipt_number
    return f"{settings.environment.upper()}-{receipt_number}"


async def open_invoice(session: AsyncSession, sale: Sale) -> PaymentOutcome:
    """Ask BTCPay to collect `sale.total_amount`. Called by pos.py AFTER the sale
    is committed as pending, because the receipt number is the `orderId`.

    On failure the sale is failed and voided with the reason BEFORE raising, so
    pos.py only has to report it — and nothing about it counts anywhere.
    """
    sale_id, receipt_number = sale.id, sale.receipt_number
    from app.services import bitcoin_pricing

    # BTC-GAP: exactly ONE method, never both. Lightning up to the limit (the
    # channel has room for so much and no more; a guest would only find out in
    # the wallet), on-chain above it. Offering both made every Lightning sale
    # derive an address that nobody ever paid (bitcoin_pricing.methods_for).
    methods = bitcoin_pricing.methods_for(sale.total_amount, await bitcoin_pricing.lightning_max(session))
    payment = SalePayment(tenant_id=sale.tenant_id, sale_id=sale_id, provider=PROVIDER_BTCPAY)
    session.add(payment)
    try:
        snap = await btcpay.create_invoice(
            amount=sale.total_amount,
            currency=sale.currency,
            order_id=order_id_for(receipt_number),
            metadata={"saleId": sale_id},
            payment_methods=methods,
        )
    except (btcpay.BTCPayError, instance_arming.InstanceNotArmed) as exc:
        now = datetime.utcnow()
        payment.last_error = str(exc)
        payment.updated_at = now
        _fail(sale, f"{VOID_NOT_STARTED}: {exc}", now)
        session.add(sale)
        await session.commit()
        # This attempt just learned something about BTCPay that the cached
        # answer behind `reachability()` does not know, so the cache goes. The
        # till greys Bitcoin out to keep ONE outage from spending a receipt
        # number per press (list_payment_methods says so), and a success
        # cached thirty seconds earlier defeats exactly that: on 2026-12-17 the
        # the Bitcoin box came back from its SSD swap, RCP_F20261217-001 died on
        # ConnectError, the till went on offering Bitcoin, and -002 died too.
        # Dropped for every BTCPayError, not just the unreachable ones: the
        # next load then measures instead of remembering, and a server that is
        # in fact fine answers the key check and keeps Bitcoin on offer.
        reset_reachability()
        logger.warning("POS %s: BTCPay invoice not created: %s", receipt_number, exc)
        raise PaymentRequestFailed(
            f"{exc} Receipt {receipt_number} was voided. Take cash instead."
        ) from exc

    payment.invoice_id = snap.id
    payment.amount_btc = snap.amount_btc
    payment.amount_sats = snap.amount_sats
    payment.payment_uri = snap.payment_uri
    payment.bolt11 = snap.bolt11
    payment.onchain_address = snap.onchain_address
    apply_snapshot(sale, payment, snap)
    sale.payment_reference = snap.id
    session.add(sale)
    await session.commit()
    return PaymentOutcome(status=sale.payment_status, reference=snap.id)


# ── Refreshing ───────────────────────────────────────────────────────────────

async def load_payment(session: AsyncSession, sale_id: int) -> Optional[SalePayment]:
    return (
        await session.exec(select(SalePayment).where(SalePayment.sale_id == sale_id))
    ).first()


async def payments_for_sales(session: AsyncSession, sale_ids: list[int]) -> dict[int, SalePayment]:
    if not sale_ids:
        return {}
    rows = (await session.exec(select(SalePayment).where(SalePayment.sale_id.in_(sale_ids)))).all()
    return {p.sale_id: p for p in rows}


async def _locked(session: AsyncSession, sale_id: int) -> tuple[Sale, SalePayment]:
    """Both rows, locked and read fresh — never out of the identity map, whose
    copy may be older than what the other poller just committed."""
    sale = (
        await session.exec(
            select(Sale).where(Sale.id == sale_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    payment = (
        await session.exec(
            select(SalePayment).where(SalePayment.sale_id == sale_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return sale, payment


async def refresh(
    session: AsyncSession, sale_id: int, *, force: bool = False, raise_unreachable: bool = False
) -> tuple[Sale, SalePayment]:
    """Ask BTCPay about one sale and apply the answer. Returns the fresh rows.

    A failure to reach BTCPay is recorded on the payment (the till shows it and
    keeps polling) and changes nothing else: an unreachable BTCPay is never
    evidence that a payment did or did not happen.
    """
    sale, payment = await _locked(session, sale_id)
    now = datetime.utcnow()
    recent = (
        payment.last_checked_at is not None
        and (now - payment.last_checked_at).total_seconds() < MIN_REFRESH_SECONDS
    )
    if not is_open(sale, payment, now) or (recent and not force):
        await session.commit()  # release the lock
        return sale, payment
    await session.commit()  # no lock held across the network call

    try:
        snap = await btcpay.get_invoice(payment.invoice_id)
    except (btcpay.BTCPayError, instance_arming.InstanceNotArmed) as exc:
        sale, payment = await _locked(session, sale_id)
        payment.last_error = str(exc)
        payment.updated_at = datetime.utcnow()
        session.add(payment)
        await session.commit()
        if raise_unreachable and isinstance(exc, btcpay.BTCPayUnreachable):
            raise
        return sale, payment

    sale, payment = await _locked(session, sale_id)
    transition = apply_snapshot(sale, payment, snap)
    session.add(sale)
    session.add(payment)
    await session.commit()
    if transition:
        logger.info("POS %s: Bitcoin payment %s (%s/%s)", sale.receipt_number, transition,
                    snap.status, snap.additional_status)
    return sale, payment


# ── What the seller can do ───────────────────────────────────────────────────

class PaymentActionRefused(Exception):
    """409 at the till, with the reason in the seller's words."""


async def cancel(session: AsyncSession, sale_id: int, user: User) -> tuple[Sale, SalePayment]:
    """"Cancel" at the till (D2). Refreshes FIRST: a guest may have paid in the
    second the seller reached for the button, and then there is nothing to cancel."""
    sale, payment = await refresh(session, sale_id, force=True)
    if sale.payment_status == PAYMENT_SETTLED:
        return sale, payment  # paid after all — the till shows "paid"
    if sale.payment_status != PAYMENT_PENDING:
        raise PaymentActionRefused("This payment is no longer open.")
    if _late_payment_on_the_way(payment):
        raise PaymentActionRefused(
            "The payment is already on its way. Wait for it, or hand over and confirm later."
        )
    sale, payment = await _locked(session, sale_id)
    now = datetime.utcnow()
    payment.cancelled_at = now
    payment.cancelled_by_user_id = user.id
    payment.updated_at = now
    _fail(sale, VOID_CANCELLED, now, by_user_id=user.id)
    session.add(sale)
    session.add(payment)
    await session.commit()
    return sale, payment


async def release(session: AsyncSession, sale_id: int, user: User) -> tuple[Sale, SalePayment]:
    """D3: "hand over, confirm later". Only once BTCPay has SEEN the payment.

    the operator: the till waits by default, but a person may decide not to — a guest
    who cannot wait, or a bottle of wine at night when nobody is queueing. The
    decision is recorded; the sale still counts only when BTCPay settles it.
    """
    sale, payment = await refresh(session, sale_id, force=True)
    if sale.payment_status == PAYMENT_SETTLED:
        return sale, payment
    if sale.payment_status != PAYMENT_PENDING or not _late_payment_on_the_way(payment):
        raise PaymentActionRefused(
            "Nothing has been paid yet. Hand over only once the payment shows as seen."
        )
    sale, payment = await _locked(session, sale_id)
    if payment.released_at is None:
        payment.released_at = datetime.utcnow()
        payment.released_by_user_id = user.id
        session.add(payment)
    await session.commit()
    return sale, payment


# ── Bolt Card (POS-BTC-2) ────────────────────────────────────────────────────

#: Sales whose card payment is in flight. A guest who holds the card a moment
#: too long produces two taps; the issuer would refuse the second (the invoice
#: can only be paid once), but asking it twice is pointless. One process only,
#: like the arming cache.
_card_in_flight: set[int] = set()


def card_offer(sale: Sale, payment: SalePayment) -> tuple[bool, Optional[str]]:
    """(the till may read a card now, a note for the counter or None).

    The note is only for the one case the seller must know about — a total
    above the card limit — not for "Bolt Card not set up", which is the normal
    state of a till without cards and would be noise under every QR.
    """
    from app.services import boltcard

    if not boltcard.configured() or not payment.bolt11:
        return False, None
    if stage_of(sale, payment) != STAGE_AWAITING:
        return False, None
    if payment.expires_at is not None and payment.expires_at <= datetime.utcnow():
        return False, None
    over = boltcard.refusal(sale.total_amount)
    if over:
        return False, over
    if not instance_arming.allow(boltcard.ARMING_CHANNEL, "till: offer Bolt Card"):
        return False, None
    return True, None


async def pay_with_card(session: AsyncSession, sale_id: int, link: str) -> tuple[Sale, SalePayment]:
    """A card was tapped: ask its issuer to pay this sale's Lightning invoice.

    Refreshes FIRST, like cancel: the guest may have paid by QR a second ago.
    Returns the fresh rows; the payment itself arrives through BTCPay and the
    poll, exactly like a scanned one.
    """
    from app.services import boltcard

    sale, payment = await refresh(session, sale_id, force=True)
    if sale.payment_status == PAYMENT_SETTLED:
        return sale, payment
    ok, note = card_offer(sale, payment)
    if not ok:
        raise PaymentActionRefused(note or "A card cannot pay this sale right now. Use the QR code.")
    if sale_id in _card_in_flight:
        raise PaymentActionRefused("The card is already being charged. One moment.")
    _card_in_flight.add(sale_id)
    try:
        await boltcard.withdraw(
            link, bolt11=payment.bolt11, amount_msat=int(payment.amount_sats or 0) * 1000
        )
    except boltcard.BoltCardError as exc:
        logger.info("POS %s: Bolt Card declined: %s", sale.receipt_number, exc)
        raise PaymentActionRefused(str(exc)) from exc
    except instance_arming.InstanceNotArmed as exc:
        raise PaymentActionRefused(
            "Bolt Card is not armed on this instance. An admin arms it in Settings → Instance."
        ) from exc
    finally:
        _card_in_flight.discard(sale_id)
    logger.info("POS %s: Bolt Card accepted by its issuer", sale.receipt_number)
    # The issuer pays within a second or two; one forced read now saves the
    # till a poll cycle when it was quick.
    return await refresh(session, sale_id, force=True)


# ── The job ──────────────────────────────────────────────────────────────────

async def run_reconcile_tick() -> dict:
    """Every open Bitcoin sale, once. Registered with a boot run (main.py).

    The boot run is what makes a restart harmless (the 04:30 reboot, a
    deploy): a guest who paid while the box was down is settled when it is
    back, not whenever somebody next opens that sale.

    One sale per session so a slow or failing one never holds the others'
    locks. A BTCPay that is unreachable stops the tick after the first sale —
    asking it about the other twenty in the same minute proves nothing new.
    """
    if not connection_settings.btcpay().configured:
        return {"skipped": "not configured"}
    from app.core import database

    now = datetime.utcnow()
    async with database.AsyncSessionLocal() as session:
        ids = (
            await session.exec(
                select(SalePayment.sale_id)
                .join(Sale, Sale.id == SalePayment.sale_id)
                .where(SalePayment.provider == PROVIDER_BTCPAY)
                .where(SalePayment.invoice_id.is_not(None))
                .where(
                    or_(
                        Sale.payment_status == PAYMENT_PENDING,
                        and_(
                            Sale.payment_status == PAYMENT_FAILED,
                            SalePayment.monitoring_expires_at > now,
                        ),
                        # POS-BTC-2: settled before the payment ids were
                        # stored. Read once; the read writes a list (maybe
                        # empty), so the row drops out of this query for good.
                        and_(
                            Sale.payment_status == PAYMENT_SETTLED,
                            SalePayment.remote_payments.is_(None),
                        ),
                    )
                )
                .order_by(SalePayment.sale_id)
            )
        ).all()

    counts = {"checked": 0, "settled": 0, "failed": 0}
    for sale_id in ids:
        async with database.AsyncSessionLocal() as session:
            before = (await session.exec(select(Sale.payment_status).where(Sale.id == sale_id))).one()
            try:
                sale, _ = await refresh(session, sale_id, force=True, raise_unreachable=True)
            except btcpay.BTCPayUnreachable as exc:
                logger.warning("Bitcoin reconcile stopped: %s", exc)
                counts["unreachable"] = 1
                break
            counts["checked"] += 1
            if sale.payment_status != before:
                counts[sale.payment_status] = counts.get(sale.payment_status, 0) + 1
    if counts["settled"] or counts["failed"]:
        logger.info("Bitcoin reconcile: %s", counts)
    return counts
