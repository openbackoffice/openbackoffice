"""The edit trail of an invoice, and the diff that makes it readable.

the operator’s extra round (2026-07-29) replaced "reopen as a new draft" with editing
in place. That is only defensible if nothing disappears when he saves, so every
edit of a non-draft invoice writes the state it replaced into
`invoice_revisions` before the new one is stored. This module owns both halves:
taking the snapshot, and turning a chain of snapshots back into "what changed".

The diff is computed here rather than in the API layer or the browser for one
reason: it is the part with rules (which fields count, what an unchanged field
looks like, how line items compare), and rules belong somewhere they can be
tested without a request.

Values come out as raw strings — ISO dates, plain decimals — with a `kind`
beside them. The screen formats them with the same helpers it uses everywhere
else, so a corrected amount reads identically in the trail and in the header.
"""
from dataclasses import dataclass, field as dc_field
from datetime import date
from decimal import Decimal
from typing import Any, Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_revision import InvoiceRevision

#: How the screen should render a value. "lines" carries the structured line
#: items instead of before/after strings.
KIND_DATE = "date"
KIND_MONEY = "money"
KIND_TEXT = "text"
KIND_LINES = "lines"


@dataclass(frozen=True)
class Change:
    field: str
    kind: str
    before: Optional[str] = None
    after: Optional[str] = None
    before_lines: list[dict] = dc_field(default_factory=list)
    after_lines: list[dict] = dc_field(default_factory=list)


def line_snapshot(items: Iterable[InvoiceLineItem]) -> list[dict]:
    """Line items as they go into JSONB.

    Decimals as strings throughout: a JSON number is a float, and a float is not
    a thing to store money in — least of all in the copy whose whole job is to
    still be exactly right in a year.
    """
    return [
        {
            "description": li.description,
            "quantity": str(li.quantity),
            "unit_price": str(li.unit_price),
            "line_total": str(li.line_total),
        }
        for li in items
    ]


def build(
    invoice: Invoice, items: Iterable[InvoiceLineItem], *, revision: int, user_id: Optional[int]
) -> InvoiceRevision:
    """Freeze the CURRENT state of an invoice as the state about to be replaced.

    Call this before mutating the invoice, never after — the whole point is that
    it captures what the recipient may already be holding.
    """
    return InvoiceRevision(
        invoice_id=invoice.id,
        revision=revision,
        changed_by_user_id=user_id,
        status=invoice.status,
        recipient_person_id=invoice.recipient_person_id,
        recipient_company_id=invoice.recipient_company_id,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        customer_reference=invoice.customer_reference,
        notes=invoice.notes,
        subtotal_amount=invoice.subtotal_amount,
        vat_amount=invoice.vat_amount,
        total_amount=invoice.total_amount,
        line_items=line_snapshot(items),
    )


async def for_invoice(session: AsyncSession, invoice_id: int) -> list[InvoiceRevision]:
    result = await session.exec(
        select(InvoiceRevision)
        .where(InvoiceRevision.invoice_id == invoice_id)
        .order_by(InvoiceRevision.revision)
    )
    return list(result.all())


async def counts_by_invoice(
    session: AsyncSession, invoice_ids: Iterable[int]
) -> dict[int, int]:
    """How many times each invoice has been corrected, in ONE query.

    Batched for the same reason the payment sums are: the finance list shows the
    "edited" marker per row, and a query per row is a fresh N+1.
    """
    ids = [i for i in invoice_ids if i is not None]
    if not ids:
        return {}
    result = await session.exec(
        select(InvoiceRevision.invoice_id).where(InvoiceRevision.invoice_id.in_(ids))  # type: ignore[attr-defined]
    )
    counts: dict[int, int] = {}
    for invoice_id in result.all():
        counts[invoice_id] = counts.get(invoice_id, 0) + 1
    return counts


def _state(
    source: InvoiceRevision | Invoice, lines: list[dict], recipient_name: str
) -> dict[str, Any]:
    return {
        "recipient": recipient_name,
        "issue_date": source.issue_date,
        "due_date": source.due_date,
        "customer_reference": source.customer_reference,
        "notes": source.notes,
        "total_amount": source.total_amount,
        "lines": lines,
    }


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (date, Decimal)):
        return str(value)
    return str(value)


def diff(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    """What changed between two states of the same invoice.

    Deliberately NOT in here: `status`. It moves through the workflow on its own
    (sent, reminded, overdue, and back to draft on an unsend), so listing it
    would fill the trail with entries nobody edited and bury the one line that
    says the amount went from 7 000 to 6 500.

    An empty result is possible and honest — saving a form without touching
    anything is still an edit, and the trail says "no changes recorded" rather
    than inventing one.
    """
    changes: list[Change] = []
    for key, label, kind in (
        ("recipient", "Recipient", KIND_TEXT),
        ("issue_date", "Issue date", KIND_DATE),
        ("due_date", "Due date", KIND_DATE),
        ("customer_reference", "Reference", KIND_TEXT),
        ("notes", "Notes", KIND_TEXT),
    ):
        if before.get(key) != after.get(key):
            changes.append(
                Change(field=label, kind=kind, before=_text(before.get(key)), after=_text(after.get(key)))
            )

    if before.get("lines") != after.get("lines"):
        changes.append(
            Change(
                field="Line items",
                kind=KIND_LINES,
                before_lines=before.get("lines") or [],
                after_lines=after.get("lines") or [],
            )
        )
    # After the lines, because the amount is the consequence of them and reads
    # as the summary of the entry above.
    if before.get("total_amount") != after.get("total_amount"):
        changes.append(
            Change(
                field="Total",
                kind=KIND_MONEY,
                before=_text(before.get("total_amount")),
                after=_text(after.get("total_amount")),
            )
        )
    return changes


RecipientKey = tuple[Optional[int], Optional[int]]


def recipient_key(source: InvoiceRevision | Invoice) -> RecipientKey:
    """(person_id, company_id) — what a recipient IS on both tables."""
    return (source.recipient_person_id, source.recipient_company_id)


def describe(
    revisions: list[InvoiceRevision],
    current: Invoice,
    current_lines: list[InvoiceLineItem],
    *,
    names: dict[RecipientKey, str],
) -> list[list[Change]]:
    """One change list per revision, oldest first.

    Each revision holds the state that was REPLACED, so its counterpart is the
    next revision — or, for the last one, the invoice as it stands today. That
    is why this walks pairs instead of comparing everything against the current
    row: comparing an old snapshot to today would attribute three separate edits
    to whichever one happened to be first.

    `names` maps each (person_id, company_id) pair that appears anywhere in the
    chain to a display name. The caller resolves them, because it is the side
    that holds the session; a recipient that has since been deleted simply has
    no entry and reads as blank rather than raising.
    """
    states = [
        _state(rev, rev.line_items or [], names.get(recipient_key(rev), ""))
        for rev in revisions
    ]
    states.append(
        _state(current, line_snapshot(current_lines), names.get(recipient_key(current), ""))
    )
    return [diff(states[i], states[i + 1]) for i in range(len(revisions))]
