"""One document on its way into the accountants' OneDrive folders (FIN-FILE-1).

the operator, 2026-10-23: a sent invoice belongs in
`Accounting/<yyyy>/<mm_Month>/01_Sales_Invoices_Debtors`, a paid supplier
invoice in `…/02_Purchase_Invoices_Expenses_Creditors`, and until now both were
dragged there by hand.

The ERP never talks to OneDrive (no Microsoft credential in the container, see
services/document_intake.py). A row here is the ERP's half of the job: it
writes a job file into the shared outbox, `deploy/bf2-accounting-filing.sh`
on the host carries it out with rclone and leaves a result file, and the next
read of a filing picks the result up (services/accounting_filing.py).

`dedupe_key` is the idempotency, and it lives in the database as UNIQUE rather
than as a check in a loop (the 15-B rule): sending an invoice twice, or marking
it sent and then mailing it, files it once.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

#: Which folder of the month the document goes to.
KIND_SALES = "sales_invoice"            # 01_Sales_Invoices_Debtors
KIND_PURCHASE = "purchase_invoice"      # 02_Purchase_Invoices_Expenses_Creditors
KIND_RECEIPT = "purchase_receipt"       # 03_Purchase_Receipts_Slips
KIND_BANK = "bank_statement"           # 04_Bank_Statements (RENT-FIN-2)
KIND_POP = "proof_of_payment"           # 05_Proof_of_Payments
#: EXP-1: the expense sheet, `<root>/<yyyy>/Expenses_<yyyy>.xlsx`. The only
#: kind with no accountants' subfolder, because it is not a document somebody
#: handed us — it is OUR summary of the year, rebuilt from the database.
KIND_EXPENSE_SHEET = "expense_sheet"
#: FIN-PL-1: `<root>/<yyyy>/Profit_and_Loss_<yyyy>.xlsx`, the second of its kind.
KIND_PROFIT_LOSS_SHEET = "profit_loss_sheet"
#: RENT-FIN-5: `<root>/<yyyy>/Rental_Payments_<yyyy>.xlsx`, the third.
KIND_RENTAL_SHEET = "rental_payments_sheet"
#: The kinds the ERP builds itself, one per company and year.
SHEET_KINDS = (KIND_EXPENSE_SHEET, KIND_PROFIT_LOSS_SHEET, KIND_RENTAL_SHEET)
#: RENT-FIN-5: a file out of the `_Inbox` that has no place of its own in the
#: month folders (an archive, a second copy, a pro forma): `<_Inbox>/_done`.
KIND_INBOX_DONE = "inbox_done"
FILING_KINDS = (
    KIND_SALES, KIND_PURCHASE, KIND_RECEIPT, KIND_BANK, KIND_POP, *SHEET_KINDS, KIND_INBOX_DONE,
)

#: copy = a file the ERP holds (rendered PDF, mail attachment, upload) goes up.
#: move = a file already in OneDrive ("Invoices to be paid") moves within it.
#: replace = a copy that MAY land on a name that is already there (EXP-1).
#:
#: The third one is a deliberate hole in "never overwrite anything in
#: OneDrive", and it is narrow on purpose: the host script accepts it only for
#: a file name the ERP itself generates (`Expenses_<yyyy>.xlsx`,
#: `Profit_and_Loss_<yyyy>.xlsx`, `Rental_Payments_<yyyy>.xlsx`), never for a document an accountant may have booked. The rule exists because a scanned
#: invoice is evidence; a derived sheet is a view, and a view that cannot be
#: replaced is a view that is wrong from the second expense onwards.
ACTION_COPY = "copy"
ACTION_MOVE = "move"
ACTION_REPLACE = "replace"

STATUS_QUEUED = "queued"
STATUS_FILED = "filed"
STATUS_FAILED = "failed"


class AccountingFiling(SQLModel, table=True):
    __tablename__ = "accounting_filings"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: The company whose folder receives the file. For an invoice between our
    #: own companies the same PDF is filed twice — debtors at the issuer,
    #: creditors at the recipient — and each row carries its own tenant.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    kind: str
    invoice_id: Optional[int] = Field(default=None, foreign_key="invoices.id", index=True)
    incoming_invoice_id: Optional[int] = Field(
        default=None, foreign_key="incoming_invoices.id", index=True
    )
    payment_id: Optional[int] = Field(default=None, foreign_key="payments.id", index=True)

    action: str
    #: copy: the file name under `files/<id>/` in the outbox.
    #: move: the rclone path of the file as it sits in OneDrive now.
    source: str
    #: Full rclone path of the destination, file name included.
    target: str

    status: str = Field(default=STATUS_QUEUED, index=True)
    error: Optional[str] = None
    #: Goes up every time the row is put back on its way, and travels with the job
    #: and its result. One row can be queued again while the host still uploads
    #: what it held before (a year's sheet, 2027-01-01); only a result of THIS
    #: revision says anything about the row.
    revision: int = Field(default=0, sa_column_kwargs={"server_default": "0"})

    dedupe_key: str = Field(unique=True, index=True)
    #: FIN-PL-1: what the profit and loss sheet was built from, so a year that
    #: did not change is not uploaded again. NULL for every other kind.
    content_digest: Optional[str] = None

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    done_at: Optional[datetime] = None

    #: A failure somebody has looked at and decided to leave (FIL-DISMISS).
    #:
    #: Not a status of its own, because the row DID fail and that stays true.
    #: The most common failure here cannot be fixed by trying again: "a
    #: different file of that name is already in that folder" means a person
    #: filed the document by hand, so the job is permanently refused and the
    #: open-filings line would carry it forever. A warning nobody can clear is
    #: one people learn to look past, and then the next real one goes unseen
    #: too (the operator, 2026-12-12).
    #:
    #: Re-queueing clears both fields: a fresh attempt that fails again is a
    #: new fact and has to be visible.
    dismissed_at: Optional[datetime] = None
    dismissed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
