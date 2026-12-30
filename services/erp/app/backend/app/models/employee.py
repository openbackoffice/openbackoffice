from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# Staff is a strictly tenant-BOUND module (unlike CRM/Tasks/Cockpit, which are
# cross-tenant): a personnel record belongs to exactly one company and must never
# leak across tenants. Every endpoint filters by the caller's active tenant and
# by-id access 404s on a tenant mismatch (anti-enumeration, like CRM Session 1).
EMPLOYMENT_TYPES = ["permanent", "part_time", "casual", "contractor"]

# Free-form on purpose: these print onto the Employee Information Form (section A)
# and exist to match what SARS/UIF registration asks for. They are NOT used in any
# logic — never branch on gender or marital status.
GENDERS = ["male", "female", "other", "prefer_not_to_say"]
MARITAL_STATUSES = ["single", "married", "divorced", "widowed", "life_partner"]

# Why an employment ended (END-EMP-1). The certificate of service prints it only
# at the employee's request, so the stored value never reaches it on its own.
TERMINATION_REASONS = [
    "mutual_agreement", "resignation", "dismissal", "retrenchment",
    "contract_expired", "retirement", "death", "other",
]


class Employee(SQLModel, table=True):
    __tablename__ = "employees"
    # Email is unique per tenant, not globally — the same person could in theory be
    # recorded under both companies. NULL emails don't collide (Postgres treats NULLs
    # as distinct), so an incompletely-filled staff sheet without an email is fine.
    # Declared here (not only in the migration) because the test DB builds its schema
    # via SQLModel.metadata.create_all(), not Alembic (see architecture.md test note).
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_employee_tenant_email"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    first_name: str
    last_name: str

    # Sensitive PII — stored in PLAINTEXT (the operator’s scope-sync choice 2026-07-15,
    # consistent with incoming_invoices bank details). Encryption-at-rest stays a
    # later project-wide refactoring. POPIA: never log these raw.
    id_number: Optional[str] = None          # SA ID / passport number
    tax_number: Optional[str] = None         # "VAT/TAX Number" on the info form
    # SARS income tax reference — a DIFFERENT number than tax_number above; the
    # Employee Information Form (section C) has both as separate rows.
    sars_income_tax_ref: Optional[str] = None
    uif_reference_no: Optional[str] = None
    # Whether this person needs a work permit at all — SA citizens / permanent
    # residents do not, foreign nationals do (old system: "Work Permit (foreign
    # nationals)"). Explicit rather than inferred from nationality: a permanent
    # resident is not a citizen yet needs no permit either, and "permit needed but the
    # number isn't on file yet" is a real state the permit fields alone can't express.
    work_permit_required: bool = Field(default=False)
    work_permit_number: Optional[str] = None
    work_permit_expires: Optional[date] = None

    date_of_birth: Optional[date] = None
    gender: Optional[str] = None             # see GENDERS
    marital_status: Optional[str] = None     # see MARITAL_STATUSES
    nationality: Optional[str] = None

    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None              # unique per tenant, see __table_args__

    # Who to call if something happens at work (Session 26). Deliberately three
    # plain columns rather than a related "contacts" table: the form asks for one
    # name and one number, and a second contact has never come up. They are NOT
    # in change_log.TRACKED_EMPLOYEE_FIELDS — that list is bank/ID/pay, the fields
    # where "who changed this, and from what" has money behind it, and adding
    # boring-but-frequent columns to it would bury the rows that matter.
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None

    # Passport-style photo for the personnel file (D67, built in Session 16).
    # Relative path under /app/data, resolved and served ONLY through the
    # authenticated GET /staff/employees/{id}/photo — deliberately NOT the public
    # /media/avatars mount that user avatars use. A user avatar is a face the
    # holder chose to publish inside the app; a staff photo is a row of a class-4
    # personnel file, and Staff is the module that keeps ID numbers and health
    # data. Same reasoning as staff_documents.py.
    photo_path: Optional[str] = None

    # Own bank details (where salary is paid to) — plaintext, see PII note above.
    bank_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_account_holder: Optional[str] = None  # may differ from the employee's own name

    # Registration status, printed on the info form (section C) for the accountant.
    # Booleans, not free text: the form's wording ("all employees earning < R17,712/month
    # are registered" / "below PAYE threshold — verify with accountant") is boilerplate
    # that belongs in the template, not in per-employee data.
    uif_contributor: bool = Field(default=True)
    paye_applicable: bool = Field(default=False)

    position: Optional[str] = None
    hire_date: Optional[date] = None
    employment_type: str                     # see EMPLOYMENT_TYPES
    # The two inputs the rate calculation needs (rate = f(hours/day, days/week)). Both
    # nullable: for an incompletely-filled record the calculator falls back to the
    # company standard (7h, 5 days) and says so. days is a small int (a week has 7).
    working_hours_per_day: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(4, 2), nullable=True))
    working_days_per_week: Optional[int] = None

    # Current compensation (denormalised snapshot for quick access). The traceable
    # HISTORY of changes lives in employment_contracts versions (Chantel's raises).
    salary_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    hourly_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))
    daily_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(12, 2), nullable=True))

    # Skills the employee LEARNED here — the substance of the Proof of Work Certificate
    # (Elton: tiling, flooring). Decision D12 (the operator, 2026-07-16): maintained as we go,
    # NOT reconstructed at issuing time — nobody remembers three years later what someone
    # picked up, and that memory gap is exactly what makes the certificate worthless to
    # the person it is supposed to help.
    # Shape: [{"skill": str, "acquired_on": "YYYY-MM-DD"|None, "note": str|None}]
    skills_acquired: list = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )

    is_active: bool = Field(default=True)

    # End of employment (END-EMP-1), see services/employment_end.py. Written only
    # by /staff/employees/{id}/employment-end; is_active follows the end date.
    last_working_day: Optional[date] = None
    employment_end_date: Optional[date] = None   # paid until, inclusive
    termination_reason: Optional[str] = None     # see TERMINATION_REASONS

    # OneDrive folder for this personnel file (FB4). Same shape and same rule as
    # the CRM's `persons.onedrive_folder_url`: a URL, never an upload.
    #
    # It sits BESIDE the per-document links on the Documents tab rather than
    # replacing them. D166 made `EmployeeDocument` link-only because the operator
    # wants OneDrive as the single source of documents; this is the other half
    # of that thought — the folder those documents live in, reachable in one
    # click instead of one-by-one.
    onedrive_folder_url: Optional[str] = None

    # Optional link into the CRM (the same human may also be a Person record).
    crm_person_id: Optional[int] = Field(default=None, foreign_key="persons.id")
    # Optional link to a login account. Dormant since 4a ("Employee = HR record
    # WITHOUT a login"); Session 12 (D46) makes it load-bearing: if this points at
    # a user, that user's /me self-area resolves to THIS record — own balance, own
    # leave requests, own review prep, and nothing else. It grants no access to the
    # Staff module; a colleague without the staff module still cannot open anyone
    # else's file. The 4f magic link and the 4b kiosk stay in place next to it as
    # the low-barrier path for people without a device or account.
    user_account_id: Optional[int] = Field(default=None, foreign_key="users.id")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
