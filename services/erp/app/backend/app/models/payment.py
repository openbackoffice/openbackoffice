from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy import Column, Numeric
from sqlmodel import Field, SQLModel


class Payment(SQLModel, table=True):
    """One payment against one invoice, incoming or outgoing (Session 15, D80).

    Rows, not a paid/unpaid flag, because the operator’s rule for this feature was
    "derive the status, do not stamp it" — an invoice can now never read "paid"
    while money is still outstanding, since both facts come from the same sum.
    A flag would let them drift apart, which is exactly what dropping the
    "closed" status in 14-B was about.

    Dual nullable FK, mirroring LedgerEntry.matched_invoice_id /
    matched_incoming_invoice_id: exactly one of the two is set. A payment made
    and a payment received are the same shape and the same arithmetic, so one
    table serves both and "what moved in July" is one query.

    tenant_id is copied from the parent document. Denormalised on purpose: every
    money query in the app filters by company through tenant_scope(), and
    without it the dashboard sums would need a join just to be allowed to run.
    """

    __tablename__ = "payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    invoice_id: Optional[int] = Field(default=None, foreign_key="invoices.id", index=True)
    incoming_invoice_id: Optional[int] = Field(
        default=None, foreign_key="incoming_invoices.id", index=True
    )

    amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    paid_on: date
    #: Free text: "EFT ref 4471", "cash on site", "deposit". Never parsed.
    note: Optional[str] = None

    #: WHO paid, or from which account (Session 25, D121). a colleague files a settled
    #: supplier invoice into `Paid by a colleague` / `Paid by the operator` /
    #: `Paid by tenant A_the bank` in OneDrive, so the fact already exists in
    #: his workflow and had nowhere to live in the ERP.
    #:
    #: It belongs on the payment, not on the invoice, for the same reason the
    #: date does: two instalments can come from two accounts. And it is NOT
    #: `created_by_user_id` — the ERP user who types the row is often not the
    #: person whose account the money left. Free text with suggestions from
    #: earlier payments rather than a fixed list, because the vocabulary differs
    #: per company and the accountants are mid-restructure.
    paid_by: Optional[str] = None

    #: FIN-PAY-1 (the operator, 2026-10-23): an invoice between our two own companies
    #: is ONE document seen from two sides — tenant A's receivable and tenant B's
    #: payable (services/intercompany.py). Recording the money on one side now
    #: records it on the other, and this column points from the copy back to
    #: the payment a person entered. Unique: one original has at most one copy.
    #:
    #: Removal is done in code (services/intercompany.remove_payment_pair), not
    #: by ON DELETE CASCADE: the test schema comes from the models, so a delete
    #: rule that lives only in the migration would never be exercised.
    mirror_of_payment_id: Optional[int] = Field(
        default=None, foreign_key="payments.id", unique=True, index=True
    )

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
