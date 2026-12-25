from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

REVIEW_STATUSES = ["open", "completed"]

# Rating vocabulary for the employer-side assessment (D9). Kept as words because these
# print verbatim onto the review PDF and the Proof of Work Certificate. Ordered best to
# worst; nothing branches on the order, it exists so the UI can render them in sequence.
RATING_SCALE = ["excellent", "good", "satisfactory", "needs_improvement"]


class AnnualReview(SQLModel, table=True):
    """Employee review ("Jahresgespräch"), held on the employee's hire-date
    anniversary (Session 4d, decision D1 — 4b held it in December for everyone).

    The anniversary is when the leave cycle turns over, and that is the only
    moment at which "carry unused days forward" has an unambiguous meaning. The
    13th cheque used to be decided here too; it moved to its own December round
    (ThirteenthChequeDecision, D2) because a budget round across everyone has a
    different rhythm than a conversation about one person.

    Both sides prepare independently (highlights / lowlights / general — the
    employee side is entered on-behalf or via the kiosk form, since staff have no
    logins), each side explicitly releases its input to the other, and the review
    is discussed and closed in person. Completion records the negotiated leave
    outcome: a carry-over and/or days paid out — the ONLY way unused days survive
    the cycle-end forfeit (see LeavePolicy.carry_over_from_previous).

    `year` stays the calendar year the conversation happens in: a 12-month cycle
    has exactly one anniversary per calendar year, so "one review per employee
    per year" still holds and the unique constraint survives the rebuild.
    """
    __tablename__ = "annual_reviews"
    __table_args__ = (
        UniqueConstraint("employee_id", "year", name="uq_annual_review_employee_year"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    year: int

    # The INCOMING cycle this review opens — the one a carry-over lands in. The
    # outgoing cycle it is drawn from is the one immediately before (A5). Stored
    # so the carry-over target stays auditable after the fact.
    cycle_start: date
    cycle_end: date

    status: str = Field(default="open")      # see REVIEW_STATUSES

    employee_highlights: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    employee_lowlights: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    employee_general: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    manager_highlights: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    manager_lowlights: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    manager_general: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # Employer-side assessment, discussed and signed off IN the meeting (it prints on
    # the review PDF). This is the ONLY place punctuality and reliability are recorded —
    # decision D9 (the operator, 2026-07-16): the Proof of Work Certificate reads its rating
    # from the most recent completed review instead of inventing one at issuing time.
    # Explicitly rejected: deriving either from absence/sick patterns, which would score
    # illness as a performance defect.
    # Word scale, not 1-5: a reference letter reads "punctuality: excellent", never "4/5".
    # These are manager-side fields and follow manager_input_released like the ones above.
    punctuality: Optional[str] = Field(default=None)      # see RATING_SCALE
    reliability: Optional[str] = Field(default=None)      # see RATING_SCALE
    rating_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # "Für die andere Seite freigeschaltet" — until released, one side's prep is
    # private to its author(s). The 4c UI hides unreleased input accordingly.
    employee_input_released: bool = Field(default=False)
    manager_input_released: bool = Field(default=False)

    # Outcomes, set on completion. The 13th cheque is NOT here — see D2 and
    # ThirteenthChequeDecision.
    carry_over_days: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(5, 2), nullable=True))
    days_paid_out: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(5, 2), nullable=True))
    outcome_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # OneDrive link to the signed, filed PDF — link, not upload (4e storage decision:
    # one truth, no HR PII duplicated onto the server). Same pattern as
    # leave_requests.document_url / crm_notes.document_url.
    document_url: Optional[str] = None

    completed_at: Optional[datetime] = None
    completed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
