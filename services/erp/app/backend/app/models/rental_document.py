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

    open    expected, not here yet; it has a task with a due date and an owner
    filed   the ERP put the document into the accountants' folder (from a mail
            or an upload), `filing_id` says where
    done    closed without a file from the ERP: filed by hand, not issued, or
            the person deleted its task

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
    task_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"),
                         nullable=True, index=True),
    )
    #: Set once a task was made. A task is hard-deleted (into the trash), which
    #: nulls `task_id`; without this flag the next pass could not tell "never
    #: had one" from "the person deleted it" and would make it again.
    task_made: bool = Field(default=False)

    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    closed_at: Optional[datetime] = None
    closed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
