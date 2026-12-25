import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import select, or_
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core import regional
from app.core.database import get_session
from app.models.invoice import Invoice, InvoiceLineItem, INVOICE_STATUSES
from app.models.invoice_bitcoin import InvoiceBitcoinPayment, InvoicePayLink
from app.models.invoice_revision import InvoiceRevision
from app.models.bank_transaction import LedgerEntry
from app.models.tenant import Tenant
from app.models.person import Person
from app.models.company import Company
from app.models.task import Task
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.services.invoice_numbering import next_invoice_number, number_prefix
from app.services.recurring import substitute_month_placeholders, add_months
from app.services import accounting_filing, intercompany, invoice_bitcoin, invoice_revisions, mail_crm_link, mail_smtp
from app.services.mail_accounts import visible_accounts
from app.services.pdf import render_invoice_pdf, save_invoice_pdf
from app.services.payments import (
    PAID,
    ZERO,
    effective_status,
    outstanding,
    paid_by_invoice,
    paid_for,
    payment_state,
)
from app.services import instance_arming

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/invoices", tags=["invoices"])
persons_router = APIRouter(prefix="/persons", tags=["invoices"])
companies_router = APIRouter(prefix="/companies", tags=["invoices"])


def _vat_rate_for(tenant: Tenant) -> Optional[Decimal]:
    """The rate a NEW computation uses: None when the company charges no VAT,
    else its own rate or its jurisdiction's (NI-4). A company that is VAT
    registered but has neither cannot invoice — Company settings refuses that
    state, so reaching it means the rate was removed afterwards."""
    if not tenant.vat_enabled:
        return None
    rate = jurisdictions.effective_vat_rate(tenant)
    if rate is None:
        raise HTTPException(
            409,
            "This company is VAT registered but has no VAT rate. Set one in Company settings.",
        )
    return rate

# Allowed status transitions. draft->sent is handled here; reopen (creating a
# new version) is a separate endpoint, not a status transition.
#
# paid -> sent is the correction path for a mis-click (D66, 2026-07-26). It
# mirrors what incoming invoices have always allowed with approved <-> paid.
# Without it, paid became terminal when "closed" was dropped, and the only way
# back would have been Reopen, which mints a new version and a new number for
# what is really a slip of the mouse. The status trail keeps the correction
# visible either way.
#
# Since D80 (2026-07-28) "paid" is NOT in this map, on either side of an arrow.
# It is no longer a state anyone sets: it is what summing the payment rows says.
# The correction path paid -> sent that D66 added is now "delete the payment",
# which is the same act described honestly. Everything below is workflow only.
ALLOWED_TRANSITIONS = {
    "draft": {"sent"},
    "sent": {"overdue", "reminded"},
    "overdue": {"reminded", "sent"},
    "reminded": {"overdue", "sent"},
}

#: What a caller may write. The full INVOICE_STATUSES set still describes what
#: can be READ, because a derived "paid" comes back out of the read path.
SETTABLE_STATUSES = sorted(ALLOWED_TRANSITIONS.keys())


# ── Schemas ──────────────────────────────────────────────────────

class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    quantity: Decimal = Decimal("1")
    unit_price: Decimal


class LineItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal
    sort_order: int


class InvoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: Optional[int] = None  # default: creator's active tenant
    recipient_person_id: Optional[int] = None
    recipient_company_id: Optional[int] = None
    issue_date: date
    due_date: Optional[date] = None
    customer_reference: Optional[str] = None
    notes: Optional[str] = None
    line_items: list[LineItemIn] = []
    #: INV-BTC-1: off unless asked for (the operator: "per default off, aber anwählbar").
    bitcoin_enabled: bool = False

    @model_validator(mode="after")
    def _exactly_one_recipient(self):
        if bool(self.recipient_person_id) == bool(self.recipient_company_id):
            raise ValueError("Exactly one of recipient_person_id or recipient_company_id must be set")
        return self


class InvoiceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient_person_id: Optional[int] = None
    recipient_company_id: Optional[int] = None
    issue_date: date
    due_date: date
    customer_reference: Optional[str] = None
    notes: Optional[str] = None
    line_items: list[LineItemIn] = []
    #: INV-BTC-1. None = leave as it is, so a caller that predates the switch
    #: does not turn it off by not knowing it exists.
    bitcoin_enabled: Optional[bool] = None

    @model_validator(mode="after")
    def _exactly_one_recipient(self):
        if bool(self.recipient_person_id) == bool(self.recipient_company_id):
            raise ValueError("Exactly one of recipient_person_id or recipient_company_id must be set")
        return self


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str


class BulkRecurringIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_invoice_id: int
    #: How long the SERIES is, counting the invoice you are standing on
    #: (the operator’s extra round, 2026-07-29): 2 means this one plus one more, so one
    #: invoice is created. It used to mean "how many to add", and typing 2 handed
    #: back three invoices for one rent.
    #:
    #: Renamed from `count` on purpose rather than reinterpreted in place. Every
    #: schema here is extra='forbid', so an old caller still sending `count` gets
    #: a 422 instead of quietly generating one invoice fewer than it asked for —
    #: the same reasoning as the POS edit schema in Session 16.
    total_count: int


class RecurringPreviewItem(BaseModel):
    """One row of "this is what the button will do".

    `invoice_number_prefix` stops at the date: the last two digits count up
    per company and date and are settled when the row is inserted, by which
    time something else may have been issued on that date. A preview that
    guessed them would be showing a number that may never exist.
    """

    model_config = ConfigDict(extra="forbid")
    #: True for the template itself — the first row of the series already exists
    #: and is listed so the count on screen means the same thing as the count in
    #: the field.
    exists: bool
    invoice_id: Optional[int]
    invoice_number_prefix: str
    issue_date: date
    due_date: date
    total_amount: Decimal
    #: Month placeholders already substituted, so the reader sees "Cottage Rental
    #: August" against the August date instead of "{MONTH_NAME}".
    line_descriptions: list[str]


class InvoiceMailIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: str  # comma-separated
    cc: str = ""
    subject: str
    body_html: str
    #: Empty = the shared mailbox of the invoice's own company.
    account_key: str = ""


class InvoiceMailAccountOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    address: str
    display_name: str
    is_personal: bool
    #: The shared mailbox of the company the invoice belongs to — the one the
    #: document's letterhead already implies.
    is_invoice_company: bool


class InvoiceMailOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice: "InvoiceOut"
    mail_id: int
    contact_linked: bool


class RevisionLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    quantity: str
    unit_price: str
    line_total: str


class RevisionChangeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str
    kind: str  # date | money | text | lines
    before: Optional[str] = None
    after: Optional[str] = None
    before_lines: list[RevisionLineOut] = []
    after_lines: list[RevisionLineOut] = []


class InvoiceRevisionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    revision: int
    changed_at: datetime
    changed_by_name: Optional[str]
    changes: list[RevisionChangeOut]


class InvoiceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    invoice_number: str
    version: int
    superseded_by_id: Optional[int]
    #: How often this invoice has been corrected after going out. Non-zero is
    #: what puts the "edited" marker on the row — the list stays one line per
    #: invoice, which is the whole point of correcting in place.
    revision_count: int
    recurring_parent_id: Optional[int]
    status: str
    recipient_person_id: Optional[int]
    recipient_company_id: Optional[int]
    recipient_name: str
    recipient_email: Optional[str]
    issue_date: date
    due_date: date
    customer_reference: Optional[str]
    currency: str
    subtotal_amount: Decimal
    vat_amount: Decimal
    total_amount: Decimal
    #: Derived from the payment rows, never stored (D80). `status` above already
    #: reads "paid" when nothing is outstanding.
    amount_paid: Decimal
    amount_outstanding: Decimal
    payment_state: str  # unpaid | partially_paid | paid
    #: Money due EARLIER than due_date. Not a payment — see services/payments.py.
    deposit_amount: Optional[Decimal]
    deposit_due_date: Optional[date]
    notes: Optional[str]
    pdf_path: Optional[str]
    #: INV-BTC-1: the PDF carries a Bitcoin pay link and QR.
    bitcoin_enabled: bool
    created_at: datetime
    updated_at: datetime
    line_items: list[LineItemOut]


# ── Helpers ──────────────────────────────────────────────────────

async def _get_tenant(session: AsyncSession, tenant_id: int) -> Tenant:
    tenant = await session.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(500, "Tenant not found for current user")
    return tenant


async def _resolve_recipient_info(
    session: AsyncSession, inv: Invoice | InvoiceRevision
) -> tuple[str, Optional[str]]:
    """Returns (display_name, email) of the recipient — email feeds the Send-mail prefill.

    Takes a revision snapshot as well as a live invoice: both carry the same two
    recipient columns, and the edit trail has to be able to name a recipient that
    was corrected away.
    """
    if inv.recipient_person_id:
        p = await session.get(Person, inv.recipient_person_id)
        return (f"{p.first_name} {p.last_name}", p.primary_email) if p else ("(deleted person)", None)
    if inv.recipient_company_id:
        c = await session.get(Company, inv.recipient_company_id)
        return (c.name, c.primary_email) if c else ("(deleted company)", None)
    return "(no recipient)", None


async def _validate_recipient(session: AsyncSession, tenant_id: int, person_id, company_id):
    # Existence check only — contacts are cross-tenant (decision 2026-07-10,
    # Optimierungsrunde CRM): an tenant A invoice may go to a tenant B-badged contact.
    # The invoice itself stays bound to its tenant; tenant_id kept for call-site
    # stability and possible future warnings.
    # Deactivated contacts are blocked (decision 2026-07-13, Optimierungsrunde
    # Finance/Invoicing): they stay findable in search but must be reactivated
    # before new invoices can reference them.
    if person_id:
        p = await session.get(Person, person_id)
        if not p:
            raise HTTPException(404, "Recipient person not found")
        if p.is_archived:
            raise HTTPException(409, "This contact is deactivated — reactivate it before creating an invoice")
    if company_id:
        c = await session.get(Company, company_id)
        if not c:
            raise HTTPException(404, "Recipient company not found")
        if c.status == "archived":
            raise HTTPException(409, "This contact is deactivated — reactivate it before creating an invoice")


async def _check_bitcoin(
    session: AsyncSession, enabled: bool, tenant_id: int, recipient_company_id: Optional[int]
) -> None:
    """INV-BTC-1: switching Bitcoin on is refused where the PDF could not carry
    it (another company than the store's owner, or our own other company as
    recipient). Refused rather than stored and ignored: a switch that reads "on"
    while the PDF shows nothing is the kind of silent disagreement D80 is about."""
    if not enabled:
        return
    problem = await invoice_bitcoin.offer_problem(
        session, SimpleNamespace(tenant_id=tenant_id, recipient_company_id=recipient_company_id)
    )
    if problem:
        raise HTTPException(422, problem)


def _compute_totals(line_items: list[LineItemIn], vat_rate: Optional[Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    # Quantize per line (same rounding _save_line_items stores) so the subtotal
    # always equals the sum of the displayed line totals — summing raw products
    # can drift by a cent with fractional quantities.
    subtotal = sum(((li.quantity * li.unit_price).quantize(Decimal("0.01")) for li in line_items), Decimal("0.00"))
    vat = (subtotal * vat_rate).quantize(Decimal("0.01")) if vat_rate is not None else Decimal("0.00")
    total = subtotal + vat
    return subtotal, vat, total


async def _invoice_out(
    session: AsyncSession,
    inv: Invoice,
    paid: Optional[Decimal] = None,
    revision_count: Optional[int] = None,
) -> InvoiceOut:
    items_result = await session.exec(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == inv.id).order_by(InvoiceLineItem.sort_order)
    )
    items = items_result.all()
    recipient_name, recipient_email = await _resolve_recipient_info(session, inv)
    # List endpoints pass pre-summed values (one query each for the page); a
    # single document looks its own up.
    if paid is None:
        paid = await paid_for(session, inv.id)
    if revision_count is None:
        revision_count = (await invoice_revisions.counts_by_invoice(session, [inv.id])).get(inv.id, 0)
    return InvoiceOut(
        id=inv.id,
        tenant_id=inv.tenant_id,
        invoice_number=inv.invoice_number,
        version=inv.version,
        superseded_by_id=inv.superseded_by_id,
        revision_count=revision_count,
        recurring_parent_id=inv.recurring_parent_id,
        status=effective_status(inv.status, inv.total_amount, paid),
        amount_paid=paid,
        amount_outstanding=outstanding(inv.total_amount, paid),
        payment_state=payment_state(inv.total_amount, paid),
        deposit_amount=inv.deposit_amount,
        deposit_due_date=inv.deposit_due_date,
        recipient_person_id=inv.recipient_person_id,
        recipient_company_id=inv.recipient_company_id,
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        issue_date=inv.issue_date,
        due_date=inv.due_date,
        customer_reference=inv.customer_reference,
        currency=inv.currency,
        subtotal_amount=inv.subtotal_amount,
        vat_amount=inv.vat_amount,
        total_amount=inv.total_amount,
        notes=inv.notes,
        pdf_path=inv.pdf_path,
        bitcoin_enabled=inv.bitcoin_enabled,
        created_at=inv.created_at,
        updated_at=inv.updated_at,
        line_items=[
            LineItemOut(
                id=li.id, description=li.description, quantity=li.quantity,
                unit_price=li.unit_price, line_total=li.line_total, sort_order=li.sort_order,
            )
            for li in items
        ],
    )


async def _save_line_items(session: AsyncSession, invoice_id: int, items: list[LineItemIn]):
    for idx, li in enumerate(items):
        line_total = (li.quantity * li.unit_price).quantize(Decimal("0.01"))
        session.add(InvoiceLineItem(
            invoice_id=invoice_id, description=li.description,
            quantity=li.quantity, unit_price=li.unit_price,
            line_total=line_total, sort_order=idx,
        ))


def _tenant_prefix(tenant: Tenant) -> str:
    return tenant.invoice_prefix or tenant.name[:1].upper()


def _resolve_tenant_filter(tenant: Optional[str], user: User) -> Optional[int]:
    """Maps the ?tenant= query param to a tenant_id filter (None = no filter).

    Finance lists default to the user's active tenant; "all" makes the
    cross-tenant view explicit (documented pattern: cross-tenant queries are
    allowed but must be an explicit query param, CLAUDE.md §4).

    Session 12: this decides the VIEW only. Which companies the caller may see
    at all is a separate clause added by `_scoped_finance_query` — "all" must
    never mean "all companies in the database".
    """
    if tenant is None:
        return user.default_tenant_id
    if tenant == "all":
        return None
    if not tenant.isdigit():
        raise HTTPException(400, "tenant must be a tenant id or 'all'")
    return int(tenant)


def _scoped_finance_query(query, model, tenant_filter: Optional[int], perms):
    """Apply the ?tenant= view choice AND the caller's company rights.

    Both clauses always run. If the requested company is one the caller does not
    hold, the intersection is empty and the list comes back empty rather than
    leaking — no separate error path to forget.
    """
    query = query.where(tenant_scope(model, perms))
    if tenant_filter is not None:
        query = query.where(model.tenant_id == tenant_filter)
    return query


async def _apply_auto_overdue(
    session: AsyncSession, invoices: list[Invoice], paid_map: dict[int, Decimal]
) -> None:
    """Flip sent invoices past their due date to overdue, lazily on read.

    Decision 2026-07-13 (Optimierungsrunde Finance/Invoicing, E7): overdue is
    derived automatically instead of requiring a manual status click. Persisted
    here rather than computed per-response so tiles, filters and the bank
    auto-match (which queries by status) all see the same value.

    Settled invoices are skipped since D80. Their stored status is now whatever
    workflow state they were in when the money arrived, so without this a paid
    invoice past its due date would churn to "overdue" in the column on every
    read — invisible on screen, because the derived status wins, but a lie in
    the database and a pointless write on every list load.
    """
    today = date.today()
    changed = False
    for inv in invoices:
        if payment_state(inv.total_amount, paid_map.get(inv.id, ZERO)) == PAID:
            continue
        if inv.status == "sent" and inv.due_date < today:
            inv.status = "overdue"
            inv.updated_at = datetime.utcnow()
            session.add(inv)
            changed = True
    if changed:
        await session.commit()


async def _create_invoice_with_number(
    session: AsyncSession, invoice_prefix: str, defaults: dict,
) -> Invoice:
    """Insert an Invoice under the next free number, retrying on a collision.

    A collision now means a second writer took the same next number between
    our read and our commit; the retry reads its row and counts past it.

    The number's date comes out of `defaults["issue_date"]` rather than from a
    parameter of its own: every call site already sets that field, and reading it
    here is the one way a caller cannot forget to keep the two in step.

    Callers beware: the rollback on a collision expires EVERY ORM object loaded in
    this session (regardless of expire_on_commit). Read anything you still need from
    ORM objects into plain values BEFORE calling this, or re-fetch them via
    session.get() afterwards — a plain attribute access on an expired object raises
    MissingGreenlet in async context. Takes the prefix as a string (not the Tenant)
    for the same reason.
    """
    issue_date: date = defaults["issue_date"]
    for _ in range(5):
        number = await next_invoice_number(session, invoice_prefix, issue_date)
        inv = Invoice(invoice_number=number, **defaults)
        session.add(inv)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            continue
        await session.refresh(inv)
        return inv
    raise HTTPException(500, "Could not generate a unique invoice number, please retry")


# ── Routes ───────────────────────────────────────────────────────

@router.get("", response_model=list[InvoiceOut])
async def list_invoices(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    recipient_person_id: Optional[int] = Query(default=None),
    recipient_company_id: Optional[int] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    tenant: Optional[str] = Query(default=None, description="tenant id or 'all' (default: active tenant)"),
    include_superseded: bool = Query(
        default=False,
        description="include rows replaced under the old supersede model (version-history card only)",
    ),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant_filter = _resolve_tenant_filter(tenant, user)
    query = _scoped_finance_query(select(Invoice), Invoice, tenant_filter, perms)
    # Superseded rows stay out of the list (the operator’s extra round, 2026-07-29:
    # "es ist nur noch eine und die invoice nummer ist dieselbe geblieben").
    # Nothing new lands here — reopen is gone — but the rows the old model
    # produced are still in the database, and leaving them visible would show
    # every corrected invoice twice AND count it twice in the money tiles.
    #
    # `include_superseded` is the one exception, and it exists for exactly one
    # caller: the version-history card, which reconstructs an old chain and needs
    # the replaced document to link to. Opt-in, so no list and no money tile can
    # pick it up by accident.
    if not include_superseded:
        query = query.where(Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
    # NB: status is filtered AFTER the query since D80, not in SQL. "paid" and
    # "partially_paid" are sums over the payment rows, so a WHERE on the stored
    # column would answer a different question than the screen is asking.
    if recipient_person_id:
        query = query.where(Invoice.recipient_person_id == recipient_person_id)
    if recipient_company_id:
        query = query.where(Invoice.recipient_company_id == recipient_company_id)
    if date_from:
        query = query.where(Invoice.issue_date >= date_from)
    if date_to:
        query = query.where(Invoice.issue_date <= date_to)
    result = await session.exec(query.order_by(Invoice.issue_date.desc(), Invoice.id.desc()))
    invoices = list(result.all())
    invoice_ids = [inv.id for inv in invoices]
    paid_map = await paid_by_invoice(session, invoice_ids)
    revision_map = await invoice_revisions.counts_by_invoice(session, invoice_ids)
    await _apply_auto_overdue(session, invoices, paid_map)
    outs = [
        await _invoice_out(session, inv, paid_map.get(inv.id, ZERO), revision_map.get(inv.id, 0))
        for inv in invoices
    ]
    if status_filter:
        outs = [
            o for o in outs
            if o.status == status_filter or o.payment_state == status_filter
        ]
    return outs


class BitcoinOfferOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The company whose invoices may offer Bitcoin, or None for none.
    tenant_id: Optional[int]
    company_name: Optional[str]


class BitcoinSwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.get("/bitcoin-offer", response_model=BitcoinOfferOut)
async def bitcoin_offer(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """INV-BTC-1: which company's invoices show the "Offer Bitcoin" switch.
    Registered before `/{invoice_id}`, which would otherwise read the path as an
    id. Names a company only to a caller who holds it."""
    owner = await invoice_bitcoin.bitcoin_tenant(session)
    if owner is None or not perms.may_use_tenant(owner.id):
        return BitcoinOfferOut(tenant_id=None, company_name=None)
    return BitcoinOfferOut(tenant_id=owner.id, company_name=owner.display_name)


@router.post("", response_model=InvoiceOut, status_code=201)
async def create_invoice(
    body: InvoiceCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Invoicing tenant is choosable at create time (decision 2026-07-13,
    # Optimierungsrunde Finance/Invoicing) — defaults to the active tenant.
    tenant = await session.get(Tenant, body.tenant_id or user.default_tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    if not perms.may_use_tenant(tenant.id):
        raise HTTPException(403, "You do not have access to this company")
    await _validate_recipient(session, tenant.id, body.recipient_person_id, body.recipient_company_id)
    await _check_bitcoin(session, body.bitcoin_enabled, tenant.id, body.recipient_company_id)

    vat_rate = _vat_rate_for(tenant)
    subtotal, vat, total = _compute_totals(body.line_items, vat_rate)
    due_date = body.due_date or (body.issue_date + timedelta(days=tenant.invoice_due_days))

    inv = await _create_invoice_with_number(session, _tenant_prefix(tenant), dict(
        tenant_id=tenant.id,
        # NI-2 b2: the issuing company's currency (its own or the installation's).
        currency=regional.effective_currency(tenant),
        recipient_person_id=body.recipient_person_id,
        recipient_company_id=body.recipient_company_id,
        issue_date=body.issue_date,
        due_date=due_date,
        customer_reference=body.customer_reference,
        notes=body.notes,
        bitcoin_enabled=body.bitcoin_enabled,
        status="draft",
        subtotal_amount=subtotal,
        vat_amount=vat,
        vat_rate=vat_rate,
        total_amount=total,
        created_by_user_id=user.id,
    ))
    await _save_line_items(session, inv.id, body.line_items)
    await session.commit()
    return await _invoice_out(session, inv)


@router.get("/{invoice_id}", response_model=InvoiceOut)
async def get_invoice(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Existence check only — by-id reads/ops work regardless of the active tenant
    # (decision 2026-07-13, Optimierungsrunde Finance/Invoicing, E4: the cross-tenant
    # CRM Financial-Info links invoices of both companies, and the "Both" list view
    # must be able to manage them). The LIST default stays tenant-filtered.
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    paid = await paid_for(session, inv.id)
    await _apply_auto_overdue(session, [inv], {inv.id: paid})
    return await _invoice_out(session, inv, paid)


@router.put("/{invoice_id}", response_model=InvoiceOut)
async def update_invoice(
    invoice_id: int,
    body: InvoiceUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Edit an invoice — including one that has already gone out.

    Until the operator’s extra round (2026-07-29) this refused anything past draft and
    pointed at /reopen, which minted a second invoice with a second number and
    left both in the list. His verdict after using it: "das verstehe ich nicht".

    So a sent invoice is now edited in place, keeping its id and its number, and
    the state it replaces is written to `invoice_revisions` first. Two guards
    stand around that:

      - money already booked against the document blocks the edit outright.
        Changing a total out from under a payment is how a half-paid invoice
        becomes a fully paid one without anybody transferring anything.
      - a superseded row from the old model stays read-only; the correction
        belongs on the version that replaced it.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.superseded_by_id is not None:
        raise HTTPException(
            409, "This invoice was replaced by a newer version — edit that one instead"
        )
    is_correction = inv.status != "draft"
    if is_correction:
        paid = await paid_for(session, inv.id)
        if paid > ZERO:
            raise HTTPException(
                409,
                "A payment is recorded against this invoice. Remove it first, then correct the invoice.",
            )

    # VAT follows the INVOICE's tenant, not the caller's active tenant — with
    # cross-tenant by-id access these can differ.
    tenant = await _get_tenant(session, inv.tenant_id)
    await _validate_recipient(session, tenant.id, body.recipient_person_id, body.recipient_company_id)
    bitcoin_enabled = inv.bitcoin_enabled if body.bitcoin_enabled is None else body.bitcoin_enabled
    await _check_bitcoin(session, bitcoin_enabled, tenant.id, body.recipient_company_id)

    # NI-4: a correction keeps the rate the invoice was issued at; only an
    # invoice that carried no VAT yet takes today's.
    vat_rate = None
    if tenant.vat_enabled:
        vat_rate = inv.vat_rate if inv.vat_rate is not None else _vat_rate_for(tenant)
    subtotal, vat, total = _compute_totals(body.line_items, vat_rate)

    if is_correction:
        # BEFORE any field is touched: the snapshot has to be what the recipient
        # may already be holding.
        replaced_items = await session.exec(
            select(InvoiceLineItem)
            .where(InvoiceLineItem.invoice_id == invoice_id)
            .order_by(InvoiceLineItem.sort_order)
        )
        existing = await invoice_revisions.counts_by_invoice(session, [invoice_id])
        session.add(invoice_revisions.build(
            inv, replaced_items.all(),
            revision=existing.get(invoice_id, 0) + 1,
            user_id=user.id,
        ))

    # A DRAFT's number follows its issue date (2026-11-25). The date is in the
    # number so that July's invoice cannot pass for August's (D108); a draft
    # moved from July to August under its July number is that mistake rebuilt
    # by an edit. Nobody outside holds a draft's number yet, so it can change.
    # An invoice that has gone out keeps its number, whatever its date says.
    renumbered = not is_correction and body.issue_date != inv.issue_date
    new_number: Optional[str] = None
    if renumbered:
        new_number = await next_invoice_number(session, _tenant_prefix(tenant), body.issue_date)
        await _follow_send_reminders(session, inv.id, inv.invoice_number, new_number, body.issue_date)

    inv.recipient_person_id = body.recipient_person_id
    inv.recipient_company_id = body.recipient_company_id
    inv.issue_date = body.issue_date
    inv.due_date = body.due_date
    inv.customer_reference = body.customer_reference
    inv.notes = body.notes
    inv.bitcoin_enabled = bitcoin_enabled
    inv.subtotal_amount = subtotal
    inv.vat_amount = vat
    inv.vat_rate = vat_rate
    inv.total_amount = total
    inv.updated_at = datetime.utcnow()
    session.add(inv)

    old_items = await session.exec(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    for li in old_items.all():
        await session.delete(li)
    await _save_line_items(session, invoice_id, body.line_items)

    # FIN-1: an invoice to our other own company is a payable over there. Kept
    # in step here rather than in a background job, so the two books can never
    # disagree even for a moment.
    await intercompany.sync_mirror(session, inv)
    if new_number is not None:
        # Assigned LAST, after every SELECT above: each of them autoflushes, and
        # a colliding number flushed there would escape the 409 below. A draft
        # has no intercompany mirror (only live statuses do), so the mirror
        # sync above has no reference to carry the new number into.
        inv.invoice_number = new_number
        session.add(inv)
    try:
        await session.commit()
    except IntegrityError:
        if not renumbered:
            raise
        # Only the new number can collide here: another invoice was created on
        # the same date between our count and our commit. Nothing was saved,
        # so saving again counts past it.
        await session.rollback()
        raise HTTPException(
            409, "Another invoice took this number a moment ago. Nothing was saved, please save again."
        )
    await session.refresh(inv)
    return await _invoice_out(session, inv)


@router.put("/{invoice_id}/bitcoin", response_model=InvoiceOut)
async def set_invoice_bitcoin(
    invoice_id: int,
    body: BitcoinSwitchIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """INV-BTC-1: switch the Bitcoin offer on or off, on any invoice that is
    not replaced — sent or half paid included.

    Its own route and not a field of the edit, because the edit of a sent
    invoice writes a revision and refuses once money is booked. Neither fits:
    the switch changes no amount and no line, only whether the next PDF carries
    a pay link, and a customer who paid half by EFT may want the rest in
    Bitcoin. Off kills the link at once (the pay page answers 404); on again
    brings the same link back.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.superseded_by_id is not None:
        raise HTTPException(409, "This invoice was replaced by a newer version")
    await _check_bitcoin(session, body.enabled, inv.tenant_id, inv.recipient_company_id)
    inv.bitcoin_enabled = body.enabled
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await session.commit()
    await session.refresh(inv)
    return await _invoice_out(session, inv)


async def _render_and_store_pdf(session: AsyncSession, inv: Invoice) -> bytes:
    """Render the invoice and file the render under /data.

    Shared by the download route and the send-by-mail route, so the PDF the
    customer receives as an attachment is byte-for-byte the one the archive
    keeps — the same equivalence the POS receipt relies on.
    """
    tenant = await _get_tenant(session, inv.tenant_id)
    items_result = await session.exec(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == inv.id).order_by(InvoiceLineItem.sort_order)
    )
    line_items = items_result.all()
    recipient_person = await session.get(Person, inv.recipient_person_id) if inv.recipient_person_id else None
    recipient_company = await session.get(Company, inv.recipient_company_id) if inv.recipient_company_id else None

    # INV-BTC-1: the pay link and QR under the bank details, or None. Creates
    # (and commits) the link on the first render that carries it.
    bitcoin = await invoice_bitcoin.pdf_offer(session, inv)
    pdf_bytes = render_invoice_pdf(inv, line_items, tenant, recipient_person, recipient_company, bitcoin)

    # Persist the latest render for archival purposes (bill-to is a live link, so this
    # reflects CRM data as of render time, not necessarily as of the original send date).
    inv.pdf_path = save_invoice_pdf(tenant, inv, pdf_bytes)
    session.add(inv)
    await session.commit()
    return pdf_bytes


async def _file_to_onedrive(
    session: AsyncSession, inv: Invoice, user: User, pdf_bytes: Optional[bytes] = None
) -> None:
    """FIN-FILE-1: queue the sent invoice for the accountants' OneDrive folders.

    After the send has committed, and never able to undo it: an invoice that
    went out is sent whether or not the filing worked, and the filing row (or
    its absence) says which. Off entirely while no outbox is configured.
    """
    if accounting_filing.outbox_root() is None:
        return
    try:
        if pdf_bytes is None:
            # "Mark as sent" renders nothing on its own. The archive copy
            # under /data is the same render, so this also refreshes it.
            pdf_bytes = await _render_and_store_pdf(session, inv)
        filings = await accounting_filing.file_sent_invoice(session, inv, pdf_bytes, user.id)
        await session.commit()
        accounting_filing.publish(filings)
    except Exception:
        logger.exception("Invoice %s: queuing the OneDrive filing failed", inv.id)
        await session.rollback()
    await session.refresh(inv)


@router.get("/{invoice_id}/pdf")
async def get_invoice_pdf(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    pdf_bytes = await _render_and_store_pdf(session, inv)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{inv.invoice_number}.pdf"'},
    )


# ── Send-reminder ↔ invoice status (FB5) ─────────────────────────
#
# The FB1 reminder ("Send invoice X", due on the issue date) is ABOUT a status
# transition, so the transition has to settle it. the operator marked an invoice as
# sent and the notification kept saying "Send invoice … due today" — two
# surfaces disagreeing about one fact. Matched on the link + the module marker,
# never on the title: titles are display text, and module="finance" is only
# ever written by the system (the dashboard task form has no module field).

def _invoice_task_link(invoice_id: int) -> str:
    return f"/finance/invoices/{invoice_id}"


async def _send_reminders_for(
    session: AsyncSession, invoice_id: int, *, completed: bool
) -> list[Task]:
    """Open (completed=False) or completed (True) send-reminders of one invoice."""
    query = (
        select(Task)
        .where(Task.module == "finance")
        .where(Task.links.contains([_invoice_task_link(invoice_id)]))  # type: ignore[attr-defined]
    )
    query = query.where(
        Task.completed_at.is_not(None) if completed else Task.completed_at.is_(None)  # type: ignore[union-attr]
    )
    return list((await session.exec(query)).all())


async def _settle_send_reminders(session: AsyncSession, invoice_id: int) -> None:
    """Leaving draft completes the reminder — adds to the session, no commit."""
    for task in await _send_reminders_for(session, invoice_id, completed=False):
        task.completed_at = datetime.utcnow()
        session.add(task)


async def _follow_send_reminders(
    session: AsyncSession, invoice_id: int, old_number: str, new_number: str, issue_date: date
) -> None:
    """A draft that took a new number and date carries its open reminder along.

    The title names the number and the due date is the issue date (see
    `_send_reminder_task`); a reminder left behind would ask someone to send an
    invoice that no longer exists under that name, on a day it is not due.
    The number is REPLACED inside the title rather than the title rewritten, so
    a reminder someone retitled by hand keeps their words. Completed reminders
    stay as they were: they record what happened. The time of day is kept, so
    a reminder someone moved to the afternoon stays there.
    """
    for task in await _send_reminders_for(session, invoice_id, completed=False):
        task.title = task.title.replace(old_number, new_number)
        if task.due_date is not None:
            task.due_date = datetime.combine(issue_date, task.due_date.time())
        session.add(task)


async def _revive_send_reminders(session: AsyncSession, invoice_id: int) -> None:
    """Unsend makes the job real again, so the completed reminder reopens
    (decision the operator, FB5 scope sync). Reopening rather than minting a second
    task: two open "Send invoice X" rows would both demand the same click.
    A manually created invoice never had a reminder, and this quietly does
    nothing there — that is the intended shape, not a missing case."""
    for task in await _send_reminders_for(session, invoice_id, completed=True):
        task.completed_at = None
        session.add(task)


@router.post("/{invoice_id}/send", response_model=InvoiceOut)
async def send_invoice(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status != "draft":
        raise HTTPException(409, f"Cannot send invoice with status '{inv.status}'")
    inv.status = "sent"
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await _settle_send_reminders(session, inv.id)
    # FIN-1: an invoice to our other own company is a payable over there. Kept
    # in step here rather than in a background job, so the two books can never
    # disagree even for a moment.
    await intercompany.sync_mirror(session, inv)
    await session.commit()
    await session.refresh(inv)
    await _file_to_onedrive(session, inv, user)
    return await _invoice_out(session, inv)


@router.get("/{invoice_id}/mail-accounts", response_model=list[InvoiceMailAccountOut])
async def invoice_mail_accounts(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Which mailboxes this invoice may go out from, best first.

    The shared mailbox of the INVOICE's company leads, because that is the
    letterhead the document already carries — a tenant B invoice arriving from
    info@tenant A would be the same brand leak the guest automation has open
    in `guest_automation.py`, and there is no reason to build a second one.
    Personal mailboxes stay in the list (the operator answers from his own address
    often enough) but never lead.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    accounts = [a for a in await visible_accounts(session, user, perms) if a.smtp_configured]
    accounts.sort(
        key=lambda a: (
            not (a.tenant_id == inv.tenant_id and not a.is_personal),
            a.is_personal,
            a.address,
        )
    )
    return [
        InvoiceMailAccountOut(
            key=a.key,
            address=a.address,
            display_name=a.display_name,
            is_personal=a.is_personal,
            is_invoice_company=a.tenant_id == inv.tenant_id and not a.is_personal,
        )
        for a in accounts
    ]


@router.post(
    "/{invoice_id}/send-mail", response_model=InvoiceMailOut, status_code=201,
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def send_invoice_by_mail(
    invoice_id: int,
    body: InvoiceMailIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Send the invoice out of the app: PDF attached, Sent record filed, contact linked.

    The gap the operator pointed at (2026-07-29): "nun, da wir die mailfunktion haben
    ... Invoice generiert direkt aus dem mail senden, dem kontakt anhängen." Up
    to now Send downloaded the PDF to the browser and opened a `mailto:` draft
    the user had to attach it to by hand — which means the app never knew
    whether the invoice actually went out, and nothing about it ever reached the
    contact's history.

    Three things happen here and they happen in this order on purpose:
      1. the PDF is rendered and attached,
      2. the mail is delivered and the Sent record written,
      3. the invoice flips draft -> sent.
    The status moves LAST because a failed delivery must not leave an invoice
    claiming it was sent. The reverse — delivered but the flag not set — is
    visible and one click from correct.

    The contact link is written explicitly rather than left to the address
    matcher: the recipient of an invoice is a CRM record we already have by id,
    and matching it back from a string would fail on exactly the contact whose
    billing address differs from the one in their card.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.superseded_by_id is not None:
        raise HTTPException(409, "This invoice was replaced by a newer version")

    usable = await visible_accounts(session, user, perms)
    if body.account_key:
        account = next((a for a in usable if a.key == body.account_key), None)
        if account is None:
            raise HTTPException(403, "You do not have access to this mailbox")
    else:
        account = next(
            (a for a in usable if a.tenant_id == inv.tenant_id and not a.is_personal), None
        )
    if account is None or not account.smtp_configured:
        raise HTTPException(
            400,
            "No mailbox is configured for sending. Set one up under Settings, or use the download instead.",
        )

    to_addrs = mail_smtp.parse_address_list(body.to)
    if not to_addrs:
        raise HTTPException(400, "At least one recipient is required")
    cc_addrs = mail_smtp.parse_address_list(body.cc) if body.cc else []

    pdf_bytes = await _render_and_store_pdf(session, inv)
    attachments = [(f"{inv.invoice_number}.pdf", "application/pdf", pdf_bytes)]

    tenant_id = account.tenant_id or inv.tenant_id
    try:
        mail = await mail_smtp.send_mail(
            session, account, user, tenant_id,
            to_addrs=to_addrs, subject=body.subject, body_html=body.body_html,
            cc_addrs=cc_addrs, attachments=attachments,
        )
    except HTTPException:
        raise
    except mail_smtp.MailSentButNotRecorded:
        logger.exception("Invoice %s sent via %s but persisting the Sent record failed", inv.id, account.key)
        raise HTTPException(
            500,
            "The invoice was sent, but recording it failed. Do not send it again — check the mailbox.",
        )
    except Exception as exc:
        logger.exception("Invoice %s could not be mailed via %s", inv.id, account.key)
        raise HTTPException(502, f"Mail delivery failed: {exc}")

    link = await mail_crm_link.create_manual_link(
        session, mail,
        person_id=inv.recipient_person_id,
        company_id=inv.recipient_company_id,
    )

    if inv.status == "draft":
        inv.status = "sent"
        inv.updated_at = datetime.utcnow()
        session.add(inv)
    # Unconditional on purpose: re-mailing an already-sent invoice must also
    # settle a reminder that is somehow still open (pre-FB5 rows, or a manual
    # mark-as-sent that predates this coupling).
    await _settle_send_reminders(session, inv.id)

    # FIN-1: an invoice to our other own company is a payable over there. Kept
    # in step here rather than in a background job, so the two books can never
    # disagree even for a moment.
    await intercompany.sync_mirror(session, inv)
    await session.commit()
    await session.refresh(inv)
    await session.refresh(mail)
    await _file_to_onedrive(session, inv, user, pdf_bytes)
    return InvoiceMailOut(
        invoice=await _invoice_out(session, inv),
        mail_id=mail.id,
        contact_linked=link is not None,
    )


@router.put("/{invoice_id}/status", response_model=InvoiceOut)
async def update_invoice_status(
    invoice_id: int,
    body: StatusUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if body.status == "paid":
        # D80: settlement is a payment, not a click. Saying so beats a generic
        # "invalid status" that leaves the caller guessing which door to use.
        raise HTTPException(
            400,
            "Paid is derived from recorded payments. Record a payment on this invoice instead.",
        )
    if body.status not in SETTABLE_STATUSES:
        raise HTTPException(400, f"Invalid status. Allowed: {SETTABLE_STATUSES}")
    paid = await paid_for(session, inv.id)
    if payment_state(inv.total_amount, paid) == PAID:
        raise HTTPException(
            409,
            "This invoice is fully paid. Remove the payment first if it needs to go back.",
        )
    allowed = ALLOWED_TRANSITIONS.get(inv.status, set())
    if body.status not in allowed:
        raise HTTPException(400, f"Cannot transition from '{inv.status}' to '{body.status}'")
    inv.status = body.status
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    if body.status != "draft":
        # Covers draft -> sent (the "Mark as sent" button) and, for the same
        # pre-FB5 reason as the mail path, any later transition that finds a
        # reminder still open.
        await _settle_send_reminders(session, inv.id)
    # FIN-1: an invoice to our other own company is a payable over there. Kept
    # in step here rather than in a background job, so the two books can never
    # disagree even for a moment.
    await intercompany.sync_mirror(session, inv)
    await session.commit()
    await session.refresh(inv)
    return await _invoice_out(session, inv)


@router.post("/{invoice_id}/unsend", response_model=InvoiceOut)
async def unsend_invoice(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Take a sent invoice back to draft.

    the operator’s extra round: "ich kann fälschlicherweise verschickte invoices ...
    nicht mehr zurückziehen — es müsste eine möglichkeit geben, zurück als draft
    oder not sent zu setzen." There was none: `sent` only ever moved forward
    through the workflow, and the only door back minted a new document.

    This does not claim to unsend an email. It says the document is not in play
    any more, which is the fact the list has to reflect once a replacement went
    out. Money already booked blocks it — an invoice somebody has paid is not
    a draft, and the honest correction there is to remove the payment first.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status == "draft":
        raise HTTPException(409, "This invoice is already a draft")
    if inv.superseded_by_id is not None:
        raise HTTPException(409, "This invoice was replaced by a newer version")
    paid = await paid_for(session, inv.id)
    if paid > ZERO:
        raise HTTPException(
            409,
            "A payment is recorded against this invoice. Remove it first, then withdraw the invoice.",
        )
    inv.status = "draft"
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    await _revive_send_reminders(session, inv.id)
    # FIN-1: an invoice to our other own company is a payable over there. Kept
    # in step here rather than in a background job, so the two books can never
    # disagree even for a moment.
    await intercompany.sync_mirror(session, inv)
    await session.commit()
    await session.refresh(inv)
    return await _invoice_out(session, inv)


@router.get("/{invoice_id}/revisions", response_model=list[InvoiceRevisionOut])
async def invoice_revision_trail(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Every correction this invoice has been through, oldest first."""
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    revisions = await invoice_revisions.for_invoice(session, invoice_id)
    if not revisions:
        return []

    items_result = await session.exec(
        select(InvoiceLineItem)
        .where(InvoiceLineItem.invoice_id == invoice_id)
        .order_by(InvoiceLineItem.sort_order)
    )
    current_lines = list(items_result.all())

    # Resolve every recipient that appears anywhere in the chain, once each —
    # the recipient can have been corrected too, and the trail has to be able to
    # say from whom to whom.
    names: dict[invoice_revisions.RecipientKey, str] = {}
    for source in [*revisions, inv]:
        key = invoice_revisions.recipient_key(source)
        if key not in names:
            names[key] = (await _resolve_recipient_info(session, source))[0]

    authors: dict[int, str] = {}
    for rev in revisions:
        if rev.changed_by_user_id and rev.changed_by_user_id not in authors:
            author = await session.get(User, rev.changed_by_user_id)
            authors[rev.changed_by_user_id] = author.name if author else ""

    trail = invoice_revisions.describe(revisions, inv, current_lines, names=names)
    return [
        InvoiceRevisionOut(
            id=rev.id,
            revision=rev.revision,
            changed_at=rev.changed_at,
            changed_by_name=authors.get(rev.changed_by_user_id or 0) or None,
            changes=[
                RevisionChangeOut(
                    field=change.field,
                    kind=change.kind,
                    before=change.before,
                    after=change.after,
                    before_lines=[RevisionLineOut(**li) for li in change.before_lines],
                    after_lines=[RevisionLineOut(**li) for li in change.after_lines],
                )
                for change in changes
            ],
        )
        for rev, changes in zip(revisions, trail)
    ]


@router.post("/{invoice_id}/duplicate", response_model=InvoiceOut, status_code=201)
async def duplicate_invoice(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Copy an invoice into a fresh, independent draft (decision 2026-07-13, E5).

    Unlike /reopen this starts a NEW lineage: version 1, no superseded/recurring
    link back to the source. Dates are re-derived from today + tenant terms.
    """
    src = await session.get(Invoice, invoice_id)
    if not src:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(src.tenant_id, perms)

    tenant = await _get_tenant(session, src.tenant_id)
    await _validate_recipient(session, tenant.id, src.recipient_person_id, src.recipient_company_id)

    src_items_result = await session.exec(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == src.id).order_by(InvoiceLineItem.sort_order)
    )
    # Snapshot plain values before the number-collision helper (its rollback
    # would expire src/tenant/the item ORM objects — see _create_invoice_with_number).
    item_values = [
        LineItemIn(description=li.description, quantity=li.quantity, unit_price=li.unit_price)
        for li in src_items_result.all()
    ]
    prefix = _tenant_prefix(tenant)
    invoice_due_days = tenant.invoice_due_days
    vat_rate = _vat_rate_for(tenant)
    defaults = dict(
        tenant_id=src.tenant_id,
        # A duplicate is a NEW invoice: today's currency of the company, like
        # every other new row, not the one the source was issued in (NI-2 b2).
        currency=regional.effective_currency(tenant),
        recipient_person_id=src.recipient_person_id,
        recipient_company_id=src.recipient_company_id,
        customer_reference=src.customer_reference,
        notes=src.notes,
        bitcoin_enabled=src.bitcoin_enabled,
        status="draft",
        created_by_user_id=user.id,
    )

    subtotal, vat, total = _compute_totals(item_values, vat_rate)
    today = date.today()
    new_inv = await _create_invoice_with_number(session, prefix, dict(
        **defaults,
        issue_date=today,
        due_date=today + timedelta(days=invoice_due_days),
        subtotal_amount=subtotal,
        vat_amount=vat,
        vat_rate=vat_rate,
        total_amount=total,
    ))
    await _save_line_items(session, new_inv.id, item_values)
    await session.commit()
    return await _invoice_out(session, new_inv)


@router.delete("/{invoice_id}", status_code=204)
async def delete_invoice(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Delete a DRAFT invoice (decision 2026-07-13, E6 — e.g. accidental recurring drafts).

    Sent and later statuses keep their no-delete rule (accounting trail); use the
    status chain instead. Version/recurring links pointing at the draft are
    detached so the predecessor becomes the current version again.
    """
    inv = await session.get(Invoice, invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(inv.tenant_id, perms)
    if inv.status != "draft":
        raise HTTPException(409, "Only draft invoices can be deleted — non-drafts are part of the accounting trail")

    ledger_result = await session.exec(select(LedgerEntry).where(LedgerEntry.matched_invoice_id == invoice_id))
    if ledger_result.first():
        raise HTTPException(409, "This invoice is matched to a bank transaction — unmatch it first")
    # INV-BTC-1: a customer who opened a Bitcoin payment on it holds the PDF,
    # so the draft went out in all but name, and BTCPay knows the invoice.
    if (await session.exec(
        select(InvoiceBitcoinPayment.id).where(InvoiceBitcoinPayment.invoice_id == invoice_id)
    )).first() is not None:
        raise HTTPException(409, "A Bitcoin payment was started on this invoice, so it cannot be deleted")

    # Detach references: a predecessor superseded by this draft becomes current
    # again; recurring children lose their (now meaningless) template link.
    refs_result = await session.exec(
        select(Invoice).where(
            or_(Invoice.superseded_by_id == invoice_id, Invoice.recurring_parent_id == invoice_id)
        )
    )
    for ref in refs_result.all():
        if ref.superseded_by_id == invoice_id:
            ref.superseded_by_id = None
        if ref.recurring_parent_id == invoice_id:
            ref.recurring_parent_id = None
        ref.updated_at = datetime.utcnow()
        session.add(ref)

    # An open "Send invoice X" reminder for a deleted draft would nag about a
    # document that no longer exists. Completed ones stay — they record work
    # that really happened (sent once, later withdrawn and deleted).
    for task in await _send_reminders_for(session, invoice_id, completed=False):
        await session.delete(task)

    items_result = await session.exec(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    for li in items_result.all():
        await session.delete(li)
    # An invoice that was sent, corrected and then withdrawn is a draft again and
    # may be deleted — its edit trail goes with it. Keeping revisions of a
    # document that no longer exists would leave rows nothing can render, and
    # their foreign key would block the delete outright.
    for rev in await invoice_revisions.for_invoice(session, invoice_id):
        await session.delete(rev)
    # INV-BTC-1: a previewed PDF made a pay link; it goes with the draft.
    for link in (await session.exec(select(InvoicePayLink).where(InvoicePayLink.invoice_id == invoice_id))).all():
        await session.delete(link)
    # Flush the FK-clearing updates + line-item deletes BEFORE deleting the parent —
    # without mapped relationships SQLAlchemy has no dependency info and may order
    # the invoice DELETE first, violating invoice_line_items_invoice_id_fkey.
    # FIN-1: before the row goes. Once the invoice is deleted there is no
    # recipient_company_id left to work out which mirror belonged to it.
    await intercompany.remove_mirror(session, invoice_id)
    await accounting_filing.detach(session, invoice_id=invoice_id)
    await session.flush()
    await session.delete(inv)
    await session.commit()
    return Response(status_code=204)


def _recurring_schedule(
    template_issue_date: date, template_due_date: date, total_count: int
) -> list[tuple[date, date]]:
    """The (issue_date, due_date) pairs a run will create.

    Both dates move by whole calendar months, which is what the operator asked for
    ("neues datum und due date jeweils plus einen monat"). The due date is
    derived from the TEMPLATE's due date rather than recomputed as issue +
    tenant terms: a document with a hand-set payment term keeps it, and monthly
    rent stays due on the same day of the month instead of drifting by the
    two or three days that "+30 days" costs across a year.

    Starts at 1 because index 0 IS the template — the row that already exists.
    """
    return [
        (add_months(template_issue_date, i), add_months(template_due_date, i))
        for i in range(1, total_count)
    ]


def _validate_total_count(total_count: int) -> None:
    if total_count < 2:
        raise HTTPException(
            400, "A recurring series needs at least 2 invoices — this one plus one more"
        )
    if total_count > 60:
        raise HTTPException(400, "A recurring series is limited to 60 invoices")


@router.get("/{invoice_id}/recurring-preview", response_model=list[RecurringPreviewItem])
async def recurring_preview(
    invoice_id: int,
    total_count: int = Query(..., description="length of the series INCLUDING this invoice"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What "Generate recurring" is about to do, before it does it.

    Reads nothing back into the database. It exists because the run is otherwise
    invisible until it has already happened: the operator’s first one produced three
    invoices that all carried the same number stem and differed only in a date he
    could not see from the list, and he mailed the wrong one. The first row is the
    template itself so that the number on screen and the number in the field are
    the same number.
    """
    _validate_total_count(total_count)
    template = await session.get(Invoice, invoice_id)
    if not template:
        raise HTTPException(404, "Invoice not found")
    assert_tenant_allowed(template.tenant_id, perms)
    tenant = await _get_tenant(session, template.tenant_id)
    prefix = _tenant_prefix(tenant)

    items_result = await session.exec(
        select(InvoiceLineItem)
        .where(InvoiceLineItem.invoice_id == template.id)
        .order_by(InvoiceLineItem.sort_order)
    )
    items = [(li.description, li.quantity, li.unit_price) for li in items_result.all()]

    rows = [
        RecurringPreviewItem(
            exists=True,
            invoice_id=template.id,
            invoice_number_prefix=template.invoice_number,
            issue_date=template.issue_date,
            due_date=template.due_date,
            total_amount=template.total_amount,
            line_descriptions=[description for description, _, _ in items],
        )
    ]
    for issue_date, due_date in _recurring_schedule(
        template.issue_date, template.due_date, total_count
    ):
        substituted = [
            LineItemIn(
                description=substitute_month_placeholders(description, issue_date),
                quantity=quantity,
                unit_price=unit_price,
            )
            for (description, quantity, unit_price) in items
        ]
        _, _, total = _compute_totals(substituted, _vat_rate_for(tenant))
        rows.append(
            RecurringPreviewItem(
                exists=False,
                invoice_id=None,
                invoice_number_prefix=number_prefix(prefix, issue_date),
                issue_date=issue_date,
                due_date=due_date,
                total_amount=total,
                line_descriptions=[li.description for li in substituted],
            )
        )
    return rows


# 09:00, matching the frontend's default task time and the CRM follow-up, so a
# reminder lands at the top of the day it is for rather than at midnight.
INVOICE_TASK_DUE_TIME = time(9, 0)


def _send_reminder_task(invoice: Invoice, owner_user_id: int) -> Task:
    """"Send invoice X" — one reminder per generated draft (FB1).

    DUE ON THE ISSUE DATE, not the invoice's due date. The two are different
    jobs: the issue date is when someone has to press send, the due date is when
    the customer has to pay. A reminder on the latter arrives a month late.

    This is what makes it safe for the Finance list to stop showing drafts by
    default. A twelve-month run puts eleven future drafts in the table, and
    scrolling past them all year to find this month's real work is how the
    wrong month's invoice went out on 2026-07-29 (D108). Now the drafts sit
    quietly out of the default view and the calendar raises each one on the day
    it is actually due to go.

    `module="finance"` is a marker, not a gate — the tasks feed only filters on
    it when a caller asks, so the reminder still appears in the ordinary
    dashboard list and the calendar. Visibility is "company" for the same reason
    a follow-up is: whoever is at the desk that morning should be able to send it.

    FB8: the reminder now names the CUSTOMER.

    It always could — the invoice knows its recipient — and until now it did
    not, so nine open reminders on the production board showed the tenant badge
    ("tenant B") where a reader looks for the customer, and none of them appeared
    on the customer's own contact page. Measured on 2026-08-10: ten such tasks,
    all ten resolvable to a company, none carrying a contact.

    ⚠️ BOTH recipient columns may be NULL. `models/invoice.py` has no CHECK
    constraint tying them together, and `bulk_recurring` writes through a dict
    that bypasses the input schema. The obvious
    `"company" if invoice.recipient_company_id else "person"` would then produce
    a task with a `contact_type` and no `contact_id` — which `_validate_contact`
    rejects with 422 on every later PATCH, so the reminder would become
    uneditable. Both empty means both fields stay empty; it is not a case to
    guess at.
    """
    contact_id, contact_type = None, None
    if invoice.recipient_company_id is not None:
        contact_id, contact_type = invoice.recipient_company_id, "company"
    elif invoice.recipient_person_id is not None:
        contact_id, contact_type = invoice.recipient_person_id, "person"

    return Task(
        tenant_id=invoice.tenant_id,
        owner_user_id=owner_user_id,
        title=f"Send invoice {invoice.invoice_number}",
        due_date=datetime.combine(invoice.issue_date, INVOICE_TASK_DUE_TIME),
        visibility="company",
        module="finance",
        links=[f"/finance/invoices/{invoice.id}"],
        contact_id=contact_id,
        contact_type=contact_type,
    )


@router.post("/bulk-recurring", response_model=list[InvoiceOut], status_code=201)
async def bulk_recurring(
    body: BulkRecurringIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    _validate_total_count(body.total_count)

    template = await session.get(Invoice, body.template_invoice_id)
    if not template:
        raise HTTPException(404, "Template invoice not found")
    assert_tenant_allowed(template.tenant_id, perms)

    tenant = await _get_tenant(session, template.tenant_id)
    template_items_result = await session.exec(
        select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == template.id).order_by(InvoiceLineItem.sort_order)
    )
    template_items = template_items_result.all()

    # Snapshot every ORM attribute into plain values before the loop: a number-collision
    # rollback inside _create_invoice_with_number expires template/tenant/user, and the
    # next attribute access would raise MissingGreenlet (root cause of the intermittent
    # 500 this endpoint had — collisions are birthday-paradox likely with a 2-digit
    # daily suffix once enough invoices share a creation date).
    prefix = _tenant_prefix(tenant)
    tenant_id = tenant.id
    vat_rate = _vat_rate_for(tenant)
    currency = regional.effective_currency(tenant)
    template_id = template.id
    schedule = _recurring_schedule(template.issue_date, template.due_date, body.total_count)
    recipient_person_id = template.recipient_person_id
    recipient_company_id = template.recipient_company_id
    customer_reference = template.customer_reference
    template_notes = template.notes
    template_bitcoin = template.bitcoin_enabled
    user_id = user.id
    item_values = [(li.description, li.quantity, li.unit_price) for li in template_items]

    outs: list[InvoiceOut] = []
    for issue_date, due_date in schedule:
        substituted_items = [
            LineItemIn(
                description=substitute_month_placeholders(description, issue_date),
                quantity=quantity,
                unit_price=unit_price,
            )
            for (description, quantity, unit_price) in item_values
        ]
        subtotal, vat, total = _compute_totals(substituted_items, vat_rate)

        new_inv = await _create_invoice_with_number(session, prefix, dict(
            tenant_id=tenant_id,
            currency=currency,
            recipient_person_id=recipient_person_id,
            recipient_company_id=recipient_company_id,
            recurring_parent_id=template_id,
            issue_date=issue_date,
            due_date=due_date,
            customer_reference=customer_reference,
            notes=template_notes,
            # INV-BTC-1: a series for a customer who pays in Bitcoin stays so.
            bitcoin_enabled=template_bitcoin,
            status="draft",
            subtotal_amount=subtotal,
            vat_amount=vat,
            vat_rate=vat_rate,
            total_amount=total,
            created_by_user_id=user_id,
        ))
        await _save_line_items(session, new_inv.id, substituted_items)
        session.add(_send_reminder_task(new_inv, user_id))
        await session.commit()
        # Serialize immediately — a collision rollback in a LATER iteration would
        # expire this instance before a deferred end-of-loop serialization.
        outs.append(await _invoice_out(session, new_inv))

    return outs


# ── CRM cross-linking ────────────────────────────────────────────

@persons_router.get("/{person_id}/invoices", response_model=list[InvoiceOut])
async def person_invoices(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    result = await session.exec(
        select(Invoice)
        .where(Invoice.recipient_person_id == person_id)
        .where(Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
        .where(tenant_scope(Invoice, perms))
        .order_by(Invoice.issue_date.desc())
    )
    return [await _invoice_out(session, inv) for inv in result.all()]


@companies_router.get("/{company_id}/invoices", response_model=list[InvoiceOut])
async def company_invoices(
    company_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    result = await session.exec(
        select(Invoice)
        .where(Invoice.recipient_company_id == company_id)
        .where(Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
        .where(tenant_scope(Invoice, perms))
        .order_by(Invoice.issue_date.desc())
    )
    return [await _invoice_out(session, inv) for inv in result.all()]
