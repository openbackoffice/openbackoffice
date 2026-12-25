import csv
import io
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, model_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.database import get_session
from app.models.tenant import Tenant
from app.models.bank_transaction import BankTransactionRaw, LedgerEntry, BANK_CATEGORIES, BANK_TRANSACTION_STATUSES
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.user import User
from app.models.person import Person
from app.models.company import Company
from app.api.v1.deps import current_user
from app.services.bank_csv import parse_bank_csv
from app.services.name_matching import NAME_MATCH_THRESHOLD, name_similarity

router = APIRouter(prefix="/bank", tags=["bank"])

# A bank transaction's counterparty text rarely matches a contact name character
# for character (extra branch codes, "PTY LTD", payment refs). Fuzzy-name matching
# (decision 2026-07-14, Runde 3, Frage C) widens the net for the eventual mass CSV
# import: a candidate is suggested when the amount matches exactly OR the names are
# similar enough, and each candidate carries why it matched so the (future) /bank UI
# can rank them.
# Threshold and comparison now live in app.services.name_matching — the incoming
# invoice scanner (Session 15) needs the identical comparison, and two copies drift.


_name_similarity = name_similarity


# ── Schemas ──────────────────────────────────────────────────────

class PreviewRowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: Optional[date]
    counterparty: str
    memo: Optional[str]
    amount: Optional[Decimal]
    balance_after: Optional[Decimal]
    error: Optional[str]


class ImportPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[PreviewRowOut]
    valid_count: int
    error_count: int


class ImportCommitOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    imported: int
    skipped: int
    batch_id: str


class MatchCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str  # "invoice" | "incoming_invoice"
    id: int
    label: str
    amount: Decimal
    matched_on: str  # "amount" | "name" | "amount+name"
    name_score: float  # 0..1 similarity of the counterparty name (0.0 if amount-only)


class BankTransactionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    bank_account: str
    import_batch_id: str
    date: date
    amount: Decimal
    currency: str
    counterparty: str
    memo: Optional[str]
    balance_after: Optional[Decimal]
    status: str
    created_at: datetime
    category: Optional[str] = None
    matched_invoice_id: Optional[int] = None
    matched_incoming_invoice_id: Optional[int] = None
    suggested_matches: list[MatchCandidate] = []


class MatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_id: Optional[int] = None
    incoming_invoice_id: Optional[int] = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if bool(self.invoice_id) == bool(self.incoming_invoice_id):
            raise ValueError("Exactly one of invoice_id or incoming_invoice_id must be set")
        return self


class CategorizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str


class ExportPaymentsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incoming_invoice_ids: list[int]


# ── Helpers ──────────────────────────────────────────────────────

async def _outgoing_recipient_name(session: AsyncSession, inv: Invoice) -> str:
    if inv.recipient_person_id:
        p = await session.get(Person, inv.recipient_person_id)
        return f"{p.first_name} {p.last_name}" if p else ""
    if inv.recipient_company_id:
        c = await session.get(Company, inv.recipient_company_id)
        return c.name if c else ""
    return ""


async def _find_match_candidates(
    session: AsyncSession, tenant_id: int, amount: Decimal, counterparty: str = ""
) -> list[MatchCandidate]:
    """Suggest ledger matches by amount AND fuzzy counterparty name (decision
    2026-07-14, Runde 3, Frage C — was amount-only in 3b). Positive amount = income,
    matched against our open outgoing invoices; negative = expense, matched against
    open incoming invoices. A candidate is returned when the amount matches exactly
    OR the names are similar (>= NAME_MATCH_THRESHOLD); ranked amount+name > amount
    > name so the best guess sits first for the eventual mass import."""
    abs_amount = abs(amount)
    scored: list[tuple[float, float, MatchCandidate]] = []  # (rank, name_score, candidate)

    async def _consider(cand_id: int, cand_label: str, cand_amount: Decimal, cand_name: str, ctype: str):
        amount_hit = cand_amount == abs_amount
        name_score = _name_similarity(counterparty, cand_name) if counterparty else 0.0
        name_hit = name_score >= NAME_MATCH_THRESHOLD
        if not (amount_hit or name_hit):
            return
        matched_on = "amount+name" if amount_hit and name_hit else ("amount" if amount_hit else "name")
        # rank: amount+name (3) > amount (2) > name (1); name_score breaks ties
        rank = 3 if amount_hit and name_hit else (2 if amount_hit else 1)
        scored.append((rank, name_score, MatchCandidate(
            type=ctype, id=cand_id, label=cand_label, amount=cand_amount,
            matched_on=matched_on, name_score=round(name_score, 3),
        )))

    if amount > 0:
        result = await session.exec(
            select(Invoice).where(
                Invoice.tenant_id == tenant_id,
                Invoice.status.in_(["sent", "overdue", "reminded"]),
                # Never offer a replaced document as the match for a payment —
                # the money belongs to the version that took its place.
                Invoice.superseded_by_id.is_(None),  # type: ignore[union-attr]
            )
        )
        for inv in result.all():
            name = await _outgoing_recipient_name(session, inv)
            await _consider(inv.id, inv.invoice_number, inv.total_amount, name, "invoice")
    elif amount < 0:
        result = await session.exec(
            select(IncomingInvoice).where(
                IncomingInvoice.tenant_id == tenant_id,
                IncomingInvoice.status.in_(["draft", "approved"]),
            )
        )
        for ii in result.all():
            await _consider(ii.id, ii.counterparty_name, ii.amount, ii.counterparty_name, "incoming_invoice")

    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [c for _, _, c in scored]


async def _txn_out(session: AsyncSession, txn: BankTransactionRaw) -> BankTransactionOut:
    ledger_result = await session.exec(
        select(LedgerEntry).where(LedgerEntry.raw_transaction_id == txn.id)
    )
    ledger = ledger_result.first()
    suggested = await _find_match_candidates(session, txn.tenant_id, txn.amount, txn.counterparty) if txn.status == "pending" else []
    return BankTransactionOut(
        id=txn.id, tenant_id=txn.tenant_id, bank_account=txn.bank_account,
        import_batch_id=txn.import_batch_id, date=txn.date, amount=txn.amount,
        currency=txn.currency, counterparty=txn.counterparty, memo=txn.memo,
        balance_after=txn.balance_after, status=txn.status, created_at=txn.created_at,
        category=ledger.category if ledger else None,
        matched_invoice_id=ledger.matched_invoice_id if ledger else None,
        matched_incoming_invoice_id=ledger.matched_incoming_invoice_id if ledger else None,
        suggested_matches=suggested,
    )


async def _get_or_create_ledger_entry(session: AsyncSession, txn_id: int, user_id: int) -> LedgerEntry:
    result = await session.exec(select(LedgerEntry).where(LedgerEntry.raw_transaction_id == txn_id))
    entry = result.first()
    if not entry:
        entry = LedgerEntry(raw_transaction_id=txn_id, confirmed_by_user_id=user_id)
    else:
        entry.confirmed_by_user_id = user_id
        entry.confirmed_at = datetime.utcnow()
    return entry


# ── Routes ───────────────────────────────────────────────────────

@router.get("/categories", response_model=list[str])
async def list_categories(user: User = Depends(current_user)):
    return BANK_CATEGORIES


@router.post("/import")
async def import_bank_csv(
    file: UploadFile = File(...),
    bank_account: str = Form(...),
    dry_run: bool = Query(default=False),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(400, "Empty file")
    if not bank_account.strip():
        raise HTTPException(400, "bank_account is required")

    parsed_rows = parse_bank_csv(raw_bytes)
    if not parsed_rows:
        raise HTTPException(400, "No data rows found in CSV")

    if dry_run:
        error_count = sum(1 for r in parsed_rows if r.error)
        return ImportPreviewOut(
            rows=[
                PreviewRowOut(
                    date=r.date, counterparty=r.counterparty, memo=r.memo,
                    amount=r.amount, balance_after=r.balance_after, error=r.error,
                )
                for r in parsed_rows
            ],
            valid_count=len(parsed_rows) - error_count,
            error_count=error_count,
        )

    batch_id = uuid.uuid4().hex
    # NI-2 b2: a statement is in the account holder's currency — the active
    # company's own, else the installation's.
    currency = regional.effective_currency(await session.get(Tenant, user.default_tenant_id))
    imported = 0
    for row in parsed_rows:
        if row.error:
            continue
        session.add(BankTransactionRaw(
            tenant_id=user.default_tenant_id,
            bank_account=bank_account,
            import_batch_id=batch_id,
            date=row.date,
            amount=row.amount,
            currency=currency,
            counterparty=row.counterparty,
            memo=row.memo,
            balance_after=row.balance_after,
            raw_data=row.raw,
            status="pending",
        ))
        imported += 1
    await session.commit()
    return ImportCommitOut(imported=imported, skipped=len(parsed_rows) - imported, batch_id=batch_id)


@router.get("/transactions", response_model=list[BankTransactionOut])
async def list_transactions(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    category: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    query = select(BankTransactionRaw).where(BankTransactionRaw.tenant_id == user.default_tenant_id)
    if status_filter:
        if status_filter not in BANK_TRANSACTION_STATUSES:
            raise HTTPException(400, f"Invalid status. Allowed: {BANK_TRANSACTION_STATUSES}")
        query = query.where(BankTransactionRaw.status == status_filter)
    if date_from:
        query = query.where(BankTransactionRaw.date >= date_from)
    if date_to:
        query = query.where(BankTransactionRaw.date <= date_to)
    result = await session.exec(query.order_by(BankTransactionRaw.date.desc()))
    txns = result.all()
    outs = [await _txn_out(session, t) for t in txns]
    if category:
        outs = [o for o in outs if o.category == category]
    return outs


@router.patch("/transactions/{txn_id}/match", response_model=BankTransactionOut)
async def match_transaction(
    txn_id: int,
    body: MatchIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    txn = await session.get(BankTransactionRaw, txn_id)
    if not txn or txn.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Bank transaction not found")

    if body.invoice_id:
        inv = await session.get(Invoice, body.invoice_id)
        if not inv or inv.tenant_id != user.default_tenant_id:
            raise HTTPException(404, "Invoice not found")
    if body.incoming_invoice_id:
        ii = await session.get(IncomingInvoice, body.incoming_invoice_id)
        if not ii or ii.tenant_id != user.default_tenant_id:
            raise HTTPException(404, "Incoming invoice not found")

    entry = await _get_or_create_ledger_entry(session, txn_id, user.id)
    entry.matched_invoice_id = body.invoice_id
    entry.matched_incoming_invoice_id = body.incoming_invoice_id
    entry.category = None
    session.add(entry)

    txn.status = "matched"
    session.add(txn)
    await session.commit()
    await session.refresh(txn)
    return await _txn_out(session, txn)


@router.patch("/transactions/{txn_id}/categorize", response_model=BankTransactionOut)
async def categorize_transaction(
    txn_id: int,
    body: CategorizeIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    txn = await session.get(BankTransactionRaw, txn_id)
    if not txn or txn.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Bank transaction not found")
    if body.category not in BANK_CATEGORIES:
        raise HTTPException(400, f"Invalid category. Allowed: {BANK_CATEGORIES}")

    entry = await _get_or_create_ledger_entry(session, txn_id, user.id)
    entry.category = body.category
    entry.matched_invoice_id = None
    entry.matched_incoming_invoice_id = None
    session.add(entry)

    txn.status = "categorized"
    session.add(txn)
    await session.commit()
    await session.refresh(txn)
    return await _txn_out(session, txn)


@router.post("/export-payments")
async def export_payments(
    body: ExportPaymentsIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if not body.incoming_invoice_ids:
        raise HTTPException(400, "No incoming invoices selected")

    invoices = []
    for iid in body.incoming_invoice_ids:
        inv = await session.get(IncomingInvoice, iid)
        if not inv or inv.tenant_id != user.default_tenant_id:
            raise HTTPException(404, f"Incoming invoice {iid} not found")
        if inv.status != "approved":
            raise HTTPException(400, f"Incoming invoice {iid} must be 'approved' before export (status: {inv.status})")
        invoices.append(inv)

    # Generic column layout — no real the bank ZA payment-batch sample was available
    # at Session 3b's scope-sync (same reasoning as the generic CSV import format above).
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Beneficiary Name", "Account Number", "Branch Code", "Amount", "Reference"])
    for inv in invoices:
        writer.writerow([
            inv.counterparty_name,
            inv.counterparty_account_number or "",
            inv.counterparty_branch_code or "",
            f"{inv.amount:.2f}",
            inv.counterparty_reference_to_use or "",
        ])
    csv_bytes = output.getvalue().encode("utf-8-sig")

    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="payment-batch-{date.today().isoformat()}.csv"'},
    )
