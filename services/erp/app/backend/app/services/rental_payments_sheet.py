"""`Rental_Payments_<yyyy>.xlsx`: the rental money of a year as it reached the bank
(RENT-FIN-5b), beside the expense sheet and the profit and loss.

One row per movement the bank has confirmed, on the day the bank shows it, with
the stays it pays and the names of the documents that prove it. Derived from the
ERP's own rows and rewritten in full, by the half-hour job that also keeps the
profit and loss current (`profit_loss_sheet.run_tick`).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.accounting_filing import AccountingFiling
from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.rental_document import RentalDocumentRead
from app.models.rental_payment import (
    SOURCE_AIRBNB_PAYOUT,
    SOURCE_BOOKING_PAYOUT,
    SOURCE_LABELS,
    SOURCE_NB_TRANSFER,
    STATE_BANK_CONFIRMED,
    RentalPayment,
    RentalPaymentAllocation,
)
from app.models.tenant import Tenant
from app.services import accounting_filing, rental_doc_reader as reader, rental_payments as rp
from app.services import table_export as te
from app.services.expenses import WRITTEN_BY


async def _names(session: AsyncSession, tenant_id: int) -> list[tuple[RentalDocumentRead, str]]:
    """Every document the ERP has read and filed, with the name it is filed under."""
    rows = (await session.exec(
        select(RentalDocumentRead, AccountingFiling.target)
        .join(AccountingFiling, AccountingFiling.id == RentalDocumentRead.filing_id)  # type: ignore[arg-type]
        .where(RentalDocumentRead.tenant_id == tenant_id)
        .order_by(RentalDocumentRead.id)
    )).all()
    return [(read, target.rsplit("/", 1)[-1]) for read, target in rows]


def _proof(payment: RentalPayment, day: date, filed: list[tuple[RentalDocumentRead, str]],
           stays: list) -> tuple[str, str]:
    """(the document about this payment, the bank's own), as file names."""
    # A payment taken over from the old list names no reservation itself.
    refs = {p.ref for p in rp.refs_of(payment)} | {b.channel_ref for _, b in stays if b is not None and b.channel_ref}

    def about(read: RentalDocumentRead) -> bool:
        facts = read.facts or {}
        if payment.source == SOURCE_BOOKING_PAYOUT:
            return read.rule == reader.KIND_PAYOUT and any(s["ref"] in refs for s in facts.get("stays", []))
        if payment.source == SOURCE_AIRBNB_PAYOUT:
            return read.rule == reader.KIND_AIRBNB_FEES and any(f["ref"] in refs for f in facts.get("fees", []))
        return (payment.source == SOURCE_NB_TRANSFER and read.rule == reader.KIND_CARD_FEES
                and any(c["ref"] == payment.external_id for c in facts.get("transfers", [])))

    def bank(read: RentalDocumentRead) -> bool:
        return (read.rule == reader.KIND_BANK and read.period_start is not None and read.period_end is not None
                and read.period_start <= day <= read.period_end)

    statements = [(r, n) for r, n in filed if bank(r)]
    official = [n for r, n in statements if (r.facts or {}).get("form") == reader.BANK_MONTHLY]
    return (next((n for r, n in filed if about(r)), ""),
            (official or [n for _, n in statements] or [""])[0])


async def build(session: AsyncSession, tenant: Tenant, year: int) -> te.Table:
    table = te.Table(f"Rental payments {year}", [
        te.Col("Bank day", "date"), te.Col("Amount", "money", total=True), te.Col("Source"), te.Col("Reference"),
        te.Col("Gross", "money", total=True), te.Col("Fee", "money", total=True), te.Col("Net", "money", total=True),
        te.Col("Currency"), te.Col("Booking", "int"), te.Col("Guest"), te.Col("Check-in", "date"),
        te.Col("For this stay", "money", total=True), te.Col("Document"), te.Col("Bank statement"),
    ], note=f"Written by {WRITTEN_BY} from what the bank has confirmed. Do not edit by hand: "
            "this file is rebuilt and overwritten when something changes in the ERP.")
    rows = (await session.exec(
        select(RentalPayment, BankTransactionRaw)
        .join(BankTransactionRaw, BankTransactionRaw.id == RentalPayment.bank_transaction_id, isouter=True)  # type: ignore[arg-type]
        .where(RentalPayment.tenant_id == tenant.id, RentalPayment.state == STATE_BANK_CONFIRMED,
               RentalPayment.source.in_(rp.BANK_SOURCES))  # type: ignore[attr-defined]
    )).all()
    # Ticked by a person: no line behind it, so the day it was paid out.
    found = [(tx.date if tx is not None else p.paid_on, p, tx) for p, tx in rows]
    found = sorted((f for f in found if f[0].year == year), key=lambda f: (f[0], f[1].id))
    stays: dict[int, list] = {}
    for share, b in (await session.exec(
        select(RentalPaymentAllocation, Booking)
        .join(Booking, Booking.id == RentalPaymentAllocation.booking_id)  # type: ignore[arg-type]
        .where(RentalPaymentAllocation.payment_id.in_([p.id for _, p, _ in found]))  # type: ignore[attr-defined]
        .order_by(Booking.check_in, Booking.id)
    )).all():
        stays.setdefault(share.payment_id, []).append((share, b))
    filed = await _names(session, tenant.id)
    for day, p, tx in found:
        source = SOURCE_LABELS.get(p.source, p.source)
        mine = stays.get(p.id) or [(None, None)]
        for n, (share, b) in enumerate(mine):
            stay = [b.id, b.guest_name or "Guest", b.check_in, share.amount] if b is not None else [None] * 4
            if n == 0:
                net = rp.net_of(p)
                table.add([day, tx.amount if tx is not None else net, source, p.external_id or p.booking_ref or "",
                           p.amount_gross, p.fee, net, p.currency, *stay, *_proof(p, day, filed, mine)])
            else:
                table.add([day, None, source, p.external_id or p.booking_ref or "", None, None, None, None,
                           *stay, None, None], continues=True)
    table.totals = te.currencies_agree([p.currency for _, p, _ in found])
    return table


def digest(table: te.Table, root: str) -> str:
    content = [root, [c.name for c in table.cols], [[str(v) for v in row] for row in table.rows]]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


async def rebuild(
    session: AsyncSession, *, tenant: Tenant, year: int, user_id: Optional[int] = None,
    only_if_changed: bool = False,
) -> Optional[AccountingFiling]:
    """Queue the year's sheet for the company's folder. Does not commit. None when
    filing is off, when the bank confirmed nothing in that year, or
    (`only_if_changed`) when the filed sheet says the same already."""
    root = accounting_filing.accounting_root(tenant)
    if accounting_filing.outbox_root() is None or root is None:
        return None
    filed = await accounting_filing.rental_sheet_filing(session, tenant.id, year)
    table = await build(session, tenant, year)
    if not table.rows and filed is None:
        return None
    mark = digest(table, root)
    if only_if_changed and filed is not None and filed.content_digest == mark:
        return None
    return await accounting_filing.file_rental_sheet(
        session, tenant=tenant, year=year, data=te.to_xlsx(table), digest=mark, user_id=user_id)
