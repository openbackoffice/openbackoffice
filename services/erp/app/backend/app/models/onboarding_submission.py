"""
Employee onboarding submission (Session 26) — what a new hire filled in about
themselves, waiting for HR to look at it.

**This table exists so the public endpoint never touches `employees`.** HR
creates the personnel record first (name, position, pay, contract) and sends an
onboarding link; the new hire completes the file on their phone. What they type
lands HERE, as a proposal. HR then transfers it field by field through the
authenticated update path, so `identity_sync` and the change log see the write
exactly as they see a typed one. The same shape as the suggestion queue built in
Session 27: the system prepares, a person decides.

Two consequences worth stating, because both were decisions and not accidents:

- `payload` holds ONLY the whitelisted onboarding fields (`ONBOARDING_FIELDS` in
  the API module). It is not a scratch area — an unknown key here would be a
  field nobody validated arriving on a public route.
- `competency_result` is a SEPARATE column, never mixed into `payload`. It
  carries two things in sequence: the raw answers (written while the wizard
  runs) and the section scores the server computes at submit. Payload is the
  employee's own data; this is a measurement about them, and the two have
  different readers (`payload` feeds the transfer UI, this one is manage-only).
"""
from datetime import datetime
from typing import Final, Optional

from sqlalchemy import Column, ForeignKey, Index, Integer, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

#: Where a submission stands. `draft` while the new hire is still typing,
#: `submitted` once they press send (the only state that asks HR for an action),
#: then `applied` or `rejected` once HR has dealt with it.
#:
#: Deliberately NOT a status on the Employee: an employee is active or not, and
#: "onboarding" is a property of this process, not of the person. Adding a
#: lifecycle column to `employees` would put a second, competing answer next to
#: `is_active` for every screen that asks whether someone works here.
SUBMISSION_STATUSES: Final[tuple[str, ...]] = ("draft", "submitted", "applied", "rejected")

#: The states in which a submission is still the ONE live onboarding process for
#: this employee. The partial unique index below is scoped to exactly these.
OPEN_STATUSES: Final[tuple[str, ...]] = ("draft", "submitted")

#: Who put a value into the draft. `office` = pre-filled from the personnel
#: record when the link was minted, `scan` = read off a photographed document and
#: ACCEPTED by the person, `typed` = they wrote it themselves.
#:
#: The three are ranked in exactly one place and in one direction: a scan may
#: fill an EMPTY field, and may never silently replace an `office` or `typed`
#: value — it offers, and the person chooses. Same shape as the HR review one
#: level up: the system prepares, a human decides.
FIELD_ORIGINS: Final[tuple[str, ...]] = ("office", "scan", "typed")

#: What the office pre-fills into a fresh draft. Deliberately SHORT.
#:
#: These three already appear on the wizard's welcome screen, so pre-filling them
#: reveals nothing a holder of the link cannot see anyway. Everything else stays
#: out even when HR has it — `id_number`, `date_of_birth`, the bank block, and
#: also `address` and `phone`. Those are the fields whose leak through a
#: forwarded URL is the whole reason for D15, and for a NEW hire the office
#: rarely has them, so excluding them costs almost nothing and keeps the promise
#: easy to state (the operator’s scope answer, 2026-08-12).
OFFICE_PREFILL_FIELDS: Final[tuple[str, ...]] = ("first_name", "last_name", "email")

#: What a photo in the wizard is of. `bank_card` is here so OCR can read an
#: account number off it, and it is the one kind that can NEVER be transferred
#: into the personnel file (D15): once the four bank fields are in the record,
#: the picture has done its job, and filing it would be one more copy of bank
#: PII rather than one fewer.
PHOTO_KINDS: Final[tuple[str, ...]] = ("id_copy", "bank_card", "work_permit", "other")

#: Which photo kinds may become a document in the personnel file, and as what.
#:
#: `bank_card` is ABSENT, and its absence is the rule rather than an oversight:
#: once the four bank fields are on the record the picture has done its job, and
#: filing it would add a copy of bank PII instead of removing one (D15). The
#: review UI reads this map to decide whether "Add to documents" is offered at
#: all, and the transfer path reads it again — a card can only be discarded, on
#: both sides.
PHOTO_KIND_TO_DOC_TYPE: Final[dict[str, str]] = {
    "id_copy": "id_copy",
    "work_permit": "work_permit",
    "other": "other",
}


class OnboardingSubmission(SQLModel, table=True):
    __tablename__ = "onboarding_submissions"
    __table_args__ = (
        # ONE open onboarding process per employee.
        #
        # A partial index, NOT a UniqueConstraint: an unconditional constraint
        # would be correct exactly once and then wrong forever — after the first
        # transfer, every later submission for the same person (a re-hire, a
        # second attempt after a rejection) would collide with the closed row
        # that is only kept as a record.
        #
        # Declared on the MODEL and not only in the migration because the test
        # database is built by SQLModel.metadata.create_all() rather than by
        # Alembic (architecture.md, test note). A rule that lives only in the
        # migration is a rule the suite never exercises. The test DB is Postgres,
        # so postgresql_where genuinely applies there.
        Index(
            "uq_onboarding_submission_open_per_employee",
            "employee_id",
            unique=True,
            postgresql_where=text("status IN ('draft', 'submitted')"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Domain table, so it carries the company like every other one — copied from
    #: the employee at creation rather than joined for, same reasoning as
    #: `document_intake_files.tenant_id`.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)

    #: The link most recently issued for this submission — a POINTER, not
    #: history. It is re-pointed when HR mints a fresh link for an unfinished
    #: submission (an expired link must not strand half-typed answers), so it
    #: answers "which link is live" and nothing else. The audit trail of every
    #: link ever issued lives in `staff_access_tokens`, which is append-only.
    #:
    #: Deliberately unlike `leave_requests.self_service_token_id`, which records
    #: WHICH link produced a finished request and is therefore immutable.
    token_id: Optional[int] = Field(
        default=None, foreign_key="staff_access_tokens.id", index=True
    )

    #: The whitelisted fields the new hire filled in. Keys are validated against
    #: ONBOARDING_FIELDS on the way in; nothing else can ever get here.
    payload: dict = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )

    #: Where each value in `payload` came from: {field: "office"|"scan"|"typed"}.
    #:
    #: Beside the payload rather than inside it, for the same reason as
    #: `competency_result`: `payload` has the property that every key is an
    #: Employee column (bar one), and the transfer path leans on that. This is
    #: metadata ABOUT those values, not another value.
    #:
    #: It exists because three writers fill one draft — the office pre-fills, a
    #: scan reads, the person types — and without provenance the reviewer sees
    #: only "they entered X" and cannot tell a deliberate correction from
    #: something OCR guessed off a blurry photo (the operator, click-through
    #: 2026-08-12). Purely informational: nothing branches on it, so a client
    #: that lied about it would mislead a reader, not gain a permission.
    payload_origin: Optional[dict] = Field(
        default=None, sa_column=Column(JSONB, nullable=True)
    )

    #: The skills check, when the link was minted with one. Shape:
    #: {"answers": [{"task_id": int, "answer": str, "answered_at": iso}],
    #:  "sections": {"numeracy": {"correct": int, "total": int}, ...}}
    #: `answers` arrives while the wizard runs; `sections` is computed server-side
    #: at submit. `writing` never gets a score — see the module docstring of the
    #: competency routes.
    competency_result: Optional[dict] = Field(
        default=None, sa_column=Column(JSONB, nullable=True)
    )

    #: OCR calls made from this submission. Counts ATTEMPTS, not successes: a
    #: budget that only counts what worked is a budget an attacker never reaches.
    ocr_scan_count: int = Field(default=0)

    status: str = Field(default="draft", index=True)  # see SUBMISSION_STATUSES
    submitted_at: Optional[datetime] = None

    reviewed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    reviewed_at: Optional[datetime] = None
    #: Mandatory when rejecting or returning; the reason is shown back to the new
    #: hire on a return, and to HR on the file after a rejection.
    review_note: Optional[str] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class OnboardingPhoto(SQLModel, table=True):
    """A photo the new hire took in the wizard.

    Files live under /app/data/onboarding/{submission_id}/ — the same
    host-persisted bind mount as staff documents, and served ONLY through
    authenticated (HR) or token-bound (own submission) endpoints. Never a public
    /media mount: this is a picture of an ID document.

    **The directory is a corridor, not an archive.** Transferring the submission
    keeps the photos HR ticked as personnel documents and deletes the rest;
    rejecting deletes all of them. Nothing is supposed to still be here once the
    submission is closed — otherwise ID copies sit on the disk and in every
    backup because somebody forgot a checkbox.
    """
    __tablename__ = "onboarding_photos"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: CASCADE stated here and not only in the migration, for the same reason as
    #: document_intake_files: the suite builds its schema from this model, so a
    #: delete rule declared only in Alembic is a rule no test ever runs.
    submission_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("onboarding_submissions.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    kind: str  # see PHOTO_KINDS
    #: Relative to /app/data, resolved at serve time — the stored value never
    #: contains an absolute or parent path (staff_documents.py pattern).
    file_path: str
    content_type: str
    size_bytes: int
    created_at: datetime = Field(default_factory=datetime.utcnow)
