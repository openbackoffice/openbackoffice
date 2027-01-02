"""The rentals' documents for the books, and the export as CSV or XLSX (RENT-FIN-2).

Rentals -> Payments shows which document is expected, where to get it and where
it goes; a fetched file is uploaded here and filed. The export replaces the
read-only workbook of the old plan (scope sync 2026-12-02: "Export statt Excel").

Tenant axis: every row and every export line belongs to ONE company and is
listed only for the companies the user holds; a by-id access to another
company's row answers 404.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, allowed_tenant_ids, current_user, user_permissions
from app.core.database import get_session
from app.models.accounting_filing import STATUS_FAILED, STATUS_QUEUED, AccountingFiling
from app.models.booking import Booking
from app.models.document_intake import DocumentIntakeFile
from app.models.property import Property
from app.models.rental_document import (
    STATUS_DONE,
    STATUS_OPEN,
    RentalDocumentRead,
    RentalExpectedDocument,
)
from app.models.rental_payment import STATE_BANK_CONFIRMED, RentalPayment, RentalPaymentAllocation
from app.models.tenant import Tenant
from app.models.user import User
from app.core import regional
from app.services import accounting_filing, booking_bitcoin, rental_bank_match, rental_doc_inbox
from app.services import rental_doc_intake
from app.services import rental_doc_reader as reader, rental_documents as rd, rental_payments as rp
from app.services import table_export as te

router = APIRouter(tags=["rental-documents"])


class BookingRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    label: str


class DocumentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    rule: str
    label: str
    title: str
    doc_ref: Optional[str]
    status: str
    #: What a person sees: to_fetch | incomplete | filing | filed | failed | done
    state: str
    #: One line beside it: the way to get it, what is missing, why it failed.
    detail: str
    #: What a filed document says, where the ERP has read it.
    stays: int
    amount: Optional[Decimal]
    currency: Optional[str]
    month: date
    file_day: date
    available_from: date
    due_on: date
    overdue: bool
    where: str
    hint: str
    folder: str
    bookings: list[BookingRef]
    owner_name: Optional[str]
    filing_status: Optional[str]
    filing_target: Optional[str]
    filing_error: Optional[str]
    mail_id: Optional[int]
    note: Optional[str]
    checklist: list[str]
    closed_at: Optional[datetime]


class MonthOut(BaseModel):
    """One month's documents, over all companies the user holds."""
    model_config = ConfigDict(extra="forbid")
    month: date
    previous: Optional[date]
    next: Optional[date]
    docs_done: int
    docs_total: int
    #: Movements that reach the bank account, and how many it has confirmed.
    payments_in: int
    payments_matched: int
    documents: list[DocumentOut]


class DocumentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: done = closed without a file from the ERP (filed by hand, not issued);
    #: reopen = back to open.
    action: str
    note: Optional[str] = None


class DropResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    #: filed | known | read | unreadable | unknown | refused
    status: str
    label: Optional[str]
    tenant_id: Optional[int]
    filed_as: Optional[str]
    #: What the ERP did with it, and what a person still has to look at.
    done: list[str]
    attention: list[str]


async def _read_behind(session: AsyncSession, doc: RentalExpectedDocument) -> Optional[RentalDocumentRead]:
    if doc.filing_id is None:
        return None
    return (await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == doc.tenant_id,
                                         RentalDocumentRead.filing_id == doc.filing_id)
        .order_by(RentalDocumentRead.id.desc())  # type: ignore[union-attr]
    )).first()


def _figure(read: RentalDocumentRead) -> tuple[int, Optional[Decimal]]:
    """How many stays a document is about, and its one amount."""
    facts = read.facts or {}
    if read.rule == reader.KIND_PAYOUT:
        stays = facts.get("stays", [])
        return len(stays), sum((Decimal(s["net"]) for s in stays), Decimal("0"))
    if read.rule == reader.KIND_AIRBNB_FEES:
        fees = facts.get("fees", [])
        return len(fees), sum((Decimal(f["amount"]) for f in fees), Decimal("0"))
    if read.rule == reader.KIND_BANK:
        return 0, None
    return 0, Decimal(facts["total"]) if facts.get("total") is not None else None


async def _state(session: AsyncSession, doc: RentalExpectedDocument, tenant: Tenant,
                 filing: Optional[AccountingFiling], see_bank: bool) -> tuple[str, str]:
    rule = rd.RULES[doc.rule]
    if doc.status == STATUS_DONE:
        return "done", doc.note or "Closed without a file"
    if doc.status != STATUS_OPEN:
        if filing is not None and filing.status == STATUS_FAILED:
            return "failed", filing.error or "The file could not be put in its folder."
        return ("filing" if filing is not None and filing.status == STATUS_QUEUED else "filed"), ""
    if doc.rule == reader.KIND_BANK:
        begun = (await session.exec(
            select(RentalDocumentRead.id).where(
                RentalDocumentRead.tenant_id == doc.tenant_id, RentalDocumentRead.rule == reader.KIND_BANK,
                RentalDocumentRead.period_end >= doc.month,  # type: ignore[operator]
                RentalDocumentRead.period_start <= rd.month_end(doc.month)).limit(1)  # type: ignore[operator]
        )).first()
        if begun is not None:
            reached = await rental_bank_match.coverage(session, tenant, doc.month, rd.month_end(doc.month))
            reason = (reached.reason or "").removeprefix("Incomplete: ")
            # The figures of the account are for whoever may see it.
            return "incomplete", reason[:1].upper() + reason[1:] if see_bank else "A part of the month is missing."
    return "to_fetch", rule.where


async def _out(session: AsyncSession, doc: RentalExpectedDocument, today: date, perms: Permissions) -> DocumentOut:
    rule = rd.RULES[doc.rule]
    bookings = []
    for bid in doc.booking_ids or []:
        b = await session.get(Booking, bid)
        if b is not None:
            bookings.append(BookingRef(
                id=b.id, label=f"#{b.id} {b.guest_name or 'Guest'} {b.check_in:%d.%m.}-{b.check_out:%d.%m.%Y}"))
    tenant = await session.get(Tenant, doc.tenant_id)
    owner_id = await rd.owner_for(session, tenant, doc.owner_role) if doc.status == STATUS_OPEN else None
    owner = await session.get(User, owner_id) if owner_id else None
    filing = await session.get(AccountingFiling, doc.filing_id) if doc.filing_id else None
    checklist = await rd.bank_checklist(session, doc) \
        if doc.rule == "bank_statement" and doc.status == STATUS_OPEN else []
    state, detail = await _state(session, doc, tenant, filing, perms.has("finance"))
    read = await _read_behind(session, doc)
    stays, amount = _figure(read) if read is not None else (0, None)
    return DocumentOut(
        id=doc.id, tenant_id=doc.tenant_id, rule=doc.rule, label=rule.label, title=doc.title,
        doc_ref=doc.doc_ref, status=doc.status, state=state, detail=detail, stays=stays or len(bookings),
        amount=amount, currency=(read.facts.get("currency") if read else None) or regional.effective_currency(tenant),
        month=doc.month, file_day=doc.file_day,
        available_from=doc.available_from, due_on=doc.due_on,
        overdue=doc.status == STATUS_OPEN and doc.due_on < today,
        where=rule.where, hint=rule.hint, folder=rd.target_folder(rule, doc.file_day), bookings=bookings,
        owner_name=(owner.name or owner.email) if owner else None,
        filing_status=filing.status if filing else None,
        filing_target=filing.target if filing else None,
        filing_error=filing.error if filing else None,
        mail_id=doc.mail_id, note=doc.note, checklist=checklist, closed_at=doc.closed_at,
    )


async def _require(session: AsyncSession, doc_id: int, perms: Permissions) -> RentalExpectedDocument:
    doc = await session.get(RentalExpectedDocument, doc_id)
    if doc is None or doc.tenant_id not in allowed_tenant_ids(perms):
        raise HTTPException(404, "Document not found")
    return doc


@router.get("/rental-documents", response_model=list[DocumentOut])
async def list_documents(
    include_closed: bool = Query(default=False),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Open documents first by due date; with `include_closed` the last 90 days'
    closed ones after them."""
    await accounting_filing.sync(session)
    today = booking_bitcoin.local_today()
    tenants = list(allowed_tenant_ids(perms))
    q = select(RentalExpectedDocument).where(
        RentalExpectedDocument.tenant_id.in_(tenants))  # type: ignore[attr-defined]
    if include_closed:
        q = q.where((RentalExpectedDocument.status == STATUS_OPEN)
                    | (RentalExpectedDocument.closed_at >= datetime.utcnow() - timedelta(days=90)))
    else:
        q = q.where(RentalExpectedDocument.status == STATUS_OPEN)
    docs = (await session.exec(q)).all()
    open_docs = sorted((d for d in docs if d.status == STATUS_OPEN), key=lambda d: (d.due_on, d.id))
    closed = sorted((d for d in docs if d.status != STATUS_OPEN),
                    key=lambda d: (d.closed_at or datetime.min, d.id), reverse=True)
    return [await _out(session, d, today, perms) for d in [*open_docs, *closed]]


@router.get("/rental-documents/month", response_model=MonthOut)
async def month_documents(
    month: Optional[date] = Query(default=None),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """A month's documents. Without `month` the oldest one that still misses
    something, else the newest."""
    await accounting_filing.sync(session)
    today = booking_bitcoin.local_today()
    tenants = list(allowed_tenant_ids(perms))
    rows = (await session.exec(
        select(RentalExpectedDocument).where(
            RentalExpectedDocument.tenant_id.in_(tenants))  # type: ignore[attr-defined]
        .order_by(RentalExpectedDocument.id)
    )).all()
    months = sorted({d.month for d in rows})
    chosen = rd.month_start(month) if month is not None else next(
        iter(sorted(d.month for d in rows if d.status == STATUS_OPEN)),
        months[-1] if months else rd.month_start(today))
    here = [d for d in rows if d.month == chosen]
    # Files by payout day, from before they were asked for by month, are part of
    # the month's own row once it is closed.
    whole = {(d.tenant_id, d.property_id) for d in here
             if d.rule == "bk_payout" and d.status != STATUS_OPEN and not rd.DAY_KEY.match(d.dedupe_key)}
    here = [d for d in here if not (rd.DAY_KEY.match(d.dedupe_key) and (d.tenant_id, d.property_id) in whole)
            # A rule that is gone, closed without a file: nothing to see there.
            and not (d.rule in rd.RETIRED and d.filing_id is None)]
    order = {rule: n for n, rule in enumerate(rd.RULES)}
    here.sort(key=lambda d: (d.tenant_id, order[d.rule], d.title, d.id))
    states = (await session.exec(
        select(RentalPayment.state).where(
            RentalPayment.tenant_id.in_(tenants), RentalPayment.source.in_(rp.BANK_SOURCES),  # type: ignore[attr-defined]
            RentalPayment.amount_gross > 0,
            RentalPayment.paid_on >= chosen, RentalPayment.paid_on <= rd.month_end(chosen))
    )).all()
    return MonthOut(
        month=chosen,
        previous=next((m for m in reversed(months) if m < chosen), None),
        next=next((m for m in months if m > chosen), None),
        docs_done=sum(1 for d in here if d.status != STATUS_OPEN), docs_total=len(here),
        payments_in=len(states), payments_matched=sum(1 for s in states if s == STATE_BANK_CONFIRMED),
        documents=[await _out(session, d, today, perms) for d in here],
    )


@router.post("/rental-documents/refresh")
async def refresh_documents(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Plan and file now (every mail pass does it anyway)."""
    return await rd.reconcile(session, booking_bitcoin.local_today())


@router.post("/rental-documents/drop", response_model=list[DropResult])
async def drop_documents(
    files: list[UploadFile] = File(...),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Any documents at once (PDF, XLSX, CSV, or a ZIP of them). Each is
    recognised by what it says, filed in its company's folder and month, and its
    figures are used. One answer per document, always 200: a file that is not
    recognised is an answer, and it is not stored."""
    limit = rental_doc_intake.MAX_TOTAL_BYTES
    data: list[tuple[str, bytes]] = []
    left = limit
    for f in files:
        content = await f.read(left + 1)
        left -= len(content)
        if left < 0:
            raise HTTPException(413, "That is more than 100 MB at once.")
        data.append((f.filename or "document", content))
    results = await rental_doc_intake.drop(
        session, data, allowed=allowed_tenant_ids(perms), user_id=user.id,
        today=booking_bitcoin.local_today(), may_see_bank=perms.has("finance"))
    return [DropResult(**vars(r)) for r in results]


@router.post("/rental-documents/{doc_id}/upload", response_model=DocumentOut, status_code=201)
async def upload_document(
    doc_id: int,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    doc = await _require(session, doc_id, perms)
    data = await file.read(accounting_filing.MAX_UPLOAD_BYTES + 1)
    try:
        filing = await rd.upload(session, doc, filename=file.filename or "document", data=data,
                                 user_id=user.id)
    except accounting_filing.FilingRefused as exc:
        raise HTTPException(400, str(exc))
    accounting_filing.publish([filing])
    await session.refresh(doc)
    return await _out(session, doc, booking_bitcoin.local_today(), perms)


@router.patch("/rental-documents/{doc_id}", response_model=DocumentOut)
async def patch_document(
    doc_id: int,
    body: DocumentPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    doc = await _require(session, doc_id, perms)
    if body.action == "done":
        if doc.status != STATUS_OPEN:
            raise HTTPException(409, "This document is already closed.")
        await rd.close(session, doc, STATUS_DONE, user.id, note=body.note)
    elif body.action == "reopen":
        if doc.status == STATUS_OPEN:
            raise HTTPException(409, "This document is open.")
        await rd.reopen(session, doc)
    else:
        raise HTTPException(422, "action must be done or reopen")
    await session.refresh(doc)
    return await _out(session, doc, booking_bitcoin.local_today(), perms)


# ── A file in the accounting folder's inbox ──────────────────────


class InboxDecision(BaseModel):
    """What an unrecognised file is: one of the expected documents, or nothing
    for the books."""
    model_config = ConfigDict(extra="forbid")
    document_id: Optional[int] = None


@router.post("/rental-documents/inbox/{file_id}", status_code=204, response_model=None)
async def decide_inbox_file(
    file_id: int,
    body: InboxDecision,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
) -> None:
    """With `document_id` the file is filed as that document, without one it is
    moved to `_done`. Either way it leaves the inbox."""
    row = await session.get(DocumentIntakeFile, file_id)
    waiting = await rental_doc_inbox.waiting_for_a_person(session, list(allowed_tenant_ids(perms)))
    if row is None or row.id not in {w.id for w in waiting}:
        raise HTTPException(404, "File not found")
    try:
        if body.document_id is None:
            await rental_doc_inbox.not_for_the_books(session, row, user.id)
            return
        doc = await _require(session, body.document_id, perms)
        if doc.tenant_id != row.tenant_id:
            raise HTTPException(422, "The file lies in another company's folder.")
        await rental_doc_inbox.assign(session, row, doc, user.id)
    except accounting_filing.FilingRefused as exc:
        await session.rollback()
        raise HTTPException(409, str(exc))


# ── Export (CSV and XLSX) ────────────────────────────────────────


def _payments_table(payments, stays_of, names: dict[int, str]) -> te.Table:
    """One row per payment and stay. The first row of a payment carries its
    amounts; a payment that settles several stays (a NightsBridge transfer)
    continues on grey rows below with only the stay filled in, so every
    column holds the same kind of thing all the way down and a sum counts the
    payment once (walk-through 2026-12-03: "nicht über mehrere Zeilen
    scanbar")."""
    table = te.Table("Payments", [
        te.Col("Date", "date"), te.Col("Company"), te.Col("Source"), te.Col("Reference"),
        te.Col("Gross", "money", total=True), te.Col("Fee", "money", total=True),
        te.Col("Net", "money", total=True), te.Col("Currency"), te.Col("Bank confirmed"),
        te.Col("Booking", "int"), te.Col("Guest"), te.Col("Check-in", "date"),
        te.Col("For this stay", "money", total=True), te.Col("Note"),
    ])
    for p in payments:
        key = [p.paid_on, names.get(p.tenant_id, ""), p.source, p.external_id or ""]
        stays = stays_of.get(p.id) or [(None, None)]
        for i, (alloc, b) in enumerate(stays):
            stay = ([b.id, b.guest_name or "Guest", b.check_in, alloc.amount]
                    if b is not None else [None, None, None, None])
            if i == 0:
                table.add(key + [
                    p.amount_gross, p.fee, p.amount_net, p.currency,
                    "yes" if p.state == "bank_confirmed" else "no",
                ] + stay + [p.note or ""])
            else:
                table.add(key + [None, None, None, None, None] + stay + [None], continues=True)
    table.totals = te.currencies_agree([p.currency for p in payments])
    return table


@router.get("/rental-payments/export")
async def export_table(
    kind: str = Query(..., pattern="^(payments|bookings)$"),
    date_from: date = Query(...),
    date_to: date = Query(...),
    format: str = Query("csv", pattern="^(csv|xlsx)$"),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """`payments`: every money movement dated in the range (a month: the
    payouts), one row per stay it covers. `bookings`: every stay arriving in
    the range, with value, paid, open and its status in words. `format=xlsx`
    gives the same rows as a formatted spreadsheet (widths, dates, totals)."""
    if date_to < date_from:
        raise HTTPException(422, "date_to is before date_from")
    if (date_to - date_from).days > 800:
        raise HTTPException(422, "At most about two years at once")
    tenants = list(allowed_tenant_ids(perms))
    names = {t.id: t.display_name for t in (await session.exec(
        select(Tenant).where(Tenant.id.in_(tenants)))).all()}  # type: ignore[attr-defined]
    span = f"{date_from:%Y-%m-%d}_{date_to:%Y-%m-%d}"

    if kind == "payments":
        payments = (await session.exec(
            select(RentalPayment).where(
                RentalPayment.tenant_id.in_(tenants),  # type: ignore[attr-defined]
                RentalPayment.paid_on >= date_from, RentalPayment.paid_on <= date_to,
            ).order_by(RentalPayment.paid_on, RentalPayment.id)
        )).all()
        stays_of: dict[int, list] = {}
        if payments:
            for alloc, b in (await session.exec(
                select(RentalPaymentAllocation, Booking)
                .join(Booking, Booking.id == RentalPaymentAllocation.booking_id)  # type: ignore[arg-type]
                .where(RentalPaymentAllocation.payment_id.in_([p.id for p in payments]))  # type: ignore[attr-defined]
                .order_by(Booking.check_in, Booking.id)
            )).all():
                stays_of.setdefault(alloc.payment_id, []).append((alloc, b))
        return te.response(_payments_table(payments, stays_of, names),
                           f"rental-payments_{span}", format)

    today = booking_bitcoin.local_today()
    pairs = (await session.exec(
        select(Booking, Property)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id.in_(tenants),  # type: ignore[attr-defined]
               Booking.check_in >= date_from, Booking.check_in <= date_to)
        .order_by(Booking.check_in, Booking.id)
    )).all()
    open_docs = {}
    for d in (await session.exec(
        select(RentalExpectedDocument).where(
            RentalExpectedDocument.tenant_id.in_(tenants),  # type: ignore[attr-defined]
        )
    )).all():
        for bid in d.booking_ids or []:
            filed, missing = open_docs.get(bid, (0, 0))
            open_docs[bid] = (filed + (d.status != STATUS_OPEN), missing + (d.status == STATUS_OPEN))
    table = te.Table("Bookings", [
        te.Col("Booking", "int"), te.Col("Company"), te.Col("Property"), te.Col("Guest"),
        te.Col("Channel"), te.Col("Check-in", "date"), te.Col("Check-out", "date"),
        te.Col("Nights", "int"), te.Col("Status"), te.Col("Collection"),
        te.Col("Value", "money", total=True), te.Col("Paid", "money", total=True),
        te.Col("Open", "money", total=True), te.Col("Fees", "money", total=True),
        te.Col("Currency"), te.Col("Payment status"), te.Col("Documents"),
    ])
    currencies = []
    for b, prop in pairs:
        money = await rp.money_for(session, b, today)
        currency, _t, _p = await booking_bitcoin.currency_of(session, b)
        currencies.append(currency)
        filed, missing = open_docs.get(b.id, (0, 0))
        table.add([
            b.id, names.get(prop.tenant_id, ""), prop.name, b.guest_name or "", b.channel or b.source,
            b.check_in, b.check_out, (b.check_out - b.check_in).days,
            b.status, money.collection or "", money.value, money.paid,
            money.open, money.fees, currency, money.status_text,
            f"{filed} filed, {missing} open" if filed or missing else "",
        ])
    table.totals = te.currencies_agree(currencies)
    return te.response(table, f"rental-bookings_{span}", format)
