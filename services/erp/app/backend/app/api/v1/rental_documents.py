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
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, allowed_tenant_ids, current_user, user_permissions
from app.core.database import get_session
from app.models.accounting_filing import AccountingFiling
from app.models.booking import Booking
from app.models.property import Property
from app.models.rental_document import (
    STATUS_DONE,
    STATUS_OPEN,
    RentalExpectedDocument,
)
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services import accounting_filing, booking_bitcoin, rental_documents as rd, rental_payments as rp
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
    file_day: date
    available_from: date
    due_on: date
    overdue: bool
    where: str
    folder: str
    bookings: list[BookingRef]
    owner_name: Optional[str]
    task_id: Optional[int]
    filing_status: Optional[str]
    filing_target: Optional[str]
    filing_error: Optional[str]
    mail_id: Optional[int]
    note: Optional[str]
    checklist: list[str]
    closed_at: Optional[datetime]


class DocumentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: done = closed without a file from the ERP (filed by hand, not issued);
    #: reopen = back to open.
    action: str
    note: Optional[str] = None


async def _out(session: AsyncSession, doc: RentalExpectedDocument, today: date) -> DocumentOut:
    rule = rd.RULES[doc.rule]
    bookings = []
    for bid in doc.booking_ids or []:
        b = await session.get(Booking, bid)
        if b is not None:
            bookings.append(BookingRef(
                id=b.id, label=f"#{b.id} {b.guest_name or 'Guest'} {b.check_in:%d.%m.}-{b.check_out:%d.%m.%Y}"))
    task = await session.get(Task, doc.task_id) if doc.task_id else None
    owner = await session.get(User, task.owner_user_id) if task else None
    filing = await session.get(AccountingFiling, doc.filing_id) if doc.filing_id else None
    checklist = await rd.bank_checklist(session, doc) \
        if doc.rule == "bank_statement" and doc.status == STATUS_OPEN else []
    return DocumentOut(
        id=doc.id, tenant_id=doc.tenant_id, rule=doc.rule, label=rule.label, title=doc.title,
        doc_ref=doc.doc_ref, status=doc.status, file_day=doc.file_day,
        available_from=doc.available_from, due_on=doc.due_on,
        overdue=doc.status == STATUS_OPEN and doc.due_on < today,
        where=rule.where, folder=rd.target_folder(rule, doc.file_day), bookings=bookings,
        owner_name=(owner.name or owner.email) if owner else None, task_id=doc.task_id,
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
    return [await _out(session, d, today) for d in [*open_docs, *closed]]


@router.post("/rental-documents/refresh")
async def refresh_documents(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Plan and file now (every mail pass does it anyway)."""
    return await rd.reconcile(session, booking_bitcoin.local_today())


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
    return await _out(session, doc, booking_bitcoin.local_today())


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
    return await _out(session, doc, booking_bitcoin.local_today())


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
