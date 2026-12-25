"""Payment mails → payment rows and link events (RENT-FIN-1, 2026-12-02).

Same shape as nightsbridge_mail: the mailboxes are already synced into
`mails`, so reading them needs no API, no credential, no timer and no
connection — it runs inside the NightsBridge pass (the ten-minute needs-you
tick and the hourly guest run), with outbound mail off too.

Every form below was MEASURED on the box (read-only psql, 2026-12-02) or, for
Airbnb, on the two payout mails in the owner's Gmail (none had reached the
company mailbox yet):

  CARD     from paybridge@nightsbridge.co.za
           subject "Credit card payment - Booking No.:123000001  [3D Secure]"
           (the suffix only for 3D Secure; one measured without it)
           body, label line then value line: "Transaction Date:" "08 October
           2026", "Payment ID:" "9900001", "Booking ID:" "123000001",
           "Amount:" "R11092.50" (no thousands separator); "successfully
           debited by PayBridge". No fee anywhere.
  REVERSAL from paybridge@nightsbridge.co.za
           subject "Credit Card reversal on booking ID 123000001"
           body "Payment ID: 9900001", "Reversal ID: 9900002",
           "Reversal Amount: R12465.99", "Reversal Date: 2026-11-02".
  LINK     from noreply@nightsbridge.co.za AND noreply@nightsbridge.com (both
           measured) — subject "Credit card payment link - Booking No.:
           123000001"; body "Booking ID:" "123000001", "Arriving:"
           "2026-12-03", "Amount:" "R1,913.00" (WITH separator), and the link
           ".../paybridge/link/booking/<code>". The code is the link's key.
  AIRBNB   from automated@airbnb.com, German (the account's language)
           subject "Wir haben eine Auszahlung in Höhe von R4’412.12 ZAR
           gesendet" (thousands separator ’); body per stay a block
           "<guest>" "R…ZAR" "Unterkunft • 30.4.2026 - 3.5.2026"
           "<listing> (<id>)" "HM…", then "Gesamtbetrag der Auszahlung:"
           "R…ZAR". Only the NET amount; the payout's own id appears only in
           the button link (`payoutTransaction=`), and not in every mail.
           English since 2026-12-14 (two copies measured): subject "We sent
           a payout of R5,300.34 ZAR", the same block per stay, "Total paid:"
           at the end, and the payout's own id as text under "Payout ID".
           Any other wording stays unreadable rather than guessed at.

Every NightsBridge mail arrives twice (two synced mailboxes). The platform's
id is UNIQUE per company and source (payments) or per company (links), so the
second copy is recorded as a duplicate of the first.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.mail import Mail
from app.models.rental_payment import (
    SOURCE_AIRBNB_PAYOUT,
    SOURCE_PAYBRIDGE_CARD,
    SOURCE_REFUND,
    RentalMailRead,
    RentalPayment,
    RentalPaymentLink,
)
from app.services import rental_payments
from app.services.nightsbridge_mail import mail_lines

logger = logging.getLogger(__name__)

KIND_CARD = "card"
KIND_REFUND = "refund"
KIND_LINK = "link"
KIND_AIRBNB = "airbnb_payout"

def _nb_domains() -> tuple[str, ...]:
    """NightsBridge's domains: the one its booking mails come from (the
    configured senders, `nightsbridge_senders`) plus `.com`, from which the
    card payment links also arrive (measured)."""
    domains = {"@" + s.split("@", 1)[1].strip().lower()
               for s in settings.nightsbridge_senders.split(",") if "@" in s}
    return tuple(sorted(domains | {"@nightsbridge.com"}))


_AIRBNB_DOMAINS = ("@airbnb.com",)

_CARD_SUBJECT = re.compile(r"^\s*Credit card payment\s*-\s*Booking No\.?\s*:\s*(\d+)", re.I)
_LINK_SUBJECT = re.compile(r"^\s*Credit card payment link\s*-\s*Booking No\.?\s*:\s*(\d+)", re.I)
_REFUND_SUBJECT = re.compile(r"^\s*Credit card reversal on booking ID\s*(\d+)", re.I)
#: The two measured wordings, German and English.
_AIRBNB_SUBJECT = re.compile(r"\bAuszahlung\b|\bsent a payout\b", re.I)
_AIRBNB_TOTALS = ("gesamtbetrag der auszahlung", "total paid")
_AIRBNB_ANY_SUBJECT = re.compile(r"\bAuszahlung\b|\bpayout\b", re.I)

#: "R11092.50", "R1,913.00", "R4’412.12 ZAR", "R 12 465.99".
_AMOUNT = re.compile(r"R\s?(\d[\d,’'  ]*\.\d{2})")
#: A line that IS an amount: "R4’412.12 ZAR" (Airbnb), optional currency code.
_AMOUNT_LINE = re.compile(r"^R\s?\d[\d,’' ]*\.\d{2}(\s+[A-Z]{3})?$")
_LINK_CODE = re.compile(r"/paybridge/link/booking/([A-Za-z0-9]+)")
_PAYOUT_TX = re.compile(r"payoutTransaction=([A-Za-z0-9]+)")
_AIRBNB_CODE = re.compile(r"^HM[A-Z0-9]{8,}$")
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


class UnreadablePaymentMail(ValueError):
    pass


def classify(from_addr: str, subject: str) -> Optional[str]:
    sender = (from_addr or "").strip().lower()
    subject = subject or ""
    if sender.endswith(_nb_domains()):
        # The link subject starts like the card subject: check it first.
        if _LINK_SUBJECT.search(subject):
            return KIND_LINK
        if _CARD_SUBJECT.search(subject):
            return KIND_CARD
        if _REFUND_SUBJECT.search(subject):
            return KIND_REFUND
        return None
    if sender.endswith(_AIRBNB_DOMAINS) and _AIRBNB_ANY_SUBJECT.search(subject):
        return KIND_AIRBNB
    return None


# ── Parsing (pure) ───────────────────────────────────────────────


def parse_amount(text: str) -> Optional[Decimal]:
    m = _AMOUNT.search(text or "")
    if not m:
        return None
    try:
        return Decimal(re.sub(r"[,’'  ]", "", m.group(1)))
    except InvalidOperation:
        return None


def value_after(lines: list[str], label: str) -> Optional[str]:
    """The value of "Label:" — on the same line after it, or the next line
    (NightsBridge sets label and value in separate elements)."""
    key = label.lower().rstrip(":")
    for i, ln in enumerate(lines):
        low = ln.lower()
        if low.startswith(key):
            rest = ln[len(key):].lstrip(" :").strip()
            if rest:
                return rest
            if i + 1 < len(lines):
                return lines[i + 1].strip()
    return None


def _date(text: Optional[str]) -> Optional[date]:
    if not text:
        return None
    text = text.strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)
    if m and m.group(2).lower() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return None
    return None


@dataclass
class ParsedCard:
    payment_id: str
    booking_id: str
    paid_on: date
    amount: Decimal


@dataclass
class ParsedRefund:
    reversal_id: str
    payment_id: Optional[str]
    booking_id: str
    paid_on: date
    amount: Decimal


@dataclass
class ParsedLink:
    link_code: str
    booking_id: str
    amount: Optional[Decimal]


@dataclass
class ParsedPayout:
    total: Decimal
    payout_id: Optional[str]
    #: (Airbnb code, net amount for that stay)
    stays: list[tuple[str, Decimal]] = field(default_factory=list)


def parse_card(subject: str, html: str) -> ParsedCard:
    lines = mail_lines(html)
    text = "\n".join(lines)
    if "successfully debited" not in text.lower():
        raise UnreadablePaymentMail("No 'successfully debited' line: not a completed card payment")
    sub = _CARD_SUBJECT.search(subject or "")
    payment_id = (value_after(lines, "Payment ID:") or "").strip()
    booking_id = (value_after(lines, "Booking ID:") or (sub.group(1) if sub else "")).strip()
    paid_on = _date(value_after(lines, "Transaction Date:"))
    amount = parse_amount(value_after(lines, "Amount:") or "")
    missing = [n for n, ok in (("Payment ID", re.fullmatch(r"\d+", payment_id)),
                               ("Booking ID", re.fullmatch(r"\d+", booking_id)),
                               ("Transaction Date", paid_on), ("Amount", amount)) if not ok]
    if missing:
        raise UnreadablePaymentMail("Missing in the mail: " + ", ".join(missing))
    return ParsedCard(payment_id=payment_id, booking_id=booking_id, paid_on=paid_on, amount=amount)


def parse_refund(subject: str, html: str) -> ParsedRefund:
    lines = mail_lines(html)
    sub = _REFUND_SUBJECT.search(subject or "")
    reversal_id = (value_after(lines, "Reversal ID:") or "").strip()
    booking_id = (value_after(lines, "Booking ID:") or (sub.group(1) if sub else "")).strip()
    payment_id = (value_after(lines, "Payment ID:") or "").strip() or None
    paid_on = _date(value_after(lines, "Reversal Date:"))
    amount = parse_amount(value_after(lines, "Reversal Amount:") or "")
    missing = [n for n, ok in (("Reversal ID", re.fullmatch(r"\d+", reversal_id)),
                               ("Booking ID", re.fullmatch(r"\d+", booking_id)),
                               ("Reversal Date", paid_on), ("Reversal Amount", amount)) if not ok]
    if missing:
        raise UnreadablePaymentMail("Missing in the mail: " + ", ".join(missing))
    return ParsedRefund(reversal_id=reversal_id, payment_id=payment_id, booking_id=booking_id,
                        paid_on=paid_on, amount=amount)


def parse_link(subject: str, html: str) -> ParsedLink:
    lines = mail_lines(html)
    sub = _LINK_SUBJECT.search(subject or "")
    booking_id = (value_after(lines, "Booking ID:") or (sub.group(1) if sub else "")).strip()
    code = _LINK_CODE.search(html or "")
    if not code or not re.fullmatch(r"\d+", booking_id):
        raise UnreadablePaymentMail("Missing in the mail: " + ", ".join(
            n for n, ok in (("payment link", code), ("Booking ID", booking_id.isdigit())) if not ok))
    return ParsedLink(link_code=code.group(1), booking_id=booking_id,
                      amount=parse_amount(value_after(lines, "Amount:") or ""))


def parse_airbnb_payout(subject: str, html: str) -> ParsedPayout:
    if not _AIRBNB_SUBJECT.search(subject or ""):
        raise UnreadablePaymentMail("An Airbnb payout mail with a new wording")
    lines = mail_lines(html)
    total = None
    for i, ln in enumerate(lines):
        if ln.lower().startswith(_AIRBNB_TOTALS):
            total = parse_amount(ln) or (parse_amount(lines[i + 1]) if i + 1 < len(lines) else None)
            break
    stays: list[tuple[str, Decimal]] = []
    last_amount: Optional[Decimal] = None
    started = False
    for ln in lines:
        if ln.strip().lower() == "details":
            started = True
            continue
        if not started:
            continue
        if ln.lower().startswith(("gesamtbetrag", "total paid")):
            break
        # An amount line is "R…" with a currency code after it; the guest's
        # name and the listing never start that way.
        amount = parse_amount(ln) if _AMOUNT_LINE.search(ln) else None
        if amount is not None:
            last_amount = amount
        elif _AIRBNB_CODE.fullmatch(ln.strip()) and last_amount is not None:
            stays.append((ln.strip(), last_amount))
            last_amount = None
    # The id Airbnb prints is the one on its own statement, so it wins over the
    # one in the button's link.
    printed = (value_after(lines, "Payout ID") or "").strip()
    tx = re.fullmatch(r"([A-Za-z0-9]{10,})", printed) or _PAYOUT_TX.search(html or "")
    if total is None or not stays:
        raise UnreadablePaymentMail("Missing in the mail: " + ", ".join(
            n for n, ok in (("total", total is not None), ("stays with an HM code", stays)) if not ok))
    return ParsedPayout(total=total, payout_id=tx.group(1) if tx else None, stays=stays)


# ── Applying ─────────────────────────────────────────────────────


async def _existing(session: AsyncSession, tenant_id: int, source: str, external_id: str
                    ) -> Optional[RentalPayment]:
    return (await session.exec(
        select(RentalPayment).where(
            RentalPayment.tenant_id == tenant_id, RentalPayment.source == source,
            RentalPayment.external_id == external_id,
        )
    )).first()


async def _record(session: AsyncSession, mail: Mail, kind: str, outcome: str, *,
                  payment: Optional[RentalPayment] = None, link: Optional[RentalPaymentLink] = None,
                  error: Optional[str] = None) -> RentalMailRead:
    row = RentalMailRead(tenant_id=mail.tenant_id, mail_id=mail.id, kind=kind, outcome=outcome,
                         payment_id=payment.id if payment else None,
                         link_id=link.id if link else None, error=error)
    session.add(row)
    await session.flush()
    return row


async def _new_payment(session: AsyncSession, mail: Mail, kind: str, **fields
                       ) -> tuple[Optional[RentalPayment], str]:
    dup = await _existing(session, mail.tenant_id, fields["source"], fields["external_id"])
    if dup is not None:
        return dup, "duplicate"
    payment = RentalPayment(tenant_id=mail.tenant_id, mail_id=mail.id, origin="mail", **fields)
    session.add(payment)
    await session.flush()
    await rental_payments.attach_refs(session, payment)
    return payment, "refund" if kind == KIND_REFUND else ("payout" if kind == KIND_AIRBNB else "payment")


async def read_mail(session: AsyncSession, mail: Mail) -> RentalMailRead:
    kind = classify(mail.from_addr, mail.subject or "")
    if kind is None:
        raise ValueError("not a payment mail")
    html = mail.body_html or mail.body_text or ""
    subject = mail.subject or ""
    try:
        if kind == KIND_CARD:
            p = parse_card(subject, html)
            payment, outcome = await _new_payment(
                session, mail, kind, source=SOURCE_PAYBRIDGE_CARD, external_id=p.payment_id,
                paid_on=p.paid_on, amount_gross=p.amount, booking_ref=f"NB-{p.booking_id}",
            )
            return await _record(session, mail, kind, outcome, payment=payment)
        if kind == KIND_REFUND:
            p = parse_refund(subject, html)
            original = (await _existing(session, mail.tenant_id, SOURCE_PAYBRIDGE_CARD, p.payment_id)
                        if p.payment_id else None)
            payment, outcome = await _new_payment(
                session, mail, kind, source=SOURCE_REFUND, external_id=p.reversal_id,
                paid_on=p.paid_on, amount_gross=-p.amount, amount_net=-p.amount, fee=Decimal("0.00"),
                booking_ref=f"NB-{p.booking_id}",
                reverses_payment_id=original.id if original else None,
                note=f"Reverses card payment {p.payment_id}." if p.payment_id else None,
            )
            return await _record(session, mail, kind, outcome, payment=payment)
        if kind == KIND_LINK:
            p = parse_link(subject, html)
            link = (await session.exec(
                select(RentalPaymentLink).where(
                    RentalPaymentLink.tenant_id == mail.tenant_id,
                    RentalPaymentLink.link_code == p.link_code,
                )
            )).first()
            if link is not None:
                return await _record(session, mail, kind, "duplicate", link=link)
            ref = f"NB-{p.booking_id}"
            booking = await rental_payments.booking_by_ref(session, mail.tenant_id, ref)
            link = RentalPaymentLink(
                tenant_id=mail.tenant_id, link_code=p.link_code, booking_ref=ref,
                booking_id=booking.id if booking else None, amount=p.amount,
                sent_at=mail.received_at, mail_id=mail.id,
            )
            session.add(link)
            await session.flush()
            return await _record(session, mail, kind, "link", link=link)
        # Airbnb
        p = parse_airbnb_payout(subject, html)
        codes = "+".join(code for code, _ in p.stays)
        external = p.payout_id or f"{mail.received_at.date().isoformat()}:{codes}:{p.total}"
        payment, outcome = await _new_payment(
            session, mail, kind, source=SOURCE_AIRBNB_PAYOUT, external_id=external,
            paid_on=mail.received_at.date(), amount_gross=p.total, amount_net=p.total,
            booking_ref=",".join(f"{code}={amount}" for code, amount in p.stays),
        )
        return await _record(session, mail, kind, outcome, payment=payment)
    except UnreadablePaymentMail as exc:
        return await _record(session, mail, kind, "unreadable", error=str(exc))


# ── Ingest ───────────────────────────────────────────────────────

_lock = asyncio.Lock()


def _candidates():
    sender = func.lower(Mail.from_addr)
    domains = [sender.like(f"%{d}") for d in _nb_domains() + _AIRBNB_DOMAINS]
    subjects = [Mail.subject.ilike(p) for p in (  # type: ignore[union-attr]
        "%credit card payment%", "%credit card reversal%", "%auszahlung%", "%payout%")]
    seen = select(RentalMailRead.mail_id).where(RentalMailRead.mail_id != None)  # noqa: E711
    return (
        select(Mail)
        .where(or_(*domains), or_(*subjects), Mail.id.not_in(seen))  # type: ignore[union-attr]
        .order_by(Mail.received_at, Mail.id)
    )


async def _read_again(session: AsyncSession) -> int:
    """Mails nobody could read and nobody set aside, after the reader learned
    their wording. Still unreadable: the row stays as it is.

    Each attempt is a savepoint. A full rollback would expire everything the
    caller has loaded, on every pass, for as long as one such mail waits."""
    again = 0
    waiting = (await session.exec(
        select(RentalMailRead.id, RentalMailRead.mail_id)
        .where(RentalMailRead.outcome == "unreadable", RentalMailRead.dismissed_at == None,  # noqa: E711
               RentalMailRead.mail_id != None)  # noqa: E711
        .order_by(RentalMailRead.id)
    )).all()
    for read_id, mail_id in waiting:
        try:
            mail = await session.get(Mail, mail_id)
            if mail is None or classify(mail.from_addr, mail.subject or "") is None:
                continue
            async with session.begin_nested() as attempt:
                await session.delete(await session.get(RentalMailRead, read_id))
                await session.flush()
                if (await read_mail(session, mail)).outcome == "unreadable":
                    await attempt.rollback()
                    continue
            await session.commit()
            again += 1
        except Exception:
            logger.exception("Payment mail %s could not be read again", mail_id)
    return again


async def ingest_pending(session: AsyncSession) -> dict:
    """Read new payment mails, attach what waited for its booking, give
    bookings their collection, and convert the old field. Commits per mail."""
    report = {"read": 0, "unreadable": 0}
    async with _lock:
        report["read"] += await _read_again(session)
        for mail in (await session.exec(_candidates())).all():
            if classify(mail.from_addr, mail.subject or "") is None:
                continue
            try:
                row = await read_mail(session, mail)
                await session.commit()
                report["read"] += 1
                if row.outcome == "unreadable":
                    report["unreadable"] += 1
            except Exception:
                logger.exception("Payment mail %s could not be read", mail.id)
                await session.rollback()
        try:
            report["matched"] = await rental_payments.match_pending(session)
            report["collections"] = await rental_payments.fill_collections(session)
            report["converted"] = await rental_payments.convert_prepaid(session)
            report["repaired"] = await rental_payments.repair_refund_legacy(session)
            await session.commit()
        except Exception:
            logger.exception("Payment matching / conversion failed")
            await session.rollback()
    return report
