"""Mirror an invoice between the two own companies onto the other side.

tenant A invoices tenant B (rent, shared costs). Until now that produced a
receivable on the tenant A side and **nothing at all** on the tenant B side: the
dashboard showed "tenant B — Nothing outstanding" while an overdue R 57 500 sat
against it. The money was owed either way; only one of the two books knew.

WHAT MAKES THIS DETECTABLE AT ALL
---------------------------------
`tenants.crm_company_id` links each tenant to its own row in the CRM. So an
invoice whose `recipient_company_id` equals some tenant's `crm_company_id` is
by definition addressed to one of our own companies, and that tenant is the one
that owes the money. No heuristics on names, no configuration to keep in sync.

WHAT THIS DELIBERATELY DOES NOT TOUCH
-------------------------------------
The mirror's STATUS after creation. It is created as `approved` and then left
alone. A human marks a payable paid, and a sync that reasserted `approved` on
every save would silently undo that. Amounts and dates ARE kept in step,
because a corrected invoice that stays wrong on the other side is worse than no
mirror at all.

PAYMENTS ARE MIRRORED (FIN-PAY-1, the operator 2026-10-23)
----------------------------------------------------
Until 2026-10-23 this module said the opposite: "one transfer is two entries",
and closing the payable because the receivable was paid "would book a payment
nobody made on that side". the operator overruled that, and the old reasoning was the
weaker one: between our two companies it is ONE bank transfer, visible on both
statements. Recording it twice by hand produced exactly the complaint — tenant A
showed the invoice paid, tenant B still showed it owed.

So a payment recorded on either side is copied to the other (`mirror_payment`),
linked through `payments.mirror_of_payment_id`, and removing either removes
both (`remove_payment_pair`). The copy is a system side effect like the payable
itself: a user who may only see tenant A still settles tenant B's copy, the same way
sending the invoice already creates it there.

What the copy does NOT do is overpay. If the other side already holds enough
payments of its own (recorded by hand before this existed), the copy is skipped
and logged rather than pushed past the total.

The STATUS column is still never touched — paid is derived from the payment
rows (D80), so mirroring the rows is all it takes.

⚠️ `approved`, not `draft`, and that is a decision rather than a default:
`dashboard.PAYABLE_STATUSES` is `("approved",)`. A mirror in `draft` exists in
the database, satisfies every test, and remains invisible on exactly the screen
this was built for.
"""

import logging
from decimal import Decimal
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.payment import Payment
from app.models.tenant import Tenant
from app.services import accounting_filing
from app.services.payments import outstanding, paid_for

logger = logging.getLogger(__name__)

#: Source statuses that mean "this is a real, outstanding claim".
#: `draft` is excluded on purpose — the recurring rent invoices sit in draft
#: months ahead (measured on production: eight of them into 2027), and mirroring
#: those would invent debt that nobody owes yet.
LIVE_STATUSES = ("sent", "reminded", "overdue")

#: Marker in `incoming_invoices.external_ref`. Follows the existing convention
#: on that column (`mail:103/…`, `onedrive:…`), so it reads like the others and
#: cannot collide with them.
REF_PREFIX = "intercompany:invoice:"


def mirror_ref(invoice_id: int) -> str:
    return f"{REF_PREFIX}{invoice_id}"


async def _recipient_tenant(session: AsyncSession, invoice: Invoice) -> Optional[Tenant]:
    """The tenant that IS the recipient company, or None for a normal customer."""
    if invoice.recipient_company_id is None:
        return None
    result = await session.exec(
        select(Tenant).where(Tenant.crm_company_id == invoice.recipient_company_id)
    )
    tenant = result.first()
    if tenant is None or tenant.id == invoice.tenant_id:
        # Same tenant on both ends would be a company invoicing itself. Not a
        # business case, and mirroring it would put the row in the books twice.
        return None
    return tenant


#: Public name for the same question (INV-BTC-1 asks it: an invoice to our own
#: other company never offers Bitcoin).
recipient_tenant = _recipient_tenant


async def _existing_mirror(session: AsyncSession, invoice_id: int) -> Optional[IncomingInvoice]:
    result = await session.exec(
        select(IncomingInvoice).where(IncomingInvoice.external_ref == mirror_ref(invoice_id))
    )
    return result.first()


async def _line_items(session: AsyncSession, invoice_id: int) -> list[dict]:
    result = await session.exec(
        select(InvoiceLineItem)
        .where(InvoiceLineItem.invoice_id == invoice_id)
        .order_by(InvoiceLineItem.sort_order)  # type: ignore[arg-type]
    )
    # ⚠️ EXACTLY `{description, amount}`, and nothing else.
    #
    # `incoming_invoices` stores this column as free JSONB, so anything can be
    # written into it — but it is read back as `LineItemIn(**li)`, and that model
    # carries `extra="forbid"`. The first version of this function wrote the
    # outgoing invoice's shape (quantity, unit_price, line_total) and every list
    # of payables containing a mirror would have answered 500. Nothing in the
    # write path complains; the full suite found it three files away.
    #
    # `amount` is the LINE total, matching how the rest of the module dumps it
    # (`li.model_dump(mode="json")` renders Decimal as a string).
    return [
        {"description": li.description, "amount": str(li.line_total)}
        for li in result.all()
    ]


async def sync_mirror(session: AsyncSession, invoice: Invoice) -> Optional[IncomingInvoice]:
    """Create, update or remove the payable on the receiving company's side.

    Idempotent: safe to call after every change to an invoice. Adds to the
    session but does NOT commit — the caller owns the transaction, so the
    mirror and the invoice move together or not at all.
    """
    recipient = await _recipient_tenant(session, invoice)
    mirror = await _existing_mirror(session, invoice.id) if invoice.id else None

    # A superseded invoice was replaced by a newer version; its claim is gone
    # and the replacement carries its own mirror.
    is_live = (
        recipient is not None
        and invoice.status in LIVE_STATUSES
        and invoice.superseded_by_id is None
    )

    if not is_live:
        if mirror is not None:
            # Covers unsend, supersede, a recipient changed to a real customer,
            # and deletion. Leaving a stale payable behind would be a debt that
            # no longer exists, which is the more expensive direction of wrong.
            # Its filing in Creditors stays: the file is in OneDrive regardless.
            await accounting_filing.detach(session, incoming_invoice_id=mirror.id)
            await session.delete(mirror)
            logger.info(
                "intercompany: removed mirror for invoice %s (status=%s)",
                invoice.invoice_number, invoice.status,
            )
        return None

    assert recipient is not None  # narrowed by is_live
    issuer = await session.get(Tenant, invoice.tenant_id)
    issuer_name = (
        (issuer.legal_name or issuer.display_name) if issuer else "Unknown"
    )

    if mirror is None:
        mirror = IncomingInvoice(
            tenant_id=recipient.id,
            external_ref=mirror_ref(invoice.id),
            # Created ready to pay: this document did not arrive from a stranger,
            # it was raised in this very system. See the module docstring for why
            # `draft` would make it invisible on the dashboard.
            status="approved",
            counterparty_name=issuer_name,
        )
        session.add(mirror)
        logger.info(
            "intercompany: mirroring %s onto tenant %s",
            invoice.invoice_number, recipient.name,
        )

    # Kept in step on every sync: a corrected amount or a moved due date has to
    # reach the other side, otherwise the two books disagree about the number.
    mirror.counterparty_company_id = issuer.crm_company_id if issuer else None
    mirror.counterparty_name = issuer_name
    mirror.amount = Decimal(invoice.total_amount)
    mirror.currency = invoice.currency
    mirror.issue_date = invoice.issue_date
    mirror.due_date = invoice.due_date
    mirror.document_kind = "invoice"
    mirror.deposit_amount = invoice.deposit_amount
    mirror.deposit_due_date = invoice.deposit_due_date
    mirror.counterparty_reference_to_use = invoice.invoice_number
    mirror.line_items = await _line_items(session, invoice.id)

    if issuer is not None:
        mirror.counterparty_vat_number = issuer.vat_number
        mirror.counterparty_registration_no = issuer.registration_no
        mirror.counterparty_address = issuer.physical_address
        mirror.counterparty_email = issuer.invoice_email
        mirror.counterparty_bank_name = issuer.bank_name
        mirror.counterparty_account_number = issuer.bank_account_number
        mirror.counterparty_branch_code = issuer.bank_branch_code
        mirror.counterparty_swift_bic = issuer.bank_swift_bic

    session.add(mirror)
    return mirror


async def remove_mirror(session: AsyncSession, invoice_id: int) -> None:
    """Drop the mirror for an invoice that is being deleted.

    Separate from `sync_mirror` because deletion has no invoice left to inspect
    — by the time the row is gone, `recipient_company_id` is gone with it.
    """
    mirror = await _existing_mirror(session, invoice_id)
    if mirror is not None:
        await accounting_filing.detach(session, incoming_invoice_id=mirror.id)
        await session.delete(mirror)
        logger.info("intercompany: removed mirror for deleted invoice %s", invoice_id)


# ── Payments (FIN-PAY-1) ─────────────────────────────────────────────────────

def _invoice_id_from_ref(external_ref: Optional[str]) -> Optional[int]:
    if not external_ref or not external_ref.startswith(REF_PREFIX):
        return None
    try:
        return int(external_ref[len(REF_PREFIX):])
    except ValueError:
        return None


async def counterpart_of(session: AsyncSession, payment: Payment):
    """The OTHER side's document for a payment, or None for a normal invoice.

    Outgoing invoice → its payable over there; a payable that is a mirror →
    the invoice it mirrors. Anything else has no other side.
    """
    if payment.invoice_id is not None:
        return await _existing_mirror(session, payment.invoice_id)
    if payment.incoming_invoice_id is not None:
        incoming = await session.get(IncomingInvoice, payment.incoming_invoice_id)
        invoice_id = _invoice_id_from_ref(incoming.external_ref) if incoming else None
        if invoice_id is not None:
            return await session.get(Invoice, invoice_id)
    return None


async def mirror_payment(session: AsyncSession, payment: Payment) -> Optional[Payment]:
    """Record the same money on the other company's copy of the invoice.

    Call after the original has been added and flushed (it needs an id). Adds
    to the session, does NOT commit — the caller's transaction carries both
    rows or neither. Returns the copy, or None when there is no other side or
    the other side cannot take it without being overpaid.
    """
    if payment.mirror_of_payment_id is not None:
        return None  # a copy is never copied back
    counterpart = await counterpart_of(session, payment)
    if counterpart is None:
        return None
    if counterpart.status == "draft":
        # A payable taken back to draft via Correct is somebody re-checking the
        # figures. Settling it behind their back would undo that.
        logger.info("intercompany: not mirroring payment %s, other side is a draft", payment.id)
        return None

    incoming = isinstance(counterpart, IncomingInvoice)
    total = counterpart.amount if incoming else counterpart.total_amount
    already = await paid_for(session, counterpart.id, incoming=incoming)
    if payment.amount > outstanding(total, already):
        # Recorded by hand on both sides before FIN-PAY-1, or amounts out of
        # step. Pushing past the total would invent an overpayment.
        logger.warning(
            "intercompany: not mirroring payment %s (%s), other side has only %s outstanding",
            payment.id, payment.amount, outstanding(total, already),
        )
        return None

    copy = Payment(
        tenant_id=counterpart.tenant_id,
        invoice_id=None if incoming else counterpart.id,
        incoming_invoice_id=counterpart.id if incoming else None,
        amount=payment.amount,
        paid_on=payment.paid_on,
        note=payment.note,
        paid_by=payment.paid_by,
        mirror_of_payment_id=payment.id,
        created_by_user_id=payment.created_by_user_id,
    )
    session.add(copy)
    logger.info(
        "intercompany: payment %s mirrored onto %s %s (tenant %s)",
        payment.id, "payable" if incoming else "invoice", counterpart.id, counterpart.tenant_id,
    )
    return copy


async def partner_of(session: AsyncSession, payment: Payment) -> Optional[Payment]:
    """The linked payment on the other side, whichever direction the link runs."""
    if payment.mirror_of_payment_id is not None:
        return await session.get(Payment, payment.mirror_of_payment_id)
    result = await session.exec(
        select(Payment).where(Payment.mirror_of_payment_id == payment.id)
    )
    return result.first()


async def remove_payment_pair(session: AsyncSession, payment: Payment) -> Optional[Payment]:
    """Delete a payment and its partner on the other side, copy first.

    The copy goes first and is flushed, because it holds the foreign key; the
    unit of work has no relationship to order the two DELETEs by. Returns the
    partner that was removed, if any. Does not commit.
    """
    partner = await partner_of(session, payment)
    copy, original = (
        (payment, partner) if payment.mirror_of_payment_id is not None else (partner, payment)
    )
    if copy is not None:
        await accounting_filing.detach(session, payment_id=copy.id)
        await session.delete(copy)
        await session.flush()
    if original is not None:
        await accounting_filing.detach(session, payment_id=original.id)
        await session.delete(original)
    return partner
