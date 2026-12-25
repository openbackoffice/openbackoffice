from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy import Column, Numeric
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import regional

# draft -> approved -> paid (approved <-> paid allowed both ways for correcting mistakes;
# draft -> paid directly is not, forcing a review step before a payment batch is built)
INCOMING_INVOICE_STATUSES = ["draft", "approved", "paid"]

# See document_kind on the model below: a display label, not a status.
DOCUMENT_KINDS = ["invoice", "quotation", "payment_slip"]


class IncomingInvoice(SQLModel, table=True):
    __tablename__ = "incoming_invoices"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    counterparty_name: str
    # Optional CRM links — an incoming invoice may come from a supplier that isn't in the CRM at all.
    counterparty_company_id: Optional[int] = Field(default=None, foreign_key="companies.id")
    counterparty_person_id: Optional[int] = Field(default=None, foreign_key="persons.id")

    # Bank details needed for the multi-payment CSV export (the bank ZA portal).
    counterparty_bank_name: Optional[str] = None
    counterparty_account_number: Optional[str] = None
    counterparty_branch_code: Optional[str] = None
    counterparty_swift_bic: Optional[str] = None
    counterparty_reference_to_use: Optional[str] = None

    # The supplier AS AN ORGANISATION, off the letterhead (D171, 2026-08-02).
    # The scanner has read these since Session 15, but nothing stored them: they
    # lived in React state on the detail page, so a reload lost them and the
    # AUTOMATIC intake (15-B) — which has no page at all — threw them away the
    # moment the draft was written. That is why pressing "add to the CRM" on a
    # scanned invoice produced an empty form even though every field was printed
    # on the document (the operator 2026-08-01).
    #
    # Stored next to the bank block for the same reason that one is stored: it
    # is a SNAPSHOT of what this document said, not a live view of the supplier.
    # A contact edited later must not rewrite history on a filed invoice.
    counterparty_address: Optional[str] = None
    counterparty_vat_number: Optional[str] = None
    counterparty_registration_no: Optional[str] = None
    counterparty_email: Optional[str] = None
    counterparty_phone: Optional[str] = None

    amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    # NI-2 b2: the installation's currency when the writer names none. Every
    # route that creates one of these sets the company's own explicitly.
    currency: str = Field(default_factory=lambda: regional.current().currency)
    issue_date: date
    due_date: date
    status: str = Field(default="draft")  # see INCOMING_INVOICE_STATUSES

    # What KIND of document this row was filed from (FB10, 2026-08-12). A pure
    # display label, NOT a status and NOT a workflow: draft -> approved -> paid
    # is unchanged, and none of the status-equality sites care about this field.
    #   "invoice"      — the normal case, a supplier bill (default).
    #   "quotation"    — an accepted quote used as the payment document. In ZA
    #                    a deposit is often paid straight off the quote and a
    #                    classic invoice never follows, so the scanner's
    #                    "not an invoice" verdict is overridden by a human
    #                    ("Read as invoice anyway").
    #   "payment_slip" — an EFT slip / proof of payment recorded as a paid
    #                    expense in one step ("Record as paid expense").
    # Out-only: it is set when the row is created and never sent back by the
    # edit form (IncomingInvoiceCreate/Update are extra="forbid").
    document_kind: str = Field(default="invoice")

    # Money the supplier wants BEFORE the due date ("50% on order"). Not a
    # payment — see app/services/payments.py for why the two must stay apart.
    # Filled by the document scanner when it reads a deposit line, editable after.
    deposit_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2)))
    deposit_due_date: Optional[date] = None

    # [{description, amount}] — kept as embedded JSON rather than its own table like
    # invoice_line_items: incoming invoices don't need per-line reporting/queries.
    line_items: list = Field(default_factory=list, sa_column=Column(JSONB))

    # OneDrive/email link to the original document (the operator’s choice, Session 3b bootstrap:
    # external link only, no PDF upload/storage for incoming invoices).
    # Since Session 25 this also carries the rclone-style path of a watched-folder
    # document (`onedrive:.../Invoices to be paid/foo.pdf`). Still a pointer, still
    # nothing stored: what distinguishes the two shapes is simply whether it
    # starts with http, and the UI renders a link or an "Open document" action.
    external_ref: Optional[str] = None

    # Set when the automatic intake could not read everything it needed and fell
    # back to a placeholder (Session 25). It is NOT a status: the invoice is a
    # normal draft that a human must look at before approving, and clearing the
    # flag is a side effect of editing it. A separate status would have meant a
    # second thing that can disagree with `status`, which is the mistake D80
    # spent a session undoing.
    needs_review: bool = Field(default=False)
    #: One line naming what was unreadable, shown next to the flag. Never parsed.
    review_reason: Optional[str] = None

    # ── Expense tracking (EXP-1, 2026-12-11) ─────────────────────────────
    # Only a `payment_slip` row carries these: money already spent, recorded
    # through "Record expense" or by the bot from a photographed till slip.
    # See models/expense.py for why an expense is this row and not a table of
    # its own, and what the two fields answer that an invoice never asks.
    #
    # Nullable without a default, both of them: an older slip, and one the bot
    # booked before anybody said what it was for, genuinely has no answer. A
    # category of "other" would read as a decision somebody made.
    expense_category: Optional[str] = Field(default=None, index=True)
    #: company_card | cash | private_card — see expense.PAID_WITH.
    expense_paid_with: Optional[str] = None
    #: Who was out of pocket, for cash and a private card. Free text rather
    #: than a user id: a colleague buying soap is not necessarily a colleague’s login,
    #: and a person who leaves must not take the expense's history with them.
    expense_paid_by_person: Optional[str] = None

    # FIN-PL-1: how this document counts in profit and loss, see
    # models/profit_loss.py. NULL = the normal case (it counts, unless the
    # rentals module already booked it as an investment).
    profit_loss_treatment: Optional[str] = None

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
