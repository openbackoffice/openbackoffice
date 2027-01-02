"""Documents dropped in, or come by mail: whose they are, where they go, and what
they prove (RENT-FIN-5).

`drop()` takes what a person throws in (PDFs, spreadsheets, an archive of them)
and answers per file. `read_mails()` runs the same over the mailboxes. Both end
in `_take()`, so a document has the same effect whichever way it came.

── Whose ────────────────────────────────────────────────────────────────────

The company comes out of the document: an account number, the platform's number
of a listing, a reservation. Never the company somebody is working in at the
moment, which is how one company's statement ends up in the other's books. A
document of a company the person does not hold gets the same answer as one of no
company at all.

── What it may change ───────────────────────────────────────────────────────

Scope sync 2027-01-01: **what a document proves, the ERP enters itself; what a
person typed, it never changes silently.** A payout, its fee and a bank tick are
proven. A booking's value and a typed amount become a question with a proposal
(`RentalPaymentReview`), and "Keep as is" closes it for good: the item's key
holds the proposal, so the same document cannot raise it again.

── The past ─────────────────────────────────────────────────────────────────

Before `rental_docs_from` a document is read, filed and matched like any other,
but raises no question and no task.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.config import settings
from app.models.accounting_filing import KIND_BANK, KIND_PURCHASE, KIND_SALES, AccountingFiling
from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.incoming_invoice import IncomingInvoice
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.models.property import Property
from app.models.rental_document import (
    ORIGIN_DROP,
    ORIGIN_MAIL,
    READ_FILED,
    READ_IGNORED,
    READ_NOTED,
    READ_UNREADABLE,
    STATUS_FILED,
    STATUS_OPEN,
    RentalDocumentRead,
    RentalExpectedDocument,
)
from app.models.rental_payment import (
    COLLECTION_PLATFORM,
    COLLECTION_WE,
    GUEST_MONEY_SOURCES,
    SOURCE_AIRBNB_PAYOUT,
    SOURCE_BOOKING_PAYOUT,
    SOURCE_NB_TRANSFER,
    SOURCE_PAYBRIDGE_CARD,
    STATE_ANNOUNCED,
    RentalPayment,
    RentalPaymentAllocation,
)
from app.models.tenant import Tenant
from app.services import accounting_filing, rental_bank_match as bank, rental_doc_reader as reader
from app.services import rental_document_tasks, rental_documents as rd, rental_payments as rp

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")
#: A typed value against a printed one.
VALUE_SLACK = Decimal("1.00")
#: Sums of a whole month, each part rounded on its own.
MONTH_SLACK = Decimal("0.05")

MAX_FILES = 50
MAX_TOTAL_BYTES = 100 * 1024 * 1024
ALLOWED = (".pdf", ".xlsx", ".csv")
#: How far back a company without rentals has its mail read.
MAIL_DAYS = 45

NOT_DEDUCTED = "Commission is invoiced separately"

# What became of one file, for the answer.
FILED, KNOWN, READ, UNREADABLE, UNKNOWN, REFUSED = (
    "filed", "known", "read", "unreadable", "unknown", "refused")

LABELS = {
    reader.KIND_PAYOUT: "Booking.com payout statement",
    reader.KIND_COMMISSION: "Booking.com commission invoice",
    reader.KIND_AIRBNB_REPORT: "Airbnb earnings report",
    reader.KIND_AIRBNB_FEES: "Airbnb service fee invoices",
    reader.KIND_BANK: "Bank statement",
    reader.KIND_PROFORMA: "Pro forma invoice",
    reader.KIND_CARD_FEES: "PayBridge invoice",
}
BANK_LABELS = {
    reader.BANK_LIST: "Bank list, money in only",
    reader.BANK_EXPORT: "Bank export",
}

#: The order matters: a payout statement teaches the ERP a listing's number,
#: which the commission invoice needs; the bank comes after what it confirms,
#: and after the card fees that tell two combinations of cards apart.
ORDER = [reader.KIND_PAYOUT, reader.KIND_AIRBNB_FEES, reader.KIND_AIRBNB_REPORT,
         reader.KIND_COMMISSION, reader.KIND_PROFORMA, reader.KIND_CARD_FEES, reader.KIND_BANK]

NOT_YOURS = "This document does not belong to a company you can work with here."


@dataclass
class Result:
    name: str
    status: str
    label: Optional[str] = None
    tenant_id: Optional[int] = None
    #: Month folder, subfolder and file name, where a copy was filed.
    filed_as: Optional[str] = None
    done: list[str] = field(default_factory=list)
    attention: list[str] = field(default_factory=list)


# ── Archives ───────────────────────────────────────────────────────────────

def is_archive(data: bytes) -> bool:
    if data[:4] != b"PK\x03\x04":
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return "[Content_Types].xml" not in z.namelist()
    except zipfile.BadZipFile:
        return True  # broken: unpack() says so


def unpack(files: Iterable[tuple[str, bytes]]) -> tuple[list[tuple[str, bytes]], list[Result]]:
    """Every document in what was dropped, and an answer for what was left out.
    In memory, and the sizes are counted while reading, not believed."""
    found: list[tuple[str, bytes]] = []
    refused: list[Result] = []
    total = 0

    def add(name: str, data: bytes) -> None:
        nonlocal total
        if len(found) >= MAX_FILES:
            refused.append(Result(name, REFUSED, attention=[f"More than {MAX_FILES} files at once."]))
        elif total + len(data) > MAX_TOTAL_BYTES:
            refused.append(Result(name, REFUSED, attention=["More than 100 MB at once."]))
        elif not data:
            refused.append(Result(name, REFUSED, attention=["The file is empty."]))
        elif len(data) > accounting_filing.MAX_UPLOAD_BYTES:
            refused.append(Result(name, REFUSED, attention=["The file is larger than 25 MB."]))
        else:
            total += len(data)
            found.append((name, data))

    for name, data in files:
        if not is_archive(data):
            add(name, data)
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    # The path inside is a label, nothing is ever written to it.
                    inner = PurePosixPath(info.filename.replace("\\", "/")).name
                    if info.is_dir() or not inner or inner.startswith(".") or "__MACOSX" in info.filename:
                        continue
                    label = f"{name}: {inner}"
                    if inner.lower().endswith(".zip"):
                        refused.append(Result(label, REFUSED, attention=["An archive inside an archive is not opened."]))
                    elif not inner.lower().endswith(ALLOWED):
                        refused.append(Result(label, REFUSED, attention=["Only PDF, XLSX and CSV files are read."]))
                    elif info.flag_bits & 0x1:
                        refused.append(Result(label, REFUSED, attention=["The file is protected by a password."]))
                    elif len(found) >= MAX_FILES:
                        refused.append(Result(label, REFUSED, attention=[f"More than {MAX_FILES} files at once."]))
                    else:
                        with z.open(info) as part:
                            add(label, part.read(accounting_filing.MAX_UPLOAD_BYTES + 1))
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError):
            refused.append(Result(name, REFUSED, attention=["The archive could not be opened."]))
    return found, refused


# ── Whose is it ────────────────────────────────────────────────────────────

def passwords_of(tenant: Tenant) -> list[str]:
    """What a bank protects its statement with: the company's account or
    registration number, in the spellings people use. Never logged."""
    out: list[str] = []
    digits = re.sub(r"\D", "", tenant.bank_account_number or "")
    if len(digits) >= 6:
        bare = digits.lstrip("0")
        out += [digits, bare, bare.zfill(9), bare.zfill(10), bare.zfill(11), bare.zfill(13)]
    number = (tenant.registration_no or "").strip()
    if len(number) >= 6:
        out += [number, re.sub(r"\D", "", number), number.replace("/", "")]
    return list(dict.fromkeys(p for p in out if p))


async def _tenants_of_refs(session: AsyncSession, refs: Iterable[str]) -> set[int]:
    wanted = [r.upper() for r in refs]
    if not wanted:
        return set()
    return set((await session.exec(
        select(Property.tenant_id).join(Booking, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(func.upper(Booking.channel_ref).in_(wanted))
    )).all())


async def company_of(session: AsyncSession, reading: reader.Reading) -> Optional[Tenant]:
    """The one company a document names, over all companies of the installation.
    The caller decides whether the person may have it."""
    tenants = list((await session.exec(select(Tenant).order_by(Tenant.id))).all())
    hits: set[int] = set()
    if reading.account:
        hits = {t.id for t in tenants if reader.same_account(t.bank_account_number, reading.account)}
    elif reading.account_tail:
        hits = {t.id for t in tenants
                if len(bank.account_of(t)) >= 7 and bank.account_of(t).endswith(reading.account_tail)}
    elif reading.property_ref:
        hits = set((await session.exec(
            select(Property.tenant_id).where(Property.booking_com_ref == reading.property_ref)
        )).all()) or await _tenants_of_refs(session, (s.ref for s in reading.stays))
    elif reading.fees:
        hits = await _tenants_of_refs(session, (f.ref for f in reading.fees))
    elif reading.kind == reader.KIND_CARD_FEES:
        # The cards and transfers it charges for, else the customer's name.
        hits = set((await session.exec(
            select(RentalPayment.tenant_id).where(or_(
                (RentalPayment.source == SOURCE_PAYBRIDGE_CARD)
                & RentalPayment.external_id.in_([c.ref for c in reading.cards]),  # type: ignore[union-attr]
                (RentalPayment.source == SOURCE_NB_TRANSFER)
                & RentalPayment.external_id.in_([c.ref for c in reading.transfers])))  # type: ignore[union-attr]
        )).all()) or {t.id for t in tenants if _same_company(reading.customer, t)}
    elif reading.kind == reader.KIND_BANK and reading.lines:
        # An export that names no account: whose lines does it repeat?
        keys = bank.line_keys(reading.lines)
        counts = (await session.exec(
            select(BankTransactionRaw.tenant_id, func.count()).where(BankTransactionRaw.line_key.in_(keys))  # type: ignore[union-attr]
            .group_by(BankTransactionRaw.tenant_id)
        )).all()
        hits = {tid for tid, n in counts if n >= 3}
    return next((t for t in tenants if t.id in hits), None) if len(hits) == 1 else None


def _same_company(name: Optional[str], tenant: Tenant) -> bool:
    plain = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    return bool(plain) and plain in {re.sub(r"[^a-z0-9]", "", (n or "").lower())
                                     for n in (tenant.name, tenant.display_name)}


async def _props(session: AsyncSession, tenant_id: int) -> dict[int, Property]:
    return {p.id: p for p in (await session.exec(
        select(Property).where(Property.tenant_id == tenant_id))).all()}


async def listing_of(session: AsyncSession, tenant_id: int, reading: reader.Reading) -> Optional[Property]:
    """The listed property behind the platform's number. Learned once, from a
    statement whose stays all belong to one listing. A stay can be booked on
    another listing than the unit it is in, so the number wins over the stays."""
    props = await _props(session, tenant_id)
    known = [p for p in props.values() if p.booking_com_ref == reading.property_ref]
    if known:
        return known[0]
    roots: set[int] = set()
    for stay in reading.stays:
        booking = await rp.booking_by_ref(session, tenant_id, stay.ref)
        if booking is not None and booking.property_id in props:
            roots.add(rd._root(props, booking.property_id).id)
    if len(roots) != 1:
        return None
    listing = props[roots.pop()]
    if listing.booking_com_ref is not None:
        return None
    listing.booking_com_ref = reading.property_ref
    session.add(listing)
    await session.flush()
    return listing


# ── Questions ──────────────────────────────────────────────────────────────

def _asks(tenant: Tenant, day: date) -> bool:
    start = rd.docs_from(tenant)
    return start is not None and day >= start


async def _guest_money(session: AsyncSession, booking_id: int) -> Decimal:
    return Decimal((await session.exec(
        select(func.coalesce(func.sum(RentalPaymentAllocation.amount), 0))
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.booking_id == booking_id,
               RentalPayment.source.in_(GUEST_MONEY_SOURCES))  # type: ignore[attr-defined]
    )).one())


def _round_rate(part: Decimal, whole: Decimal) -> bool:
    """Is `part` a plain percentage of `whole`? A commission is, when the value
    it is taken from is right, whatever the platform adds on top of the price."""
    if whole <= 0 or part <= 0:
        return False
    percent = part / whole * 100
    nearest = (percent * 2).quantize(Decimal("1")) / 2
    return 5 <= nearest <= 30 and abs(nearest / 100 * whole - part) <= Decimal("0.02")


async def _check_value(
    session: AsyncSession, tenant: Tenant, booking: Booking, gross: Decimal, commission: Optional[Decimal],
    day: date, where: str,
) -> Optional[str]:
    """The stay's value against what the platform charged the guest. Money the
    guest paid us on top (an extra night by card) belongs to the value too."""
    if booking.collection not in (None, COLLECTION_PLATFORM):
        return None
    value = Decimal(booking.booking_value) if booking.booking_value is not None else None
    extra = await _guest_money(session, booking.id)
    if value is not None:
        if any(abs(value - (gross + e)) <= VALUE_SLACK for e in (ZERO, extra)):
            return None
        if commission is not None and any(_round_rate(commission, value - e) for e in (ZERO, extra)):
            return None
    if not _asks(tenant, day):
        return None
    proposed = gross + extra
    # A fee printed as base plus VAT can be a cent off the round price behind it.
    whole = proposed.quantize(Decimal("1"))
    if abs(proposed - whole) <= bank.SAME_MONEY:
        proposed = whole.quantize(bank.CENT)
    text = f"{where} says {gross:,.2f}" + (f", plus {extra:,.2f} paid by the guest" if extra else "")
    message = f"The stay's value is {value:,.2f}, but {text}." if value is not None \
        else f"The stay has no value. {text[0].upper()}{text[1:]}."
    await rp.add_review(
        session, tenant_id=tenant.id, dedupe_key=f"value:{booking.id}:{proposed}", booking_id=booking.id,
        origin="document", kind="value_differs", message=message,
        erp_value=f"{value:,.2f}" if value is not None else None, sheet_value=f"{proposed:,.2f}",
        proposed_value=proposed,
    )
    return f"#{booking.id}: {message}"


# ── Payout statement ───────────────────────────────────────────────────────

async def _payout_of(session: AsyncSession, tenant_id: int, ref: str, booking: Optional[Booking]
                     ) -> Optional[tuple[RentalPayment, Optional[RentalPaymentAllocation]]]:
    """The payout already recorded for a reservation, whoever recorded it."""
    for payment in (await session.exec(
        select(RentalPayment).where(RentalPayment.tenant_id == tenant_id,
                                    RentalPayment.source == SOURCE_BOOKING_PAYOUT,
                                    RentalPayment.booking_ref.contains(ref))  # type: ignore[union-attr]
    )).all():
        if any(p.ref == ref for p in rp.refs_of(payment)):
            share = (await session.exec(
                select(RentalPaymentAllocation).where(
                    RentalPaymentAllocation.payment_id == payment.id,
                    RentalPaymentAllocation.booking_id == booking.id)
            )).first() if booking is not None else None
            return payment, share
    if booking is None:
        return None
    row = (await session.exec(
        select(RentalPayment, RentalPaymentAllocation)
        .join(RentalPaymentAllocation, RentalPaymentAllocation.payment_id == RentalPayment.id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.booking_id == booking.id, RentalPayment.source == SOURCE_BOOKING_PAYOUT)
        .order_by(RentalPayment.id)
    )).first()
    return (row[0], row[1]) if row else None


async def _apply_payout(session: AsyncSession, tenant: Tenant, reading: reader.Reading, out: Result) -> list[int]:
    """One movement per day money was paid out, with the shares printed on the
    statement. Returns the stays it covers."""
    covered: list[int] = []
    for paid_on in sorted({s.paid_on for s in reading.stays}):
        stays = [s for s in reading.stays if s.paid_on == paid_on]
        net = sum((s.net for s in stays), ZERO)
        found: list[tuple[reader.Stay, Optional[Booking], Optional[tuple]]] = []
        for stay in stays:
            booking = await rp.booking_by_ref(session, tenant.id, stay.ref)
            if booking is not None:
                covered.append(booking.id)
            found.append((stay, booking, await _payout_of(session, tenant.id, stay.ref, booking)))
        names = ", ".join(f"#{b.id}" for _, b, _ in found if b is not None)
        strangers = [s.ref for s, b, _ in found if b is None]

        external_id = f"{reading.property_ref}/{paid_on.isoformat()}"
        taken = (await session.exec(
            select(RentalPayment.id).where(RentalPayment.tenant_id == tenant.id,
                                           RentalPayment.source == SOURCE_BOOKING_PAYOUT,
                                           RentalPayment.external_id == external_id))).first()
        if taken is None and all(known is None for _, _, known in found):
            fee = sum((s.fee or ZERO for s in stays), ZERO)
            payment = RentalPayment(
                tenant_id=tenant.id, source=SOURCE_BOOKING_PAYOUT,
                external_id=external_id, paid_on=paid_on,
                amount_gross=net + fee, fee=fee, amount_net=net,
                currency=reading.currency or regional.effective_currency(tenant), state=STATE_ANNOUNCED,
                booking_ref=rp.write_refs([rp.RefShare(s.ref, s.net, s.fee or ZERO) for s in stays]),
                origin="document", note=NOT_DEDUCTED if all(s.fee is None for s in stays) else None,
            )
            session.add(payment)
            await session.flush()
            await rp.attach_refs(session, payment)
            out.done.append(f"Payout of {paid_on:%d %b %Y}, {net:,.2f}, recorded" + (f" for {names}" if names else ""))
        else:
            await _compare_payout(session, tenant, paid_on, net, found, out)
        if strangers:
            out.attention.append(
                f"No booking with the number {', '.join(strangers)} yet. The payout attaches itself once there is one.")
        for stay, booking, _ in found:
            if booking is not None:
                said = await _check_value(session, tenant, booking, stay.gross, stay.commission, paid_on,
                                          "the payout statement")
                if said:
                    out.attention.append(said)
    await session.flush()
    return covered


async def _compare_payout(session: AsyncSession, tenant: Tenant, paid_on: date, net: Decimal,
                          found: list, out: Result) -> None:
    """A payout that is already recorded is compared, never recorded twice."""
    off = []
    for stay, booking, known in found:
        label = f"#{booking.id}" if booking is not None else stay.ref
        if known is None:
            off.append(f"{label} is missing from the recorded payout")
            continue
        payment, share = known
        alone = len(rp.refs_of(payment)) <= 1
        if share is None:
            have = rp.net_of(payment) if alone else stay.net
        elif share.fee is None and payment.fee is None and alone:
            have = rp.net_of(payment)
        else:
            have = Decimal(share.amount) - Decimal(share.fee or 0)
        if abs(have - stay.net) > bank.SAME_MONEY:
            off.append(f"{label}: recorded {have:,.2f}, the statement says {stay.net:,.2f}")
        elif alone and payment.fee is None:
            # The fee was simply not known. The document proves it.
            fee = stay.fee or ZERO
            payment.fee, payment.amount_net, payment.amount_gross = fee, stay.net, stay.net + fee
            session.add(payment)
            if share is not None:
                share.amount, share.fee = stay.net + fee, fee
                session.add(share)
    if not off:
        out.done.append(f"Payout of {paid_on:%d %b %Y}, {net:,.2f}, was already recorded and agrees")
        return
    text = f"Payout of {paid_on:%d %b %Y}: {'; '.join(off)}."
    out.attention.append(text)
    if _asks(tenant, paid_on):
        booking = next((b for _, b, _ in found if b is not None), None)
        await rp.add_review(
            session, tenant_id=tenant.id, booking_id=booking.id if booking else None, origin="document",
            kind="payout_differs", dedupe_key=f"payout:{paid_on}:{net}", message=text)


# ── Airbnb ─────────────────────────────────────────────────────────────────

async def settle_airbnb_fees(session: AsyncSession, tenant: Tenant) -> tuple[list[str], list[str]]:
    """Put the fees known from invoices on the payouts they belong to. The
    payout mail names only the net, so gross is net plus fee, on the payment AND
    on its share: the booking page reads the one, profit and loss the other.
    Returns what was recorded, and what a person has to look at."""
    fees: dict[str, Decimal] = {}
    for read in (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id,
                                         RentalDocumentRead.rule == reader.KIND_AIRBNB_FEES,
                                         RentalDocumentRead.outcome.in_([READ_FILED, READ_NOTED]))  # type: ignore[attr-defined]
        .order_by(RentalDocumentRead.id)
    )).all():
        # Last file wins: the same invoice is on the file in either language.
        fees.update({f["ref"]: Decimal(f["amount"]) for f in read.facts.get("fees", [])})
    done: list[str] = []
    asked: list[str] = []
    if not fees:
        return done, asked
    for payment in (await session.exec(
        select(RentalPayment).where(RentalPayment.tenant_id == tenant.id,
                                    RentalPayment.source == SOURCE_AIRBNB_PAYOUT,
                                    RentalPayment.fee == None)  # noqa: E711
        .order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all():
        parts = rp.refs_of(payment)
        if not parts or any(p.ref not in fees for p in parts):
            continue
        net = rp.net_of(payment)
        shares = [rp.RefShare(p.ref, net if len(parts) == 1 else p.net, fees[p.ref]) for p in parts]
        if any(s.net is None for s in shares):
            continue
        payment.fee = sum((s.fee for s in shares), ZERO)
        payment.amount_net, payment.amount_gross = net, net + payment.fee
        payment.booking_ref = rp.write_refs(shares)
        payment.updated_at = datetime.utcnow()
        session.add(payment)
        rows = list((await session.exec(
            select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id))).all())
        for share in shares:
            booking = await rp.booking_by_ref(session, tenant.id, share.ref)
            row = next((r for r in rows if booking is not None and r.booking_id == booking.id), None)
            if row is None and len(rows) == len(shares) == 1:
                row = rows[0]  # a person put it on this stay
                booking = await session.get(Booking, row.booking_id)
            if row is None:
                continue
            row.amount, row.fee = share.net + share.fee, share.fee
            session.add(row)
            done.append(f"Fee of {share.fee:,.2f} recorded on #{row.booking_id}")
            said = await _check_value(session, tenant, booking, Decimal(row.amount), None, payment.paid_on, "Airbnb")
            if said:
                asked.append(said)
    await session.flush()
    return done, asked


async def _check_report(session: AsyncSession, tenant: Tenant, reading: reader.Reading, out: Result) -> None:
    rows = (await session.exec(
        select(RentalPayment).where(RentalPayment.tenant_id == tenant.id,
                                    RentalPayment.source == SOURCE_AIRBNB_PAYOUT,
                                    RentalPayment.paid_on >= reading.period_start,
                                    RentalPayment.paid_on <= reading.period_end)
    )).all()
    have = sum((rp.net_of(p) for p in rows), ZERO)
    if abs(have - reading.total) <= MONTH_SLACK:
        out.done.append(f"{len(rows)} payouts, {reading.total:,.2f}, agree with the report")
        return
    text = (f"Airbnb reports {reading.total:,.2f} paid out in {reading.period_start:%B %Y}, "
            f"recorded are {have:,.2f}.")
    out.attention.append(text)
    if _asks(tenant, reading.period_start):
        await rp.add_review(session, tenant_id=tenant.id, origin="document", kind="payout_differs",
                            dedupe_key=f"airbnb:{reading.period_start:%Y-%m}:{reading.total}", message=text)


# ── Commission invoice ─────────────────────────────────────────────────────

async def _statement_stays(session: AsyncSession, tenant_id: int, property_ref: str) -> dict[str, dict]:
    stays: dict[str, dict] = {}
    for read in (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant_id,
                                         RentalDocumentRead.rule == reader.KIND_PAYOUT,
                                         RentalDocumentRead.property_ref == property_ref,
                                         RentalDocumentRead.outcome.in_([READ_FILED, READ_NOTED]))  # type: ignore[attr-defined]
        .order_by(RentalDocumentRead.id)
    )).all():
        stays.update({s["ref"]: s for s in read.facts.get("stays", [])})
    return stays


async def check_commissions(session: AsyncSession, tenant: Tenant, user_id: Optional[int] = None) -> dict[int, str]:
    """Hold every commission invoice not settled yet against the payouts of its
    month. Runs again when a statement comes later. Returns read id -> text."""
    said: dict[int, str] = {}
    props = await _props(session, tenant.id)
    for read in (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id,
                                         RentalDocumentRead.rule == reader.KIND_COMMISSION,
                                         RentalDocumentRead.outcome.in_([READ_FILED, READ_NOTED]))  # type: ignore[attr-defined]
        .order_by(RentalDocumentRead.id)
    )).all():
        if read.facts.get("checked"):
            continue
        listing = next((p for p in props.values() if p.booking_com_ref == read.property_ref), None)
        if listing is None or read.period_start is None or read.period_end is None:
            continue
        month = f"{read.period_start:%B %Y}"
        total, sales = Decimal(read.facts["total"]), Decimal(read.facts["gross"])
        commission, vat = Decimal(read.facts["commission"]), Decimal(read.facts["vat"])
        stays = [s for s in (await _statement_stays(session, tenant.id, read.property_ref)).values()
                 if read.period_start <= date.fromisoformat(s["check_out"]) <= read.period_end]
        family = [pid for pid in props if rd._root(props, pid).id == listing.id]
        bookings = [b for b in (await session.exec(
            select(Booking).where(Booking.property_id.in_(family), Booking.status != "cancelled",  # type: ignore[attr-defined]
                                  Booking.check_out >= read.period_start, Booking.check_out <= read.period_end)
        )).all() if rd._channel(b) == "booking_com"]
        seen = {s["ref"] for s in stays}
        waiting = [b for b in bookings if b.collection == COLLECTION_PLATFORM and (b.channel_ref or "") not in seen]
        own = [b for b in bookings if b.collection == COLLECTION_WE]
        if waiting or not (stays or own):
            said[read.id] = f"To be checked against the payout statement with the stays leaving in {month}"
            continue

        kept = sum((Decimal(s["fee"]) for s in stays if s.get("fee") is not None), ZERO)
        deducted = any(s.get("fee") is not None for s in stays)
        rate = commission / sales if sales else ZERO
        before_tax = total - vat
        own_value = sum((Decimal(b.booking_value or 0) for b in own), ZERO)
        slack = MONTH_SLACK + VALUE_SLACK * len(own)
        if deducted or not stays:
            # Stays we collect for ourselves are on the invoice, in no payout.
            expected = kept + own_value * rate * (1 + (vat / before_tax if before_tax else 0))
            agrees = abs(total - expected) <= slack
            against = f"{expected:,.2f}"
        else:
            charged = sum((Decimal(s["gross"]) for s in stays), ZERO) + own_value
            agrees = abs(sales - charged) <= slack + VALUE_SLACK * len(stays)
            against = f"commission on {charged:,.2f} of stays, where the invoice has {sales:,.2f}"

        # Kept from the payouts or not: the statement knows, the sentence on the
        # invoice is the fallback.
        to_pay = not deducted if stays else read.facts.get("netted") is False
        if to_pay and read.incoming_invoice_id is None:
            draft = await _draft(session, tenant, read, user_id)
            read.incoming_invoice_id = draft.id
            said[read.id] = f"{total:,.2f} was not deducted. It waits as a draft in Finance, due {draft.due_date:%d %b %Y}"
        elif agrees:
            said[read.id] = f"{total:,.2f} agrees with the payouts of {month}"
        if not agrees:
            text = f"Commission invoice {read.number} of {month} is {total:,.2f}, expected {against}."
            said[read.id] = f"{said[read.id]}. {text}" if read.id in said else text
            if _asks(tenant, read.period_start):
                await rp.add_review(session, tenant_id=tenant.id, origin="document", kind="invoice_total_differs",
                                    dedupe_key=f"commission:{read.number}", message=text)
        read.facts = {**read.facts, "checked": True}
        session.add(read)
    await session.flush()
    return said


# ── Card processor's invoice ───────────────────────────────────────────────

async def check_card_fees(session: AsyncSession, tenant: Tenant) -> dict[int, tuple[list[str], list[str]]]:
    """Hold every card invoice against the fees on the transfers. The cards of a
    transfer can be on the invoice of the month before, so all of them count, and
    a transfer the bank has not shown yet waits. Returns read id -> (agrees, asked)."""
    reads = await bank.card_invoices(session, tenant.id)
    printed = bank.printed_fees(reads)
    said: dict[int, tuple[list[str], list[str]]] = {}
    for read in reads:
        if read.facts.get("checked"):
            continue
        agrees: list[str] = []
        asked: list[str] = []
        open_ends = False
        for charge in read.facts.get("transfers", []):
            transfer = (await session.exec(
                select(RentalPayment).where(RentalPayment.tenant_id == tenant.id,
                                            RentalPayment.source == SOURCE_NB_TRANSFER,
                                            RentalPayment.external_id == charge["ref"])
            )).first()
            cards = [] if transfer is None else list((await session.exec(
                select(RentalPayment).where(RentalPayment.settled_by_payment_id == transfer.id))).all())
            if not cards or any(c.external_id not in printed for c in cards):
                open_ends = True
                continue
            expected = sum((printed[c.external_id] for c in cards), Decimal(charge["amount"]))
            if transfer.fee is not None and abs(Decimal(transfer.fee) - expected) <= bank.SAME_MONEY:
                agrees.append(f"Transfer {charge['ref']}: fee of {expected:,.2f} agrees")
                continue
            text = (f"Transfer {charge['ref']}: the PayBridge invoice charges {expected:,.2f}, recorded is "
                    f"{f'{Decimal(transfer.fee):,.2f}' if transfer.fee is not None else 'no fee'}.")
            asked.append(text)
            if _asks(tenant, transfer.paid_on):
                await rp.add_review(session, tenant_id=tenant.id, origin="document", kind="invoice_total_differs",
                                    dedupe_key=f"card_fee:{charge['ref']}:{expected}", payment_id=transfer.id,
                                    message=text)
        said[read.id] = (agrees, asked)
        if not open_ends:
            read.facts = {**read.facts, "checked": True}
            session.add(read)
    await session.flush()
    return said


async def _unknown_cards(session: AsyncSession, tenant: Tenant, reading: reader.Reading, out: Result) -> None:
    """A card payment the processor charged for and the ERP never heard of: money
    a guest paid that is on no stay."""
    known = set((await session.exec(
        select(RentalPayment.external_id).where(
            RentalPayment.tenant_id == tenant.id, RentalPayment.source == SOURCE_PAYBRIDGE_CARD,
            RentalPayment.external_id.in_([c.ref for c in reading.cards]))  # type: ignore[union-attr]
    )).all())
    for card in reading.cards:
        if card.ref in known or not _asks(tenant, card.day):
            continue
        text = (f"The PayBridge invoice charges {card.amount:,.2f} for card payment {card.ref} of "
                f"{card.day:%d %b %Y}, which is not recorded.")
        out.attention.append(text)
        await rp.add_review(session, tenant_id=tenant.id, origin="document", kind="card_unknown",
                            dedupe_key=f"card_unknown:{card.ref}", message=text)


async def _draft(session: AsyncSession, tenant: Tenant, read: RentalDocumentRead, user_id: Optional[int]
                 ) -> IncomingInvoice:
    """The invoice as a draft in Finance, or the one somebody recorded already."""
    from app.services import document_intake
    from app.services.document_scanner import ScannedInvoice

    total = Decimal(read.facts["total"])
    issued = date.fromisoformat(read.facts["issued_on"])
    due = date.fromisoformat(read.facts["due_on"]) if read.facts.get("due_on") else None
    existing = (await session.exec(
        select(IncomingInvoice).where(
            IncomingInvoice.tenant_id == tenant.id, IncomingInvoice.amount == total,
            or_(IncomingInvoice.counterparty_reference_to_use == read.number, IncomingInvoice.issue_date == issued),
            IncomingInvoice.counterparty_name.ilike("%booking.com%"))  # type: ignore[attr-defined]
    )).first()
    if existing is not None:
        return existing
    filing = await session.get(AccountingFiling, read.filing_id) if read.filing_id else None
    return await document_intake.create_draft_from_scan(
        session, tenant_id=tenant.id,
        scanned=ScannedInvoice(
            counterparty_name="Booking.com B.V.", amount=total, currency=read.facts.get("currency"),
            issue_date=issued, due_date=due, counterparty_reference_to_use=read.number, confidence="high"),
        external_ref=filing.target if filing else "", file_name=read.filename, fallback_date=issued,
        created_by_user_id=user_id,
    )


# ── Pro forma ──────────────────────────────────────────────────────────────

def _name_words(name: Optional[str]) -> set[str]:
    text = unicodedata.normalize("NFKD", name or "")
    return set(re.findall(r"[^\W\d_]+", "".join(c for c in text if not unicodedata.combining(c)).lower()))


def _same_guest(a: Optional[str], b: Optional[str]) -> bool:
    """One name, or one of the two is only a part of it (a first name)."""
    x, y = _name_words(a), _name_words(b)
    return bool(x and y) and (x <= y or y <= x)


async def _check_proforma(session: AsyncSession, tenant: Tenant, reading: reader.Reading, out: Result) -> None:
    """Name, days and total against the booking. It proves no payment and closes
    no document: only an invoice from Finance does (scope sync)."""
    rows = [b for b in (await session.exec(
        select(Booking).join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id == tenant.id, Booking.status != "cancelled")
    )).all() if _same_guest(b.guest_name, reading.guest)
        and abs((b.check_in - reading.check_in).days) <= 14]
    exact = [b for b in rows if (b.check_in, b.check_out) == (reading.check_in, reading.check_out)]
    rows = exact or rows
    if len(rows) != 1:
        out.attention.append(f"No single booking of {reading.guest} around {reading.check_in:%d %b %Y} was found.")
        return
    booking = rows[0]
    dates = (booking.check_in, booking.check_out) != (reading.check_in, reading.check_out)
    value = Decimal(booking.booking_value) if booking.booking_value is not None else None
    amount = value is None or abs(value - reading.total) > VALUE_SLACK
    if not dates and not amount:
        out.done.append(f"Agrees with #{booking.id}")
        return
    when = worth = ""
    if dates:
        when = (f"{reading.check_in:%d %b} to {reading.check_out:%d %b %Y} (booking: "
                    f"{booking.check_in:%d %b} to {booking.check_out:%d %b %Y})")
    if amount:
        worth = f"{reading.total:,.2f} (booking: {f'{value:,.2f}' if value is not None else 'no value'})"
    name = f"Pro forma {reading.number or ''}".strip()
    out.attention.append(f"#{booking.id}: {name} says {' and '.join(t for t in (when, worth) if t)}.")
    if _asks(tenant, reading.check_out):
        # Two questions when both differ: taking the amount says nothing about the days.
        key = f"proforma:{booking.id}:{reading.check_in}:{reading.check_out}:{reading.total}"
        common = dict(tenant_id=tenant.id, booking_id=booking.id, origin="document")
        if amount:
            await rp.add_review(
                session, **common, kind="value_differs", dedupe_key=key, message=f"{name} says {worth}.",
                erp_value=f"{value:,.2f}" if value is not None else None,
                sheet_value=f"{reading.total:,.2f}", proposed_value=reading.total)
        if dates:
            await rp.add_review(
                session, **common, kind="dates_differ", dedupe_key=f"{key}:dates" if amount else key,
                message=f"{name} says {when}.")


# ── Bank ───────────────────────────────────────────────────────────────────

async def _apply_bank(session: AsyncSession, tenant: Tenant, reading: reader.Reading, batch: str,
                      today: date, out: Result, may_see_bank: bool) -> None:
    new = await bank.store(session, tenant, reading, batch)
    out.done.append(f"{new} of {len(reading.lines)} lines are new" if new else
                    f"All {len(reading.lines)} lines were known already")
    if not await _has_rentals(session, tenant.id):
        return
    report = await bank.run(session, tenant, today, rd.docs_from(tenant))
    for m in report.matched:
        stays = ", ".join(f"#{b}" for b in m.booking_ids)
        out.done.append(f"{m.day:%d %b} {m.amount:,.2f}: {m.text}" + (f" for {stays}" if stays else ""))
    for m in report.unsolved:
        if _asks(tenant, m.day):
            out.attention.append(f"{m.day:%d %b} {m.amount:,.2f}: no single combination of card payments explains it")
    unknown = [m for m in report.unknown if _asks(tenant, m.day)]
    if may_see_bank:
        out.attention += [f"{m.day:%d %b} {m.amount:,.2f}: {m.text}. Is this a stay?" for m in unknown]
    elif unknown:
        out.attention.append(f"{len(unknown)} bank {'line needs' if len(unknown) == 1 else 'lines need'} "
                             "somebody with access to Finance")


async def _has_rentals(session: AsyncSession, tenant_id: int) -> bool:
    return (await session.exec(select(Property.id).where(Property.tenant_id == tenant_id).limit(1))).first() is not None


# ── Filing ─────────────────────────────────────────────────────────────────

@dataclass
class Place:
    kind: str
    day: date
    name: str
    #: The month the document is about, as the expected rows name it.
    month: date


def place_of(reading: reader.Reading, name: str, today: date) -> Optional[Place]:
    """Where a document goes and what it is called there. None: not filed, or
    not yet, because its month is not over and the platform will reissue it."""
    start = reading.period_start
    month = rd.month_start(start) if start else None
    if reading.kind in (reader.KIND_PAYOUT, reader.KIND_AIRBNB_REPORT, reader.KIND_AIRBNB_FEES):
        if month is None or rd.next_month(month) > today:
            return None
        if reading.kind == reader.KIND_PAYOUT:
            return Place(KIND_SALES, rd.month_end(month), f"BK_Payout_{month:%Y-%m}_{reading.property_ref}.pdf", month)
        if reading.kind == reader.KIND_AIRBNB_REPORT:
            return Place(KIND_SALES, rd.month_end(month), f"ABNB_Report_{month:%Y-%m}.pdf", month)
        return Place(KIND_PURCHASE, rd.month_end(month), f"ABNB_Fees_{month:%Y-%m}.pdf", month)
    if reading.kind == reader.KIND_CARD_FEES:
        return Place(KIND_PURCHASE, reading.issued_on, f"PB_Invoice_{month:%Y-%m}_{reading.number}.pdf", month)
    if reading.kind == reader.KIND_COMMISSION:
        return Place(KIND_PURCHASE, reading.issued_on, f"BK_Commission_{month:%Y-%m}_{reading.number}.pdf", month)
    if reading.kind == reader.KIND_BANK:
        end = reading.period_end
        if reading.form == reader.BANK_MONTHLY:
            stem = f"Statement_{end.isoformat()}" + (f"_No{reading.number}" if reading.number else "")
        else:
            word = "Statement" if reading.form == reader.BANK_MULTI else "Transactions"
            stem = f"{word}_{start.isoformat()}_to_{end.isoformat()}"
        ext = ".xlsx" if reading.form == reader.BANK_EXPORT else ".pdf"
        return Place(KIND_BANK, end, stem + ext, rd.month_start(end))
    return None


def _same_document(reading: reader.Reading, read: RentalDocumentRead) -> bool:
    """The same document in another language or downloaded again: other bytes,
    the same figures."""
    facts = read.facts or {}
    if (read.rule, read.property_ref, read.number) != (reading.kind, reading.property_ref, reading.number):
        return False
    mine = reading.facts()
    if reading.kind == reader.KIND_PAYOUT:
        def stays(f: dict) -> list:
            return sorted((s["ref"], s["paid_on"], s["net"]) for s in f.get("stays", []))
        return mine["period_start"] == facts.get("period_start") and stays(mine) == stays(facts)
    keys = ("period_start", "period_end", "total", "form", "account", "account_tail", "fees", "line_count")
    return reading.kind != reader.KIND_PROFORMA and all(mine.get(k) == facts.get(k) for k in keys)


async def _rows(session: AsyncSession, tenant_id: int, rule: str) -> list[RentalExpectedDocument]:
    return list((await session.exec(
        select(RentalExpectedDocument).where(RentalExpectedDocument.tenant_id == tenant_id,
                                             RentalExpectedDocument.rule == rule)
        .order_by(RentalExpectedDocument.id)
    )).all())


async def _filed_by_hand(session: AsyncSession, tenant_id: int, reading: reader.Reading, place: Place,
                         listing: Optional[Property]) -> Optional[RentalExpectedDocument]:
    """The row somebody already uploaded this document to, before or beside the
    drop. Its bytes are not kept, so the row's own month and listing decide."""
    # One the ERP read itself is no stranger's: a statement issued again with
    # other figures is another document.
    read = set((await session.exec(
        select(RentalDocumentRead.filing_id).where(RentalDocumentRead.tenant_id == tenant_id,
                                                   RentalDocumentRead.rule == reading.kind)
    )).all())
    for row in await _rows(session, tenant_id, reading.kind):
        if row.status != STATUS_FILED or row.filing_id is None or row.filing_id in read:
            continue
        if reading.kind == reader.KIND_PAYOUT:
            hit = listing is not None and row.property_id == listing.id and (
                row.dedupe_key == f"{reading.kind}:{place.month:%Y-%m}:{listing.id}"
                or bool(rd.DAY_KEY.match(row.dedupe_key)) and row.file_day == max(s.paid_on for s in reading.stays))
        elif reading.kind == reader.KIND_COMMISSION:
            hit = row.doc_ref == reading.number or (
                listing is not None and row.dedupe_key == f"{reading.kind}:{place.month:%Y-%m}:{listing.id}")
        else:
            hit = (reading.kind in (reader.KIND_AIRBNB_REPORT, reader.KIND_AIRBNB_FEES, reader.KIND_CARD_FEES)
                   and row.dedupe_key == f"{reading.kind}:{place.month:%Y-%m}")
        if hit:
            return row
    return None


async def _close_rows(session: AsyncSession, tenant: Tenant, reading: reader.Reading, place: Place, *,
                      read: RentalDocumentRead, listing: Optional[Property], covered: list[int],
                      user_id: Optional[int]) -> int:
    """Close every expected row this document answers."""
    now = datetime.utcnow()
    rows = await _rows(session, tenant.id, reading.kind)
    key = f"{reading.kind}:{place.month:%Y-%m}"
    if reading.kind == reader.KIND_COMMISSION:
        if listing is not None:
            key = f"{key}:{listing.id}"
            hits = [r for r in rows if r.dedupe_key == key]
        else:
            # Whose listing is not known yet: the month's only open row, else a
            # row of its own, which also tells the mail filing it is done.
            hits = [r for r in rows if r.dedupe_key.startswith(f"{key}:") and r.status == STATUS_OPEN]
            hits = hits if len(hits) == 1 else []
            key = f"mail:{reading.kind}:{reading.number}"
    elif reading.kind == reader.KIND_PAYOUT:
        # A row may name stays two statements pay out; it waits for both.
        done = set(covered)
        for other in (await session.exec(
            select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id,
                                             RentalDocumentRead.rule == reader.KIND_PAYOUT,
                                             RentalDocumentRead.filing_id != None)  # noqa: E711
        )).all():
            done |= set(other.facts.get("booking_ids", []))
        # The month's own statement answers its row, whichever stays the plan
        # thought it would hold.
        key = f"{key}:{listing.id}" if listing is not None else ""
        hits = [r for r in rows if r.dedupe_key == key or (r.booking_ids and set(r.booking_ids) <= done)]
    elif reading.kind == reader.KIND_BANK:
        hits = []  # see close_bank_months
    else:
        hits = [r for r in rows if r.dedupe_key == key]
    closed = 0
    for row in hits:
        # A row somebody closed without a file gets the file it was missing.
        if row.status == STATUS_OPEN or row.filing_id is None:
            closed += row.status == STATUS_OPEN
            _mark_filed(session, row, read, user_id, now)
    if not hits and key and reading.kind != reader.KIND_BANK:
        await _add_filed_row(session, tenant, reading.kind, key, place, read, listing)
    return closed


def _mark_filed(session: AsyncSession, row: RentalExpectedDocument, read: RentalDocumentRead,
                user_id: Optional[int], now: datetime) -> None:
    row.status, row.filing_id, row.mail_id = STATUS_FILED, read.filing_id, read.mail_id
    row.doc_ref = read.number or row.doc_ref
    row.closed_at, row.updated_at, row.closed_by_user_id = now, now, user_id
    session.add(row)


async def _add_filed_row(session: AsyncSession, tenant: Tenant, rule: str, key: str, place: Place,
                         read: RentalDocumentRead, listing: Optional[Property]) -> None:
    """A document that came before the plan asked for it: under the plan's own
    key, so the plan finds it there and asks nobody."""
    now = datetime.utcnow()
    title = f"{rd.RULES[rule].label} {place.month:%B %Y}" + (f", {listing.name}" if listing is not None else "")
    session.add(RentalExpectedDocument(
        tenant_id=tenant.id, rule=rule, dedupe_key=key, title=title, doc_ref=read.number,
        property_id=listing.id if listing is not None else None, month=place.month, file_day=place.day,
        available_from=place.day, due_on=place.day, owner_role=rd.RULES[rule].owner, status=STATUS_FILED, filing_id=read.filing_id,
        mail_id=read.mail_id, closed_at=now, updated_at=now,
    ))
    await session.flush()


async def close_bank_months(session: AsyncSession, tenant: Tenant, read: RentalDocumentRead,
                            user_id: Optional[int], out: Optional[Result] = None) -> int:
    """A month's statement is there when the bank's own monthly statement ends in
    it, or when the ledger holds every line of the month, from whatever files."""
    closed, now = 0, datetime.utcnow()
    rows = [r for r in await _rows(session, tenant.id, reader.KIND_BANK) if r.status == STATUS_OPEN]
    touched = [r for r in rows if read.period_start and read.period_end
               and read.period_start <= rd.month_end(r.file_day) and read.period_end >= rd.month_start(r.file_day)]
    for row in touched:
        official = (read.facts.get("form") == reader.BANK_MONTHLY
                    and rd.month_start(read.period_end) == rd.month_start(row.file_day))
        state = bank.Coverage(True) if official else await bank.coverage(
            session, tenant, rd.month_start(row.file_day), rd.month_end(row.file_day))
        if state.complete and read.filing_id is not None:
            _mark_filed(session, row, read, user_id, now)
            closed += 1
        elif out is not None and state.reason:
            out.attention.append(f"{row.title} stays open. {state.reason}")
    await session.flush()
    return closed


# ── One document ───────────────────────────────────────────────────────────

async def _lock(session: AsyncSession, tenant_id: int) -> None:
    """A drop and the ten-minute pass must not work on one company at once."""
    await session.exec(select(func.pg_advisory_xact_lock(func.hashtext("rental-documents"), tenant_id)))


async def _take(
    session: AsyncSession, name: str, data: bytes, reading: reader.Reading, tenant: Tenant, *,
    origin: str, user_id: Optional[int], today: date, may_see_bank: bool, mail_id: Optional[int] = None,
    move_from: Optional[str] = None,
) -> tuple[Result, list[AccountingFiling]]:
    """Everything one readable document of a known company does. No commit.
    `move_from`: it lies in the accounting folder already and is moved, not copied."""
    await _lock(session, tenant.id)
    label = BANK_LABELS.get(reading.form or "", LABELS[reading.kind])
    out = Result(name, READ, label=label, tenant_id=tenant.id)
    sha = hashlib.sha256(data).hexdigest()
    read = (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id, RentalDocumentRead.sha256 == sha)
    )).first()
    if read is not None and read.outcome in (READ_FILED, READ_NOTED) and (
            read.filing_id is not None or place_of(reading, name, today) is None):
        out.status, out.filed_as = KNOWN, await _filed_as(session, read.filing_id)
        out.done.append("Already filed" if read.filing_id else "Already read")
        return out, []
    if read is None:
        read = RentalDocumentRead(tenant_id=tenant.id, sha256=sha, filename=name[:200], rule=reading.kind,
                                  origin=origin, mail_id=mail_id, created_by_user_id=user_id)
    read.rule, read.number, read.property_ref = reading.kind, reading.number, reading.property_ref
    read.period_start, read.period_end = reading.period_start, reading.period_end
    checked = (read.facts or {}).get("checked")
    read.facts, read.reason = reading.facts(), reading.reason
    if checked:
        read.facts = {**read.facts, "checked": True}
    if not reading.ok:
        read.outcome = READ_UNREADABLE
        session.add(read)
        out.status = UNREADABLE
        out.attention.append(f"{reading.reason} Nothing of it was used.")
        return out, []

    twin = next((r for r in (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id,
                                         RentalDocumentRead.rule == reading.kind,
                                         RentalDocumentRead.sha256 != sha,
                                         RentalDocumentRead.outcome.in_([READ_FILED, READ_NOTED]))  # type: ignore[attr-defined]
        .order_by(RentalDocumentRead.id.desc())  # type: ignore[union-attr]
    )).all() if _same_document(reading, r)), None)
    if twin is not None and (twin.filing_id is not None or place_of(reading, name, today) is None):
        read.outcome, read.filing_id = twin.outcome, twin.filing_id
        read.facts = dict(twin.facts)
        session.add(read)
        out.status, out.filed_as = KNOWN, await _filed_as(session, twin.filing_id)
        out.done.append("Already filed, the same document in another copy or language" if twin.filing_id
                        else "Already read, the same document in another copy or language")
        return out, []

    # What it proves.
    read.outcome = READ_NOTED
    listing: Optional[Property] = None
    covered: list[int] = []
    if reading.property_ref:
        listing = await listing_of(session, tenant.id, reading)
    if reading.kind == reader.KIND_PAYOUT:
        covered = await _apply_payout(session, tenant, reading, out)
        read.facts = {**read.facts, "booking_ids": covered}
    elif reading.kind == reader.KIND_AIRBNB_REPORT:
        await _check_report(session, tenant, reading, out)
    elif reading.kind == reader.KIND_PROFORMA:
        await _check_proforma(session, tenant, reading, out)
    elif reading.kind == reader.KIND_CARD_FEES:
        await _unknown_cards(session, tenant, reading, out)
    session.add(read)
    await session.flush()
    if reading.kind == reader.KIND_BANK:
        await _apply_bank(session, tenant, reading, uuid.uuid4().hex, today, out, may_see_bank)
    elif reading.kind == reader.KIND_AIRBNB_FEES:
        done, asked = await settle_airbnb_fees(session, tenant)
        out.done += done
        out.attention += asked

    # Where it goes.
    queued: list[AccountingFiling] = []
    place = place_of(reading, name, today)
    if place is None:
        if reading.kind != reader.KIND_PROFORMA:
            out.done.append(f"Its figures are in. Drop it again when {reading.period_start:%B %Y} is over, "
                            "then it is filed")
    else:
        by_hand = await _filed_by_hand(session, tenant.id, reading, place, listing)
        if by_hand is not None:
            read.filing_id, read.outcome = by_hand.filing_id, READ_FILED
            out.status = KNOWN
            out.done.insert(0, "Already filed, no second copy")
        else:
            filing = await accounting_filing._queue(
                session, tenant=tenant, kind=place.kind, day=place.day,
                filename=await _free_name(session, tenant.id, place.name),
                dedupe_key=f"rentaldoc:read:{tenant.id}:{sha}", data=None if move_from else data,
                move_from=move_from, user_id=user_id)
            if filing is None:
                out.attention.append(f"Not filed: no accounting folder is set for this company ({rd.COMPANY_SETTINGS}).")
            else:
                read.filing_id, read.outcome = filing.id, READ_FILED
                out.status = FILED
                queued.append(filing)
        out.filed_as = await _filed_as(session, read.filing_id)
    session.add(read)
    await session.flush()
    if place is not None and read.filing_id is not None:
        if reading.kind == reader.KIND_BANK:
            closed = await close_bank_months(session, tenant, read, user_id, out)
        else:
            closed = await _close_rows(session, tenant, reading, place, read=read, listing=listing,
                                       covered=covered, user_id=user_id)
        if closed:
            out.done.append("1 expected document closed" if closed == 1 else f"{closed} expected documents closed")
    if reading.kind in (reader.KIND_COMMISSION, reader.KIND_PAYOUT):
        said = await check_commissions(session, tenant, user_id)
        if read.id in said:
            out.done.append(said[read.id])
    elif reading.kind == reader.KIND_CARD_FEES:
        agrees, asked = (await check_card_fees(session, tenant)).get(read.id, ([], []))
        out.done += agrees
        out.attention += asked
    await rental_document_tasks.sync(session, tenant)
    return out, queued


async def _free_name(session: AsyncSession, tenant_id: int, name: str) -> str:
    """Another document of the same month and kind (issued again, say) gets a
    name of its own: nothing in the accounting folder is ever written over."""
    stem, _, ext = name.rpartition(".")
    for n in range(2, 20):
        if await rd._filed_already(session, tenant_id, name) is None:
            break
        name = f"{stem}_{n}.{ext}"
    return name


async def _filed_as(session: AsyncSession, filing_id: Optional[int]) -> Optional[str]:
    filing = await session.get(AccountingFiling, filing_id) if filing_id else None
    return "/".join(filing.target.split("/")[-4:]) if filing is not None else None


# ── The ways in ────────────────────────────────────────────────────────────

async def drop(session: AsyncSession, files: list[tuple[str, bytes]], *, allowed: Iterable[int],
               user_id: int, today: date, may_see_bank: bool) -> list[Result]:
    """Everything a person threw in, one answer per document. Commits per
    document, so one that fails takes nothing else with it."""
    allowed = set(allowed)
    items, results = unpack(files)
    passwords: list[str] = []
    for tenant in (await session.exec(select(Tenant).where(Tenant.id.in_(allowed)))).all():  # type: ignore[union-attr]
        passwords += passwords_of(tenant)
    readings = [(name, data, await run_in_threadpool(reader.recognise, data, passwords)) for name, data in items]
    readings.sort(key=lambda r: reading_order(r[2]))
    for name, data, reading in readings:
        if reading is None:
            results.append(Result(name, UNKNOWN, attention=[
                "The ERP does not know this document."]))
            continue
        if reading.kind == reader.KIND_LOCKED:
            results.append(Result(name, UNREADABLE, attention=[
                f"{reading.reason} Neither the account nor the registration number of your companies opens it."]))
            continue
        try:
            tenant = await company_of(session, reading)
            if tenant is None or tenant.id not in allowed:
                hint = ""
                if reading.kind == reader.KIND_COMMISSION:
                    hint = " Drop a payout statement of the same listing first, it teaches the ERP the number."
                results.append(Result(name, REFUSED, label=LABELS[reading.kind], attention=[NOT_YOURS + hint]))
                continue
            result, queued = await _take(
                session, name, data, reading, tenant, origin=ORIGIN_DROP, user_id=user_id, today=today,
                may_see_bank=may_see_bank)
            await session.commit()
            accounting_filing.publish(queued)
            results.append(result)
        except Exception:
            logger.exception("A dropped document could not be worked through")
            await session.rollback()
            results.append(Result(name, UNREADABLE, label=LABELS.get(reading.kind), attention=[
                "Something went wrong while working through it. Nothing of it was used."]))
    return results


def reading_order(reading: Optional[reader.Reading]) -> tuple[int, date]:
    if reading is None or reading.kind not in ORDER:
        return 99, date.min
    return ORDER.index(reading.kind), reading.period_start or reading.issued_on or date.min


def _bank_domains() -> tuple[str, ...]:
    return tuple("@" + d.strip().lower() for d in settings.bank_statement_domains.split(",") if d.strip())


async def read_mails(session: AsyncSession, tenant: Tenant, start: date, today: date, *,
                     bank_only: bool = False) -> list[AccountingFiling]:
    """The same documents, come by mail to this company's mailboxes. Opens no
    connection. Does not commit.

    A sender can be forged, and a forged statement would tick payments that
    never came. So a mailed bank statement counts only when it is protected with
    a number of the company, which a stranger does not have; a payment
    confirmation is no statement and is never read at all."""
    from app.services.rental_payment_mail import _nb_domains

    banks = _bank_domains()
    domains = banks if bank_only else (*banks, *rd._BK_INVOICE_DOMAINS, *_nb_domains())
    if not domains:
        return []
    sender = func.lower(Mail.from_addr)
    rows = (await session.exec(
        select(Mail, MailAttachment)
        .join(MailAttachment, MailAttachment.mail_id == Mail.id)  # type: ignore[arg-type]
        .where(Mail.tenant_id == tenant.id, Mail.received_at >= datetime.combine(start, time.min),
               Mail.soft_deleted == False,  # noqa: E712
               MailAttachment.content_id == None,  # noqa: E711
               or_(*[sender.like(f"%{d}") for d in domains]),
               or_(func.lower(MailAttachment.filename).like("%.pdf"), func.lower(MailAttachment.filename).like("%.xlsx")))
        .order_by(Mail.received_at, Mail.id, MailAttachment.id)
    )).all()
    queued: list[AccountingFiling] = []
    for mail, att in rows:
        if rd._NB_INVOICE_FILE.match(att.filename or "") or (att.size_bytes or 0) > accounting_filing.MAX_UPLOAD_BYTES:
            continue
        try:
            data = (Path(settings.mail_attachments_dir) / att.file_path).read_bytes()
        except OSError:
            logger.warning("rental documents: attachment %s missing on disk", att.file_path)
            continue
        sha = hashlib.sha256(data).hexdigest()
        if (await session.exec(
            select(RentalDocumentRead.id).where(RentalDocumentRead.tenant_id == tenant.id,
                                                RentalDocumentRead.sha256 == sha)
        )).first() is not None:
            continue
        from_bank = (mail.from_addr or "").strip().lower().endswith(banks)
        reading = await run_in_threadpool(reader.recognise, data, passwords_of(tenant))
        reason = None
        if reading is None:
            reason = "None of the rentals' documents."
        elif reading.kind == reader.KIND_LOCKED:
            reason = reading.reason
        elif (reading.kind == reader.KIND_BANK) != from_bank:
            reason = "Not a document this sender issues."
        elif from_bank and reader.recognise(data).kind != reader.KIND_LOCKED:  # type: ignore[union-attr]
            reason = "A statement by mail counts only when it is protected. Drop it in by hand."
        else:
            company = await company_of(session, reading)
            if company is None and reading.kind == reader.KIND_COMMISSION:
                company = tenant  # a listing not learned yet; the mailbox says whose
            if company is None or company.id != tenant.id:
                reason = "Names no company, or another than this mailbox's."
        if reason is not None:
            session.add(RentalDocumentRead(
                tenant_id=tenant.id, sha256=sha, filename=(att.filename or "")[:200], rule="none",
                outcome=READ_IGNORED, reason=reason, origin=ORIGIN_MAIL, mail_id=mail.id))
            await session.flush()
            continue
        _, filings = await _take(session, att.filename or "document", data, reading, tenant, origin=ORIGIN_MAIL,
                                 user_id=None, today=today, may_see_bank=False, mail_id=mail.id)
        queued += filings
    return queued


async def settle(session: AsyncSession, tenant: Tenant, today: date) -> None:
    """What earlier documents can explain now: a payout mail or a booking came
    after them. Part of every pass. Does not commit."""
    await _lock(session, tenant.id)
    await settle_airbnb_fees(session, tenant)
    await check_commissions(session, tenant)
    await bank.run(session, tenant, today, rd.docs_from(tenant))
    await check_card_fees(session, tenant)
    await _close_waiting(session, tenant)


async def _close_waiting(session: AsyncSession, tenant: Tenant) -> None:
    """Rows planned after their document came. One that had a file and was
    reopened by a person stays open."""
    waiting = [r for r in (await session.exec(
        select(RentalExpectedDocument).where(
            RentalExpectedDocument.tenant_id == tenant.id, RentalExpectedDocument.status == STATUS_OPEN,
            RentalExpectedDocument.filing_id == None,  # noqa: E711
            RentalExpectedDocument.rule.in_([reader.KIND_PAYOUT, reader.KIND_COMMISSION, reader.KIND_BANK]))  # type: ignore[attr-defined]
    )).all()]
    if not waiting:
        return
    now = datetime.utcnow()
    reads = list((await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant.id,
                                         RentalDocumentRead.filing_id != None)  # noqa: E711
        .order_by(RentalDocumentRead.id)
    )).all())
    props = await _props(session, tenant.id)
    # One file per payout, as it was asked for before RENT-FIN-5: together they
    # are the month.
    by_day: dict[int, RentalExpectedDocument] = {}
    for old in await _rows(session, tenant.id, reader.KIND_PAYOUT):
        if old.status == STATUS_FILED and old.filing_id is not None and rd.DAY_KEY.match(old.dedupe_key):
            by_day.update({b: old for b in old.booking_ids})
    paid_by: dict[int, RentalDocumentRead] = {}
    for read in (r for r in reads if r.rule == reader.KIND_PAYOUT):
        for stay in read.facts.get("stays", []):
            booking = await rp.booking_by_ref(session, tenant.id, stay["ref"])
            if booking is not None:
                paid_by[booking.id] = read
    for row in waiting:
        listing = props.get(row.property_id)
        if row.rule == reader.KIND_PAYOUT:
            own = next((r for r in reads if r.rule == row.rule and listing is not None and r.period_start
                        and r.property_ref == listing.booking_com_ref
                        and row.dedupe_key == f"{row.rule}:{r.period_start:%Y-%m}:{listing.id}"), None)
            if own is not None:
                _mark_filed(session, row, own, None, now)
            elif row.booking_ids and all(b in paid_by for b in row.booking_ids):
                _mark_filed(session, row, paid_by[row.booking_ids[0]], None, now)
            elif row.booking_ids and all(b in by_day for b in row.booking_ids):
                old = by_day[row.booking_ids[-1]]
                row.status, row.filing_id, row.closed_at, row.updated_at = STATUS_FILED, old.filing_id, now, now
                session.add(row)
        elif row.rule == reader.KIND_COMMISSION:
            read = next((r for r in reads if r.rule == row.rule and listing is not None and r.period_start
                         and listing.booking_com_ref is not None and r.property_ref == listing.booking_com_ref
                         and row.dedupe_key == f"{row.rule}:{r.period_start:%Y-%m}:{listing.id}"), None)
            if read is not None:
                _mark_filed(session, row, read, None, now)
        else:
            for read in (r for r in reads if r.rule == reader.KIND_BANK):
                if await close_bank_months(session, tenant, read, None):
                    break
    await session.flush()


async def read_other_companies(session: AsyncSession, today: date, only: Optional[list[int]] = None) -> int:
    """A company without rentals has a bank account too: its mailed statement is
    filed and its lines kept, and nothing is asked. Commits per company."""
    filed = 0
    rentals = set(await rd._tenants_with_rentals(session))
    ids = [t.id for t in (await session.exec(select(Tenant).order_by(Tenant.id))).all()
           if t.id not in rentals and t.bank_account_number and (only is None or t.id in only)]
    for tid in ids:
        try:
            tenant = await session.get(Tenant, tid)
            queued = await read_mails(session, tenant, today - timedelta(days=MAIL_DAYS), today, bank_only=True)
            await session.commit()
            accounting_filing.publish(queued)
            filed += len(queued)
        except Exception:
            logger.exception("Bank statements of company %s could not be read", tid)
            await session.rollback()
    return filed
