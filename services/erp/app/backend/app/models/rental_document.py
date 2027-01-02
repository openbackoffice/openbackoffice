"""The documents the accountants need for the money of the rentals (RENT-FIN-2).

the operator, 2026-12-02: for the books he wants every document behind every money
movement of the rentals, safely filed: the platform's payout statement, its
commission invoice, the channel manager's reconciliation and invoices, the bank
statement. Until now that was a hand-kept sheet ("Doc Rules" R01-M03) with
around eighty open lines.

One row here is ONE expected document, not one per booking and rule (E7: the
sheet's logic produced 80 tasks for 25 bookings). A weekly payout that pays
three stays is one statement and one row; `booking_ids` says which stays.

What a row is for is `rule` (see services/rental_documents.py, where the rules,
their dates and the "where to get it" text live). A row is

    open    expected, not here yet; its month's task names it
    filed   the ERP put the document into the accountants' folder (from a mail,
            a drop or the inbox folder), `filing_id` says where
    done    closed without a file from the ERP: filed by hand, or not issued

The reminder is ONE task per month and person (`RentalDocumentTask`), not one
per row (RENT-FIN-5): a month has about seven documents, and seven tasks with
four dates were seven things to tick for one visit to one page.

`dedupe_key` is the idempotency, UNIQUE per company (the 15-B rule): the pass
that plans the documents runs after every mail sync and must find its own rows
again. `doc_ref` is the document's own number (an invoice number) when the ERP
read one; the mail reader uses it so a mail that arrives twice (two synced
mailboxes) files once.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

STATUS_OPEN = "open"
STATUS_FILED = "filed"
STATUS_DONE = "done"
STATUSES = (STATUS_OPEN, STATUS_FILED, STATUS_DONE)

#: Who gets the task (the operator’s rule): what the company's bank account needs goes
#: to the person who looks after it, everything else to the default owner.
OWNER_DEFAULT = "default"
OWNER_BANK = "bank"


class RentalExpectedDocument(SQLModel, table=True):
    __tablename__ = "rental_expected_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "dedupe_key", name="uq_rental_docs_tenant_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    rule: str = Field(index=True)
    dedupe_key: str
    title: str
    #: The document's own number once known (invoice number, payout id).
    doc_ref: Optional[str] = Field(default=None, index=True)

    #: The property the document is about, where there is one (a platform
    #: issues one commission invoice per listed property).
    property_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("properties.id", ondelete="SET NULL"), nullable=True),
    )
    #: The stays behind it, for the list. Ids of THIS company's bookings only.
    booking_ids: list = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]")
    )

    #: Which month folder it belongs in (the document's own date).
    file_day: date
    #: The month the document is ABOUT (its first day): the commission for March
    #: is issued in April and filed there, and belongs to March all the same.
    month: date = Field(index=True)
    available_from: date
    due_on: date
    owner_role: str = Field(default=OWNER_DEFAULT)

    status: str = Field(default=STATUS_OPEN, index=True)
    filing_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("accounting_filings.id", ondelete="SET NULL"),
                         nullable=True, index=True),
    )
    mail_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
    )
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    closed_at: Optional[datetime] = None
    closed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class RentalDocumentTask(SQLModel, table=True):
    """The reminder for one month's documents, one per company and person.

    The row outlives its task. A task is hard-deleted (into the trash), which
    nulls `task_id`, and that is how a later pass knows the person wanted it
    gone: it is not made again. `closed_by_erp` tells the ERP closing it with
    the last document, which a document that comes later may undo, from a person
    ticking it off, which nothing undoes."""
    __tablename__ = "rental_document_tasks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "month", "user_id", name="uq_rental_document_tasks_month_user"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    month: date
    #: The list as the ERP wrote it last. A person who adds a line of their own
    #: owns the text from then on.
    written: str = Field(default="")
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False))
    task_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True),
    )
    closed_by_erp: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow)


#: How a document came in.
ORIGIN_DROP = "drop"
ORIGIN_MAIL = "mail"
ORIGIN_INBOX = "inbox"

#: What became of it.
READ_FILED = "filed"            # read, and a copy went to the accountants' folder
READ_NOTED = "noted"            # read, its figures are used, nothing (or nothing yet) to file
READ_UNREADABLE = "unreadable"  # ours, but its numbers do not prove themselves
READ_IGNORED = "ignored"        # a mail attachment that is none of ours


class RentalDocumentRead(SQLModel, table=True):
    """One file the ERP has read (RENT-FIN-5): what it is and what it says.

    The memory that makes reading idempotent: the same bytes of the same company
    are read once (`sha256`, UNIQUE per company), whichever way they came and
    whatever they were called. `facts` is the reading itself
    (services/rental_doc_reader.Reading.facts), kept because one document
    explains another that may come weeks later: a fee invoice before the payout
    it belongs to, a commission invoice before the payout statement."""
    __tablename__ = "rental_document_reads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sha256", name="uq_rental_document_reads_tenant_sha"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    sha256: str
    #: As it was called when it came. A label, never evidence.
    filename: str
    rule: str = Field(index=True)
    #: The document's own number, where it has one.
    number: Optional[str] = None
    #: The platform's number of the listed property.
    property_ref: Optional[str] = Field(default=None, index=True)
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    outcome: str = Field(default=READ_NOTED, index=True)
    reason: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    facts: dict = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False, server_default="{}"))
    filing_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("accounting_filings.id", ondelete="SET NULL"),
                         nullable=True, index=True),
    )
    mail_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
    )
    #: The draft made from a commission invoice that has to be paid.
    incoming_invoice_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("incoming_invoices.id", ondelete="SET NULL"), nullable=True),
    )
    origin: str = Field(default=ORIGIN_DROP)
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
