"""Profit and loss per company (FIN-PL-1).

    GET  /profit-loss          the year: rows by month, result, what to know
    GET  /profit-loss/lines    the lines behind one number of it
    GET  /profit-loss/xlsx     the same year as a file
    PUT  /profit-loss/classify what a paid document was, so it lands in the right row

Everything is added up in services/profit_loss.py. Finance-gated in router.py
(view to read, manage to classify). ONE company per request: two companies'
results in one number would hide a loss behind a profit, and an invoice between
the two would count on both sides of it.
"""
import logging
from datetime import date
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, assert_tenant_allowed, current_user, user_permissions
from app.core.database import get_session
from app.core.timezone import business_today
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.profit_loss import NOT_COUNTED, TREATMENTS
from app.models.tenant import Tenant
from app.models.user import User
from app.services import accounting_filing, expenses, profit_loss, profit_loss_sheet

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profit-loss", tags=["profit-loss"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class RowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    #: Twelve amounts, January first.
    months: list[Decimal]
    total: Decimal
    lines: int


class CurrencyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: str
    income: list[RowOut]
    expenses: list[RowOut]
    #: Money that moved and is neither: investments, loans, transfers.
    excluded: list[RowOut]
    income_months: list[Decimal]
    expense_months: list[Decimal]
    result_months: list[Decimal]
    income_total: Decimal
    expense_total: Decimal
    result: Decimal
    #: VAT inside the income, where the ERP knows it.
    vat_in_income: Decimal
    #: Open as of today, whatever year is in view. Not part of the result.
    receivable: Decimal
    payable: Decimal


class NoteChoiceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    treatment: str


class NoteItemOut(BaseModel):
    """One thing the note is about. With `choices`, `PUT /classify` on
    `source` / `source_id` settles it without leaving the page."""
    model_config = ConfigDict(extra="forbid")
    text: str
    link: Optional[str]
    source: Optional[str]
    source_id: Optional[int]
    choices: list[NoteChoiceOut]


class NoteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    text: str
    level: str  # info | warning
    link: Optional[str]
    items: list[NoteItemOut]


class SheetOut(BaseModel):
    """What became of the year's file in the accounting folder. All null when
    filing is off, or before the first one."""
    model_config = ConfigDict(extra="forbid")
    id: Optional[int] = None
    target: Optional[str] = None
    status: Optional[str] = None
    error: Optional[str] = None


class TreatmentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str


class ProfitLossOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    company: str
    year: int
    #: "Result", or what it is missing: "Result before wages".
    result_name: str
    #: stays | sales | wages, when they are not in the result.
    missing: list[str]
    #: The company's own currency first. Never added up.
    currencies: list[CurrencyOut]
    notes: list[NoteOut]
    meaning: str
    #: The choices for "not part of profit and loss".
    treatments: list[TreatmentOut]
    sheet: SheetOut


class LineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: str
    key: str
    label: str
    day: date
    amount: Decimal
    currency: str
    party: str
    reference: str
    source: str
    source_id: Optional[int]
    category: Optional[str]
    treatment: Optional[str]
    editable: bool


class ClassifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["invoice", "incoming_invoice"]
    id: int
    #: An expense category key, or null for none. Suppliers' bills and slips only.
    category: Optional[str] = None
    #: One of the treatments, "counted", or null for the normal case.
    treatment: Optional[str] = None


async def _company(
    tenant: Optional[str], user: User, perms: Permissions, session: AsyncSession
) -> Tenant:
    if tenant == "all":
        raise HTTPException(400, "Profit and loss is shown for one company at a time.")
    if tenant is not None and not tenant.isdigit():
        raise HTTPException(400, "tenant must be a tenant id")
    tenant_id = int(tenant) if tenant else user.default_tenant_id
    assert_tenant_allowed(tenant_id, perms)
    row = await session.get(Tenant, tenant_id)
    if row is None:
        raise HTTPException(404, "Not found")
    return row


Year = Query(default=None, ge=2000, le=2100, description="calendar year, default: this one")
Company = Query(default=None, description="tenant id (default: the active company)")


async def _build(tenant, year, user, perms, session) -> profit_loss.ProfitLoss:
    company = await _company(tenant, user, perms, session)
    access = profit_loss.access_for(perms, company.id, user.default_tenant_id)
    return await profit_loss.build(session, company, year or business_today().year, access)


def _row(r: profit_loss.Row) -> RowOut:
    return RowOut(key=r.key, label=r.label, months=r.months, total=r.total, lines=r.lines)


@router.get("", response_model=ProfitLossOut)
async def get_profit_loss(
    tenant: Optional[str] = Company,
    year: Optional[int] = Year,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    pl = await _build(tenant, year, user, perms, session)
    await accounting_filing.sync(session)
    filed = await accounting_filing.profit_loss_filing(session, pl.tenant_id, pl.year)
    return ProfitLossOut(
        tenant_id=pl.tenant_id,
        company=pl.company,
        year=pl.year,
        result_name=profit_loss_sheet.result_name(pl),
        missing=pl.missing,
        currencies=[
            CurrencyOut(
                currency=c.currency,
                income=[_row(r) for r in c.income],
                expenses=[_row(r) for r in c.expenses],
                excluded=[_row(r) for r in c.excluded],
                income_months=c.income_months,
                expense_months=c.expense_months,
                result_months=c.result_months,
                income_total=sum(c.income_months),
                expense_total=sum(c.expense_months),
                result=c.result,
                vat_in_income=c.vat_in_income,
                receivable=c.receivable,
                payable=c.payable,
            )
            for c in pl.currencies
        ],
        notes=[
            NoteOut(code=n.code, text=n.text, level=n.level, link=n.link, items=[
                NoteItemOut(
                    text=i.text, link=i.link, source=i.source, source_id=i.source_id,
                    choices=[NoteChoiceOut(label=label, treatment=t) for label, t in i.choices],
                )
                for i in n.items
            ])
            for n in pl.notes
        ],
        meaning=profit_loss_sheet.MEANING,
        treatments=[TreatmentOut(key=k, label=v) for k, v in NOT_COUNTED.items()],
        sheet=SheetOut(
            id=filed.id, target=filed.target, status=filed.status, error=filed.error,
        ) if filed else SheetOut(),
    )


@router.get("/lines", response_model=list[LineOut])
async def get_profit_loss_lines(
    section: Literal["income", "expense", "excluded"],
    currency: str,
    tenant: Optional[str] = Company,
    year: Optional[int] = Year,
    key: Optional[str] = Query(default=None, description="one row; default: the whole section"),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The lines behind a number, newest first. Their sum IS that number."""
    pl = await _build(tenant, year, user, perms, session)
    return [
        LineOut(
            section=l.section, key=l.key, label=l.label, day=l.day, amount=l.amount,
            currency=l.currency, party=l.party, reference=l.reference, source=l.source,
            source_id=l.source_id, category=l.category, treatment=l.treatment, editable=l.editable,
        )
        for l in reversed(pl.lines)
        if l.section == section and l.currency == currency
        and (key is None or l.key == key) and (month is None or l.day.month == month)
    ]


@router.get("/xlsx")
async def download_profit_loss(
    tenant: Optional[str] = Company,
    year: Optional[int] = Year,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The file as THIS person may see it: without a right, without that source.
    Only the one in the accounting folder is always complete."""
    pl = await _build(tenant, year, user, perms, session)
    return Response(
        content=profit_loss_sheet.build_workbook(pl),
        media_type=XLSX,
        headers={"Content-Disposition":
                 f'attachment; filename="{accounting_filing.profit_loss_sheet_name(pl.year)}"'},
    )


@router.put("/classify", status_code=204)
async def classify(
    body: ClassifyIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Say what a paid document was. Only the fields that are sent change.

    Works on a paid bill on purpose, which the invoice edit form does not: this
    changes how the money is READ, never an amount, a date or a payment.
    """
    doc = await session.get(Invoice if body.source == "invoice" else IncomingInvoice, body.id)
    if doc is None:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(doc.tenant_id, perms)
    sent = body.model_fields_set

    if "treatment" in sent:
        if body.treatment is not None and body.treatment not in TREATMENTS:
            raise HTTPException(400, f"treatment must be one of: {', '.join(TREATMENTS)}")
        doc.profit_loss_treatment = body.treatment
    recategorised = False
    if "category" in sent:
        if body.source == "invoice":
            raise HTTPException(400, "Only suppliers' bills and expenses have a category.")
        try:
            await expenses.assert_known_category(session, body.category)
        except expenses.ExpenseRefused as exc:
            raise HTTPException(400, str(exc)) from exc
        recategorised = doc.expense_category != body.category
        doc.expense_category = body.category
    session.add(doc)
    is_slip = body.source == "incoming_invoice" and doc.document_kind == expenses.EXPENSE_KIND
    tenant_id, year = doc.tenant_id, doc.issue_date.year
    # Committed before the sheet is built, as in `POST /expenses`: a failed
    # rebuild rolls back, and that must not take the choice with it.
    await session.commit()
    if recategorised and is_slip:
        # The expense sheet groups by the same category. The profit and loss
        # sheet follows by itself (profit_loss_sheet.run_tick).
        sheet = await expenses.rebuild_sheet(
            session, tenant_id=tenant_id, year=year, user_id=user.id
        )
        await session.commit()
        accounting_filing.publish([sheet])
    logger.info("Profit and loss: %s %s classified by user %s", body.source, body.id, user.id)
