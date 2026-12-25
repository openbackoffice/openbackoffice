from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# Clause 3 of the employment contract. "indefinite" runs until terminated per clause 7;
# "fixed_term" expires on end_date unless extended in writing.
CONTRACT_TYPES = ["indefinite", "fixed_term"]


class EmploymentContract(SQLModel, table=True):
    __tablename__ = "employment_contracts"

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)

    version: int = Field(default=1)          # 1-based; a raise/renewal creates the next version
    start_date: date
    end_date: Optional[date] = None

    # Contract clause 3 ("Commencement and Duration") renders as one of two checkboxes.
    # Distinct from employees.employment_type (permanent/casual/...): that describes the
    # working arrangement, this the legal duration. A fixed_term contract must carry an
    # end_date; indefinite must not.
    contract_type: str = Field(default="indefinite")   # see CONTRACT_TYPES

    # Clause 2 (Position and Duties). reports_to/department are plain text, not FKs:
    # they print on paper and may name someone who has no user account.
    reports_to: Optional[str] = None
    department: Optional[str] = None
    # Bullet list under clause 2 — ["Maintain the garden", ...]. Per contract version, so
    # a role change is traceable through the version chain like compensation is.
    duties: list = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )

    # Clause 4 (Working Hours). Free text, e.g. "08:00 – 16:00, Monday to Friday" — the
    # tenant A template splits the year into summer (Sep–Apr) and winter (May–Aug).
    summer_hours: Optional[str] = None
    winter_hours: Optional[str] = None

    # Controls whether the discretionary 13th-cheque clause is printed at all. The clause
    # must stay worded as voluntary — a promised 13th cheque becomes an enforceable claim,
    # which is the whole point of the 4b "discretionary" decision (see D2).
    thirteenth_cheque_eligible: bool = Field(default=False)

    # Compensation captured PER version — this is what makes salary history traceable
    # (the operator’s Chantel case: two raises = two superseding versions, each recording the
    # terms of its period). Nullable so an early/partial contract record still works.
    salary_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    hourly_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    daily_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))

    # Optional pointer to the signed PDF (a stored EmployeeDocument path or an
    # OneDrive/email link) — same "link, not a second upload" pattern as
    # crm_notes.document_url / incoming_invoices.external_ref. The actual file upload
    # path is POST /staff/employees/{id}/documents (doc_type=contract).
    content_pdf_path: Optional[str] = None

    # Self-referential version chain: the CURRENT contract has superseded_by_id = NULL;
    # each older version points at the one that replaced it (same shape as invoices).
    superseded_by_id: Optional[int] = Field(default=None, foreign_key="employment_contracts.id")

    signed_at: Optional[datetime] = None
    uploaded_at: datetime = Field(default_factory=datetime.utcnow)
    uploaded_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
