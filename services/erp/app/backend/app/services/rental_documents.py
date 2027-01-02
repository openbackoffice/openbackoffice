"""Which documents the rentals' money needs, and getting them filed (RENT-FIN-2).

the operator, walk-through 2026-12-02: for the books he wants every document behind
every money movement of the rentals, filed where the accountants look. The ERP
knows which document to expect, files it itself when it arrives, and otherwise
makes ONE task per month (`rental_document_tasks`) that lists what is missing and
where to get it.

── The rules ────────────────────────────────────────────────────────────────

Taken from the hand-kept "Doc Rules" sheet (R01-M03), scope syncs 2026-12-03 and
2027-01-01. Everything is asked for per MONTH, because that is what the platforms
issue: one file per month and listing, complete once the month is over.

    bk_payout       platform payout statement, per listing
    bk_commission   platform commission invoice, per listing, by check-out,
                    issued on the 3rd of the following month
    airbnb_report   earnings report, by payout day
    airbnb_fees     service fee invoices, by arrival
    paybridge_inv   the card processor's invoice, for a month with card payments
    bank_statement  the company's monthly statement, from the 21st, to the
                    person who looks after the bank account, with the list of
                    money that should be on it
    nb_invoice      the channel manager's own invoice: arrives by mail, never
                    planned, only filed (and closes nothing)

The channel manager's payment reconciliation is no longer asked for: the bank
statement and the processor's invoice give the same answer (scope sync
2027-01-01).

Fixed in code on purpose (lean rule, scope sync): a rule changes when a
platform changes how it works, and that is a code change anyway.

── Where they arrive ───────────────────────────────────────────────────────

Measured on the box 2026-12-03: only the channel manager's invoice comes by
mail regularly (attached to its monthly statement, "N<number>.pdf"); the
platform's commission invoice came by mail exactly once. Those two are read
from `mails` (no connection is opened), their date taken from the PDF itself —
a statement on 2 November carried October's invoice too, and filing it by the
mail's date would have put it in the wrong month — and copied into
`02_Purchase_Invoices_Expenses_Creditors`. Everything else is an upload on
Rentals -> Payments: the ERP names it by convention and files it.

A file that is already in the accountants' folder (Finance filed it when the
invoice was paid) is not copied again: the row points at that filing.

── From when ────────────────────────────────────────────────────────────────

`tenants.settings["rental_docs_from"]`: set to the first of the month on the
first run and never moved by the ERP (scope sync: from December 2026, the past
stays in the old sheet). A deploy therefore never invents tasks for the past.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.accounting_filing import KIND_BANK, KIND_PURCHASE, KIND_SALES, AccountingFiling
from app.models.booking import Booking
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.models.property import Property
from app.models.rental_document import (
    OWNER_BANK,
    OWNER_DEFAULT,
    STATUS_DONE,
    STATUS_FILED,
    STATUS_OPEN,
    RentalExpectedDocument,
)
from app.models.rental_payment import (
    PAYOUT_SOURCES,
    SOURCE_LABELS,
    SOURCE_NB_TRANSFER,
    SOURCE_PAYBRIDGE_CARD,
    STATE_BANK_CONFIRMED,
    RentalPayment,
    RentalPaymentAllocation,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.services import accounting_filing, rental_payments

logger = logging.getLogger(__name__)

#: Where a person finds the accounting folder, in the words of the menu.
COMPANY_SETTINGS = "Administration > Company"

FROM_KEY = "rental_docs_from"
OWNER_KEY = "rental_docs_owner_user_id"
BANK_OWNER_KEY = "rental_docs_bank_owner_user_id"

#: The statement cycle ends around the 20th (sheet M01: "cycle ends ~20th").
BANK_CYCLE_END_DAY = 20


@dataclass(frozen=True)
class Rule:
    label: str
    where: str                # the way there, short enough for one line
    kind: str                 # accounting_filing kind -> month subfolder
    prefix: str               # file name convention for an upload
    owner: str = OWNER_DEFAULT
    hint: str = ""            # what else to know, a tap further


#: Everything but the bank statement is fetched in one go after the month, once
#: the last of it (the commission invoice, on the 3rd) is out.
DUE_DAY = 10
BANK_DUE_DAYS = 5

RULES: dict[str, Rule] = {
    "bk_payout": Rule(
        "Booking.com payout statement",
        "Extranet > Finance > Payouts > the month > PDF",
        KIND_SALES, "BK_Payout",
        hint="One per listing, once the month is over. It covers every payout of that month.",
    ),
    "bk_commission": Rule(
        "Booking.com commission invoice",
        "Extranet > Finance > Invoices > PDF",
        KIND_PURCHASE, "BK_Commission",
        hint="One per listing, issued on the 3rd for the stays that left in the month before.",
    ),
    # One per month since 2026-12-19: Airbnb offers no PDF for a single payout,
    # only a report of a finished month (the operator, with the account open).
    "airbnb_report": Rule(
        "Airbnb earnings report",
        "Airbnb on a computer > Earnings > View all reports > the month > Get PDF report",
        KIND_SALES, "ABNB_Report", hint="It covers every payout of that month.",
    ),
    "airbnb_fees": Rule(
        "Airbnb service fee invoices",
        "Airbnb on a computer > Earnings > View all reports > the month > VAT invoices",
        KIND_PURCHASE, "ABNB_Fees", hint="One PDF with the invoice of every stay that arrived in the month.",
    ),
    "paybridge_inv": Rule(
        "PayBridge invoice",
        "NightsBridge > Payments > PayBridge Invoices",
        KIND_PURCHASE, "PB_Invoice", hint="The fees of the month's card payments and transfers.",
    ),
    "bank_statement": Rule(
        "Bank statement",
        "Online banking > the monthly statement as PDF",
        KIND_BANK, "Statement", owner=OWNER_BANK,
        hint="The ERP ticks every payment it finds on it. A list with money in only does not complete a month.",
    ),
    "nb_invoice": Rule(
        "NightsBridge invoice", "Arrives by mail with the monthly statement", KIND_PURCHASE, "NB",
    ),
    # No longer planned; the names stay for rows from before.
    "airbnb_payout": Rule("Airbnb payout details", "Covered by the monthly report", KIND_SALES, "ABNB_Payout"),
    "nb_recon": Rule("NightsBridge payment reconciliation", "No longer needed", KIND_SALES, "NB_Recon"),
}
#: Rows of these are cleared away: the rule itself is gone.
RETIRED = ("airbnb_payout", "nb_recon")
#: A payout row used to stand for one day's payout, a file nobody can download.
DAY_KEY = re.compile(r"^bk_payout:\d{4}-\d\d-\d\d:")

#: The platform's invoice mail (measured: "Booking.com Invoice <number>",
#: attachment `invoice-<number>.pdf`). The channel manager's domains come from
#: the payment reader, which derives them from `nightsbridge_senders`.
_BK_INVOICE_DOMAINS = ("@booking.com",)
_NB_INVOICE_FILE = re.compile(r"^(N\d{5,})\.pdf$", re.I)
_BK_INVOICE_FILE = re.compile(r"^invoice-(\d{6,})\.pdf$", re.I)
_NB_DATE = re.compile(r"Invoice Date:\s*(\d{2})/(\d{2})/(\d{4})")
_BK_DATE = re.compile(r"(?<![A-Za-z])Date:\s*(\d{2})/(\d{2})/(\d{4})")
_BK_PERIOD = re.compile(r"Period:\s*(\d{2})/(\d{2})/(\d{4})")


# ── Small date helpers ─────────────────────────────────────────────────────

def month_start(d: date) -> date:
    return d.replace(day=1)


def next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def month_end(d: date) -> date:
    return next_month(d) - timedelta(days=1)


def _months(first: date, last: date) -> Iterable[date]:
    m = month_start(first)
    while m <= last:
        yield m
        m = next_month(m)


def _channel(b: Booking) -> str:
    return (b.channel or "").strip().lower().replace(".", "_")


# ── Settings ───────────────────────────────────────────────────────────────

def docs_from(tenant: Tenant) -> Optional[date]:
    raw = (tenant.settings or {}).get(FROM_KEY)
    try:
        return date.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


def ensure_docs_from(tenant: Tenant, today: date) -> date:
    """The first of this month on the first run; kept from then on. Does not commit."""
    current = docs_from(tenant)
    if current is not None:
        return current
    start = month_start(today)
    tenant.settings = {**(tenant.settings or {}), FROM_KEY: start.isoformat()}
    return start


async def owner_for(session: AsyncSession, tenant: Tenant, role: str) -> Optional[int]:
    """The configured user for this kind of document, else the first active admin."""
    keys = (BANK_OWNER_KEY, OWNER_KEY) if role == OWNER_BANK else (OWNER_KEY,)
    for key in keys:
        uid = (tenant.settings or {}).get(key)
        if uid:
            user = await session.get(User, uid)
            if user is not None and user.is_active and user.role != "service":
                return user.id
    return (await session.exec(
        select(User.id).where(User.role == "admin", User.is_active == True)  # noqa: E712
        .order_by(User.id)
    )).first()


def target_folder(rule: Rule, day: date) -> str:
    return f"{accounting_filing.month_folder(day)}/{accounting_filing.SUBFOLDERS[rule.kind]}"


# ── What to expect ─────────────────────────────────────────────────────────

@dataclass
class Spec:
    rule: str
    key: str
    title: str
    month: date
    file_day: date
    available_from: date
    property_id: Optional[int] = None
    booking_ids: list[int] = field(default_factory=list)

    @property
    def due_on(self) -> date:
        if self.rule == "bank_statement":
            return self.available_from + timedelta(days=BANK_DUE_DAYS)
        return next_month(self.month).replace(day=DUE_DAY)


async def _tenant_bookings(session: AsyncSession, tenant_id: int) -> tuple[list[Booking], dict[int, Property]]:
    props = {p.id: p for p in (await session.exec(
        select(Property).where(Property.tenant_id == tenant_id)
    )).all()}
    if not props:
        return [], props
    bookings = (await session.exec(
        select(Booking).where(Booking.property_id.in_(list(props)),  # type: ignore[attr-defined]
                              Booking.status != "cancelled")
        .order_by(Booking.check_in, Booking.id)
    )).all()
    return list(bookings), props


def _root(props: dict[int, Property], pid: int) -> Property:
    """The listed property: a studio's parent is what the platform lists."""
    p = props[pid]
    seen = {p.id}
    while p.parent_id and p.parent_id in props and p.parent_id not in seen:
        p = props[p.parent_id]
        seen.add(p.id)
    return p


async def _paid_on(session: AsyncSession, tenant_id: int) -> dict[int, date]:
    """The day a stay's platform payout really came, where one is recorded."""
    return {bid: day for bid, day in (await session.exec(
        select(RentalPaymentAllocation.booking_id, RentalPayment.paid_on)
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)  # type: ignore[arg-type]
        .where(RentalPayment.tenant_id == tenant_id, RentalPayment.source.in_(PAYOUT_SOURCES))  # type: ignore[attr-defined]
        .order_by(RentalPayment.paid_on.desc())  # type: ignore[attr-defined]
    )).all()}


async def plan(session: AsyncSession, tenant: Tenant, start: date, today: date) -> list[Spec]:
    """Every document this company should have by today, from `start` on."""
    bookings, props = await _tenant_bookings(session, tenant.id)
    if not props:
        return []
    paid = await _paid_on(session, tenant.id)
    specs: dict[str, Spec] = {}

    def add(rule: str, month: date, file_day: date, ready: date, *, listing: Optional[Property] = None,
            booking_id: Optional[int] = None) -> None:
        if month < month_start(start) or ready > today:
            return
        key = f"{rule}:{month:%Y-%m}" + (f":{listing.id}" if listing is not None else "")
        title = f"{RULES[rule].label} {month:%B %Y}" + (f", {listing.name}" if listing is not None else "")
        spec = specs.setdefault(key, Spec(rule, key, title, month, file_day, ready,
                                          listing.id if listing is not None else None))
        if booking_id is not None and booking_id not in spec.booking_ids:
            spec.booking_ids.append(booking_id)

    def add_month(rule: str, day: date, booking_id: int, listing: Optional[Property] = None) -> None:
        month = month_start(day)
        add(rule, month, month_end(month), next_month(month), listing=listing, booking_id=booking_id)

    for b in bookings:
        ch = _channel(b)
        root = _root(props, b.property_id)
        paid_on = paid.get(b.id) or rental_payments.expected_payout(b, today)
        if ch == "booking_com":
            if b.collection == rental_payments.COLLECTION_PLATFORM and paid_on:
                add_month("bk_payout", paid_on, b.id, root)
            month = month_start(b.check_out)
            issued = next_month(month).replace(day=3)
            add("bk_commission", month, issued, issued, listing=root, booking_id=b.id)
        elif ch == "airbnb" and paid_on:
            add_month("airbnb_report", paid_on, b.id)
            add_month("airbnb_fees", b.check_in, b.id)

    card_days = (await session.exec(
        select(RentalPayment.paid_on).where(
            RentalPayment.tenant_id == tenant.id,
            RentalPayment.source == SOURCE_PAYBRIDGE_CARD,
            RentalPayment.paid_on >= month_start(start),
        )
    )).all()
    for month in sorted({month_start(d) for d in card_days}):
        add("paybridge_inv", month, month_end(month), next_month(month))

    # The bank statement: every month from the start, for a company with stays.
    if bookings:
        for month in _months(start, today):
            ready = month.replace(day=BANK_CYCLE_END_DAY + 1)
            add("bank_statement", month, ready, ready)
    return list(specs.values())


async def bank_checklist(session: AsyncSession, doc: RentalExpectedDocument) -> list[str]:
    """What should be on this month's statement (the operator: "abhaken oder melden")."""
    end = doc.file_day.replace(day=BANK_CYCLE_END_DAY)
    begin = (month_start(end) - timedelta(days=1)).replace(day=BANK_CYCLE_END_DAY) + timedelta(days=1)
    rows = (await session.exec(
        select(RentalPayment).where(
            RentalPayment.tenant_id == doc.tenant_id,
            RentalPayment.paid_on >= begin, RentalPayment.paid_on <= end,
        ).order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all()
    lines: list[str] = []
    cards = [p for p in rows if p.source == SOURCE_PAYBRIDGE_CARD and p.state != STATE_BANK_CONFIRMED]
    for p in rows:
        if p.source in (*PAYOUT_SOURCES, SOURCE_NB_TRANSFER, "eft", "refund"):
            tick = "✓" if p.state == STATE_BANK_CONFIRMED else "○"
            amount = p.amount_net if p.amount_net is not None else p.amount_gross
            lines.append(f"{tick} {p.paid_on:%d.%m.%Y} {SOURCE_LABELS.get(p.source, p.source)} {p.external_id or ''} "
                         f"{amount} {p.currency}".replace("  ", " "))
    if cards:
        total = sum((Decimal(p.amount_gross) for p in cards), Decimal("0"))
        lines.append(f"○ Card payments not seen yet: {len(cards)}, {total} {cards[0].currency} before fees. "
                     "They arrive as NIGHTSB transfers")
    bookings, _props = await _tenant_bookings(session, doc.tenant_id)
    paid = await _paid_on(session, doc.tenant_id)
    for b in bookings:
        if b.id in paid:
            continue  # its payout is a line of its own above
        if _channel(b) in ("booking_com", "airbnb") and b.collection == rental_payments.COLLECTION_PLATFORM:
            paid_on = rental_payments.expected_payout(b, end)
            if paid_on and begin <= paid_on <= end:
                lines.append(f"○ {paid_on:%d.%m.%Y} payout expected, {_channel(b)} #{b.id}")
    return lines


# ── Mail ──────────────────────────────────────────────────────────────────

def _pdf_text(att: MailAttachment) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(Path(settings.mail_attachments_dir) / att.file_path))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:2])
    except Exception:  # an unreadable PDF is a fallback to the mail's date, not an error
        logger.warning("rental documents: could not read %s", att.file_path)
        return ""


def _dmy(match: Optional[re.Match]) -> Optional[date]:
    if not match:
        return None
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


@dataclass
class MailDoc:
    rule: str
    ref: str
    issued: date
    period: Optional[date]   # the month a commission invoice is for


def ref_of(filename: Optional[str]) -> Optional[str]:
    """The invoice number in a mailed invoice's file name, or None."""
    name = filename or ""
    match = _NB_INVOICE_FILE.match(name)
    if match:
        return match.group(1).upper()
    match = _BK_INVOICE_FILE.match(name)
    return match.group(1) if match else None


def read_attachment(sender: str, att: MailAttachment, received: date) -> Optional[MailDoc]:
    """Which document this attachment is, and its own date. None = not ours."""
    from app.services.rental_payment_mail import _nb_domains

    sender = (sender or "").strip().lower()
    name = att.filename or ""
    nb = _NB_INVOICE_FILE.match(name)
    if nb and sender.endswith(_nb_domains()):
        text = _pdf_text(att)
        return MailDoc("nb_invoice", nb.group(1).upper(), _dmy(_NB_DATE.search(text)) or received, None)
    bk = _BK_INVOICE_FILE.match(name)
    if bk and sender.endswith(_BK_INVOICE_DOMAINS):
        text = _pdf_text(att)
        issued = _dmy(_BK_DATE.search(text)) or received
        period = _dmy(_BK_PERIOD.search(text))
        return MailDoc("bk_commission", bk.group(1), issued,
                       month_start(period) if period else month_start(issued - timedelta(days=5)))
    return None


async def _filed_already(session: AsyncSession, tenant_id: int, filename: str) -> Optional[AccountingFiling]:
    return (await session.exec(
        select(AccountingFiling).where(
            AccountingFiling.tenant_id == tenant_id,
            AccountingFiling.target.like(f"%/{accounting_filing.safe_filename(filename)}"),  # type: ignore[attr-defined]
            AccountingFiling.status != "failed",
        ).order_by(AccountingFiling.id)
    )).first()


async def file_mails(session: AsyncSession, tenant: Tenant, start: date) -> list[AccountingFiling]:
    """File the invoices that came by mail since `start`. Does not commit."""
    if accounting_filing.accounting_root(tenant) is None or accounting_filing.outbox_root() is None:
        return []
    rows = (await session.exec(
        select(Mail, MailAttachment)
        .join(MailAttachment, MailAttachment.mail_id == Mail.id)  # type: ignore[arg-type]
        .where(Mail.tenant_id == tenant.id,
               Mail.received_at >= datetime.combine(start, time.min),
               Mail.soft_deleted == False,  # noqa: E712
               MailAttachment.content_id == None)  # noqa: E711
        .order_by(Mail.received_at, Mail.id, MailAttachment.id)
    )).all()
    queued: list[AccountingFiling] = []
    for mail, att in rows:
        ref = ref_of(att.filename)
        if ref is None:
            continue
        known = (await session.exec(
            select(RentalExpectedDocument.id).where(
                RentalExpectedDocument.tenant_id == tenant.id,
                RentalExpectedDocument.doc_ref == ref,
            )
        )).first()
        if known is not None:
            continue  # the second mailbox's copy, or read on an earlier pass
        found = read_attachment(mail.from_addr, att, mail.received_at.date())
        if found is None:
            continue
        filing = await _filed_already(session, tenant.id, att.filename)
        if filing is None:
            try:
                data = (Path(settings.mail_attachments_dir) / att.file_path).read_bytes()
            except OSError:
                logger.warning("rental documents: attachment %s missing on disk", att.file_path)
                continue
            filing = await accounting_filing._queue(
                session, tenant=tenant, kind=RULES[found.rule].kind, day=found.issued,
                filename=att.filename, dedupe_key=f"rentaldoc:mail:{att.id}", data=data,
            )
            if filing is None:
                continue
            queued.append(filing)
        await _record_mail_doc(session, tenant, found, mail, filing)
    return queued


async def _record_mail_doc(
    session: AsyncSession, tenant: Tenant, found: MailDoc, mail: Mail, filing: AccountingFiling
) -> None:
    now = datetime.utcnow()
    doc: Optional[RentalExpectedDocument] = None
    if found.rule == "bk_commission" and found.period is not None:
        # The invoice closes the planned row of its month, if exactly one waits
        # (two listed properties = two invoices, and the mail does not say which).
        waiting = (await session.exec(
            select(RentalExpectedDocument).where(
                RentalExpectedDocument.tenant_id == tenant.id,
                RentalExpectedDocument.rule == "bk_commission",
                RentalExpectedDocument.status == STATUS_OPEN,
                RentalExpectedDocument.dedupe_key.like(f"bk_commission:{found.period:%Y-%m}:%"),  # type: ignore[attr-defined]
            )
        )).all()
        if len(waiting) == 1:
            doc = waiting[0]
    if doc is None:
        rule = RULES[found.rule]
        doc = RentalExpectedDocument(
            tenant_id=tenant.id, rule=found.rule, dedupe_key=f"mail:{found.rule}:{found.ref}",
            title=f"{rule.label} {found.ref}", file_day=found.issued,
            month=found.period or month_start(found.issued),
            available_from=found.issued, due_on=found.issued, owner_role=rule.owner,
        )
    doc.doc_ref = found.ref
    doc.status, doc.filing_id, doc.mail_id = STATUS_FILED, filing.id, mail.id
    doc.closed_at, doc.updated_at = now, now
    session.add(doc)
    await session.flush()


# ── The pass ──────────────────────────────────────────────────────────────

async def _upsert(session: AsyncSession, tenant: Tenant, spec: Spec) -> None:
    doc = (await session.exec(
        select(RentalExpectedDocument).where(
            RentalExpectedDocument.tenant_id == tenant.id,
            RentalExpectedDocument.dedupe_key == spec.key,
        )
    )).first()
    rule = RULES[spec.rule]
    if doc is None:
        session.add(RentalExpectedDocument(
            tenant_id=tenant.id, rule=spec.rule, dedupe_key=spec.key, title=spec.title,
            property_id=spec.property_id, booking_ids=spec.booking_ids, month=spec.month, file_day=spec.file_day,
            available_from=spec.available_from, due_on=spec.due_on, owner_role=rule.owner,
        ))
    elif doc.status == STATUS_OPEN and sorted(doc.booking_ids or []) != sorted(spec.booking_ids):
        doc.booking_ids = spec.booking_ids  # a stay added to the same month
        doc.updated_at = datetime.utcnow()
        session.add(doc)


async def _clear_away(session: AsyncSession, tenant_id: int, planned: set[str]) -> None:
    """Open rows the plan no longer asks for: a rule that is gone, a stay that
    was cancelled, a payout that came a month later than expected. One nobody
    touched says nothing and goes; one somebody did is closed when its rule is
    gone, and otherwise left alone."""
    now = datetime.utcnow()
    for doc in (await session.exec(
        select(RentalExpectedDocument).where(
            RentalExpectedDocument.tenant_id == tenant_id, RentalExpectedDocument.status == STATUS_OPEN)
    )).all():
        if doc.dedupe_key in planned or doc.dedupe_key.startswith("mail:"):
            continue
        if doc.filing_id is None and not doc.note:
            await session.delete(doc)
        elif doc.rule in RETIRED or DAY_KEY.match(doc.dedupe_key):
            doc.status, doc.closed_at, doc.updated_at = STATUS_DONE, now, now
            session.add(doc)
    await session.flush()


async def _tenants_with_rentals(session: AsyncSession) -> list[int]:
    return sorted((await session.exec(select(Property.tenant_id).distinct())).all())


async def reconcile(session: AsyncSession, today: date, only: Optional[list[int]] = None) -> dict:
    """Plan, file what came by mail, keep tasks in step. Commits per company.
    `only` limits the pass to these companies (tests)."""
    from app.services import rental_doc_intake, rental_document_tasks  # they build on this module

    report = {"planned": 0, "filed_from_mail": 0, "tasks": 0}
    # Ids, not rows: a commit or rollback for one company must not leave the
    # next one as an expired object (MissingGreenlet in an async session).
    for tid in await _tenants_with_rentals(session):
        if only is not None and tid not in only:
            continue
        try:
            tenant = await session.get(Tenant, tid)
            if tenant is None:
                continue
            start = ensure_docs_from(tenant, today)
            session.add(tenant)
            specs = await plan(session, tenant, start, today)
            for spec in specs:
                await _upsert(session, tenant, spec)
                report["planned"] += 1
            await session.flush()
            # RENT-FIN-5: read by content first; what the readers do not know
            # is still filed by its name.
            queued = await rental_doc_intake.read_mails(session, tenant, start, today)
            queued += await file_mails(session, tenant, start)
            await rental_doc_intake.settle(session, tenant, today)
            await _clear_away(session, tenant.id, {s.key for s in specs})
            report["filed_from_mail"] += len(queued)
            report["tasks"] += await rental_document_tasks.sync(session, tenant, today)
            await session.commit()
            accounting_filing.publish(queued)
        except Exception:
            logger.exception("Rental documents for company %s could not be planned", tid)
            await session.rollback()
    report["filed_from_mail"] += await rental_doc_intake.read_other_companies(session, today, only)
    return report


# ── A person's actions ────────────────────────────────────────────────────

def upload_name(doc: RentalExpectedDocument, original: str) -> str:
    rule = RULES[doc.rule]
    return f"{rule.prefix}_{doc.month:%Y-%m}_{accounting_filing.safe_filename(original)}"


async def upload(
    session: AsyncSession, doc: RentalExpectedDocument, *, filename: str, data: bytes, user_id: int,
    move_from: Optional[str] = None,
) -> AccountingFiling:
    """The file a person fetched: name it, file it, close the row. `move_from`: it
    lies in the accounting folder already and is moved.
    Commits; the caller publishes."""
    if doc.status != STATUS_OPEN:
        raise accounting_filing.FilingRefused("This document is already closed. Reopen it first.")
    if not data:
        raise accounting_filing.FilingRefused("The file is empty.")
    if len(data) > accounting_filing.MAX_UPLOAD_BYTES:
        raise accounting_filing.FilingRefused("That file is larger than 25 MB.")
    tenant = await session.get(Tenant, doc.tenant_id)
    if accounting_filing.accounting_root(tenant) is None:
        raise accounting_filing.FilingRefused(
            f"No accounting folder is set for this company. Add it under {COMPANY_SETTINGS}."
        )
    if accounting_filing.outbox_root() is None:
        raise accounting_filing.FilingRefused("Filing is not set up on this installation.")
    filing = await accounting_filing._queue(
        session, tenant=tenant, kind=RULES[doc.rule].kind, day=doc.file_day,
        filename=upload_name(doc, filename),
        dedupe_key=f"rentaldoc:{doc.id}:{datetime.utcnow():%Y%m%d%H%M%S%f}",
        data=None if move_from else data, move_from=move_from, user_id=user_id,
    )
    assert filing is not None  # root and outbox checked above
    await close(session, doc, STATUS_FILED, user_id, filing_id=filing.id)
    return filing


async def close(
    session: AsyncSession, doc: RentalExpectedDocument, status: str, user_id: Optional[int],
    *, filing_id: Optional[int] = None, note: Optional[str] = None,
) -> None:
    now = datetime.utcnow()
    doc.status, doc.closed_at, doc.closed_by_user_id, doc.updated_at = status, now, user_id, now
    if filing_id is not None:
        doc.filing_id = filing_id
    if note is not None:
        doc.note = note.strip() or None
    session.add(doc)
    await _tasks_follow(session, doc)
    await session.commit()


async def _tasks_follow(session: AsyncSession, doc: RentalExpectedDocument) -> None:
    from app.services import rental_document_tasks

    await session.flush()
    await rental_document_tasks.sync(session, await session.get(Tenant, doc.tenant_id))


async def reopen(session: AsyncSession, doc: RentalExpectedDocument) -> None:
    """Back to open, and back on its month's task if the ERP had ticked it off."""
    doc.status, doc.closed_at, doc.closed_by_user_id = STATUS_OPEN, None, None
    doc.updated_at = datetime.utcnow()
    session.add(doc)
    await _tasks_follow(session, doc)
    await session.commit()
