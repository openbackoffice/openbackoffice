"""Session 10: per-user dashboard widget system.

Three endpoints:
- GET/PUT /dashboard/config — the user's ordered widget list (on/off + order).
- GET /dashboard/cashflow — expected money in/out per company over a rolling
  window (default 7 days), split per tenant, NEVER aggregated across companies
  (the operator wants the naked numbers per firm, and since NI-2 b2 two companies
  may not even share a currency).
- GET /dashboard/outstanding — all open receivables/payables per company.

Status semantics (scope-sync the operator 2026-07-25):
- money IN  = outgoing invoices in sent/reminded/overdue, due inside the window
  — ALL overdue ones count regardless of age (still expected money).
- money OUT = incoming invoices in approved, same window rule.
- drafts never count (not sent / not released), paid/closed never count.

The dashboard is a cross-tenant aggregation surface (module class 1): no ACTIVE-
tenant filter anywhere here — the per-company split is the point of the widget.
Which companies a user may see at all is the rights axis and does apply
(Session 12).

⚠ Session 12, the important bit: this router serves OTHER modules' data. Holding
"dashboard" gets you the surface, not the contents — /cashflow and /outstanding
additionally require the finance module, and each widget key declares which
module backs it so the customize panel cannot offer a widget whose data the user
may not read. Without that, "dashboard" would quietly be a superset of every
module in the system.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.database import get_session
from app.core.timezone import business_day_bounds, business_today
from app.models.dashboard_config import UserDashboardConfig
from app.models.sale import Sale
from app.models.invoice import Invoice
from app.models.incoming_invoice import IncomingInvoice
from app.models.person import Person
from app.models.company import Company
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    current_user,
    require_module,
    tenant_scope,
    user_permissions,
)
from app.api.v1.invoices import _apply_auto_overdue
# Aliased: this module already has an endpoint called outstanding(), and the
# later def would shadow a plain import — the calls below would then invoke the
# route coroutine instead of the helper.
from app.services.invoice_recipients import recipient_names as _recipient_names
from app.services.payments import PAID, ZERO, paid_by_invoice, payment_state
from app.services.payments import outstanding as outstanding_amount
from app.services import pos_payments, sale_books

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# Ordered registry: (key, enabled by default, default span). Order = default
# render order; `span` None means "the frontend registry's own defaultSpan".
#
# ── Session 24-ONB (2026-08-03): the default IS the operator’s layout ───────────────
# Until now the default switched EIGHT widgets on, which mirrored the
# pre-widget dashboard rather than anything anybody actually uses. Measured on
# the production box the same day: the one human account had five on and had
# turned stat_tiles, staff_inbox and cashflow OFF. a colleague and a colleague were
# about to be created and would have inherited the busy version, so the first
# thing each of them did on day one would have been to undo it.
#
# the operator’s wording was "minimalistisch und stark an unsere operations
# angelehnt", and the five that survive are exactly the operational ones:
# what is happening (calendar), what came in (email), what is owed
# (outstanding), who is arriving (bookings), what is to do (tasks). The three
# that went are a counter (stat_tiles duplicates the tasks widget's own
# counters), a queue that is empty for most people (staff_inbox) and a
# seven-day forecast that answers a question `outstanding` already answers
# better (cashflow).
#
# This changes NOTHING for an existing account: _normalize walks the stored
# list first and only appends keys it has never seen, so a saved layout keeps
# both its order and its on/off flags. It is the empty-config path that moves.
WIDGET_DEFAULTS: list[tuple[str, bool, Optional[int]]] = [
    ("calendar", True, None),     # full embedded calendar — full width (span 2)
    ("email", True, None),        # shared inbox preview (cross-tenant since D29)
    ("outstanding", True, None),  # all open receivables/payables per company
    ("bookings", True, None),     # upcoming stays from the rentals module
    # Half width, against the registry's defaultSpan of 2, so it pairs with
    # `bookings` on one row instead of stranding it beside empty space. The
    # override lives here rather than in the frontend registry on purpose:
    # defaultSpan is what a widget gets when somebody switches it on LATER, and
    # that is a different question from how the default board is laid out.
    ("tasks", True, 1),           # full embedded task manager
    # ── Off by default, in the customize panel in this order ────────────────
    ("stat_tiles", False, None),  # open / due-soon / overdue task counters
    ("staff_inbox", False, None), # staff pendings for BOTH companies (D17)
    ("cashflow", False, None),    # 7-day expected in/out/net per company
    # Real since the extra round of 2026-07-29 ("bei pos und company ai steht
    # immer noch planned"). Still off by default: it is only interesting to
    # whoever runs the till, and the board should not grow a card for everyone.
    ("pos", False, None),         # today's takings for the active company
    ("board", False, None),       # task counts per lane (Session 22-B)
    # `streams` WAS the placeholder for this module and kept its key when the
    # Collaboration widget replaced it in 22-B. Renaming would have been a
    # silent switch-off: _normalize drops an unknown stored key and re-appends
    # the new one at its default, which is False.
    #
    # The `company_ai` placeholder that sat here is GONE (22-B closing step,
    # D134): the company assistant became the in-channel AI, where the context
    # already is. Stored configs still naming it pass through _normalize
    # untouched — the key is simply not in `visible`, so it is dropped on read
    # without rewriting anyone's saved layout (test_dashboard covers it).
    ("streams", False, None),     # the Collaboration widget: channels with unread posts
]
WIDGET_KEYS = {key for key, _, _ in WIDGET_DEFAULTS}

# Session 12: which module each widget draws from. None = the dashboard's own
# data (task counters, the embedded task manager, the calendar — the calendar
# gates its LAYERS individually in calendar_aggregator). A widget whose module
# the user does not hold is filtered out of the config entirely: it never
# renders and never appears in the customize panel.
WIDGET_MODULES: dict[str, Optional[str]] = {
    "stat_tiles": None,
    "staff_inbox": "staff",
    "cashflow": "finance",
    "outstanding": "finance",
    "email": "mail",
    "bookings": "rentals",
    "tasks": None,
    "calendar": None,
    "pos": "pos",
    # D137: the board has its own key since the 22-B feedback round, so the
    # widget follows it. It was None while the board rode on DASHBOARD.
    "board": "board",
    "streams": "collaboration",
}


def _visible_widget_keys(perms: Permissions) -> set[str]:
    return {
        key
        for key in WIDGET_KEYS
        if WIDGET_MODULES.get(key) is None or perms.has(WIDGET_MODULES[key])
    }

# Which invoice statuses mean "money still expected".
RECEIVABLE_STATUSES = ("sent", "reminded", "overdue")
PAYABLE_STATUSES = ("approved",)

# Feedback round 2026-07-25: per-widget width (1 = half, 2 = full row) and a
# small settings dict. Settings are whitelisted per widget key so a typo'd or
# stale field is a 422, not silent junk in the config row (extra='forbid'
# philosophy applied to JSON payload content).
ALLOWED_SPANS = {1, 2}


def _valid_view(v: object) -> bool:
    return v in ("week", "month", "list")


def _valid_companies(v: object) -> bool:
    # "all" or a tenant id; bool is an int subclass, so check the exact type.
    return v == "all" or type(v) is int


WIDGET_SETTING_VALIDATORS: dict[str, dict[str, object]] = {
    "calendar": {"view": _valid_view},
    "cashflow": {"companies": _valid_companies},
    "outstanding": {"companies": _valid_companies},
}


class WidgetPref(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    enabled: bool
    # None = the frontend registry's default width for this widget.
    span: Optional[int] = None
    # Widget-specific options (e.g. calendar view) — validated in put_config.
    settings: Optional[dict] = None


class DashboardConfigOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    widgets: list[WidgetPref]


class DashboardConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    widgets: list[WidgetPref]


def _normalize(stored: list[dict], perms: Permissions) -> list[WidgetPref]:
    """Stored config -> effective config: drop keys the registry no longer
    knows, append registry keys the config doesn't know yet (with their
    default enabled state). A registry change never strands a saved layout.

    Session 12: widgets whose backing module the user does not hold are dropped
    here — from the render list AND from the customize panel. A saved layout
    from before a permission change is not rewritten, only filtered on read, so
    restoring the right puts the widget back where it was.
    """
    visible = _visible_widget_keys(perms)
    out: list[WidgetPref] = []
    seen: set[str] = set()
    for entry in stored:
        key = entry.get("key")
        if key in visible and key not in seen:
            out.append(WidgetPref(
                key=key,
                enabled=bool(entry.get("enabled", False)),
                span=entry.get("span"),
                settings=entry.get("settings"),
            ))
            seen.add(key)
    for key, default_enabled, default_span in WIDGET_DEFAULTS:
        if key not in seen and key in visible:
            out.append(WidgetPref(key=key, enabled=default_enabled, span=default_span))
    return out


@router.get("/config", response_model=DashboardConfigOut)
async def get_config(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    result = await session.exec(
        select(UserDashboardConfig).where(UserDashboardConfig.user_id == user.id)
    )
    config = result.first()
    stored = config.widgets if config else []
    return DashboardConfigOut(widgets=_normalize(stored, perms))


@router.put("/config", response_model=DashboardConfigOut)
async def put_config(
    body: DashboardConfigUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    seen: set[str] = set()
    visible = _visible_widget_keys(perms)
    for pref in body.widgets:
        if pref.key not in WIDGET_KEYS:
            raise HTTPException(422, f"Unknown widget key: {pref.key}")
        # A widget the caller may not see is not merely hidden — saving it is
        # refused, so a hand-crafted PUT cannot park it in the config and have
        # it render.
        if pref.key not in visible:
            raise HTTPException(403, f"No access to the data behind widget {pref.key}")
        if pref.key in seen:
            raise HTTPException(422, f"Duplicate widget key: {pref.key}")
        seen.add(pref.key)
        if pref.span is not None and pref.span not in ALLOWED_SPANS:
            raise HTTPException(422, f"span must be 1 or 2 (widget {pref.key})")
        if pref.settings:
            validators = WIDGET_SETTING_VALIDATORS.get(pref.key, {})
            for field, value in pref.settings.items():
                check = validators.get(field)
                if check is None:
                    raise HTTPException(422, f"Unknown setting '{field}' for widget {pref.key}")
                if not check(value):  # type: ignore[operator]
                    raise HTTPException(422, f"Invalid value for setting '{field}' of widget {pref.key}")

    result = await session.exec(
        select(UserDashboardConfig).where(UserDashboardConfig.user_id == user.id)
    )
    config = result.first()
    widgets = [pref.model_dump() for pref in body.widgets]
    if config:
        config.widgets = widgets
        config.updated_at = datetime.utcnow()
    else:
        config = UserDashboardConfig(user_id=user.id, widgets=widgets)
    session.add(config)
    await session.commit()
    await session.refresh(config)
    return DashboardConfigOut(widgets=_normalize(config.widgets, perms))


class CashflowItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str  # 'invoice' | 'incoming_invoice'
    label: str  # invoice number (out) / counterparty (in) — the hover line
    contact_name: str
    amount: Decimal
    due_date: date
    overdue: bool


class CashflowDirection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total: Decimal
    items: list[CashflowItem]


class CashflowTenant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    tenant_name: str
    currency: str
    incoming: CashflowDirection
    outgoing: CashflowDirection
    net: Decimal


class CashflowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_days: int
    tenants: list[CashflowTenant]


# Session 23-A moved the recipient-name resolver into
# `app/services/invoice_recipients.py` when the notification feed became its
# second caller. Same function, same fallback, one copy.


def _direction(items: list[CashflowItem]) -> CashflowDirection:
    total = sum((i.amount for i in items), Decimal("0.00"))
    return CashflowDirection(total=total, items=items)


async def _load_flows(
    session: AsyncSession, perms: Permissions, horizon: Optional[date], today: date
) -> tuple[dict[int, list[CashflowItem]], dict[int, list[CashflowItem]]]:
    """Open receivables/payables per tenant_id, due up to `horizon`
    (None = no window, i.e. everything open). Sorted by due date."""
    inv_query = select(Invoice).where(
        Invoice.status.in_(RECEIVABLE_STATUSES),  # type: ignore[attr-defined]
        # A superseded row is a document that was replaced, not money anybody
        # still expects. It was double-counted here until the extra round of
        # 2026-07-29 took those rows out of the finance list — leaving them in
        # the tile would have put a number on the dashboard that the list it
        # links to cannot reproduce.
        Invoice.superseded_by_id.is_(None),  # type: ignore[union-attr]
        tenant_scope(Invoice, perms),
    )
    if horizon is not None:
        inv_query = inv_query.where(Invoice.due_date <= horizon)
    invoices = list((await session.exec(inv_query.order_by(Invoice.due_date))).all())
    # Since D80 the stored status no longer says whether money arrived: a settled
    # invoice sits on 'sent' or 'overdue' and only the payment sum knows better.
    # Without this filter every invoice ever paid would reappear here as an open
    # receivable the morning after the migration.
    paid_map = await paid_by_invoice(session, [i.id for i in invoices])
    # Same lazy sent->overdue flip as the invoice list (E7) — the widget and
    # the Finance pages must agree on what counts as overdue.
    await _apply_auto_overdue(session, invoices, paid_map)
    names = await _recipient_names(session, invoices)

    incoming_by_tenant: dict[int, list[CashflowItem]] = {}
    for inv in invoices:
        paid = paid_map.get(inv.id, ZERO)
        if payment_state(inv.total_amount, paid) == PAID:
            continue
        incoming_by_tenant.setdefault(inv.tenant_id, []).append(CashflowItem(
            id=inv.id,
            kind="invoice",
            label=inv.invoice_number,
            contact_name=names[inv.id],
            # What is still expected, not what was billed. A half-paid invoice
            # counting in full would overstate the month twice over.
            amount=outstanding_amount(inv.total_amount, paid),
            due_date=inv.due_date,
            overdue=inv.due_date < today,
        ))

    in_query = select(IncomingInvoice).where(
        IncomingInvoice.status.in_(PAYABLE_STATUSES),  # type: ignore[attr-defined]
        tenant_scope(IncomingInvoice, perms),
    )
    if horizon is not None:
        in_query = in_query.where(IncomingInvoice.due_date <= horizon)
    payables = list((await session.exec(in_query.order_by(IncomingInvoice.due_date))).all())
    payable_paid = await paid_by_invoice(session, [d.id for d in payables], incoming=True)

    outgoing_by_tenant: dict[int, list[CashflowItem]] = {}
    for doc in payables:
        paid = payable_paid.get(doc.id, ZERO)
        if payment_state(doc.amount, paid) == PAID:
            continue
        outgoing_by_tenant.setdefault(doc.tenant_id, []).append(CashflowItem(
            id=doc.id,
            kind="incoming_invoice",
            label=doc.counterparty_name,
            contact_name=doc.counterparty_name,
            amount=outstanding_amount(doc.amount, paid),
            due_date=doc.due_date,
            overdue=doc.due_date < today,
        ))
    return incoming_by_tenant, outgoing_by_tenant


async def _per_tenant(
    session: AsyncSession,
    perms: Permissions,
    incoming_by_tenant: dict[int, list[CashflowItem]],
    outgoing_by_tenant: dict[int, list[CashflowItem]],
) -> list[CashflowTenant]:
    # Only the caller's companies get a column — a zero row for a company they
    # may not see would still confirm it exists and that its books are empty.
    tenants = [
        t
        for t in (await session.exec(select(Tenant).order_by(Tenant.id))).all()
        if perms.may_use_tenant(t.id)
    ]
    out: list[CashflowTenant] = []
    for tenant in tenants:
        incoming = _direction(incoming_by_tenant.get(tenant.id, []))
        outgoing = _direction(outgoing_by_tenant.get(tenant.id, []))
        out.append(CashflowTenant(
            tenant_id=tenant.id,
            tenant_name=tenant.display_name,
            currency=regional.effective_currency(tenant),
            incoming=incoming,
            outgoing=outgoing,
            net=incoming.total - outgoing.total,
        ))
    return out


@router.get("/cashflow", response_model=CashflowOut)
async def cashflow(
    days: int = Query(default=7, ge=1, le=90),
    user: User = Depends(current_user),
    # Finance data on a dashboard route: holding "dashboard" is not enough.
    perms: Permissions = Depends(require_module("finance", level="view")),
    session: AsyncSession = Depends(get_session),
):
    today = date.today()
    horizon = today + timedelta(days=days)
    incoming_by_tenant, outgoing_by_tenant = await _load_flows(session, perms, horizon, today)
    return CashflowOut(
        window_days=days,
        tenants=await _per_tenant(session, perms, incoming_by_tenant, outgoing_by_tenant),
    )


@router.get("/outstanding", response_model=CashflowOut)
async def outstanding(
    user: User = Depends(current_user),
    perms: Permissions = Depends(require_module("finance", level="view")),
    session: AsyncSession = Depends(get_session),
):
    """Same shape as /cashflow but without a due-date window: everything that
    is still open, both directions, per company. window_days=0 marks it."""
    today = date.today()
    incoming_by_tenant, outgoing_by_tenant = await _load_flows(session, perms, None, today)
    return CashflowOut(
        window_days=0,
        tenants=await _per_tenant(session, perms, incoming_by_tenant, outgoing_by_tenant),
    )


# ── POS takings (extra round, 2026-07-29) ────────────────────────────

class PosTodayOut(BaseModel):
    """Cash that has already moved across the counter today.

    Deliberately its own card rather than a line in Cashflow. D85 drew that
    border in Session 16 and it still holds: cashflow and outstanding are about
    money still EXPECTED, POS takings are money already TAKEN, and adding them
    together produces a figure that answers neither question.

    Follows the ACTIVE company like the till itself does — you sell in the
    company you have open, so the card reports what that till took.
    """

    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    tenant_name: str
    business_date: date
    currency: str
    #: Settled, non-voided sales only — the same set day-end counts.
    sale_count: int
    total: Decimal
    #: Split by payment method, largest first, for the reconciliation at close.
    by_method: list["PosMethodTotal"]
    voided_count: int


class PosMethodTotal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str
    label: str
    count: int
    total: Decimal


@router.get("/pos-today", response_model=PosTodayOut)
async def pos_today(
    user: User = Depends(current_user),
    perms: Permissions = Depends(require_module("pos", level="view")),
    session: AsyncSession = Depends(get_session),
):
    tenant = await session.get(Tenant, user.default_tenant_id)
    if tenant is None:
        raise HTTPException(404, "No active company")
    today = business_today()
    start, end = business_day_bounds(today, today)

    result = await session.exec(
        select(Sale)
        .where(tenant_scope(Sale, perms))
        .where(Sale.tenant_id == tenant.id)
        .where(Sale.sold_at >= start)
        .where(Sale.sold_at < end)
    )
    sales = list(result.all())
    counted = [s for s in sales if sale_books.counts(s)]

    grouped: dict[str, list[Sale]] = {}
    for sale in counted:
        grouped.setdefault(sale.payment_method, []).append(sale)
    methods = [
        PosMethodTotal(
            method=method,
            label=(pos_payments.get(method).label if pos_payments.get(method) else method),
            count=len(rows),
            total=sum((r.total_amount for r in rows), Decimal("0.00")),
        )
        for method, rows in grouped.items()
    ]
    methods.sort(key=lambda m: m.total, reverse=True)

    return PosTodayOut(
        tenant_id=tenant.id,
        tenant_name=tenant.display_name,
        business_date=today,
        currency=regional.effective_currency(tenant),
        sale_count=len(counted),
        total=sum((s.total_amount for s in counted), Decimal("0.00")),
        by_method=methods,
        voided_count=sum(1 for s in sales if s.voided_at is not None),
    )
