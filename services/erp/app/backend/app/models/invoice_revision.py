from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class InvoiceRevision(SQLModel, table=True):
    """What an invoice looked like BEFORE somebody corrected it.

    the operator’s extra round (2026-07-29) replaced the supersede model with this one.
    Correcting a sent invoice used to mint a second invoice with a second number
    and leave both in the list, and his verdict on trying it was short: "das
    verstehe ich nicht". What he wanted instead is what an editor does — one
    document, one number, an "edited" marker, and the ability to look at what it
    said before.

    So this table is an append-only trail, not a second copy of the invoice.
    Each row is the state that was REPLACED, written at the moment of the edit;
    the live row in `invoices` is always the current truth. Reading the trail
    backwards from the current state reconstructs every version the recipient
    could have received.

    Line items live here as JSONB rather than in a mirror of
    `invoice_line_items`. They are a frozen snapshot, never queried by column,
    never joined, and never edited — a second table would buy foreign keys we
    would immediately have to work around (the lines they describe are gone) and
    cost a join on every read. `raw_data` on LedgerEntry and `skills` on Employee
    set the same precedent in this codebase.

    The accounting caveat, written down because it is a real one: a document
    already in a customer's hands is being changed under an unchanged number.
    That is the operator’s explicit decision for a three-person business that corrects
    its own typos within days. This table is what keeps it defensible — nothing
    is overwritten silently, and every earlier state stays readable with its
    timestamp and its author.
    """

    __tablename__ = "invoice_revisions"

    id: Optional[int] = Field(default=None, primary_key=True)
    invoice_id: int = Field(foreign_key="invoices.id", index=True)

    #: 1 for the state that existed before the FIRST correction. The live
    #: invoice is therefore always at revision count + 1.
    revision: int

    changed_at: datetime = Field(default_factory=datetime.utcnow)
    changed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    # ── The replaced state ────────────────────────────────────────
    # No tenant_id: an invoice cannot change companies (the field is fixed at
    # create time), so the parent's is the only one there has ever been.
    status: str
    recipient_person_id: Optional[int] = None
    recipient_company_id: Optional[int] = None
    issue_date: date
    due_date: date
    customer_reference: Optional[str] = None
    notes: Optional[str] = None
    subtotal_amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    vat_amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    total_amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))

    #: [{"description": str, "quantity": str, "unit_price": str, "line_total": str}, ...]
    #: Decimals as strings: JSON floats would round money, and this is the copy
    #: that has to still be exact in a year.
    line_items: list = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
