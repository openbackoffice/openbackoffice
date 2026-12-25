"""Recording money against an invoice, incoming or outgoing (Session 15, D80).

Sub-resource rather than fields on the invoice: a payment has its own date,
amount and note, there can be several, and each one must be removable on its own
when it was entered wrong. That is a row, not a column.

The endpoints are deliberately symmetrical across the two document kinds — the
arithmetic in services/payments.py does not care which direction the money went,
and neither should the API surface.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.user import User
from app.services import accounting_filing, intercompany
from app.services.money import parse_amount
from app.services.payments import ZERO, outstanding, paid_for, payment_state

router = APIRouter(prefix="/invoices", tags=["payments"])
incoming_router = APIRouter(prefix="/incoming-invoices", tags=["payments"])
payments_router = APIRouter(prefix="/payments", tags=["payments"])


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Deliberately a string, parsed by services/money.parse_amount rather than
    #: by Pydantic. the operator copied "78 635,78" straight off a scanned invoice and
    #: got a payment of 7 863 578.00 — a thousand times the bill, accepted in
    #: silence. The scanner could already read that notation; the payment form
    #: could not, so now both go through the same parser.
    amount: str
    paid_on: date
    note: Optional[str] = None
    #: Who paid, or from which account (D121). Optional: it is a useful fact,
    #: not a gate, and demanding it would slow down the one-click case the operator
    #: asked to keep fast.
    paid_by: Optional[str] = None


class PaymentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    invoice_id: Optional[int]
    incoming_invoice_id: Optional[int]
    amount: Decimal
    paid_on: date
    note: Optional[str]
    paid_by: Optional[str]
    created_at: datetime
    #: FIN-PAY-1: the same money is also recorded on the other own company's
    #: copy of this invoice, and removing this row removes that one too.
    mirrored: bool = False


class PaymentSummaryOut(BaseModel):
    """Returned after every write so the screen never has to re-fetch the
    invoice just to learn what is left."""
    model_config = ConfigDict(extra="forbid")
    payments: list[PaymentOut]
    total_amount: Decimal
    amount_paid: Decimal
    amount_outstanding: Decimal
    payment_state: str


def _out(p: Payment, mirrored: bool = False) -> PaymentOut:
    return PaymentOut(
        id=p.id, tenant_id=p.tenant_id, invoice_id=p.invoice_id,
        incoming_invoice_id=p.incoming_invoice_id, amount=p.amount,
        paid_on=p.paid_on, note=p.note, paid_by=p.paid_by, created_at=p.created_at,
        mirrored=mirrored,
    )


async def _load(session: AsyncSession, perms: Permissions, document_id: int, incoming: bool):
    model = IncomingInvoice if incoming else Invoice
    document = await session.get(model, document_id)
    if not document:
        raise HTTPException(404, "Invoice not found")
    # Existence check plus company permission, the same by-id semantics the rest
    # of Finance uses (decision 2026-07-13, E4).
    assert_tenant_allowed(document.tenant_id, perms)
    return document


def _total(document) -> Decimal:
    return document.amount if isinstance(document, IncomingInvoice) else document.total_amount


async def _summary(session: AsyncSession, document, incoming: bool) -> PaymentSummaryOut:
    column = Payment.incoming_invoice_id if incoming else Payment.invoice_id
    rows = (await session.exec(
        select(Payment).where(column == document.id).order_by(Payment.paid_on, Payment.id)
    )).all()
    paid = sum((p.amount for p in rows), ZERO)
    total = _total(document)
    # A row is mirrored if it IS a copy, or if a copy points at it.
    copied = set((await session.exec(
        select(Payment.mirror_of_payment_id)
        .where(Payment.mirror_of_payment_id.in_([p.id for p in rows]))  # type: ignore[union-attr]
    )).all()) if rows else set()
    return PaymentSummaryOut(
        payments=[_out(p, p.mirror_of_payment_id is not None or p.id in copied) for p in rows],
        total_amount=total,
        amount_paid=paid,
        amount_outstanding=outstanding(total, paid),
        payment_state=payment_state(total, paid),
    )


async def _list(session, perms, document_id: int, incoming: bool):
    document = await _load(session, perms, document_id, incoming)
    return await _summary(session, document, incoming)


async def _create(session, user, perms, document_id: int, body: PaymentIn, incoming: bool):
    document = await _load(session, perms, document_id, incoming)
    # Both sides keep the review step the old status map enforced: outgoing had
    # no draft -> paid arrow, incoming had none either. Dropping "paid" from
    # those maps must not quietly drop the gate with it.
    if document.status == "draft":
        raise HTTPException(
            409,
            "Approve this invoice before recording a payment against it."
            if incoming
            else "Send this invoice before recording a payment against it.",
        )
    amount = parse_amount(body.amount)
    if amount is None:
        raise HTTPException(400, f"'{body.amount}' is not an amount.")
    if amount <= ZERO:
        raise HTTPException(400, "A payment must be greater than zero.")

    # A payment cannot exceed what is owed. Not pedantry: the first real one
    # entered was a mistyped "78 635,78" that landed as 7 863 578.00 and settled
    # an 85 000 invoice without a word. A genuine over-transfer is rare and is a
    # credit to sort out separately, whereas a fat-finger here silently corrupts
    # the books — so the refusal names the exact figure that WOULD fit.
    total = _total(document)
    already = await paid_for(session, document.id, incoming=incoming)
    remaining = outstanding(total, already)
    if amount > remaining:
        raise HTTPException(
            409,
            f"That is more than is outstanding on this invoice "
            f"({remaining} of {total}). Record at most the outstanding amount.",
        )

    payment = Payment(
        tenant_id=document.tenant_id,
        invoice_id=None if incoming else document.id,
        incoming_invoice_id=document.id if incoming else None,
        amount=amount,
        paid_on=body.paid_on,
        note=(body.note or "").strip() or None,
        paid_by=(body.paid_by or "").strip() or None,
        created_by_user_id=user.id,
    )
    session.add(payment)
    await session.flush()
    # FIN-PAY-1: an invoice between our own two companies is paid on both
    # sides at once. Same transaction, so neither row exists without the other.
    await intercompany.mirror_payment(session, payment)
    await session.commit()
    if incoming:
        # FIN-FILE-1: fully paid → the document goes to Creditors of its month.
        await accounting_filing.after_incoming_payment(session, document.id, body.paid_on, user.id)
        await session.refresh(document)
    return await _summary(session, document, incoming)


# ── Outgoing ─────────────────────────────────────────────────────

@router.get("/{invoice_id}/payments", response_model=PaymentSummaryOut)
async def list_invoice_payments(
    invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _list(session, perms, invoice_id, incoming=False)


@router.post("/{invoice_id}/payments", response_model=PaymentSummaryOut, status_code=201)
async def add_invoice_payment(
    invoice_id: int,
    body: PaymentIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _create(session, user, perms, invoice_id, body, incoming=False)


# ── Incoming ─────────────────────────────────────────────────────

@incoming_router.get("/{incoming_invoice_id}/payments", response_model=PaymentSummaryOut)
async def list_incoming_payments(
    incoming_invoice_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _list(session, perms, incoming_invoice_id, incoming=True)


@incoming_router.post("/{incoming_invoice_id}/payments", response_model=PaymentSummaryOut, status_code=201)
async def add_incoming_payment(
    incoming_invoice_id: int,
    body: PaymentIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _create(session, user, perms, incoming_invoice_id, body, incoming=True)


@payments_router.get("/payers", response_model=list[str])
async def list_payers(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Distinct `paid_by` values already used, for the suggestion list.

    Learned rather than configured (D121): the vocabulary is different per
    company — tenant A files into `Paid by a colleague` / `Paid by the operator` /
    `Paid by tenant A_the bank`, tenant B has no such folders at all — and the
    accountants are mid-restructure, so a maintained list would be one more
    thing to keep true. Scoped to the companies the user may see, like every
    other read here.
    """
    rows = (
        await session.exec(
            select(Payment.paid_by)
            .where(Payment.paid_by.is_not(None))  # type: ignore[union-attr]
            .where(tenant_scope(Payment, perms))
            .distinct()
        )
    ).all()
    return sorted({(value or "").strip() for value in rows if (value or "").strip()})


# ── Removal (the correction path D66 used to spell "paid -> sent") ─

@payments_router.delete("/{payment_id}", response_model=PaymentSummaryOut)
async def delete_payment(
    payment_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    payment = await session.get(Payment, payment_id)
    if not payment:
        raise HTTPException(404, "Payment not found")
    assert_tenant_allowed(payment.tenant_id, perms)
    incoming = payment.incoming_invoice_id is not None
    document_id = payment.incoming_invoice_id if incoming else payment.invoice_id
    # INV-BTC-1: a row BTCPay settled is the record of money that is in the
    # wallet. Deleting it would make the invoice read unpaid while the money is
    # there, and the reconcile would never write it again (settled is final).
    from app.models.invoice_bitcoin import InvoiceBitcoinPayment

    if (await session.exec(
        select(InvoiceBitcoinPayment.id).where(InvoiceBitcoinPayment.payment_id == payment.id)
    )).first() is not None:
        raise HTTPException(
            409,
            "This payment arrived in Bitcoin through BTCPay. It is the record of money in the "
            "wallet and cannot be deleted here.",
        )
    # Takes the other side's copy with it (FIN-PAY-1): a payment that was
    # entered wrong on one side was wrong on both.
    await intercompany.remove_payment_pair(session, payment)
    await session.commit()
    document = await _load(session, perms, document_id, incoming)
    return await _summary(session, document, incoming)
