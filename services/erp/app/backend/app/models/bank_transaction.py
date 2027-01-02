from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import regional

# pending: just imported, no review yet. categorized: assigned a category, no invoice match.
# matched: linked to a specific outgoing or incoming invoice. Per scoping-decisions.md's
# "Bank-Ledger Konzept" (3 states, the contract doc) — no separate "ignored" state.
BANK_TRANSACTION_STATUSES = ["pending", "categorized", "matched"]


class BankTransactionRaw(SQLModel, table=True):
    __tablename__ = "bank_transactions_raw"
    __table_args__ = (
        UniqueConstraint("tenant_id", "bank_account", "line_key", name="uq_bank_raw_tenant_account_line"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    bank_account: str  # free-text label entered at upload time, e.g. "the bank Cheque"
    import_batch_id: str = Field(index=True)  # uuid4 hex, shared by every row from one CSV upload

    date: date
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))  # negative = expense, positive = income
    # NI-2 b2: the installation's currency when the writer names none. Every
    # route that creates one of these sets the company's own explicitly.
    currency: str = Field(default_factory=lambda: regional.current().currency)
    counterparty: str  # generic CSV "Description" column
    memo: Optional[str] = None  # generic CSV "Reference" column
    balance_after: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))

    #: Day, amount and balance of a line read from a statement (RENT-FIN-5).
    #: Statements overlap as a rule, and these three are the same in every
    #: format the bank prints. NULL for the generic CSV import, whose files
    #: carry no balance that could be relied on.
    line_key: Optional[str] = None

    raw_data: dict = Field(default_factory=dict, sa_column=Column(JSONB))  # original CSV row, for debugging
    status: str = Field(default="pending")  # see BANK_TRANSACTION_STATUSES

    created_at: datetime = Field(default_factory=datetime.utcnow)


class LedgerEntry(SQLModel, table=True):
    __tablename__ = "ledger_entries"

    id: Optional[int] = Field(default=None, primary_key=True)
    raw_transaction_id: int = Field(foreign_key="bank_transactions_raw.id", unique=True)

    category: Optional[str] = None
    matched_invoice_id: Optional[int] = Field(default=None, foreign_key="invoices.id")
    matched_incoming_invoice_id: Optional[int] = Field(default=None, foreign_key="incoming_invoices.id")
    matched_person_id: Optional[int] = Field(default=None, foreign_key="persons.id")
    matched_company_id: Optional[int] = Field(default=None, foreign_key="companies.id")

    confirmed_by_user_id: int = Field(foreign_key="users.id")
    confirmed_at: datetime = Field(default_factory=datetime.utcnow)
    notes: Optional[str] = None


# Hardcoded for MVP (Session 3b default, not challenged by the operator at scope-sync) — a simple
# static list is enough for a 3-person team; promoting to a per-tenant table is easy later
# if the list ever needs to grow or vary between tenant A and tenant B.
BANK_CATEGORIES = [
    "Payroll", "Utilities", "Diesel", "Maintenance",
    "RentIncome", "Interest", "BankFees", "Other",
]
