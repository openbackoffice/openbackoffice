"""The guest's copy of a till receipt — UNAUTHENTICATED routes (Session 16-B).

A guest scans the QR on the till screen and lands on `/r/{token}`, which reads
these two endpoints. THE TOKEN IS THE IDENTITY: no user, no session, no tenant.

Threat model, and why it is looser than the 4f magic link next door:

- These routes only READ, and what they read is a document we would otherwise
  print and hand to a stranger. The magic link writes into the real leave
  workflow, which is why that one expires in 48 hours and this one never does
  (D90 — a receipt is a document, not an access grant).
- Still a bearer capability, so it gets the same handling: 256-bit token, only
  sha256 stored, unique-indexed lookup, opaque 404 for anything unknown.
- Per-IP rate limit. "It is only reachable on the LAN" is not an argument: the
  whole point of the link is that it gets forwarded off the LAN.

What is deliberately NOT on the response, although it sits one join away:
tenant_id, sale id, product ids, seller user id, payment reference, and anything
else that would let a holder of one receipt reason about the business behind it.
The guest gets the receipt they were handed and nothing more.

The VAT number is emitted only when the company is actually VAT-registered —
tenant B is not, and printing an empty VAT row on a receipt is the kind of detail
that turns into a question from an inspector.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.sale import Sale, SaleLine
from app.models.tenant import Tenant
from app.models.user import User
from app.services import bitcoin_pricing, pos_payments, receipt_links, sale_books
from app.services.pdf import render_receipt_pdf

router = APIRouter(prefix="/receipts", tags=["receipts-public"])

# Its own bucket (see app/core/rate_limit.py). Roomier than the HR form's: a
# guest loads the page and then usually the PDF too, and a table of six people
# scanning their share of the bill all arrive from the same wifi NAT address.
rate_limit = FixedWindowRateLimiter(
    max_requests=60,
    window_seconds=60,
    message="Too many requests — please wait a minute and try again",
)

class PublicReceiptLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal


class PublicReceiptCompany(BaseModel):
    """Exactly what the operator asked for on the guest's copy (2026-07-29): name,
    address, registration number, and the VAT number only where there is one."""

    model_config = ConfigDict(extra="forbid")
    name: str
    registration_no: Optional[str]
    vat_number: Optional[str]
    address: Optional[str]


class PublicReceiptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: PublicReceiptCompany
    receipt_number: str
    sold_at: datetime
    #: On the guest copy by the operator’s choice — the same "served by" line the
    #: printed receipt carries, so a query about the order has a name attached.
    seller_name: Optional[str]
    payment_label: str
    currency: str
    subtotal_amount: Decimal
    vat_amount: Decimal
    total_amount: Decimal
    #: GS-BTC: the Bitcoin discount, already off total_amount. 0 otherwise.
    discount_amount: Decimal = Decimal("0.00")
    discount_label: Optional[str] = None
    vat_rate_label: str
    lines: list[PublicReceiptLine]
    note: Optional[str]
    voided: bool
    voided_at: Optional[datetime]
    void_reason: Optional[str]


async def _load(session: AsyncSession, token: str) -> tuple[Sale, Tenant, list[SaleLine], Optional[str]]:
    """Token -> everything the receipt needs, or 404.

    One shape of 404 for every failure — unknown token, deleted sale, missing
    company. A visitor learns only that there is nothing here.
    """
    link = await receipt_links.resolve(session, token)
    if link is None:
        raise HTTPException(404, "Receipt not found")
    sale = await session.get(Sale, link.sale_id)
    if sale is None:
        raise HTTPException(404, "Receipt not found")
    tenant = await session.get(Tenant, sale.tenant_id)
    if tenant is None:
        raise HTTPException(404, "Receipt not found")

    result = await session.exec(
        select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.sort_order)
    )
    lines = result.all()

    seller_name = None
    if sale.seller_user_id:
        seller = await session.get(User, sale.seller_user_id)
        seller_name = seller.name if seller else None

    # Staged before the commit inside record_retrieval, so both land together.
    if sale_books.receipt_reached_guest(sale, sale_books.VIA_OPENED):
        session.add(sale)
    await receipt_links.record_retrieval(session, link)
    return sale, tenant, lines, seller_name


@router.get("/{token}", response_model=PublicReceiptOut, dependencies=[Depends(rate_limit)])
async def public_receipt(token: str, session: AsyncSession = Depends(get_session)):
    sale, tenant, lines, seller_name = await _load(session, token)
    method = pos_payments.get(sale.payment_method)
    return PublicReceiptOut(
        company=PublicReceiptCompany(
            name=tenant.legal_name or tenant.display_name,
            registration_no=tenant.registration_no,
            vat_number=tenant.vat_number if tenant.vat_enabled else None,
            address=tenant.physical_address,
        ),
        receipt_number=sale.receipt_number,
        sold_at=sale.sold_at,
        seller_name=seller_name,
        payment_label=method.label if method else sale.payment_method,
        currency=sale.currency,
        subtotal_amount=sale.subtotal_amount,
        vat_amount=sale.vat_amount,
        total_amount=sale.total_amount,
        discount_amount=sale.discount_amount,
        discount_label=(
            bitcoin_pricing.label(sale.discount_percent) if sale.discount_percent else None
        ),
        vat_rate_label=jurisdictions.stored_vat_rate_label(sale.vat_rate, tenant),
        lines=[
            PublicReceiptLine(
                description=li.description,
                quantity=li.quantity,
                unit_price=li.unit_price,
                line_total=li.line_total,
            )
            for li in lines
        ],
        note=sale.note,
        voided=sale.voided_at is not None,
        voided_at=sale.voided_at,
        void_reason=sale.void_reason,
    )


@router.get("/{token}/pdf", dependencies=[Depends(rate_limit)])
async def public_receipt_pdf(token: str, session: AsyncSession = Depends(get_session)):
    """The same PDF the till prints, byte for byte.

    Not a second rendering path: every figure on a receipt is a snapshot column,
    so this and the authenticated route produce the same document from the same
    template. That equivalence is what lets the archive export (which uses the
    same renderer again) be built on demand instead of stored.

    `attachment`, not `inline`: this exists so the phone ends up with a FILE. That
    is what the native share sheet needs to hand to AirDrop.
    """
    sale, tenant, lines, seller_name = await _load(session, token)
    method = pos_payments.get(sale.payment_method)
    pdf_bytes = render_receipt_pdf(
        sale=sale,
        lines=lines,
        tenant=tenant,
        seller_name=seller_name,
        payment_label=method.label if method else sale.payment_method,
        vat_rate_label=jurisdictions.stored_vat_rate_label(sale.vat_rate, tenant),
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{sale.receipt_number}.pdf"'
        },
    )
