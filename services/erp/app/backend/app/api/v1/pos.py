"""Point of sale — catalogue, till, day-end (Session 16).

Deliberately small. What it is NOT, and why:

  * **Not a Finance document.** A sale never becomes an invoice (D85). POS cash
    is money that has already moved; the Finance cashflow and outstanding tiles
    are about money still expected, and a till receipt in the invoice list would
    burn a number from a scheme that issues a limited set per day and drown the
    real invoices. The day-end view here is the POS's own.
  * **Not a stock system** (the operator: "kein Lager, minimal"). SaleLine already
    records what left the shelf, so a stock column plus a movement table docks
    on later without touching this file.
  * **Not price-negotiable.** The unit price always comes from the catalogue,
    never from the request body. A till that accepts a client-supplied amount is
    a till that can be talked into any number; a discount is a change to the
    price list, which is a deliberate act with an audit trail. The one
    discount there is (GS-BTC, Bitcoin) follows the same rule: the server
    derives it from the payment method and the instance's percentage, the
    request cannot name an amount or a rate.

Tenant-BOUND like Finance and Staff (D83): everything is scoped to the caller's
ACTIVE company, and `tenant_scope` limits that to companies they may hold at
all. Both axes always run — see CLAUDE.md section 4.
"""
import csv
import io
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core import regional
from app.api.v1.deps import Permissions, current_user, tenant_scope, user_permissions
from app.core.database import get_session
from app.core.timezone import business_date, business_day_bounds, business_today, to_business
from app.models.product import Product
from app.models.receipt_link import ReceiptLink
from app.models.sale import (
    PAYMENT_FAILED,
    PAYMENT_METHODS,
    PAYMENT_PENDING,
    Sale,
    SaleLine,
)
from app.models.sale_payment import SalePayment
from app.models.tenant import Tenant
from app.models.user import User
from app.services import bitcoin_pricing, btcpay, pos_bitcoin, pos_payments, receipt_links, sale_books
from app.services.pdf import render_receipt_pdf
from app.services.receipt_numbering import next_receipt_number
from app.services.uploads import delete_product_image, product_image_url, save_product_image

router = APIRouter(prefix="/pos", tags=["pos"])

#: Same rate as Finance. Backed OUT of the shelf price here rather than added on
#: top: a price behind a bar is what the guest hands over, and tenant B is not
#: VAT-registered at all, so the same catalogue must work either way.
CENT = Decimal("0.01")


# ── Schemas ──────────────────────────────────────────────────────

class ProductIn(BaseModel):
    """Editing an existing product. Note what is NOT here: `tenant_id`.

    A product's company is fixed after creation, the same rule invoices follow.
    It cannot move: its sale lines are already attached to receipts issued in one
    company's name, and re-badging the product would make those receipts point at
    a price list belonging to someone else. Because the schema forbids extras,
    sending `tenant_id` to PUT fails loudly instead of being ignored — which is
    the whole reason the create payload is a separate class below.
    """

    model_config = ConfigDict(extra="forbid")
    name: str
    category: Optional[str] = None
    price: Decimal
    active: bool = True
    #: Quick key on the dashboard till widget (D126).
    is_favourite: bool = False

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required")
        return v

    @field_validator("category")
    @classmethod
    def _blank_category_is_none(cls, v: Optional[str]) -> Optional[str]:
        # "" and "   " must not become a category of their own — they would show
        # up as an unnamed filter chip that matches nothing useful.
        return (v or "").strip() or None

    @field_validator("price")
    @classmethod
    def _price_sane(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("Price must be greater than zero")
        return v.quantize(CENT)


class ProductCreate(ProductIn):
    """Creating a product — the one moment its company is chosen.

    the operator’s feedback round, 2026-07-28: "wenn ich ein Produkt hinzufüge, soll es
    automatisch fragen, für welchen Tenant es verfügbar sein soll." Before this,
    a product silently landed in whatever company happened to be active, so
    stocking tenant B's bar meant switching companies first and remembering to
    switch back.

    Omitted means the active company, so nothing that already worked changes.
    """

    tenant_id: Optional[int] = None


class ProductOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    name: str
    category: Optional[str]
    price: Decimal
    active: bool
    is_favourite: bool
    image_url: Optional[str]
    #: Whether this product has ever been sold. Drives the UI: a sold product can
    #: only be deactivated, never deleted, because its receipts point at it.
    was_sold: bool
    created_at: datetime
    updated_at: datetime


class CartLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int
    quantity: Decimal = Decimal("1")

    @field_validator("quantity")
    @classmethod
    def _positive(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("Quantity must be greater than zero")
        return v


class SaleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_method: str = "cash"
    note: Optional[str] = None
    lines: list[CartLineIn]

    @field_validator("lines")
    @classmethod
    def _not_empty(cls, v: list[CartLineIn]) -> list[CartLineIn]:
        if not v:
            raise ValueError("A sale needs at least one line")
        return v


class VoidIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = None


class SaleBooksIn(BaseModel):
    """`printed`: the receipt went to the printer. `record` / `internal`: what
    a person says the sale was, and that wins over any receipt."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["printed", "record", "internal"]


class SaleLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    product_id: int
    description: str
    category: Optional[str]
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal
    sort_order: int


class SaleDeliveryOut(BaseModel):
    """Did the guest get their receipt? Three facts, kept apart (Session 16-B).

    They must not be flattened into one "delivered" flag, because the system does
    not know that. It knows the receipt was made AVAILABLE (issued), whether
    somebody OPENED it (retrieved), and whether staff PUSHED it out from their own
    device (sent). A guest who ignores the QR code leaves no retrieval, and the
    honest word for that state is "not collected", not "not delivered".
    """

    model_config = ConfigDict(extra="forbid")
    link_count: int
    issued_at: Optional[datetime]
    retrieved_count: int
    first_retrieved_at: Optional[datetime]
    last_retrieved_at: Optional[datetime]
    sent_at: Optional[datetime]


class ReceiptLinkOut(BaseModel):
    """A freshly minted link. `url` carries the PLAINTEXT token and is returned
    exactly once — it is not recoverable afterwards, only replaceable."""

    model_config = ConfigDict(extra="forbid")
    link_id: int
    url: str
    issued_at: datetime
    delivery: SaleDeliveryOut


class RemotePaymentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str  # "lightning" | "onchain"
    id: str
    status: str


class SaleOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    receipt_number: str
    seller_user_id: Optional[int]
    seller_name: Optional[str]
    sold_at: datetime
    payment_method: str
    payment_label: str
    payment_status: str
    payment_reference: Optional[str]
    paid_at: Optional[datetime]
    currency: str
    subtotal_amount: Decimal
    vat_amount: Decimal
    total_amount: Decimal
    #: GS-BTC: already taken off total_amount; lines keep shelf prices.
    discount_amount: Decimal = Decimal("0.00")
    discount_percent: Optional[Decimal] = None
    voided_at: Optional[datetime]
    void_reason: Optional[str]
    note: Optional[str]
    lines: list[SaleLineOut]
    delivery: SaleDeliveryOut
    #: FIN-PL-1: set = this sale counts (services/sale_books.py). Without it,
    #: `recorded_via` says why not: internal, before_rule, or NULL for a sale
    #: nobody has decided on.
    recorded_at: Optional[datetime] = None
    recorded_via: Optional[str] = None
    #: Settles-later methods only (POS-BTC-1); None for cash. `payment_stage`
    #: is what the till says ("confirming", "expired", …), `payment_flag` why a
    #: person should look (paid after cancel, partial payment to refund, …).
    payment_stage: Optional[str] = None
    payment_flag: Optional[str] = None
    payment_released_at: Optional[datetime] = None
    #: POS-BTC-2: what BTCPay saw arrive (txid-vout / payment hash), and its
    #: own page for the invoice — the day-end's "open the transaction". The
    #: link needs a BTCPay login; see `btcpay.invoice_admin_url`.
    remote_payments: list[RemotePaymentOut] = []
    payment_link: Optional[str] = None


class SalePaymentOut(BaseModel):
    """What the till's payment screen needs, polled every two seconds.

    `seconds_left` is computed HERE rather than from `expires_at` in the
    browser: the Bitcoinize device is a de-Googled Android whose clock nobody
    sets, and a countdown that trusts it can show a guest "3 minutes" for an
    invoice that is already dead.
    """

    model_config = ConfigDict(extra="forbid")
    sale_id: int
    receipt_number: str
    payment_status: str
    stage: Optional[str]
    flag: Optional[str]
    remote_status: Optional[str]
    remote_additional_status: Optional[str]
    amount: Decimal
    currency: str
    amount_sats: Optional[int]
    payment_uri: Optional[str]
    bolt11: Optional[str]
    onchain_address: Optional[str]
    expires_at: Optional[datetime]
    seconds_left: Optional[int]
    released_at: Optional[datetime]
    cancelled_at: Optional[datetime]
    last_checked_at: Optional[datetime]
    last_error: Optional[str]
    can_cancel: bool
    can_release: bool
    voided_at: Optional[datetime]
    void_reason: Optional[str]
    #: POS-BTC-2: read a tapped Bolt Card now (NFC on beside the QR), and the
    #: one note the counter needs when it cannot (total above the card limit).
    card_ready: bool = False
    card_note: Optional[str] = None


class PaymentMethodOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    label: str
    available: bool
    unavailable_reason: Optional[str]
    #: False = listed, but the till does not offer it (POS-BTC-2: card).
    shown: bool
    #: GS-BTC: the discount this method gets (Bitcoin only), so the button can
    #: show the lower price before the sale exists. None = no discount.
    discount_percent: Optional[Decimal] = None


class JournalGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    count: int
    quantity: Optional[Decimal] = None
    total: Decimal


class JournalOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    date_from: date
    date_to: date
    currency: str
    sale_count: int
    #: Voided by a person (a mis-punch). Bitcoin sales the ERP gave up on are
    #: counted in `payment_failed_count` instead, so a short drawer and an
    #: expired invoice are not the same number.
    voided_count: int
    #: Bitcoin sales that expired, were cancelled at the till or never started.
    payment_failed_count: int = 0
    #: Bitcoin sales still waiting for BTCPay — not in any total yet.
    payment_pending_count: int = 0
    #: Paid, but not in the books and in no total: no receipt reached the guest
    #: and nobody recorded them. These wait for a decision.
    undecided_count: int = 0
    undecided_total: Decimal = Decimal("0.00")
    #: Set aside as internal use or a test, or from before the rule.
    internal_count: int = 0
    total_gross: Decimal
    total_vat: Decimal
    total_net: Decimal
    #: GS-BTC: Bitcoin discounts of the counted sales. The category rows come
    #: off the lines at shelf price, so categories − this = total_gross.
    total_discount: Decimal = Decimal("0.00")
    by_payment_method: list[JournalGroup]
    by_category: list[JournalGroup]
    by_seller: list[JournalGroup]
    by_day: list[JournalGroup]


# ── Helpers ──────────────────────────────────────────────────────

async def _active_tenant(session: AsyncSession, user: User, perms: Permissions) -> Tenant:
    """The company this till sells for.

    The active-tenant invariant (Session 12) guarantees `default_tenant_id` is a
    company the user may hold, but this checks anyway: POS is the first module a
    single-purpose account (`pos_operator`) ever opens, and if the invariant were
    ever broken this is where it would sell into the wrong company's books.
    """
    tenant_id = user.default_tenant_id
    if tenant_id is None or tenant_id not in perms.tenant_ids:
        raise HTTPException(400, "No active company selected for this account")
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(500, "Active company not found")
    return tenant


def _tenant_prefix(tenant: Tenant) -> str:
    return tenant.invoice_prefix or tenant.name[:1].upper()


async def _sold_product_ids(session: AsyncSession, product_ids: list[int]) -> set[int]:
    """Which of these products appear on any sale line (voided ones included).

    A voided sale still counts: its receipt was printed and handed over, so the
    product it names has to keep existing.
    """
    if not product_ids:
        return set()
    result = await session.exec(
        select(SaleLine.product_id).where(SaleLine.product_id.in_(product_ids)).distinct()
    )
    return set(result.all())


def _product_out(product: Product, was_sold: bool) -> ProductOut:
    return ProductOut(
        id=product.id,
        tenant_id=product.tenant_id,
        name=product.name,
        category=product.category,
        price=product.price,
        active=product.active,
        is_favourite=product.is_favourite,
        image_url=product_image_url(product.image_path),
        was_sold=was_sold,
        created_at=product.created_at,
        updated_at=product.updated_at,
    )


async def _get_product(session: AsyncSession, product_id: int, perms: Permissions) -> Product:
    """A product the caller may MANAGE — scoped to their companies, not to the
    active one.

    This is the direct consequence of letting the create form pick a company: a
    product you just created for tenant B while working in tenant A has to stay
    editable, or the feature would only be half there. Selling is NOT relaxed
    the same way — `create_sale` still refuses anything outside the active
    company, because a till belongs to one company at a time (D83).

    404 rather than 403 on a foreign company, so the id space cannot be walked.
    """
    product = await session.get(Product, product_id)
    if not product or product.tenant_id not in perms.tenant_ids:
        raise HTTPException(404, "Product not found")
    return product


def _resolve_tenant_filter(tenant: Optional[str], user: User) -> Optional[int]:
    """Maps ?tenant= to a filter (None = every company the caller may see).

    Same shape as Finance's selector: the catalogue defaults to the active
    company, and "all" makes the cross-company view an explicit request rather
    than a default. It decides the VIEW only — `tenant_scope` decides what the
    caller may see at all, and both clauses always run.
    """
    if tenant is None:
        return user.default_tenant_id
    if tenant == "all":
        return None
    if not tenant.isdigit():
        raise HTTPException(400, "tenant must be a tenant id or 'all'")
    return int(tenant)


def _resolve_period(
    date_from: Optional[date], date_to: Optional[date]
) -> tuple[date, date, datetime, datetime]:
    """The day-end window, defaulting to today and inclusive at both ends.

    Shared by the screen, the CSV and the ZIP archive on purpose. The three must
    never be able to disagree about which sales belong to a period — a disagreement
    would only ever surface in front of the accountant.

    Days are BUSINESS days (extra round, 2026-07-29). `sold_at` is stored naive
    UTC, so the bounds are translated from local midnight rather than compared
    against it: a sale rung up at 00:30 at the bar belongs to that night's
    day-end, and comparing against UTC midnight filed it under the next one.
    """
    date_from = date_from or business_today()
    date_to = date_to or date_from
    if date_to < date_from:
        raise HTTPException(400, "'to' must not be before 'from'")
    start, end = business_day_bounds(date_from, date_to)
    return date_from, date_to, start, end


async def _sales_in_period(
    session: AsyncSession, tenant: Tenant, perms: Permissions, start: datetime, end: datetime
) -> list[Sale]:
    result = await session.exec(
        select(Sale)
        .where(tenant_scope(Sale, perms))
        .where(Sale.tenant_id == tenant.id)
        .where(Sale.sold_at >= start)
        .where(Sale.sold_at < end)
        .order_by(Sale.sold_at, Sale.id)
    )
    return result.all()


async def _lines_by_sale(session: AsyncSession, sales: list[Sale]) -> dict[int, list[SaleLine]]:
    if not sales:
        return {}
    result = await session.exec(
        select(SaleLine)
        .where(SaleLine.sale_id.in_([s.id for s in sales]))
        .order_by(SaleLine.sale_id, SaleLine.sort_order)
    )
    grouped: dict[int, list[SaleLine]] = {}
    for line in result.all():
        grouped.setdefault(line.sale_id, []).append(line)
    return grouped


async def _get_sale(
    session: AsyncSession, sale_id: int, perms: Permissions, user: User
) -> Sale:
    sale = await session.get(Sale, sale_id)
    if (
        not sale
        or sale.tenant_id != user.default_tenant_id
        or sale.tenant_id not in perms.tenant_ids
    ):
        raise HTTPException(404, "Sale not found")
    return sale


def _compute_totals(
    lines: list[tuple[Product, Decimal]], vat_rate: Optional[Decimal]
) -> tuple[Decimal, Decimal, Decimal, list[Decimal]]:
    """Shelf prices in, (net, vat, gross, line totals) out.

    The inverse of the invoice calculation, and that is the whole subtlety: an
    invoice adds VAT to a net figure, while a till backs it out of the price on
    the shelf. Both end up with `subtotal + vat == total`, so the receipt and the
    invoice can be read the same way, but only one of them can be built by
    multiplying.

    Quantised per line first, then summed, so the printed lines always add up to
    the printed total — summing raw products can drift by a cent.
    """
    line_totals = [(p.price * qty).quantize(CENT) for p, qty in lines]
    gross = sum(line_totals, Decimal("0.00"))
    vat = (
        (gross - (gross / (Decimal("1") + vat_rate))).quantize(CENT)
        if vat_rate is not None else Decimal("0.00")
    )
    net = gross - vat
    return net, vat, gross, line_totals


async def _seller_names(session: AsyncSession, user_ids: set[int]) -> dict[int, str]:
    ids = {uid for uid in user_ids if uid is not None}
    if not ids:
        return {}
    result = await session.exec(select(User.id, User.name).where(User.id.in_(ids)))
    return {uid: name for uid, name in result.all()}


def _payment_label(code: str) -> str:
    method = pos_payments.get(code)
    return method.label if method else code


def _delivery_out(summary: receipt_links.DeliverySummary) -> SaleDeliveryOut:
    return SaleDeliveryOut(
        link_count=summary.link_count,
        issued_at=summary.issued_at,
        retrieved_count=summary.retrieved_count,
        first_retrieved_at=summary.first_retrieved_at,
        last_retrieved_at=summary.last_retrieved_at,
        sent_at=summary.sent_at,
    )


async def _sale_out(
    session: AsyncSession,
    sale: Sale,
    seller_name: Optional[str] = None,
    delivery: Optional[receipt_links.DeliverySummary] = None,
    payments: Optional[dict[int, SalePayment]] = None,
) -> SaleOut:
    result = await session.exec(
        select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.sort_order)
    )
    lines = result.all()
    if seller_name is None and sale.seller_user_id:
        seller_name = (await _seller_names(session, {sale.seller_user_id})).get(sale.seller_user_id)
    if delivery is None:
        # Callers rendering a LIST pass this in from one batched query — see
        # list_sales. Fetching here is the single-sale path.
        by_sale = await receipt_links.links_for_sales(session, [sale.id])
        delivery = receipt_links.summarise(by_sale.get(sale.id, []))
    # Same shape for the payment row: a list passes what it batch-loaded, and a
    # sale missing from that dict is a cash sale that has none.
    if payments is None:
        payment = await pos_bitcoin.load_payment(session, sale.id)
    else:
        payment = payments.get(sale.id)
    return SaleOut(
        id=sale.id,
        tenant_id=sale.tenant_id,
        receipt_number=sale.receipt_number,
        seller_user_id=sale.seller_user_id,
        seller_name=seller_name,
        sold_at=sale.sold_at,
        payment_method=sale.payment_method,
        payment_label=_payment_label(sale.payment_method),
        payment_status=sale.payment_status,
        payment_reference=sale.payment_reference,
        paid_at=sale.paid_at,
        currency=sale.currency,
        subtotal_amount=sale.subtotal_amount,
        vat_amount=sale.vat_amount,
        total_amount=sale.total_amount,
        discount_amount=sale.discount_amount,
        discount_percent=sale.discount_percent,
        voided_at=sale.voided_at,
        void_reason=sale.void_reason,
        note=sale.note,
        lines=[
            SaleLineOut(
                id=li.id,
                product_id=li.product_id,
                description=li.description,
                category=li.category,
                quantity=li.quantity,
                unit_price=li.unit_price,
                line_total=li.line_total,
                sort_order=li.sort_order,
            )
            for li in lines
        ],
        delivery=_delivery_out(delivery),
        recorded_at=sale.recorded_at,
        recorded_via=sale.recorded_via,
        payment_stage=pos_bitcoin.stage_of(sale, payment),
        payment_flag=payment.flag if payment else None,
        payment_released_at=payment.released_at if payment else None,
        remote_payments=[RemotePaymentOut(**p) for p in _remote_payments(payment)],
        payment_link=btcpay.invoice_admin_url(payment.invoice_id) if payment else None,
    )


def _remote_payments(payment: Optional[SalePayment]) -> list[dict[str, str]]:
    """The stored list, minus anything that is not the shape we wrote — a
    JSONB column takes whatever someone puts in it by hand."""
    if payment is None or not isinstance(payment.remote_payments, list):
        return []
    return [
        {"method": str(p.get("method", "")), "id": str(p["id"]), "status": str(p.get("status", ""))}
        for p in payment.remote_payments
        if isinstance(p, dict) and p.get("id")
    ]


def _payment_out(sale: Sale, payment: SalePayment) -> SalePaymentOut:
    now = datetime.utcnow()
    stage = pos_bitcoin.stage_of(sale, payment)
    card_ready, card_note = pos_bitcoin.card_offer(sale, payment)
    seconds_left = None
    if payment.expires_at is not None and sale.payment_status == PAYMENT_PENDING:
        seconds_left = max(0, int((payment.expires_at - now).total_seconds()))
    return SalePaymentOut(
        sale_id=sale.id,
        receipt_number=sale.receipt_number,
        payment_status=sale.payment_status,
        stage=stage,
        flag=payment.flag,
        remote_status=payment.remote_status,
        remote_additional_status=payment.remote_additional_status,
        amount=sale.total_amount,
        currency=sale.currency,
        amount_sats=payment.amount_sats,
        payment_uri=payment.payment_uri,
        bolt11=payment.bolt11,
        onchain_address=payment.onchain_address,
        expires_at=payment.expires_at,
        seconds_left=seconds_left,
        released_at=payment.released_at,
        cancelled_at=payment.cancelled_at,
        last_checked_at=payment.last_checked_at,
        last_error=payment.last_error,
        can_cancel=stage in (pos_bitcoin.STAGE_AWAITING, pos_bitcoin.STAGE_PARTIAL),
        can_release=stage == pos_bitcoin.STAGE_CONFIRMING and payment.released_at is None,
        voided_at=sale.voided_at,
        void_reason=sale.void_reason,
        card_ready=card_ready,
        card_note=card_note,
    )


# ── Catalogue ────────────────────────────────────────────────────

@router.get("/products", response_model=list[ProductOut])
async def list_products(
    search: Optional[str] = None,
    category: Optional[str] = None,
    active: Optional[bool] = Query(None, description="Omit for the full catalogue"),
    favourites: Optional[bool] = Query(None, description="Only the quick keys"),
    tenant: Optional[str] = Query(None, description="Company id, or 'all'. Default: active company"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The price list. Defaults to the active company; `?tenant=all` shows every
    company the caller holds, which is what makes a product created for the other
    company findable again without switching first."""
    tenant_filter = _resolve_tenant_filter(tenant, user)
    query = select(Product).where(tenant_scope(Product, perms))
    if tenant_filter is not None:
        query = query.where(Product.tenant_id == tenant_filter)
    if active is not None:
        query = query.where(Product.active == active)
    if favourites is not None:
        query = query.where(Product.is_favourite == favourites)
    if category:
        query = query.where(Product.category == category)
    if search:
        query = query.where(Product.name.ilike(f"%{search}%"))
    # Category first, then name: the sell grid is read the way the shelf is
    # arranged, and an alphabetical mix of beers and crisps is not that.
    result = await session.exec(query.order_by(Product.category, Product.name))
    products = result.all()

    sold = await _sold_product_ids(session, [p.id for p in products])
    return [_product_out(p, p.id in sold) for p in products]


@router.get("/categories", response_model=list[str])
async def list_categories(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """What the catalogue already uses — the suggestions behind the free-text
    category field. Free text with suggestions beats an enum here: a resort bar
    invents a category mid-season, and nobody should need a migration for it.

    Scoped to the caller's companies rather than the active one, because the
    create form can now target either: typing "Bar" for tenant B should offer the
    same word tenant A already uses, or the two drift apart by a capital letter.
    """
    result = await session.exec(
        select(Product.category)
        .where(tenant_scope(Product, perms))
        .where(Product.category.is_not(None))
        .distinct()
        .order_by(Product.category)
    )
    return list(result.all())


@router.post("/products", response_model=ProductOut, status_code=201)
async def create_product(
    payload: ProductCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Create a product for a chosen company (the operator’s feedback round).

    The company is asked for here and never again — it is fixed afterwards, like
    an invoice's. Omitting it keeps the old behaviour (active company).
    """
    if payload.tenant_id is None:
        tenant = await _active_tenant(session, user, perms)
    else:
        # 403, not 404: the caller named a company explicitly, so "it does not
        # exist" would be a lie, and there is nothing to enumerate — the picker
        # is filled from the companies they already hold.
        if payload.tenant_id not in perms.tenant_ids:
            raise HTTPException(403, "You do not have access to that company")
        tenant = await session.get(Tenant, payload.tenant_id)
        if tenant is None:
            raise HTTPException(404, "Company not found")

    product = Product(
        tenant_id=tenant.id,
        name=payload.name,
        category=payload.category,
        price=payload.price,
        active=payload.active,
        is_favourite=payload.is_favourite,
        created_by_user_id=user.id,
    )
    session.add(product)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, f"A product named '{payload.name}' already exists")
    await session.refresh(product)
    return _product_out(product, was_sold=False)


@router.get("/products/{product_id}", response_model=ProductOut)
async def get_product(
    product_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    product = await _get_product(session, product_id, perms)
    sold = await _sold_product_ids(session, [product.id])
    return _product_out(product, product.id in sold)


@router.put("/products/{product_id}", response_model=ProductOut)
async def update_product(
    product_id: int,
    payload: ProductIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Editing a product does NOT touch what was already sold.

    Every figure on a receipt is copied onto its sale line at the moment of sale,
    so a price change here applies from the next sale onwards and old receipts
    re-render unchanged. That is the one behaviour this module guarantees hardest
    and the one a test pins down.
    """
    product = await _get_product(session, product_id, perms)
    product.name = payload.name
    product.category = payload.category
    product.price = payload.price
    product.active = payload.active
    product.is_favourite = payload.is_favourite
    product.updated_at = datetime.utcnow()
    session.add(product)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, f"A product named '{payload.name}' already exists")
    await session.refresh(product)
    sold = await _sold_product_ids(session, [product.id])
    return _product_out(product, product.id in sold)


@router.delete("/products/{product_id}", status_code=204)
async def delete_product(
    product_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    product = await _get_product(session, product_id, perms)
    if await _sold_product_ids(session, [product.id]):
        raise HTTPException(
            409,
            "This product has been sold and cannot be deleted — deactivate it instead "
            "so past receipts stay intact.",
        )
    delete_product_image(product.image_path)
    await session.delete(product)
    await session.commit()
    return Response(status_code=204)


@router.post("/products/{product_id}/image", response_model=ProductOut)
async def upload_product_image(
    product_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    product = await _get_product(session, product_id, perms)
    product.image_path = await save_product_image(product.id, file, product.image_path)
    product.updated_at = datetime.utcnow()
    session.add(product)
    await session.commit()
    await session.refresh(product)
    sold = await _sold_product_ids(session, [product.id])
    return _product_out(product, product.id in sold)


@router.delete("/products/{product_id}/image", response_model=ProductOut)
async def remove_product_image(
    product_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    product = await _get_product(session, product_id, perms)
    delete_product_image(product.image_path)
    product.image_path = None
    product.updated_at = datetime.utcnow()
    session.add(product)
    await session.commit()
    await session.refresh(product)
    sold = await _sold_product_ids(session, [product.id])
    return _product_out(product, product.id in sold)


# ── Payment methods ──────────────────────────────────────────────

@router.get("/payment-methods", response_model=list[PaymentMethodOut])
async def list_payment_methods(session: AsyncSession = Depends(get_session)):
    """All methods, including the ones with no device behind them yet (D84).

    Listing an unavailable method rather than hiding it is the point: the till
    shows Bitcoin greyed out with the reason, so the plan is visible and the
    registry, the enum and the UI cannot drift apart. Card is listed with
    `shown: false` since POS-BTC-2 — the operator wanted two buttons at the till.

    For Bitcoin this also asks BTCPay whether it answers (cached briefly, see
    `pos_bitcoin.reachability`). Greying it out HERE is what keeps a receipt
    number from being spent on every attempt while BTCPay is down: the seller
    sees "not reachable, take cash" before ringing up, not after.
    """
    percent = await bitcoin_pricing.discount_percent(session)
    out = []
    for m in pos_payments.all_methods():
        available, reason = m.available, m.unavailable_reason
        if available and m.code == "bitcoin":
            problem = await pos_bitcoin.reachability()
            if problem:
                available, reason = False, problem
        out.append(PaymentMethodOut(
            code=m.code, label=m.label, available=available, unavailable_reason=reason,
            shown=m.shown,
            discount_percent=(percent if m.code == "bitcoin" and percent > 0 else None),
        ))
    return out


# ── Selling ──────────────────────────────────────────────────────

@router.post("/sales", response_model=SaleOut, status_code=201)
async def create_sale(
    payload: SaleIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    tenant = await _active_tenant(session, user, perms)

    if payload.payment_method not in PAYMENT_METHODS:
        raise HTTPException(400, f"Unknown payment method '{payload.payment_method}'")

    # Resolve the basket against the catalogue. Quantities are merged per product
    # so tapping the same tile five times prints one line reading 5x, not five
    # identical lines the guest has to add up.
    merged: dict[int, Decimal] = {}
    order: list[int] = []
    for line in payload.lines:
        if line.product_id not in merged:
            order.append(line.product_id)
            merged[line.product_id] = Decimal("0")
        merged[line.product_id] += line.quantity

    resolved: list[tuple[Product, Decimal]] = []
    for product_id in order:
        product = await session.get(Product, product_id)
        if not product or product.tenant_id != tenant.id:
            raise HTTPException(404, f"Product {product_id} not found")
        if not product.active:
            raise HTTPException(400, f"'{product.name}' is deactivated and cannot be sold")
        resolved.append((product, merged[product_id]))

    # NI-4: the company's rate (its own or its jurisdiction's), stored on the
    # sale so a reprinted receipt names the rate of its day.
    vat_rate = jurisdictions.effective_vat_rate(tenant) if tenant.vat_enabled else None
    if tenant.vat_enabled and vat_rate is None:
        raise HTTPException(
            409, "This company is VAT registered but has no VAT rate. Set one in Company settings."
        )
    net, vat, gross, line_totals = _compute_totals(resolved, vat_rate)
    # GS-BTC: Bitcoin is always cheaper by the instance's percentage
    # (bitcoin_pricing). The lines keep their shelf prices; the discount is
    # its own receipt line, and VAT is backed out of what is actually paid.
    discount, discount_percent = Decimal("0.00"), None
    if payload.payment_method == "bitcoin":
        quote = await bitcoin_pricing.price_for(session, gross)
        if quote.has_discount:
            discount, discount_percent = quote.discount, quote.percent
            gross = quote.amount
            vat = (
                (gross - (gross / (Decimal("1") + vat_rate))).quantize(CENT)
                if vat_rate is not None else Decimal("0.00")
            )
            net = gross - vat
    # NI-2 b2: the till sells in its company's currency. Read before the
    # retry loop below, whose rollback would expire `tenant`.
    currency = regional.effective_currency(tenant)

    # The method decides the outcome, the endpoint only records it (D84). A
    # method that settles later (Bitcoin) gets the sale first — its receipt
    # number is what the other end files the payment under — so it is written
    # as pending here and opened below, after the lines exist. POS-BTC-1.
    method = pos_payments.get(payload.payment_method)
    if method.settles_later:
        # Checked BEFORE the sale is written: refusing here costs no number.
        if not method.available:
            raise HTTPException(400, method.unavailable_reason)
        outcome = pos_payments.PaymentOutcome(status=PAYMENT_PENDING)
    else:
        try:
            outcome = pos_payments.charge(
                payload.payment_method, amount=gross, currency=currency
            )
        except pos_payments.PaymentMethodUnavailable as exc:
            raise HTTPException(400, str(exc))

    # Snapshot everything onto the sale and its lines. Nothing on a receipt is
    # ever read back through product_id.
    prefix = _tenant_prefix(tenant)
    for attempt in range(5):
        sale = Sale(
            tenant_id=tenant.id,
            receipt_number=await next_receipt_number(session, prefix),
            seller_user_id=user.id,
            payment_method=payload.payment_method,
            payment_status=outcome.status,
            payment_reference=outcome.reference,
            paid_at=outcome.settled_at,
            subtotal_amount=net,
            vat_amount=vat,
            vat_rate=vat_rate,
            total_amount=gross,
            discount_amount=discount,
            discount_percent=discount_percent,
            currency=currency,
            note=payload.note,
        )
        session.add(sale)
        try:
            await session.commit()
            break
        except IntegrityError:
            # Two tills drew the same number. Roll back and read again — the
            # other sale is committed by now, so the next attempt sees it.
            await session.rollback()
            if attempt == 4:
                raise HTTPException(500, "Could not allocate a receipt number")
    await session.refresh(sale)

    for idx, ((product, qty), line_total) in enumerate(zip(resolved, line_totals)):
        session.add(
            SaleLine(
                sale_id=sale.id,
                product_id=product.id,
                description=product.name,
                category=product.category,
                quantity=qty,
                unit_price=product.price,
                line_total=line_total,
                sort_order=idx,
            )
        )
    await session.commit()

    if method.settles_later:
        try:
            await method.open(session, sale)
        except pos_payments.PaymentRequestFailed as exc:
            # `open` has already failed and voided the sale with the reason;
            # the number is spent, nothing counts. 502: the fault is upstream.
            raise HTTPException(502, str(exc))
        await session.refresh(sale)

    return await _sale_out(session, sale, seller_name=user.name)


@router.get("/sales", response_model=list[SaleOut])
async def list_sales(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    limit: int = Query(50, le=200),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    query = (
        select(Sale)
        .where(tenant_scope(Sale, perms))
        .where(Sale.tenant_id == user.default_tenant_id)
    )
    # Business days, same translation as the day-end window — see
    # business_day_bounds. A list and a day-end that disagree about which sales
    # belong to the 28th is exactly the discrepancy nobody wants to explain.
    if date_from or date_to:
        start, end = business_day_bounds(date_from or date_to, date_to or date_from)
        if date_from:
            query = query.where(Sale.sold_at >= start)
        if date_to:
            query = query.where(Sale.sold_at < end)
    result = await session.exec(query.order_by(Sale.sold_at.desc(), Sale.id.desc()).limit(limit))
    sales = result.all()

    names = await _seller_names(session, {s.seller_user_id for s in sales})
    # One query for the whole page rather than one per row: the day-end list
    # shows delivery status on every line.
    by_sale = await receipt_links.links_for_sales(session, [s.id for s in sales])
    payments = await pos_bitcoin.payments_for_sales(session, [s.id for s in sales])
    return [
        await _sale_out(
            session,
            s,
            names.get(s.seller_user_id),
            receipt_links.summarise(by_sale.get(s.id, [])),
            payments,
        )
        for s in sales
    ]


@router.get("/sales/{sale_id}", response_model=SaleOut)
async def get_sale(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    sale = await _get_sale(session, sale_id, perms, user)
    return await _sale_out(session, sale)


@router.post("/sales/{sale_id}/void", response_model=SaleOut)
async def void_sale(
    sale_id: int,
    payload: VoidIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Cancel a mis-punched sale. The row stays, the money stops counting.

    Not a delete: the receipt number was already handed over, and a gap in the
    day's sequence is the one thing nobody can explain at closing time. Anyone
    who may operate the till may void — a seller who charged for the wrong drink
    has to fix it in front of the guest, not wait for an admin. The trade is
    recorded rather than prevented: who voided and why is stored and shows in the
    day-end list, which is what makes the shortcut safe to grant.
    """
    sale = await _get_sale(session, sale_id, perms, user)
    if sale.voided_at:
        raise HTTPException(409, "This sale is already voided")
    if sale.payment_status == PAYMENT_PENDING and await pos_bitcoin.load_payment(session, sale.id):
        # An open Bitcoin payment is cancelled, not merely voided: the same
        # refresh-first check as the till's Cancel, so a payment that arrived a
        # second ago is not thrown away from the day-end list (D2).
        await _cancel_payment(session, sale.id, user)
        await session.refresh(sale)
        return await _sale_out(session, sale)
    sale.voided_at = datetime.utcnow()
    sale.void_reason = (payload.reason or "").strip() or None
    sale.voided_by_user_id = user.id
    session.add(sale)
    await session.commit()
    await session.refresh(sale)
    return await _sale_out(session, sale)


@router.get("/sales/{sale_id}/receipt")
async def get_receipt_pdf(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    sale = await _get_sale(session, sale_id, perms, user)
    tenant = await session.get(Tenant, sale.tenant_id)
    result = await session.exec(
        select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.sort_order)
    )
    lines = result.all()
    names = await _seller_names(session, {sale.seller_user_id})

    pdf_bytes = render_receipt_pdf(
        sale=sale,
        lines=lines,
        tenant=tenant,
        seller_name=names.get(sale.seller_user_id),
        payment_label=_payment_label(sale.payment_method),
        vat_rate_label=jurisdictions.stored_vat_rate_label(sale.vat_rate, tenant),
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{sale.receipt_number}.pdf"'},
    )


@router.put("/sales/{sale_id}/books", response_model=SaleOut)
async def set_sale_books(
    sale_id: int,
    payload: SaleBooksIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Say whether a sale was real. Only real ones count (FIN-PL-1).

    Anyone who may operate the till may, for the reason voiding is open to
    them: the person at the counter is the one who knows.
    """
    sale = await _get_sale(session, sale_id, perms, user)
    if payload.action == "printed":
        sale_books.receipt_reached_guest(sale, sale_books.VIA_PRINTED)
    elif sale.voided_at:
        raise HTTPException(409, "This sale is voided, so it does not count either way")
    else:
        sale_books.decide(sale, payload.action == "record")
    session.add(sale)
    await session.commit()
    await session.refresh(sale)
    return await _sale_out(session, sale)


# ── Settling later: the Bitcoin payment screen (POS-BTC-1) ───────

async def _payment_or_404(session: AsyncSession, sale: Sale) -> SalePayment:
    payment = await pos_bitcoin.load_payment(session, sale.id)
    if payment is None:
        raise HTTPException(404, "This sale has no payment to follow")
    return payment


async def _cancel_payment(session: AsyncSession, sale_id: int, user: User) -> tuple[Sale, SalePayment]:
    try:
        return await pos_bitcoin.cancel(session, sale_id, user)
    except pos_bitcoin.PaymentActionRefused as exc:
        raise HTTPException(409, str(exc))


@router.get("/sales/{sale_id}/payment", response_model=SalePaymentOut)
async def get_sale_payment(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The payment screen's poll. Asks BTCPay itself before answering.

    Server-side on purpose: the browser only ever READS a status from here, it
    never reports one. A till that believed the page saying "paid" would be a
    till anyone with dev tools could settle.
    """
    sale = await _get_sale(session, sale_id, perms, user)
    await _payment_or_404(session, sale)
    sale, payment = await pos_bitcoin.refresh(session, sale.id)
    return _payment_out(sale, payment)


@router.post("/sales/{sale_id}/payment/cancel", response_model=SalePaymentOut)
async def cancel_sale_payment(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """"Cancel" on the payment screen (D2). Voids the sale at once so the till
    is free; the invoice stays payable at BTCPay until it expires, and if the
    money comes anyway the sale is reinstated and flagged."""
    sale = await _get_sale(session, sale_id, perms, user)
    await _payment_or_404(session, sale)
    sale, payment = await _cancel_payment(session, sale.id, user)
    return _payment_out(sale, payment)


@router.post("/sales/{sale_id}/payment/release", response_model=SalePaymentOut)
async def release_sale_payment(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """"Hand over, confirm later" (D3). Only once BTCPay has seen the payment;
    records who decided. The sale counts when BTCPay settles it, not now."""
    sale = await _get_sale(session, sale_id, perms, user)
    await _payment_or_404(session, sale)
    try:
        sale, payment = await pos_bitcoin.release(session, sale.id, user)
    except pos_bitcoin.PaymentActionRefused as exc:
        raise HTTPException(409, str(exc))
    return _payment_out(sale, payment)


class BoltCardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The NFC record exactly as read: `lnurlw://…` (or https). 2 KB is far
    #: above any real card and keeps a junk record from becoming a big request.
    link: str = Field(min_length=1, max_length=2048)


@router.post("/sales/{sale_id}/payment/boltcard", response_model=SalePaymentOut)
async def pay_sale_with_boltcard(
    sale_id: int,
    payload: BoltCardIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """A guest tapped a Bolt Card on the payment screen (POS-BTC-2).

    The backend, not the browser, calls the card's issuer: the issuer's URL is
    chosen by whoever made the card, and only here can it be held to https,
    public addresses and a pinned IP (services/boltcard.py). 409 with the
    reason in plain words when the card is declined or not possible; the till
    shows it and the QR stays up.
    """
    sale = await _get_sale(session, sale_id, perms, user)
    await _payment_or_404(session, sale)
    try:
        sale, payment = await pos_bitcoin.pay_with_card(session, sale.id, payload.link)
    except pos_bitcoin.PaymentActionRefused as exc:
        raise HTTPException(409, str(exc))
    return _payment_out(sale, payment)


# ── Handing the receipt to the guest (Session 16-B) ──────────────

@router.post("/sales/{sale_id}/receipt-link", response_model=ReceiptLinkOut, status_code=201)
async def issue_receipt_link(
    sale_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Mint the link behind the QR code on the till screen.

    Called automatically the moment a sale goes through (D93) and again from the
    day-end list when somebody needs the code a second time. Minting again is
    deliberately harmless: it does not disturb a link already handed out, because
    the plaintext of the earlier one cannot be recovered and killing it would
    break the bookmark of a guest who already scanned.

    This is a separate step from `create_sale` on purpose. It keeps the tested
    sale path untouched, it makes "issued" a fact of its own rather than a side
    effect of selling, and it means a sale from before this feature existed works
    through exactly the same route as a new one.
    """
    sale = await _get_sale(session, sale_id, perms, user)
    link, raw = await receipt_links.mint(session, sale_id=sale.id, user_id=user.id)
    by_sale = await receipt_links.links_for_sales(session, [sale.id])
    return ReceiptLinkOut(
        link_id=link.id,
        url=receipt_links.public_url(raw),
        issued_at=link.issued_at,
        delivery=_delivery_out(receipt_links.summarise(by_sale.get(sale.id, []))),
    )


@router.post("/receipt-links/{link_id}/sent", response_model=SaleDeliveryOut)
async def record_receipt_sent(
    link_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Record that staff pushed this receipt out from their own device.

    the operator’s second delivery route, and the one that quietly solves what no web
    API can: "wir bieten auch ein weiterleiten per whatsapp oder airdrop von
    unseren geräten". The web app never sends anything — it hands the URL to the
    operating system's share sheet, which does AirDrop and WhatsApp natively. The
    browser tells us the share completed but never which target was picked, so
    the channel is recorded as a device share and not as a guess.
    """
    link = await session.get(ReceiptLink, link_id)
    if link is None:
        raise HTTPException(404, "Receipt link not found")
    # Scope through the SALE — the link itself carries no tenant, and a link id
    # is guessable. 404 rather than 403, as everywhere else in this module.
    sale = await _get_sale(session, link.sale_id, perms, user)
    if sale_books.receipt_reached_guest(sale, sale_books.VIA_SHARED):
        session.add(sale)
    await receipt_links.record_sent(session, link)
    by_sale = await receipt_links.links_for_sales(session, [link.sale_id])
    return _delivery_out(receipt_links.summarise(by_sale.get(link.sale_id, [])))


# ── Day-end ──────────────────────────────────────────────────────

@router.get("/journal", response_model=JournalOut)
async def journal(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """What went over the counter, ready to count against the drawer (D85).

    Defaults to today, because the question this answers is almost always "does
    the cash in the till match?". Voided sales are counted separately and
    excluded from every total — they are visible precisely so a drawer that is
    short has somewhere to look.
    """
    tenant = await _active_tenant(session, user, perms)
    date_from, date_to, start, end = _resolve_period(date_from, date_to)
    sales = await _sales_in_period(session, tenant, perms, start, end)
    # Only real sales are takings (services/sale_books.py). The others are
    # named next to them, because their cash may still be in the drawer.
    paid = [s for s in sales if sale_books.is_paid(s)]
    counted = [s for s in paid if sale_books.counts(s)]
    undecided = [s for s in paid if s.recorded_at is None and s.recorded_via is None]
    # A person's void and the ERP giving up on a Bitcoin invoice are different
    # questions at closing time — "why is the drawer short?" against "did that
    # guest ever pay?" — so they are counted apart (POS-BTC-1).
    voided = [s for s in sales if s.voided_at is not None and s.payment_status != PAYMENT_FAILED]
    payment_failed = [s for s in sales if s.payment_status == PAYMENT_FAILED]
    payment_pending = [s for s in sales if s.voided_at is None and s.payment_status == PAYMENT_PENDING]

    by_method: dict[str, list[Sale]] = {}
    by_seller: dict[Optional[int], list[Sale]] = {}
    by_day: dict[date, list[Sale]] = {}
    for sale in counted:
        by_method.setdefault(sale.payment_method, []).append(sale)
        by_seller.setdefault(sale.seller_user_id, []).append(sale)
        by_day.setdefault(business_date(sale.sold_at), []).append(sale)

    names = await _seller_names(session, set(by_seller.keys()))

    # Categories come off the LINES, and off their snapshot rather than the
    # product's current category — recategorising a beer must not rewrite last
    # month's day-end, for the same reason a price change must not.
    category_rows: dict[str, tuple[int, Decimal, Decimal]] = {}
    counted_ids = [s.id for s in counted]
    if counted_ids:
        line_result = await session.exec(
            select(SaleLine).where(SaleLine.sale_id.in_(counted_ids))
        )
        for line in line_result.all():
            key = line.category or "Uncategorised"
            count, qty, total = category_rows.get(key, (0, Decimal("0"), Decimal("0.00")))
            category_rows[key] = (count + 1, qty + line.quantity, total + line.line_total)

    def _sum(rows: list[Sale], attr: str = "total_amount") -> Decimal:
        return sum((getattr(r, attr) for r in rows), Decimal("0.00"))

    return JournalOut(
        tenant_id=tenant.id,
        date_from=date_from,
        date_to=date_to,
        currency=regional.effective_currency(tenant),
        sale_count=len(counted),
        voided_count=len(voided),
        payment_failed_count=len(payment_failed),
        payment_pending_count=len(payment_pending),
        undecided_count=len(undecided),
        undecided_total=_sum(undecided),
        internal_count=len(paid) - len(counted) - len(undecided),
        total_gross=_sum(counted),
        total_vat=_sum(counted, "vat_amount"),
        total_net=_sum(counted, "subtotal_amount"),
        total_discount=_sum(counted, "discount_amount"),
        by_payment_method=[
            JournalGroup(
                key=code,
                label=_payment_label(code),
                count=len(rows),
                total=_sum(rows),
            )
            for code, rows in sorted(by_method.items())
        ],
        by_category=[
            JournalGroup(key=key, label=key, count=count, quantity=qty, total=total)
            for key, (count, qty, total) in sorted(
                category_rows.items(), key=lambda kv: kv[1][2], reverse=True
            )
        ],
        by_seller=[
            JournalGroup(
                key=str(uid) if uid is not None else "unknown",
                label=names.get(uid) or "Unknown",
                count=len(rows),
                total=_sum(rows),
            )
            for uid, rows in sorted(by_seller.items(), key=lambda kv: (kv[0] is None, kv[0]))
        ],
        by_day=[
            JournalGroup(
                key=day.isoformat(),
                label=day.strftime("%d %b %Y"),
                count=len(rows),
                total=_sum(rows),
            )
            for day, rows in sorted(by_day.items())
        ],
    )


# One row per sale LINE, not per sale (the operator’s feedback round: "day end soll
# exportierbar sein"). Line level is the only shape that loses nothing: every
# summary the screen shows — by payment method, by category, by seller, by day —
# is a pivot away, while a sale-level file would throw the products out and force
# a second export the first time someone asks "how many Castles in July".
#
# The sale-level figures repeat on each of that sale's lines, which is normal for
# a flat export and is why those four columns say `sale_` in their name.
#
# Voided sales are INCLUDED, flagged, and carry their reason. Leaving them out
# would make the file disagree with the screen, and the reason a drawer is short
# is exactly the thing worth exporting.
EXPORT_COLUMNS = [
    "receipt_number", "date", "time", "company", "seller",
    # `payment_flag` (POS-BTC-1): why a Bitcoin sale needs a person — paid after
    # cancel, a partial payment to refund. Empty for cash and for the ordinary
    # path. It is what an accountant needs to read a refund in the wallet.
    # `payment_ids` (POS-BTC-2): what arrived, `onchain:<txid>-<vout>` or
    # `lightning:<payment hash>`, space-separated — the line in the wallet.
    "payment_method", "payment_status", "payment_flag", "payment_ids", "voided", "void_reason",
    # `in_the_books` (FIN-PL-1): "no" = a test, internal use, or a sale nobody
    # has recorded. Listed like a void, and like a void in no total.
    "in_the_books",
    "product", "category", "quantity", "unit_price", "line_total",
    # `sale_discount` (GS-BTC): the Bitcoin discount, already off sale_total;
    # line totals stay at shelf price, so lines − discount = sale_total.
    "sale_discount", "sale_subtotal_excl_vat", "sale_vat", "sale_total", "currency",
]


@router.get("/journal/export")
async def export_journal_csv(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The day's takings as CSV, same period and same rows as the screen.

    Deliberately the same query as `journal()` above rather than a second,
    tidier one: an export that can disagree with the view it sits under is worse
    than no export, because the disagreement only ever surfaces in front of the
    accountant.
    """
    tenant = await _active_tenant(session, user, perms)
    date_from, date_to, start, end = _resolve_period(date_from, date_to)
    sales = await _sales_in_period(session, tenant, perms, start, end)
    lines_by_sale = await _lines_by_sale(session, sales)
    names = await _seller_names(session, {s.seller_user_id for s in sales})
    payments = await pos_bitcoin.payments_for_sales(session, [s.id for s in sales])
    company = tenant.legal_name or tenant.display_name

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(EXPORT_COLUMNS)
    for sale in sales:
        payment = payments.get(sale.id)
        for line in lines_by_sale.get(sale.id, []):
            writer.writerow([
                sale.receipt_number,
                # In business time, matching the printed receipt. The accountant
                # reconciles this column against the paper.
                to_business(sale.sold_at).strftime("%Y-%m-%d"),
                to_business(sale.sold_at).strftime("%H:%M"),
                company,
                names.get(sale.seller_user_id) or "",
                _payment_label(sale.payment_method),
                sale.payment_status,
                (payment.flag if payment else None) or "",
                " ".join(f"{p['method']}:{p['id']}" for p in _remote_payments(payment)),
                "yes" if sale.voided_at else "no",
                sale.void_reason or "",
                "yes" if sale_books.counts(sale) else "no",
                line.description,
                line.category or "",
                # Plain decimals with a point, no thousands separator and no
                # currency symbol: this file is opened by a spreadsheet, and a
                # formatted number is a number that has to be un-formatted first.
                f"{line.quantity:f}".rstrip("0").rstrip("."),
                f"{line.unit_price:.2f}",
                f"{line.line_total:.2f}",
                f"{sale.discount_amount:.2f}",
                f"{sale.subtotal_amount:.2f}",
                f"{sale.vat_amount:.2f}",
                f"{sale.total_amount:.2f}",
                sale.currency,
            ])

    filename = f"pos-day-end-{tenant.name}-{_period_slug(date_from, date_to)}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _period_slug(date_from: date, date_to: date) -> str:
    return date_from.isoformat() if date_from == date_to else f"{date_from}_{date_to}"


#: One WeasyPrint pass per receipt, inside the request. A busy month at the bar
#: is a few hundred receipts, which is seconds; far beyond that the wait stops
#: being a wait and becomes a gateway timeout. The caller is told to narrow the
#: range rather than handed a silently truncated archive — an export that quietly
#: leaves receipts out is worse than one that refuses.
MAX_ARCHIVE_RECEIPTS = 500


@router.get("/journal/archive")
async def export_journal_archive(
    date_from: Optional[date] = Query(None, alias="from"),
    date_to: Optional[date] = Query(None, alias="to"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Every receipt of a period as a ZIP, one PDF each (the operator: "alle bei uns
    als dump exportierbar ablegen").

    Rendered ON DEMAND and never stored, which is only safe because of the rule
    the POS module is built on: every figure on a receipt is a snapshot column on
    the sale and its lines. A receipt therefore renders identically today and in
    five years, so storing the file would buy nothing but disk. This is also why
    the 1.16 MB receipt had to go first — at that weight 200 receipts would be a
    230 MB archive. Without the embedded logo they are a few kilobytes each.

    Same period and same rows as the screen and the CSV, via the same helpers.
    Voided sales are included and marked in the FILENAME as well as on the
    document, so a file listing already tells the story.
    """
    tenant = await _active_tenant(session, user, perms)
    date_from, date_to, start, end = _resolve_period(date_from, date_to)
    sales = await _sales_in_period(session, tenant, perms, start, end)
    if not sales:
        raise HTTPException(404, "No receipts in this period")
    if len(sales) > MAX_ARCHIVE_RECEIPTS:
        raise HTTPException(
            400,
            f"{len(sales)} receipts in this period — the archive is limited to "
            f"{MAX_ARCHIVE_RECEIPTS} at a time. Please export a shorter range.",
        )

    lines_by_sale = await _lines_by_sale(session, sales)
    names = await _seller_names(session, {s.seller_user_id for s in sales})

    def _build() -> bytes:
        # WeasyPrint is synchronous and CPU-bound; a few hundred renders on the
        # event loop would stall every other request in the process.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            for sale in sales:
                pdf_bytes = render_receipt_pdf(
                    sale=sale,
                    lines=lines_by_sale.get(sale.id, []),
                    tenant=tenant,
                    seller_name=names.get(sale.seller_user_id),
                    payment_label=_payment_label(sale.payment_method),
                    vat_rate_label=jurisdictions.stored_vat_rate_label(sale.vat_rate, tenant),
                )
                suffix = "-VOID" if sale.voided_at else "" if sale.recorded_at else "-NOT-RECORDED"
                archive.writestr(f"{sale.receipt_number}{suffix}.pdf", pdf_bytes)
        return buf.getvalue()

    content = await run_in_threadpool(_build)
    filename = f"pos-receipts-{tenant.name}-{_period_slug(date_from, date_to)}.zip"
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
