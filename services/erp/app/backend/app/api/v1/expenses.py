"""Record expense: a card slip, a cash purchase, or money somebody advanced (EXP-1).

the operator, 2026-12-11: tenant B and tenant A pay for cleaning materials, coffee,
soaps and welcome treats by card, and nothing is recorded anywhere. "Aktuell ist
es ein bisschen ein black hole." These routes are the whole answer:

    POST /expenses        the photo (or nothing), the company, the category
    GET  /expenses        the list, with the month and category totals
    PUT  /expenses/{id}   put it in a different category
    GET/POST /expenses/categories

WHAT ONE CALL DOES, in one transaction plus one commit:

  1. creates the `payment_slip` row and settles it as fully paid, with a
     payment whose `paid_by` reads "Private card (a colleague)",
  2. hands the photographed slip to FIN-FILE-1, which files it into
     `<yyyy>/<mm_Month>/03_Purchase_Receipts_Slips` of that company,
  3. rebuilds `<yyyy>/Expenses_<yyyy>.xlsx` for that company and overwrites it.

Steps 2 and 3 are best-effort BY DESIGN. A slip somebody photographed at the
till is the thing that must not be lost; an accounting folder nobody configured
is a message on the screen, not a reason to refuse the expense. What failed
comes back in `filing_note` and is counted in the Finance header like every
other filing.

The scan is NOT here: the browser posts the photo to the existing
`POST /incoming-invoices/scan` and fills the form with what came back, so a
person sees every field before anything is written. One scanner, one set of
field rules, one place where a misread amount can be corrected.

Finance-gated in router.py (view to read, manage to write), and every row is
scoped to the companies the caller may hold.
"""
import logging
from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    user_permissions,
)
from app.api.v1.invoices import _resolve_tenant_filter, _scoped_finance_query
from app.core import regional
from app.core.database import get_session
from app.models.accounting_filing import AccountingFiling
from app.models.expense import (
    PAID_WITH,
    PAID_WITH_ADVANCED,
    UNCATEGORISED_LABEL,
    paid_by_label,
)
from app.models.incoming_invoice import IncomingInvoice
from app.models.tenant import Tenant
from app.models.user import User
from app.services import accounting_filing, expenses
from app.services.accounting_filing import FilingRefused
from app.services.expenses import EXPENSE_KIND, ExpenseRefused
from app.services.money import parse_amount
from app.services.payments import settle_draft_as_paid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/expenses", tags=["expenses"])

ZERO = Decimal("0")
#: A phone photo of a till slip. The same ceiling the filing upload uses, so a
#: file cannot pass here and be refused one step later.
MAX_RECEIPT_BYTES = accounting_filing.MAX_UPLOAD_BYTES


# ── Schemas ──────────────────────────────────────────────────────────────────

class CategoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    #: Added by somebody here, rather than part of the fixed list.
    custom: bool


class CategoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str


class ExpenseOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    spent_on: date
    amount: Decimal
    currency: str
    paid_to: str
    category: Optional[str]
    category_label: str
    paid_with: Optional[str]
    paid_with_label: Optional[str]
    paid_by_person: Optional[str]
    #: True while nobody has said what this was for — the state a slip the bot
    #: booked from Telegram arrives in, and the one the list offers to fix.
    uncategorised: bool
    #: Whether a document (photo, PDF) was filed or is on its way.
    has_document: bool
    created_at: Optional[str] = None


class CategoryTotalOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Optional[str]
    label: str
    amount: Decimal


class MonthTotalOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: int
    amount: Decimal


class SheetStateOut(BaseModel):
    """What happened to `Expenses_<yyyy>.xlsx` for the company in view."""
    model_config = ConfigDict(extra="forbid")
    #: Null when the list spans both companies, or when filing is off.
    target: Optional[str] = None
    status: Optional[str] = None
    error: Optional[str] = None
    #: The filing row's id, so the screen can offer `POST
    #: /accounting-filings/{id}/retry` on it.
    #:
    #: It was missing until 2026-12-11, and that was the whole problem with a
    #: failed sheet: every other filing hangs off a document and has a page
    #: with a Retry button, the sheet hangs off nothing, and the one screen
    #: that showed its status could not act on it. A sheet that failed stayed
    #: failed until somebody happened to record another expense.
    id: Optional[int] = None


class ExpenseListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expenses: list[ExpenseOut]
    total: Decimal
    #: Only the currencies that actually occur; a mixed list shows no total.
    currencies: list[str]
    by_category: list[CategoryTotalOut]
    by_month: list[MonthTotalOut]
    sheet: SheetStateOut


class ExpenseUpdate(BaseModel):
    """Recategorise, or correct who paid. The money stays where it is."""
    model_config = ConfigDict(extra="forbid")
    category: Optional[str] = None
    paid_with: Optional[str] = None
    paid_by_person: Optional[str] = None


class RecordExpenseOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expense: ExpenseOut
    #: One sentence when the slip or the sheet could not be filed, else null.
    #: The expense itself is recorded either way.
    filing_note: Optional[str] = None


# ── Helpers ──────────────────────────────────────────────────────────────────

def _out(inv: IncomingInvoice, labels: dict[str, str], documented: bool) -> ExpenseOut:
    key = inv.expense_category
    return ExpenseOut(
        id=inv.id,
        tenant_id=inv.tenant_id,
        spent_on=inv.issue_date,
        amount=inv.amount,
        currency=inv.currency,
        paid_to=inv.counterparty_name,
        category=key,
        category_label=labels.get(key or "", UNCATEGORISED_LABEL),
        paid_with=inv.expense_paid_with,
        paid_with_label=PAID_WITH.get(inv.expense_paid_with or ""),
        paid_by_person=inv.expense_paid_by_person,
        uncategorised=key is None,
        has_document=documented,
        created_at=inv.created_at.isoformat() if inv.created_at else None,
    )


def _check_paid_with(paid_with: Optional[str], person: Optional[str]) -> None:
    if paid_with is not None and paid_with not in PAID_WITH:
        raise HTTPException(
            400, f"paid_with must be one of: {', '.join(PAID_WITH)}"
        )
    if paid_with in PAID_WITH_ADVANCED and not (person or "").strip():
        # Cash and a private card leave somebody out of pocket. An expense that
        # does not say who is an expense nobody can be paid back for.
        raise HTTPException(400, f"Say who paid, for {PAID_WITH[paid_with].lower()}.")


async def _documented_ids(session: AsyncSession, ids: list[int]) -> set[int]:
    """Which of these expenses have a document on its way to, or in, OneDrive."""
    if not ids:
        return set()
    rows = (await session.exec(
        select(AccountingFiling.incoming_invoice_id)
        .where(AccountingFiling.incoming_invoice_id.in_(ids))  # type: ignore[attr-defined]
    )).all()
    return {r for r in rows if r is not None}


# ── Categories ───────────────────────────────────────────────────────────────

@router.get("/categories", response_model=list[CategoryOut])
async def list_expense_categories(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return [
        CategoryOut(key=key, label=label, custom=custom)
        for key, label, custom in await expenses.categories(session)
    ]


@router.post("/categories", response_model=CategoryOut, status_code=201)
async def add_expense_category(
    body: CategoryIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Add the category the fixed list is missing (the operator’s condition on EXP-1).

    Global, not per company: both companies buy the same kinds of things, and a
    category that exists for one of them would make the two sheets
    incomparable.
    """
    try:
        row = await expenses.add_category(session, body.label, user.id)
    except ExpenseRefused as exc:
        raise HTTPException(400, str(exc)) from exc
    await session.commit()
    logger.info("Expense category %r added by user %s", row.key, user.id)
    return CategoryOut(key=row.key, label=row.label, custom=True)


# ── The list ─────────────────────────────────────────────────────────────────

@router.get("", response_model=ExpenseListOut)
async def list_expenses(
    tenant: Optional[str] = Query(default=None, description="tenant id or 'all' (default: active)"),
    year: Optional[int] = Query(default=None, description="calendar year of the slip's date"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    category: Optional[str] = Query(default=None, description="a category key, or 'none'"),
    paid_with: Optional[str] = Query(default=None, description="a key, or 'advanced' for cash and private cards"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Recorded expenses, newest first, with the sums the sheet also shows."""
    tenant_filter = _resolve_tenant_filter(tenant, user)
    query = _scoped_finance_query(
        select(IncomingInvoice).where(IncomingInvoice.document_kind == EXPENSE_KIND),
        IncomingInvoice, tenant_filter, perms,
    )
    year = year or date.today().year
    query = query.where(IncomingInvoice.issue_date >= date(year, 1, 1))
    query = query.where(IncomingInvoice.issue_date <= date(year, 12, 31))
    if month:
        last = date(year + month // 12, month % 12 + 1, 1)
        query = query.where(IncomingInvoice.issue_date >= date(year, month, 1))
        query = query.where(IncomingInvoice.issue_date < last)
    if category == "none":
        query = query.where(IncomingInvoice.expense_category.is_(None))  # type: ignore[attr-defined]
    elif category:
        query = query.where(IncomingInvoice.expense_category == category)
    if paid_with == "advanced":
        query = query.where(IncomingInvoice.expense_paid_with.in_(PAID_WITH_ADVANCED))  # type: ignore[attr-defined]
    elif paid_with:
        query = query.where(IncomingInvoice.expense_paid_with == paid_with)

    rows = list((await session.exec(
        query.order_by(IncomingInvoice.issue_date.desc(), IncomingInvoice.id.desc())
    )).all())
    labels = await expenses.category_labels(session)
    documented = await _documented_ids(session, [r.id for r in rows])

    by_category: dict[Optional[str], Decimal] = {}
    by_month: dict[int, Decimal] = {}
    for inv in rows:
        amount = Decimal(inv.amount or 0)
        by_category[inv.expense_category] = by_category.get(inv.expense_category, ZERO) + amount
        by_month[inv.issue_date.month] = by_month.get(inv.issue_date.month, ZERO) + amount

    currencies = sorted({(inv.currency or "").upper() for inv in rows if inv.currency})
    return ExpenseListOut(
        expenses=[_out(inv, labels, inv.id in documented) for inv in rows],
        # A sum over two currencies is a number nobody can use; the screen
        # shows the per-currency breakdown instead (table_export does the same).
        total=sum((Decimal(i.amount or 0) for i in rows), ZERO) if len(currencies) <= 1 else ZERO,
        currencies=currencies,
        by_category=sorted(
            (
                CategoryTotalOut(
                    key=key, label=labels.get(key or "", UNCATEGORISED_LABEL), amount=value
                )
                for key, value in by_category.items()
            ),
            key=lambda c: (-c.amount, c.label),
        ),
        by_month=[MonthTotalOut(month=m, amount=by_month[m]) for m in sorted(by_month)],
        sheet=await _sheet_state(session, perms, tenant_filter, year),
    )


async def _sheet_state(
    session: AsyncSession, perms: Permissions, tenant_filter: Optional[int], year: int
) -> SheetStateOut:
    """Where this year's sheet went for the company in view, and how it went."""
    if tenant_filter is None:
        return SheetStateOut()  # the "all companies" view has no single sheet
    await accounting_filing.sync(session)
    row = (await session.exec(
        select(AccountingFiling)
        .where(AccountingFiling.dedupe_key == f"expense-sheet:{tenant_filter}:{year}")
    )).first()
    if row is None or not perms.may_use_tenant(row.tenant_id):
        return SheetStateOut()
    return SheetStateOut(id=row.id, target=row.target, status=row.status, error=row.error)


# ── Recording one ────────────────────────────────────────────────────────────

@router.post("", response_model=RecordExpenseOut, status_code=201)
async def record_expense(
    amount: str = Form(..., description="as typed; parsed by the money parser"),
    spent_on: date = Form(..., description="the date on the slip"),
    paid_to: str = Form(..., description="the shop or supplier"),
    category: Optional[str] = Form(default=None),
    paid_with: str = Form(...),
    paid_by_person: Optional[str] = Form(default=None),
    tenant_id: Optional[int] = Form(default=None, description="default: the active company"),
    currency: Optional[str] = Form(default=None),
    file: Optional[UploadFile] = File(default=None, description="the photographed slip"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant = await session.get(Tenant, tenant_id or user.default_tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    # 403 here, 404 on the by-id routes below, and that difference is on
    # purpose: `assert_tenant_allowed` answers 404 so a by-id read cannot be
    # used to enumerate rows, while this is a company somebody PICKED in a
    # selector that only offers what they hold. A 404 there would read as "the
    # company is gone". Same split as `POST /incoming-invoices`.
    if not perms.may_use_tenant(tenant.id):
        raise HTTPException(403, "You do not have access to this company")

    value = parse_amount(amount)
    if value is None:
        raise HTTPException(400, f"'{amount}' is not an amount.")
    if value <= ZERO:
        raise HTTPException(400, "An expense must be greater than zero.")
    if spent_on > date.today():
        raise HTTPException(400, "An expense cannot be dated in the future.")
    if not (paid_to or "").strip():
        raise HTTPException(400, "Say where the money went.")
    _check_paid_with(paid_with, paid_by_person)
    try:
        await expenses.assert_known_category(session, category)
    except ExpenseRefused as exc:
        raise HTTPException(400, str(exc)) from exc

    data = b""
    filename = ""
    if file is not None:
        data = await file.read()
        filename = file.filename or "receipt"
        if len(data) > MAX_RECEIPT_BYTES:
            raise HTTPException(
                413, f"That file is larger than {MAX_RECEIPT_BYTES // (1024 * 1024)} MB."
            )

    person = (paid_by_person or "").strip() or None
    inv = IncomingInvoice(
        tenant_id=tenant.id,
        counterparty_name=paid_to.strip(),
        amount=value,
        currency=(currency or regional.effective_currency(tenant)).upper(),
        issue_date=spent_on,
        due_date=spent_on,
        document_kind=EXPENSE_KIND,
        status="draft",
        expense_category=category,
        expense_paid_with=paid_with,
        expense_paid_by_person=person,
        created_by_user_id=user.id,
    )
    session.add(inv)
    await session.flush()
    # Money already gone: the one-step settle every slip uses (BOT-BELEG-1),
    # so `paid == amount` and the status derives to paid without a second flag.
    await settle_draft_as_paid(
        session, inv,
        amount=value,
        paid_on=spent_on,
        paid_by=paid_by_label(paid_with, person),
        user_id=user.id,
    )

    notes: list[str] = []
    filings = []
    if data:
        try:
            filings.append(await accounting_filing.file_upload(
                session, inv,
                proof_of_payment=False,
                filename=filename,
                data=data,
                paid_on=spent_on,
                payment_id=None,
                user_id=user.id,
            ))
        except FilingRefused as exc:
            # The expense is recorded; the photo did not reach OneDrive. Said
            # out loud, because the alternative is a slip somebody believes is
            # filed (15-B: "Not synced yet" on a screen nobody read).
            notes.append(str(exc))
    # The expense is committed BEFORE the sheet is rebuilt, and that order is
    # the whole point. A failed flush does not just raise: SQLAlchemy rolls the
    # transaction back and expunges everything created in it. Rebuilding inside
    # this transaction therefore meant that any database error while writing
    # the sheet row threw away the expense that had just been recorded — the
    # slip, the payment and all — behind a `except Exception` that says the
    # sheet could not be filed. Measured on 2026-12-11: in a full suite run the
    # request died on `refresh()` afterwards, because the row it was refreshing
    # no longer existed. The sheet is derived data and may fail on its own; what
    # the user typed may not.
    await session.commit()
    # Read while the objects are loaded. If the rebuild below has to roll back,
    # every object in the session is expired, and reading one of them from
    # ordinary (synchronous) code then raises MissingGreenlet rather than
    # fetching it — which turns a sheet that could not be written into a 500 on
    # a logging line. Plain values cannot be expired.
    inv_id, tenant_id_, user_id_, currency = inv.id, tenant.id, user.id, inv.currency
    sheet = await expenses.rebuild_sheet(
        session, tenant_id=tenant_id_, year=spent_on.year, user_id=user_id_
    )
    if sheet is not None:
        filings.append(sheet)
        await session.commit()
    accounting_filing.publish(filings)
    await session.refresh(inv)
    logger.info(
        "Expense %s recorded for tenant %s by user %s: %s %s, category %s, paid with %s",
        inv_id, tenant_id_, user_id_, currency, value, category or "none", paid_with,
    )
    labels = await expenses.category_labels(session)
    return RecordExpenseOut(
        expense=_out(inv, labels, bool(data) and not notes),
        filing_note=" ".join(notes) or None,
    )


# ── Changing one ─────────────────────────────────────────────────────────────

@router.put("/{expense_id}", response_model=ExpenseOut)
async def update_expense(
    expense_id: int,
    body: ExpenseUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Put a recorded expense in a different category, or correct who paid.

    Deliberately NOT the amount or the date: those are on the slip, and an
    expense whose amount can be retyped is a sum nobody can rely on. A wrong
    amount is corrected the way every other paid document is — through
    `POST /incoming-invoices/{id}/correct` and the payment trail that leaves.
    """
    inv = await session.get(IncomingInvoice, expense_id)
    if not inv or inv.document_kind != EXPENSE_KIND:
        raise HTTPException(404, "Expense not found")
    assert_tenant_allowed(inv.tenant_id, perms)

    fields = body.model_dump(exclude_unset=True)
    if "category" in fields:
        try:
            await expenses.assert_known_category(session, body.category)
        except ExpenseRefused as exc:
            raise HTTPException(400, str(exc)) from exc
        inv.expense_category = body.category
    if "paid_with" in fields or "paid_by_person" in fields:
        paid_with = body.paid_with if "paid_with" in fields else inv.expense_paid_with
        person = (
            body.paid_by_person if "paid_by_person" in fields else inv.expense_paid_by_person
        )
        _check_paid_with(paid_with, person)
        inv.expense_paid_with = paid_with
        inv.expense_paid_by_person = (person or "").strip() or None
    session.add(inv)

    sheet = await expenses.rebuild_sheet(
        session, tenant_id=inv.tenant_id, year=inv.issue_date.year, user_id=user.id
    )
    await session.commit()
    accounting_filing.publish([sheet])
    await session.refresh(inv)
    labels = await expenses.category_labels(session)
    documented = await _documented_ids(session, [inv.id])
    return _out(inv, labels, inv.id in documented)
