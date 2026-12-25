"""The customer's Bitcoin pay page for an outgoing invoice — UNAUTHENTICATED (INV-BTC-1).

`/pay/invoice/{token}` in the SPA, linked and QR-coded on the invoice PDF. The
twin of the stay pay page (`pay_public.py`) and under the same `/pay` prefix on
purpose: the tunnel lets `/api/v1/pay/*` through and the host audit measures it
from outside, so this needs no new door in Caddy. Everything that makes that
page safe holds here too:

* **The amount never comes from the request.** No endpoint takes an amount; the
  BTCPay invoice is for what is outstanding on the invoice, read at the click.
* **Token per invoice, 256 bits, only its hash stored**, dead the moment
  Bitcoin is switched off on the invoice or the invoice is replaced.
* **One opaque 404** for unknown, switched off, replaced, wrong company — the
  same body as the stay page's, so the two cannot be told apart from outside.
* **Rate limits shared with the stay page** (the same limiter objects, so one
  IP cannot double its budget by switching pages), plus the per-link cap.

What the response shows is what the PDF already shows: company, invoice
number, the recipient's name, dates and amounts. Not the recipient's address,
e-mail or VAT number, not the line items, not the invoice or tenant id.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.pay_public import NOT_FOUND, PublicInvoiceOut, invoice_rate_limit, rate_limit
from app.core.database import get_session
from app.models.invoice import Invoice
from app.models.invoice_bitcoin import InvoiceBitcoinPayment, InvoicePayLink
from app.models.tenant import Tenant
from app.services import invoice_bitcoin

router = APIRouter(prefix="/pay/invoice", tags=["pay-public"])


class PublicInvoicePayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_name: str
    invoice_number: str
    recipient_name: Optional[str]
    issue_date: date
    due_date: date
    currency: str
    #: open | awaiting_payment | confirming | paid | nothing_due
    stage: str
    total_amount: Decimal
    #: What is still owed — and what a Bitcoin invoice would be for.
    open_amount: Decimal
    #: Paid so far, by any method.
    paid_amount: Decimal
    paid_at: Optional[datetime]
    #: False above the Lightning limit: the page then says "on-chain only".
    lightning: bool
    invoice: Optional[PublicInvoiceOut]
    available: bool


async def _resolve(session: AsyncSession, token: str) -> tuple[InvoicePayLink, Invoice]:
    found = await invoice_bitcoin.resolve(session, token)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    return found


def _btcpay_out(payment: Optional[InvoiceBitcoinPayment]) -> Optional[PublicInvoiceOut]:
    if payment is None or payment.btcpay_invoice_id is None:
        return None
    left = None
    if payment.expires_at is not None:
        left = max(0, int((payment.expires_at - datetime.utcnow()).total_seconds()))
    return PublicInvoiceOut(
        payment_uri=payment.payment_uri,
        bolt11=payment.bolt11,
        onchain_address=payment.onchain_address,
        amount_btc=payment.amount_btc,
        amount_sats=payment.amount_sats,
        expires_at=payment.expires_at,
        seconds_left=left,
        lightning="BTC-LN" in (payment.methods or ""),
    )


async def _out(session: AsyncSession, link: InvoicePayLink, invoice: Invoice) -> PublicInvoicePayOut:
    st = await invoice_bitcoin.state(session, invoice)
    tenant = await session.get(Tenant, invoice.tenant_id)
    name = await invoice_bitcoin.recipient_name(session, invoice)
    link.last_opened_at = datetime.utcnow()
    session.add(link)
    await session.commit()
    return PublicInvoicePayOut(
        company_name=(tenant.legal_name or tenant.display_name) if tenant else "",
        invoice_number=invoice.invoice_number,
        recipient_name=name,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        currency=invoice.currency,
        stage=st.stage,
        total_amount=invoice.total_amount,
        open_amount=st.open_amount,
        paid_amount=st.paid_amount,
        paid_at=st.last_paid_at,
        lightning=st.lightning,
        invoice=_btcpay_out(st.payment) if st.stage in (
            invoice_bitcoin.STAGE_AWAITING, invoice_bitcoin.STAGE_CONFIRMING
        ) else None,
        available=invoice_bitcoin.bitcoin_available() is None,
    )


@router.get("/{token}", response_model=PublicInvoicePayOut, dependencies=[Depends(rate_limit)])
async def public_invoice_pay(token: str, session: AsyncSession = Depends(get_session)):
    link, invoice = await _resolve(session, token)
    return await _out(session, link, invoice)


@router.get("/{token}/status", response_model=PublicInvoicePayOut, dependencies=[Depends(rate_limit)])
async def public_invoice_pay_status(token: str, session: AsyncSession = Depends(get_session)):
    """Same as the page, after asking BTCPay about the running invoice."""
    link, invoice = await _resolve(session, token)
    current = await invoice_bitcoin.current_payment(session, invoice.id)
    if current is not None:
        await invoice_bitcoin.refresh(session, current.id)
        invoice = await session.get(Invoice, invoice.id)
    return await _out(session, link, invoice)


@router.post(
    "/{token}/invoice",
    response_model=PublicInvoicePayOut,
    dependencies=[Depends(rate_limit), Depends(invoice_rate_limit)],
)
async def public_invoice_pay_open(token: str, session: AsyncSession = Depends(get_session)):
    """Open (or return the running) BTCPay invoice for the outstanding amount.
    No body: there is nothing a customer could tell this endpoint that it would
    believe."""
    link, invoice = await _resolve(session, token)
    try:
        await invoice_bitcoin.open_invoice(session, link, invoice)
    except invoice_bitcoin.PayUnavailable as exc:
        raise HTTPException(503, str(exc))
    except invoice_bitcoin.PayRefused as exc:
        raise HTTPException(409, str(exc))
    found = await invoice_bitcoin.resolve(session, token)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    return await _out(session, *found)
