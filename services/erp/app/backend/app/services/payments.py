"""Payment arithmetic and the status that follows from it (Session 15, D80–D82).

The one rule this module exists to enforce: **"paid" is derived, never stamped.**
the operator’s note when he asked for partial payments said it outright ("Status
ableiten, nicht draufsetzen"), and it is the same lesson as dropping the
"closed" status in 14-B — a state that can disagree with the numbers is worse
than no state at all.

So `invoices.status` and `incoming_invoices.status` keep the WORKFLOW states
(draft, sent, reminded, approved) and no longer hold "paid". Whether something
is paid comes from summing its payment rows against its total, every time it is
read. The stored column and the money can therefore not drift.

Two amounts, deliberately not one:
  - `deposit_amount` / `deposit_due_date` is money that is DUE, and due earlier
    than the invoice itself. It is what the scanner reads off a supplier's
    "50% up front" line.
  - a `Payment` row is money that MOVED.
Folding those into one field looks tempting and destroys the ability to ask
either question. An invoice can have a deposit due and no payment, a payment and
no deposit, or both.
"""
from datetime import datetime
from decimal import Decimal
from typing import Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.payment import Payment

ZERO = Decimal("0.00")

#: Derived money state, the same three words on both sides of the ledger.
UNPAID = "unpaid"
PARTIALLY_PAID = "partially_paid"
PAID = "paid"


def payment_state(total: Decimal, paid: Decimal) -> str:
    """Three-way split of one document's money.

    `>=` rather than `==` for paid: an overpayment (a rounded-up EFT, a customer
    paying two invoices in one transfer) settles the invoice. Treating it as
    "still not paid" because the sum missed by a cent would be absurd, and it is
    the reading that survives contact with a real bank statement.

    A zero-total invoice counts as paid: there is nothing to collect.
    """
    if paid >= total:
        return PAID
    if paid > ZERO:
        return PARTIALLY_PAID
    return UNPAID


def outstanding(total: Decimal, paid: Decimal) -> Decimal:
    """Never negative: an overpayment leaves nothing outstanding, and a negative
    "still owed" would quietly subtract from every total that sums this."""
    rest = total - paid
    return rest if rest > ZERO else ZERO


async def paid_by_invoice(
    session: AsyncSession, invoice_ids: Iterable[int], *, incoming: bool = False
) -> dict[int, Decimal]:
    """Sum payments per document id, in ONE query.

    Batched because every caller is a list screen or a dashboard tile: doing it
    per row turned the finance list into N+1 queries the moment it was tried.
    Ids absent from the result have no payments; callers use .get(id, ZERO).
    """
    ids = [i for i in invoice_ids if i is not None]
    if not ids:
        return {}
    column = Payment.incoming_invoice_id if incoming else Payment.invoice_id
    result = await session.exec(select(column, Payment.amount).where(column.in_(ids)))
    totals: dict[int, Decimal] = {}
    for document_id, amount in result.all():
        totals[document_id] = totals.get(document_id, ZERO) + (amount or ZERO)
    return totals


async def paid_for(session: AsyncSession, document_id: int, *, incoming: bool = False) -> Decimal:
    return (await paid_by_invoice(session, [document_id], incoming=incoming)).get(document_id, ZERO)


def effective_status(stored_status: str, total: Decimal, paid: Decimal) -> str:
    """What the user sees, and what the API returns as `status`.

    Money wins over workflow: fully paid reads as "paid" whatever the stored
    column says. Below that the stored workflow state stands (draft, sent,
    overdue, reminded, approved) — being half-paid does not stop an invoice
    from also being overdue, and the caller shows both.
    """
    if payment_state(total, paid) == PAID:
        return PAID
    return stored_status


async def settle_draft_as_paid(
    session: AsyncSession,
    inv,
    *,
    amount: Decimal,
    paid_on,
    paid_by: Optional[str],
    user_id: Optional[int],
) -> Payment:
    """A draft incoming invoice becomes fully paid in one step. Does not commit.

    The body of `POST /incoming-invoices/{id}/record-payment` (FB10, IMP2), moved
    here in BOT-BELEG-1 because the folder watcher now does the same thing for a
    cleanly read card receipt. Two copies of "what settling means" would drift
    on exactly the details that matter: the amount becomes BOTH the total and
    the payment, so paid == total and the status derives to "paid" without a
    stored flag (D80); `due_date` is the payment date, since a slip has no
    future due date to invent one from.

    The caller checks that `inv` is a draft and that the amount is positive;
    the route answers those with 409/400, the watcher never gets there.
    """
    inv.amount = amount
    inv.due_date = paid_on
    inv.status = "approved"
    inv.needs_review = False
    inv.updated_at = datetime.utcnow()
    session.add(inv)
    payment = Payment(
        tenant_id=inv.tenant_id,
        invoice_id=None,
        incoming_invoice_id=inv.id,
        amount=amount,
        paid_on=paid_on,
        note=None,
        paid_by=(paid_by or "").strip() or None,
        created_by_user_id=user_id,
    )
    session.add(payment)
    await session.flush()
    return payment
