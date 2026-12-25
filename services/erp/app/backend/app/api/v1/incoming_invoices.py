import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.database import get_session
from app.models.bank_transaction import LedgerEntry
from app.models.incoming_invoice import (
    DOCUMENT_KINDS,
    IncomingInvoice,
    INCOMING_INVOICE_STATUSES,
)
from app.models.expense import PAID_WITH
from app.models.person import Person
from app.models.company import Company
from app.models.payment import Payment
from app.models.property import Property
from app.models.property_ledger import (
    LEDGER_CATEGORIES,
    LEDGER_ENTRY_TYPES,
    PropertyLedgerEntry,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.api.v1.invoices import _resolve_tenant_filter, _scoped_finance_query
from app.services import accounting_filing, expenses, intercompany, kb_export
from app.services.expenses import EXPENSE_KIND
from app.services.ai_provider import resolve_doc_ai
from app.services.document_scanner import (
    DocumentNotRecognized,
    DocumentScanError,
    DocumentScanNotConfigured,
    MAX_DOCUMENT_BYTES,
    ScannedInvoice,
    scan_invoice_document,
)
from app.services.money import parse_amount
from app.services.name_matching import NAME_MATCH_THRESHOLD, name_similarity
from app.services.payments import (
    PAID,
    ZERO,
    effective_status,
    outstanding,
    paid_by_invoice,
    paid_for,
    payment_state,
    settle_draft_as_paid,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/incoming-invoices", tags=["incoming-invoices"])
persons_router = APIRouter(prefix="/persons", tags=["incoming-invoices"])
companies_router = APIRouter(prefix="/companies", tags=["incoming-invoices"])

# Since D80 (2026-07-28) "paid" is gone from this map: settlement is the sum of
# the payment rows, not a click. What the map still guards is the review step —
# an incoming invoice has to be approved before money may be recorded against
# it, which is exactly what the old draft -> paid ban was protecting.
ALLOWED_TRANSITIONS = {
    "draft": {"approved"},
    "approved": {"draft"},
}

SETTABLE_STATUSES = sorted(ALLOWED_TRANSITIONS.keys())


# ── Schemas ──────────────────────────────────────────────────────

class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    amount: Decimal


class IncomingInvoiceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    counterparty_name: str
    counterparty_company_id: Optional[int] = None
    counterparty_person_id: Optional[int] = None
    counterparty_bank_name: Optional[str] = None
    counterparty_account_number: Optional[str] = None
    counterparty_branch_code: Optional[str] = None
    counterparty_swift_bic: Optional[str] = None
    counterparty_reference_to_use: Optional[str] = None
    #: The letterhead, kept on the document (D171). Editable, because a human
    #: correcting a misread address before filing the supplier is the normal
    #: case — and because the alternative was retyping it.
    counterparty_address: Optional[str] = None
    counterparty_vat_number: Optional[str] = None
    counterparty_registration_no: Optional[str] = None
    counterparty_email: Optional[str] = None
    counterparty_phone: Optional[str] = None
    amount: Decimal
    #: None = the billed company's currency (NI-2 b2). Until b2 this was "ZAR".
    currency: Optional[str] = Field(default=None, max_length=3)
    issue_date: date
    due_date: date
    deposit_amount: Optional[Decimal] = None
    deposit_due_date: Optional[date] = None
    line_items: list[LineItemIn] = []
    external_ref: Optional[str] = None


class IncomingInvoiceCreate(IncomingInvoiceUpdate):
    # Billed tenant is choosable at create time only (same pattern as InvoiceCreate,
    # decision 2026-07-13) — defaults to the creator's active tenant, fixed afterwards.
    tenant_id: Optional[int] = None
    #: At CREATE time only (FB10 Teil 2). The label describes the document this
    #: row was filed FROM, so it is settled the moment the row exists — Update
    #: deliberately still does not carry it.
    #:
    #: Why it had to move out of "Out-only": the OneDrive scan path does not use
    #: the draft service at all. It only fills the form, and the form saves
    #: through this ordinary create route — so a quotation waived there lost its
    #: badge on the way in, while the same document read from a mail kept it.
    document_kind: str = "invoice"

    @field_validator("document_kind")
    @classmethod
    def _known_document_kind(cls, value: str) -> str:
        if value not in DOCUMENT_KINDS:
            raise ValueError(f"document_kind must be one of: {', '.join(DOCUMENT_KINDS)}")
        return value


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str


class RecordPaymentIn(BaseModel):
    """Confirm an EFT slip as a fully-paid expense (FB10, IMP2)."""
    model_config = ConfigDict(extra="forbid")
    #: A string, parsed by the same money parser the payment form uses — the
    #: "78 635,78" lesson (D80) applies here too: a slip is exactly where that
    #: notation is copied from.
    amount: str
    paid_on: date
    #: Who paid / from which account (D121). Optional, like the payment form.
    paid_by: Optional[str] = None


class ScanFieldsOut(BaseModel):
    """What the model read. Everything is optional and everything is a
    SUGGESTION — the form stays fully editable and nothing is saved here."""
    model_config = ConfigDict(extra="forbid")
    counterparty_name: Optional[str]
    amount: Optional[Decimal]
    currency: Optional[str]
    issue_date: Optional[date]
    #: The date was printed in digits only and reads both ways (12/1/2026).
    #: The form warns instead of trusting the convention — EXP-1 follow-up,
    #: after a 1 December slip was filed as 12 January.
    issue_date_ambiguous: bool = False
    due_date: Optional[date]
    deposit_amount: Optional[Decimal]
    deposit_due_date: Optional[date]
    line_items: list[LineItemIn]
    counterparty_bank_name: Optional[str]
    counterparty_account_number: Optional[str]
    counterparty_branch_code: Optional[str]
    counterparty_swift_bic: Optional[str]
    counterparty_reference_to_use: Optional[str]
    #: The supplier as an organisation, so filing it as a CRM contact does not
    #: mean retyping a letterhead. Suggestions only — nothing is created here.
    counterparty_address: Optional[str]
    counterparty_vat_number: Optional[str]
    counterparty_registration_no: Optional[str]
    counterparty_email: Optional[str]
    counterparty_phone: Optional[str]


class ScanContactMatchOut(BaseModel):
    """A read-only CRM suggestion (decision 2026-07-28). Nothing is created:
    if the supplier is not in the CRM yet, the field simply stays empty."""
    model_config = ConfigDict(extra="forbid")
    company_id: Optional[int] = None
    person_id: Optional[int] = None
    name: str
    score: float


class ScanDuplicateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    counterparty_name: str
    amount: Decimal
    issue_date: date
    status: str


class IncomingInvoiceScanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: ScanFieldsOut
    confidence: str
    notes: Optional[str]
    warnings: list[str]
    contact_match: Optional[ScanContactMatchOut]
    # Same document already linked to an existing incoming invoice. A warning,
    # not a block (decision 2026-07-28): re-scanning to check a figure is a
    # legitimate thing to do, and only the user knows whether a supplier sent
    # the same PDF twice by mistake.
    duplicate_of: Optional[ScanDuplicateOut]


class RentalAssignmentOut(BaseModel):
    """Where a paid incoming invoice was booked in the rentals ledger (IMP3)."""
    model_config = ConfigDict(extra="forbid")
    entry_id: int
    property_id: int
    #: None when the reader may see the invoice but not the property. The
    #: ledger is company-blind by design (tenant A pays, tenant B rents out) and the
    #: invoice is not, so the fact of the assignment is safe to state while the
    #: property's NAME still answers to the rentals permission.
    property_name: Optional[str]
    entry_type: str
    category: str
    amount: Decimal


class AssignRentalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_id: int
    entry_type: str
    category: str
    #: Both default to the payment facts when omitted: the amount actually paid
    #: and the date of the last payment.
    amount: Optional[Decimal] = None
    entry_date: Optional[date] = None
    note: Optional[str] = None


class IncomingInvoiceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    counterparty_name: str
    counterparty_company_id: Optional[int]
    counterparty_person_id: Optional[int]
    counterparty_bank_name: Optional[str]
    counterparty_account_number: Optional[str]
    counterparty_branch_code: Optional[str]
    counterparty_swift_bic: Optional[str]
    counterparty_reference_to_use: Optional[str]
    #: What the letterhead said, as a snapshot of THIS document (D171). Read by
    #: the "add the supplier to the CRM" form so it survives a page reload and
    #: reaches drafts the automatic intake created without anyone watching.
    counterparty_address: Optional[str]
    counterparty_vat_number: Optional[str]
    counterparty_registration_no: Optional[str]
    counterparty_email: Optional[str]
    counterparty_phone: Optional[str]
    amount: Decimal
    currency: str
    issue_date: date
    due_date: date
    status: str
    #: What kind of document this row was filed from (FB10): "invoice" (default),
    #: "quotation" or "payment_slip". A display label only — Out-only, never sent
    #: back by the edit form.
    document_kind: str
    #: The rental this paid bill was booked against, or None (FB10, IMP3).
    #: Out-only and RESOLVED, not stored here: the link itself lives on the
    #: ledger entry, and this is the way back for the screen that made it.
    rental_assignment: Optional["RentalAssignmentOut"]
    #: Derived from the payment rows, never stored (D80).
    amount_paid: Decimal
    amount_outstanding: Decimal
    payment_state: str  # unpaid | partially_paid | paid
    #: Money the supplier wants before due_date. Not a payment.
    deposit_amount: Optional[Decimal]
    deposit_due_date: Optional[date]
    line_items: list[LineItemIn]
    external_ref: Optional[str]
    #: EXP-1: only ever set on a `payment_slip`. Out-only, all three — a slip's
    #: category and payer are changed in the expenses list (`PUT /expenses/{id}`),
    #: not through the invoice edit form, which knows nothing about them.
    #:
    #: They are here because the slip's own page is where a person lands when
    #: they want to correct one, and a page that shows an expense without
    #: saying what it was for or who paid is a page that cannot be checked.
    #: The category KEY, not its label: labels live in `expense_categories` and
    #: the screen already has them from `GET /expenses/categories`.
    expense_category: Optional[str]
    #: Already a sentence ("Private card"), because the mapping is a fixed dict
    #: in the model and no screen should have to carry a second copy of it.
    expense_paid_with_label: Optional[str]
    expense_paid_by_person: Optional[str]
    #: The automatic intake could not read everything (Session 25). Cleared the
    #: moment a human edits or approves the draft — the flag means "unchecked",
    #: and both of those are the check.
    needs_review: bool
    review_reason: Optional[str]
    created_at: datetime
    updated_at: datetime


# ── Helpers ──────────────────────────────────────────────────────

async def _validate_counterparty(session: AsyncSession, company_id, person_id):
    # Existence check only — contacts are cross-tenant (decision 2026-07-10,
    # Optimierungsrunde CRM). The incoming invoice itself stays tenant-bound.
    # Deactivated contacts are blocked, mirroring outgoing recipients (decision
    # 2026-07-13, Optimierungsrunde Finance/Invoicing): reactivate first.
    if company_id:
        c = await session.get(Company, company_id)
        if not c:
            raise HTTPException(404, "Counterparty company not found")
        if c.status == "archived":
            raise HTTPException(409, "This contact is deactivated — reactivate it before linking an incoming invoice")
    if person_id:
        p = await session.get(Person, person_id)
        if not p:
            raise HTTPException(404, "Counterparty person not found")
        if p.is_archived:
            raise HTTPException(409, "This contact is deactivated — reactivate it before linking an incoming invoice")


async def _rental_assignments(
    session: AsyncSession, perms: Permissions, invoice_ids: list[int]
) -> dict[int, RentalAssignmentOut]:
    """Resolve the rentals ledger entries that book these invoices (IMP3).

    One query for the whole page, not one per row: the list endpoints call this
    too, because "no assignment" and "not looked up" must not render the same.

    The property NAME is resolved only for properties the caller may see. The
    ledger is deliberately company-blind (tenant A pays, tenant B rents out — see
    models/property_ledger.py), and an invoice reader is not automatically a
    rentals reader, so the fact of the booking is reported while the name stays
    behind the rentals permission.
    """
    if not invoice_ids:
        return {}
    rows = (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.incoming_invoice_id.in_(invoice_ids)  # type: ignore[union-attr]
        )
    )).all()
    if not rows:
        return {}

    names: dict[int, str] = {}
    if perms.has("rentals", "view"):
        props = (await session.exec(
            select(Property).where(Property.id.in_({r.property_id for r in rows}))  # type: ignore[union-attr]
        )).all()
        names = {p.id: p.name for p in props if perms.may_use_tenant(p.tenant_id)}

    return {
        row.incoming_invoice_id: RentalAssignmentOut(  # type: ignore[misc]
            entry_id=row.id,
            property_id=row.property_id,
            property_name=names.get(row.property_id),
            entry_type=row.entry_type,
            category=row.category,
            amount=row.amount,
        )
        for row in rows
        if row.incoming_invoice_id is not None
    }


def _out(
    inv: IncomingInvoice,
    paid: Decimal = ZERO,
    rental: Optional[RentalAssignmentOut] = None,
) -> IncomingInvoiceOut:
    return IncomingInvoiceOut(
        rental_assignment=rental,
        status=effective_status(inv.status, inv.amount, paid),
        amount_paid=paid,
        amount_outstanding=outstanding(inv.amount, paid),
        payment_state=payment_state(inv.amount, paid),
        deposit_amount=inv.deposit_amount,
        deposit_due_date=inv.deposit_due_date,
        id=inv.id, tenant_id=inv.tenant_id, counterparty_name=inv.counterparty_name,
        counterparty_company_id=inv.counterparty_company_id, counterparty_person_id=inv.counterparty_person_id,
        counterparty_bank_name=inv.counterparty_bank_name, counterparty_account_number=inv.counterparty_account_number,
        counterparty_branch_code=inv.counterparty_branch_code, counterparty_swift_bic=inv.counterparty_swift_bic,
        counterparty_reference_to_use=inv.counterparty_reference_to_use,
        counterparty_address=inv.counterparty_address,
        counterparty_vat_number=inv.counterparty_vat_number,
        counterparty_registration_no=inv.counterparty_registration_no,
        counterparty_email=inv.counterparty_email,
        counterparty_phone=inv.counterparty_phone,
        amount=inv.amount, currency=inv.currency, issue_date=inv.issue_date, due_date=inv.due_date,
        document_kind=inv.document_kind,
        expense_category=inv.expense_category,
        expense_paid_with_label=PAID_WITH.get(inv.expense_paid_with or "") or None,
        expense_paid_by_person=inv.expense_paid_by_person,
        line_items=[LineItemIn(**li) for li in inv.line_items],
        external_ref=inv.external_ref,
        needs_review=inv.needs_review, review_reason=inv.review_reason,
        created_at=inv.created_at, updated_at=inv.updated_at,
    )


async def _last_payment_date(session: AsyncSession, invoice_id: int) -> Optional[date]:
    """When this invoice was finally settled — the ledger date that matches the
    money, rather than the date the document was written."""
    rows = (await session.exec(
        select(Payment.paid_on).where(Payment.incoming_invoice_id == invoice_id)
    )).all()
    return max(rows) if rows else None


async def _assert_no_rental_assignment(session: AsyncSession, invoice_id: int) -> None:
    """Refuse to unwind an invoice that is booked against a property (IMP3).

    Whoever introduces a link writes its delete path with it. There are TWO
    reachable doors out of a paid invoice and they must answer the same way:
    `correct` (deletes the payments, back to draft) and the click-chain
    delete_payment -> PUT /status approved->draft -> delete. Both call this.

    Not merely cosmetic: the amount sits in the rentals ledger and feeds the
    ROI. Silently keeping it while its receipt disappears would leave a figure
    on a property that nothing explains — and silently deleting it would remove
    a booking the person never asked to remove. So the answer is neither: say
    what is in the way, and let them decide.
    """
    entry = (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.incoming_invoice_id == invoice_id
        )
    )).first()
    if entry:
        raise HTTPException(
            409,
            "This invoice is assigned to a rental. Remove the rental assignment first.",
        )


async def _one_out(
    session: AsyncSession, perms: Permissions, inv: IncomingInvoice
) -> IncomingInvoiceOut:
    """The single-invoice response, with its money and its rental booking."""
    rentals = await _rental_assignments(session, perms, [inv.id])
    return _out(
        inv,
        await paid_for(session, inv.id, incoming=True),
        rentals.get(inv.id),
    )


async def _suggest_contact(
    session: AsyncSession, perms: Permissions, name: str | None
) -> Optional[ScanContactMatchOut]:
    """Best CRM match for a scanned supplier name, or None.

    Companies are checked before persons and win ties: an invoice letterhead
    names a business far more often than an individual. Contacts are cross-tenant
    (decision 2026-07-10) so there is no tenant filter here — but archived ones
    are skipped, because linking one is rejected at save time anyway.
    """
    if not name:
        return None

    best: Optional[ScanContactMatchOut] = None

    companies = await session.exec(select(Company).where(Company.status != "archived"))
    for company in companies.all():
        score = name_similarity(name, company.name)
        if score >= NAME_MATCH_THRESHOLD and (best is None or score > best.score):
            best = ScanContactMatchOut(
                company_id=company.id, name=company.name, score=round(score, 3)
            )

    persons = await session.exec(select(Person).where(Person.is_archived == False))  # noqa: E712
    for person in persons.all():
        full_name = f"{person.first_name} {person.last_name}".strip()
        score = name_similarity(name, full_name)
        if score >= NAME_MATCH_THRESHOLD and (best is None or score > best.score):
            best = ScanContactMatchOut(person_id=person.id, name=full_name, score=round(score, 3))

    return best


def _scan_out(
    scanned: ScannedInvoice,
    contact_match: Optional[ScanContactMatchOut],
    duplicate: Optional[IncomingInvoice],
) -> IncomingInvoiceScanOut:
    return IncomingInvoiceScanOut(
        fields=ScanFieldsOut(
            counterparty_name=scanned.counterparty_name,
            amount=scanned.amount,
            currency=scanned.currency,
            issue_date=scanned.issue_date,
            issue_date_ambiguous=scanned.issue_date_ambiguous,
            due_date=scanned.due_date,
            deposit_amount=scanned.deposit_amount,
            deposit_due_date=scanned.deposit_due_date,
            line_items=[
                LineItemIn(description=li.description, amount=li.amount)
                for li in scanned.line_items
            ],
            counterparty_bank_name=scanned.counterparty_bank_name,
            counterparty_account_number=scanned.counterparty_account_number,
            counterparty_branch_code=scanned.counterparty_branch_code,
            counterparty_swift_bic=scanned.counterparty_swift_bic,
            counterparty_reference_to_use=scanned.counterparty_reference_to_use,
            counterparty_address=scanned.counterparty_address,
            counterparty_vat_number=scanned.counterparty_vat_number,
            counterparty_registration_no=scanned.counterparty_registration_no,
            counterparty_email=scanned.counterparty_email,
            counterparty_phone=scanned.counterparty_phone,
        ),
        confidence=scanned.confidence,
        notes=scanned.notes,
        warnings=scanned.warnings,
        contact_match=contact_match,
        duplicate_of=(
            ScanDuplicateOut(
                id=duplicate.id,
                counterparty_name=duplicate.counterparty_name,
                amount=duplicate.amount,
                issue_date=duplicate.issue_date,
                status=duplicate.status,
            )
            if duplicate
            else None
        ),
    )


# ── Routes ───────────────────────────────────────────────────────

@router.post("/scan", response_model=IncomingInvoiceScanOut)
async def scan_incoming_invoice_document(
    file: UploadFile = File(..., description="The document bytes, fetched from OneDrive by the browser"),
    source_url: Optional[str] = Form(default=None, description="The OneDrive link the bytes came from"),
    read_as: Optional[str] = Form(
        default=None,
        description="'invoice' waives the not-an-invoice verdict (human override, FB10)",
    ),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Read a document that already lives in OneDrive and return field suggestions.

    The bytes arrive from the BROWSER, which fetched them from Graph with the
    user's own Microsoft token (decision 2026-07-28). The backend therefore never
    holds a Microsoft credential, and it never writes the file anywhere: it is
    read into memory, sent to the vision provider, and dropped when the request
    ends. `external_ref` remains the only pointer to the document.

    Creates nothing — the user reviews every field before saving.
    """
    data = await file.read()
    if len(data) > MAX_DOCUMENT_BYTES:
        raise HTTPException(413, f"This document is larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB.")

    try:
        scanned = await scan_invoice_document(
            data,
            file.filename or "",
            await resolve_doc_ai(session),
            allow_non_invoice=(read_as == "invoice"),
        )
    except DocumentScanNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except DocumentNotRecognized as exc:
        # A machine-readable code, not just a 422: 422 is also FastAPI's own
        # validation status, so the frontend must not switch on the number. The
        # override button is unlocked by error_code, never by the message text
        # (FB10). detail becomes an object here — the one place in the repo it
        # is not a plain string, deliberately.
        raise HTTPException(
            422, detail={"error_code": "not_an_invoice", "message": str(exc)}
        ) from exc
    except DocumentScanError as exc:
        # Provider outage, unreadable file, unusable payload — all things the
        # user can act on (retry, pick a different file), so say what happened
        # instead of letting it surface as a 500.
        logger.warning("Incoming invoice scan failed: %s", exc)
        raise HTTPException(502, str(exc)) from exc

    duplicate = None
    if source_url and source_url.strip():
        result = await session.exec(
            select(IncomingInvoice)
            .where(IncomingInvoice.external_ref == source_url.strip())
            .where(tenant_scope(IncomingInvoice, perms))
            .order_by(IncomingInvoice.id)
        )
        duplicate = result.first()

    contact_match = await _suggest_contact(session, perms, scanned.counterparty_name)
    return _scan_out(scanned, contact_match, duplicate)


@router.get("", response_model=list[IncomingInvoiceOut])
async def list_incoming_invoices(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    counterparty_company_id: Optional[int] = Query(default=None),
    counterparty_person_id: Optional[int] = Query(default=None),
    needs_review: Optional[bool] = Query(
        default=None, description="only drafts the automatic intake could not fully read"
    ),
    include_expenses: bool = Query(
        default=False,
        description="also list recorded expenses (payment slips), hidden here by default",
    ),
    tenant: Optional[str] = Query(default=None, description="tenant id or 'all' (default: active tenant)"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Same explicit tenant selector as GET /invoices (decision 2026-07-13,
    # Optimierungsrunde Finance/Invoicing): default = active tenant, "all" = both.
    tenant_filter = _resolve_tenant_filter(tenant, user)
    query = _scoped_finance_query(
        select(IncomingInvoice), IncomingInvoice, tenant_filter, perms
    )
    # EXP-1, the operator 2026-12-11: "soll nicht unsere in- und outcoming invoices
    # dashboard cluttern". A recorded expense is already paid the moment it
    # exists, so it has nothing to do on a list whose job is what we still owe
    # — it belongs to the Expenses screen. Hidden here, not filtered out of the
    # database: `include_expenses=true` brings them back, and the two contact
    # routes at the bottom of this file never filter at all, because on a
    # supplier's page everything we ever paid them is the point of the list.
    if not include_expenses:
        query = query.where(IncomingInvoice.document_kind != EXPENSE_KIND)
    # Status is filtered after the query since D80: "paid" and "partially_paid"
    # are sums over the payment rows, so a WHERE on the stored column would
    # answer a different question than the screen is asking.
    if counterparty_company_id:
        query = query.where(IncomingInvoice.counterparty_company_id == counterparty_company_id)
    if counterparty_person_id:
        query = query.where(IncomingInvoice.counterparty_person_id == counterparty_person_id)
    if needs_review is not None:
        query = query.where(IncomingInvoice.needs_review == needs_review)
    result = await session.exec(query.order_by(IncomingInvoice.issue_date.desc()))
    invoices = list(result.all())
    paid_map = await paid_by_invoice(session, [i.id for i in invoices], incoming=True)
    rentals = await _rental_assignments(session, perms, [i.id for i in invoices])
    outs = [_out(inv, paid_map.get(inv.id, ZERO), rentals.get(inv.id)) for inv in invoices]
    if status_filter:
        outs = [
            o for o in outs
            if o.status == status_filter or o.payment_state == status_filter
        ]
    return outs


@router.post("", response_model=IncomingInvoiceOut, status_code=201)
async def create_incoming_invoice(
    body: IncomingInvoiceCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Billed tenant is choosable at create time (decision 2026-07-13, mirrored
    # from create_invoice) — defaults to the active tenant, fixed after create.
    tenant = await session.get(Tenant, body.tenant_id or user.default_tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    if not perms.may_use_tenant(tenant.id):
        raise HTTPException(403, "You do not have access to this company")
    await _validate_counterparty(session, body.counterparty_company_id, body.counterparty_person_id)
    inv = IncomingInvoice(
        tenant_id=tenant.id,
        counterparty_name=body.counterparty_name,
        counterparty_company_id=body.counterparty_company_id,
        counterparty_person_id=body.counterparty_person_id,
        counterparty_bank_name=body.counterparty_bank_name,
        counterparty_account_number=body.counterparty_account_number,
        counterparty_branch_code=body.counterparty_branch_code,
        counterparty_swift_bic=body.counterparty_swift_bic,
        counterparty_reference_to_use=body.counterparty_reference_to_use,
        counterparty_address=body.counterparty_address,
        counterparty_vat_number=body.counterparty_vat_number,
        counterparty_registration_no=body.counterparty_registration_no,
        counterparty_email=body.counterparty_email,
        counterparty_phone=body.counterparty_phone,
        amount=body.amount,
        currency=(body.currency or regional.effective_currency(tenant)).upper(),
        issue_date=body.issue_date,
        due_date=body.due_date,
        deposit_amount=body.deposit_amount,
        deposit_due_date=body.deposit_due_date,
        line_items=[li.model_dump(mode="json") for li in body.line_items],
        external_ref=body.external_ref,
        document_kind=body.document_kind,
        status="draft",
        created_by_user_id=user.id,
    )
    session.add(inv)
    await session.commit()
    await session.refresh(inv)
    return await _one_out(session, perms, inv)


@router.post("/{incoming_invoice_id}/record-payment", response_model=IncomingInvoiceOut)
async def record_incoming_invoice_as_paid(
    incoming_invoice_id: int,
    body: RecordPaymentIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Settle a DRAFT incoming invoice as fully paid in ONE step (FB10, IMP2).

    The EFT-slip case: a proof of payment is not a bill you still owe, it is
    money already gone. Recording it the normal way — draft -> approve -> add a
    payment — is three deliberate steps for a fact that is already true. This
    does all three in one transaction: set the confirmed amount, approve, and
    record a single payment for the whole of it, so the row lands fully paid.

    Draft only, like every write here (409 otherwise): once a row is approved or
    paid its history is fixed. The confirmed amount becomes BOTH the invoice
    total and the payment, so paid == total and effective_status derives to
    "paid" without a stored flag (D80). due_date is the payment date — a slip
    has no future due date to invent one from. This is also exactly what an
    existing draft needs to be "recorded as paid", so it is a generic settle,
    not a mail-only path.
    """
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status != "draft":
        raise HTTPException(
            409,
            "Only a draft can be recorded as paid in one step — this one is already "
            "approved or paid.",
        )
    amount = parse_amount(body.amount)
    if amount is None:
        raise HTTPException(400, f"'{body.amount}' is not an amount.")
    if amount <= ZERO:
        raise HTTPException(400, "A payment must be greater than zero.")

    # A person recording a completed payment IS the check the flag asks for
    # (same reasoning as the approve transition), so the reasons go too.
    inv.review_reason = None
    payment = await settle_draft_as_paid(
        session, inv, amount=amount, paid_on=body.paid_on, paid_by=body.paid_by, user_id=user.id,
    )
    # A mirror taken back to draft via Correct can be settled here too.
    await intercompany.mirror_payment(session, payment)
    await session.commit()
    # FIN-FILE-1: settled in one step, so filed in one step too.
    await accounting_filing.after_incoming_payment(session, inv.id, body.paid_on, user.id)
    await session.refresh(inv)
    logger.info(
        "Incoming invoice %d recorded as paid (%s) by user %s, amount %s, kind %s",
        inv.id, inv.document_kind, user.id, amount, inv.document_kind,
    )
    return await _one_out(session, perms, inv)


@router.post("/{incoming_invoice_id}/assign-rental", response_model=IncomingInvoiceOut)
async def assign_incoming_invoice_to_rental(
    incoming_invoice_id: int,
    body: AssignRentalIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Book a PAID supplier invoice against a property (FB10, IMP3).

    The case: the Third Generation furnishing bill for tenant A is money that
    went into a rental, and until now the only way to make it count towards that
    property's ROI was to type the amount a second time into the rentals ledger
    — where it then sat with no connection to the document it came from.

    A LEDGER ENTRY, not a foreign key on the invoice. The module boundary
    (models/property_ledger.py, "no link in either direction") was a decision
    about what Finance has to know, and it stands: Finance still knows nothing
    about properties, the ROI still reads exactly one table, and the direction
    of the new link is from the ledger back to the receipt.

    PAID only. An unpaid bill is an intention; the rentals ledger records money
    that moved, and the ROI would otherwise count a figure that may never be
    paid. Partially paid is not enough for the same reason.

    Two gates: this router requires Finance, and the entry lands in Rentals, so
    it requires `rentals:manage` as well — the aggregation-surface rule from
    Session 12, the same shape fill_contact_from_invoice uses for the CRM.

    ONE property per invoice, enforced by a partial unique index rather than by
    this handler: a double-click is exactly how the second entry would appear.
    Undoing is deleting or re-pointing the ledger entry, which frees the index
    and brings the button back — no separate un-assign route.
    """
    if not perms.has("rentals", "manage"):
        raise HTTPException(403, "Assigning to a rental needs write access to Rentals")

    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    paid = await paid_for(session, inv.id, incoming=True)
    if payment_state(inv.amount, paid) != PAID:
        raise HTTPException(
            409,
            "Only a fully paid invoice can be assigned to a rental — the ledger "
            "records money that has moved.",
        )

    prop = await session.get(Property, body.property_id)
    if not prop:
        raise HTTPException(404, "Property not found")
    # The LEDGER is company-blind, the property is not: an entry may cross the
    # company line (tenant A pays, tenant B rents out), but you still may not book
    # against a property of a company you do not hold.
    assert_tenant_allowed(prop.tenant_id, perms)

    if body.entry_type not in LEDGER_ENTRY_TYPES:
        raise HTTPException(422, f"entry_type must be one of: {', '.join(LEDGER_ENTRY_TYPES)}")
    # income is a legal ledger type but a nonsense here: this is a bill we paid.
    if body.entry_type == "income":
        raise HTTPException(422, "A supplier invoice is not income")
    allowed = LEDGER_CATEGORIES[body.entry_type]
    if body.category not in allowed:
        raise HTTPException(
            422, f"category for {body.entry_type} must be one of: {', '.join(allowed)}"
        )

    existing = (await session.exec(
        select(PropertyLedgerEntry).where(
            PropertyLedgerEntry.incoming_invoice_id == inv.id
        )
    )).first()
    if existing:
        raise HTTPException(409, "This invoice is already assigned to a rental")

    # Defaults are the payment facts, not the invoice's own figures: what the
    # property actually cost is what was paid, on the day it was paid.
    amount = body.amount if body.amount is not None else paid
    if amount <= ZERO:
        raise HTTPException(422, "amount must be greater than zero")
    entry_date = body.entry_date or await _last_payment_date(session, inv.id) or inv.issue_date

    entry = PropertyLedgerEntry(
        property_id=prop.id,
        booking_id=None,
        entry_type=body.entry_type,
        category=body.category,
        amount=amount,
        entry_date=entry_date,
        note=body.note or f"{inv.counterparty_name} (incoming invoice #{inv.id})",
        # A deliberate human booking, so it stays editable like any manual one.
        # is_auto would lock it against the very corrections it may need.
        is_auto=False,
        incoming_invoice_id=inv.id,
        created_by_user_id=user.id,
    )
    session.add(entry)
    await session.commit()
    await session.refresh(inv)
    logger.info(
        "Incoming invoice %d assigned to property %d as %s/%s (%s) by user %s",
        inv.id, prop.id, body.entry_type, body.category, amount, user.id,
    )
    return await _one_out(session, perms, inv)


@router.get("/{incoming_invoice_id}", response_model=IncomingInvoiceOut)
async def get_incoming_invoice(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Existence check only (decision 2026-07-13, E4): the cross-tenant CRM
    # Financial-Info links incoming invoices of both companies. Since the
    # Incoming+Bank round (2026-07-13) the write/status endpoints below follow
    # the same by-id-is-existence-check semantics as outgoing invoices.
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    return await _one_out(session, perms, inv)


@router.put("/{incoming_invoice_id}", response_model=IncomingInvoiceOut)
async def update_incoming_invoice(
    incoming_invoice_id: int,
    body: IncomingInvoiceUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status != "draft":
        raise HTTPException(409, "Only draft incoming invoices can be edited — change status back to draft first")

    await _validate_counterparty(session, body.counterparty_company_id, body.counterparty_person_id)

    # EXP-1c: read the year BEFORE the edit. Correcting the date of an expense
    # can move it into another year, and then two sheets are wrong, not one:
    # the amount has to leave the old year's sheet and appear in the new one.
    # Captured as a plain value, which is the only kind that survives the
    # rebuild below rolling back and expiring the session's objects.
    was_expense = inv.document_kind == EXPENSE_KIND
    years = {inv.issue_date.year} if was_expense else set()

    inv.counterparty_name = body.counterparty_name
    inv.counterparty_company_id = body.counterparty_company_id
    inv.counterparty_person_id = body.counterparty_person_id
    inv.counterparty_bank_name = body.counterparty_bank_name
    inv.counterparty_account_number = body.counterparty_account_number
    inv.counterparty_branch_code = body.counterparty_branch_code
    inv.counterparty_swift_bic = body.counterparty_swift_bic
    inv.counterparty_reference_to_use = body.counterparty_reference_to_use
    inv.counterparty_address = body.counterparty_address
    inv.counterparty_vat_number = body.counterparty_vat_number
    inv.counterparty_registration_no = body.counterparty_registration_no
    inv.counterparty_email = body.counterparty_email
    inv.counterparty_phone = body.counterparty_phone
    inv.amount = body.amount
    if body.currency:
        inv.currency = body.currency.upper()
    inv.issue_date = body.issue_date
    inv.due_date = body.due_date
    inv.deposit_amount = body.deposit_amount
    inv.deposit_due_date = body.deposit_due_date
    inv.line_items = [li.model_dump(mode="json") for li in body.line_items]
    inv.external_ref = body.external_ref
    # Somebody has now looked at it, which is exactly what the flag was asking
    # for (Session 25). Clearing it here rather than offering a "mark as
    # reviewed" button keeps it from becoming a second thing to maintain.
    inv.needs_review = False
    inv.review_reason = None
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await session.commit()

    # EXP-1c: the year's sheet is derived from these rows, so a corrected date
    # or amount makes it wrong the moment this commit lands. Nothing rebuilt
    # it: `rebuild_sheet` hung on the `/expenses` routes only, and this is the
    # route the correction actually goes through, because the amount and the
    # date are deliberately not editable there.
    #
    # the operator’s workaround until now was to open the Expenses list and switch a
    # category to something else and back, because `PUT /expenses/{id}` does
    # call the rebuild. That is a real measurement of the gap: the way to make
    # the sheet right was to make a second, pointless change.
    #
    # Rebuilt WITHOUT ASKING, unlike the document's own file below. The sheet
    # is our summary of the database and is overwritten on every expense
    # anyway; there is nothing in it a person could lose.
    #
    # After the commit, never inside it: a database error in here rolls the
    # transaction back and expunges everything in it, so a rebuild in the same
    # transaction would throw away the correction somebody just typed and
    # report nothing worse than a sheet that could not be filed.
    if was_expense:
        years.add(inv.issue_date.year)
        tenant_id_, actor = inv.tenant_id, user.id
        sheets = []
        for year in sorted(years):
            sheet = await expenses.rebuild_sheet(
                session, tenant_id=tenant_id_, year=year, user_id=actor
            )
            if sheet is not None:
                sheets.append(sheet)
        if sheets:
            await session.commit()
            accounting_filing.publish(sheets)

    await session.refresh(inv)
    return await _one_out(session, perms, inv)


class ContactFillOut(BaseModel):
    """Which contact fields this invoice was able to complete."""
    model_config = ConfigDict(extra="forbid")
    filled: list[str]
    skipped: list[str]


@router.post("/{incoming_invoice_id}/fill-contact", response_model=ContactFillOut)
async def fill_contact_from_invoice(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Copy the letterhead into the linked contact's EMPTY fields (D171).

    The third of the three scan gaps: filing a brand-new supplier now carries
    its address and numbers across, but a supplier already in the CRM as a bare
    name stayed bare — and re-reading them off the paper was exactly the typing
    the scanner exists to remove.

    Never overwrites. A field somebody typed is a decision; a blank is not, and
    filling a blank is the only edit that cannot lose information. What was left
    alone comes back in `skipped` so the screen can say so rather than looking
    like it did nothing.

    Gated on contacts:manage ON TOP of the finance gate this router already
    carries. It writes CRM data, so a finance-only login must not reach it
    through a finance document — the aggregation-surface rule from Session 12,
    applied to a write instead of a read.
    """
    if not perms.has("contacts", "manage"):
        raise HTTPException(403, "You need permission to edit contacts")
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    target = None
    if inv.counterparty_company_id:
        target = await session.get(Company, inv.counterparty_company_id)
        # company field -> value on the invoice, labelled as the CRM names them
        candidates = {
            "primary_address": inv.counterparty_address,
            "vat_number": inv.counterparty_vat_number,
            "registration": inv.counterparty_registration_no,
            "primary_email": inv.counterparty_email,
            "phone": inv.counterparty_phone,
        }
    elif inv.counterparty_person_id:
        target = await session.get(Person, inv.counterparty_person_id)
        # A person has no VAT or registration number — those belong to an
        # organisation, and inventing columns for them on a contact card would
        # be modelling the document rather than the world.
        candidates = {
            "address": inv.counterparty_address,
            "primary_email": inv.counterparty_email,
            "phone": inv.counterparty_phone,
        }
    if target is None:
        raise HTTPException(409, "This invoice has no contact linked yet")

    filled, skipped = [], []
    for field, value in candidates.items():
        value = (value or "").strip()
        if not value:
            continue
        if (getattr(target, field, None) or "").strip():
            skipped.append(field)
            continue
        setattr(target, field, value)
        filled.append(field)
    if filled:
        target.updated_at = datetime.utcnow()
        session.add(target)
        await session.commit()
        kind = "company" if inv.counterparty_company_id else "person"
        await kb_export.export_contact_safe(session, kind, target.id)
    return ContactFillOut(filled=filled, skipped=skipped)


@router.put("/{incoming_invoice_id}/status", response_model=IncomingInvoiceOut)
async def update_status(
    incoming_invoice_id: int,
    body: StatusUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if body.status == "paid":
        raise HTTPException(
            400,
            "Paid is derived from recorded payments. Record a payment on this invoice instead.",
        )
    if body.status not in SETTABLE_STATUSES:
        raise HTTPException(400, f"Invalid status. Allowed: {SETTABLE_STATUSES}")
    paid = await paid_for(session, inv.id, incoming=True)
    if payment_state(inv.amount, paid) == PAID:
        raise HTTPException(
            409,
            "This invoice is fully paid. Remove the payment first if it needs to go back.",
        )
    allowed = ALLOWED_TRANSITIONS.get(inv.status, set())
    if body.status not in allowed:
        raise HTTPException(400, f"Cannot transition from '{inv.status}' to '{body.status}'")
    inv.status = body.status
    if body.status == "approved":
        # Approving is a person taking responsibility for the figures, so the
        # "nobody has checked this" flag has served its purpose.
        inv.needs_review = False
        inv.review_reason = None
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await session.commit()
    await session.refresh(inv)
    return await _one_out(session, perms, inv)


@router.post("/{incoming_invoice_id}/correct", response_model=IncomingInvoiceOut)
async def correct_incoming_invoice(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Undo a wrongly recorded payment and put the invoice back to draft (D123).

    the operator, 2026-07-30: "aus Versehen als bezahlt markierte Rechnungen auch
    korrigierbar machen, wie bei den outgoing". The door existed but was not a
    door anybody could find — once an incoming invoice read as paid, the header
    offered no action at all (no Edit, no status change, because "paid" is not a
    key in the transition map), and the only way back was the Remove button on
    each row of the Payments card further down the page.

    So this is one step where there were two: the payment rows go, and the
    invoice becomes an editable draft again. Deliberately NOT a soft undo — a
    payment that never happened should leave nothing behind, and the alternative
    (a reversing entry) would put a fiction in the ledger to describe a typo.
    The per-payment Remove stays for the case where only one instalment of
    several was wrong.
    """
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    await _assert_no_rental_assignment(session, inv.id)

    payments = (
        await session.exec(
            select(Payment).where(Payment.incoming_invoice_id == inv.id)
        )
    ).all()
    if not payments and inv.status == "draft":
        raise HTTPException(409, "This invoice is already an unpaid draft")

    for payment in payments:
        # FIN-PAY-1: a payable that mirrors our own other company's invoice
        # takes the matching payment over there with it.
        await intercompany.remove_payment_pair(session, payment)
    inv.status = "draft"
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await session.commit()
    await session.refresh(inv)
    logger.info(
        "Incoming invoice %d corrected by user %s: %d payment(s) removed, back to draft",
        inv.id, user.id, len(payments),
    )
    return await _one_out(session, perms, inv)


@router.delete("/{incoming_invoice_id}", status_code=204)
async def delete_incoming_invoice(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Delete a DRAFT supplier invoice — the same rule outgoing has had since
    2026-07-13 (E6), which incoming never got.

    Found in FB5 while testing the mail-attachment route: two foreign keys are
    written as ON DELETE SET NULL *specifically* for this act — the intake
    ledger's comment says "deleting a wrong draft is a decision, and the fact
    that this file was already handled has to survive it" — and no endpoint
    ever existed to perform it. Both automatic routes can produce a draft
    nobody wants (a statement the scanner took for a bill, a duplicate, a
    misfired button), and until now the only options were to edit it into
    something true or leave it in the books forever.

    Approved and later is untouchable, like outgoing: that is the accounting
    trail, and the door back is `correct`, which removes the payments and
    returns it to draft. A bank match blocks the delete outright — the
    transaction would be left pointing at nothing.
    """
    inv = await session.get(IncomingInvoice, incoming_invoice_id)
    if not inv:
        raise HTTPException(404, "Incoming invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status != "draft":
        raise HTTPException(
            409,
            "Only draft invoices can be deleted — approved ones are part of the "
            "accounting trail. Use Correct to take one back to draft first.",
        )
    payments = (await session.exec(
        select(Payment).where(Payment.incoming_invoice_id == inv.id)
    )).all()
    if payments:
        raise HTTPException(
            409, "A payment is recorded against this invoice. Remove it first."
        )
    matched = (await session.exec(
        select(LedgerEntry).where(LedgerEntry.matched_incoming_invoice_id == inv.id)
    )).first()
    if matched:
        raise HTTPException(
            409, "This invoice is matched to a bank transaction — unmatch it first"
        )
    await _assert_no_rental_assignment(session, inv.id)

    # FIN-FILE-1: a draft can carry a filing (corrected after it was filed).
    await accounting_filing.detach(session, incoming_invoice_id=inv.id)
    was_expense = (inv.document_kind == EXPENSE_KIND, inv.tenant_id, inv.issue_date.year)
    await session.delete(inv)
    await session.commit()
    # Read before the rebuild: a failure in there rolls back and expires every
    # object in the session, and reading one afterwards raises MissingGreenlet.
    actor = user.id
    if was_expense[0]:
        # EXP-1: the sheet is derived, so a deleted expense has to disappear
        # from it. Rebuilt after the delete is committed, from what is left —
        # the delete must not depend on the sheet succeeding.
        sheet = await expenses.rebuild_sheet(
            session, tenant_id=was_expense[1], year=was_expense[2], user_id=actor
        )
        if sheet is not None:
            await session.commit()
            accounting_filing.publish([sheet])
    logger.info("Incoming invoice %d deleted by user %s", incoming_invoice_id, actor)
    return Response(status_code=204)


# ── CRM cross-linking ────────────────────────────────────────────

@persons_router.get("/{person_id}/incoming-invoices", response_model=list[IncomingInvoiceOut])
async def person_incoming_invoices(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    result = await session.exec(
        select(IncomingInvoice)
        .where(IncomingInvoice.counterparty_person_id == person_id)
        .where(tenant_scope(IncomingInvoice, perms))
        .order_by(IncomingInvoice.issue_date.desc())
    )
    rows = list(result.all())
    paid_map = await paid_by_invoice(session, [i.id for i in rows], incoming=True)
    rentals = await _rental_assignments(session, perms, [i.id for i in rows])
    return [_out(inv, paid_map.get(inv.id, ZERO), rentals.get(inv.id)) for inv in rows]


@companies_router.get("/{company_id}/incoming-invoices", response_model=list[IncomingInvoiceOut])
async def company_incoming_invoices(
    company_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    result = await session.exec(
        select(IncomingInvoice)
        .where(IncomingInvoice.counterparty_company_id == company_id)
        .where(tenant_scope(IncomingInvoice, perms))
        .order_by(IncomingInvoice.issue_date.desc())
    )
    rows = list(result.all())
    paid_map = await paid_by_invoice(session, [i.id for i in rows], incoming=True)
    rentals = await _rental_assignments(session, perms, [i.id for i in rows])
    return [_out(inv, paid_map.get(inv.id, ZERO), rentals.get(inv.id)) for inv in rows]
