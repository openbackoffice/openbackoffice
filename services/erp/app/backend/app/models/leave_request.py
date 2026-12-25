from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text
from sqlmodel import Field, SQLModel

# draft -> submitted -> approved | rejected; approved/submitted -> cancelled.
# rejected is terminal (a new attempt = a new draft). All transitions are enforced
# in services/leave_workflow.py — never by ad-hoc status writes.
LEAVE_REQUEST_STATUSES = ["draft", "submitted", "approved", "rejected", "cancelled"]


class LeaveRequest(SQLModel, table=True):
    __tablename__ = "leave_requests"

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    leave_type_id: int = Field(foreign_key="leave_types.id")

    start_date: date
    end_date: date
    # Working days in range (tenant working-day config minus ZA public holidays),
    # recomputed on every create/edit — never client-supplied.
    workdays_count: Decimal = Field(sa_column=Column(Numeric(5, 2), nullable=False))

    status: str = Field(default="draft", index=True)  # see LEAVE_REQUEST_STATUSES
    reason: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # Half a day off (Session 4h, D22: fractional credits need a fractional way
    # out). Only valid on single-day requests, and currently only enabled for
    # time_off_in_lieu — extending it to quota types would push fractions into
    # the int-based cycle segmentation, deliberately deferred. A half-day request
    # still blocks its whole date in the overlap check.
    half_day: bool = Field(default=False)

    # Peak season is a WARNING, not a hard block (the operator 2026-07-16: exceptions can
    # be approved when the situation allows — the approval step is the gate).
    peak_season_conflict: bool = Field(default=False)

    # Days by which an annual request runs ahead of what has accrued so far
    # (Session 4d, decision D6). Also a warning, never a block: BCEA-literal
    # grants the full 21 days from day 1 of the cycle, so taking them early is
    # the employee's right — the approver just gets to see it. NULL = covered.
    accrual_shortfall_days: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(5, 2), nullable=True)
    )

    # Backfilled pre-system leave sheets: recorded directly as approved, with a
    # link to the signed original (OneDrive/scan) — same pointer pattern as
    # crm_notes.document_url / employment_contracts.content_pdf_path.
    is_historic: bool = Field(default=False)
    document_url: Optional[str] = None

    # Admin-on-behalf is the normal flow (employees have no logins yet) — creator
    # is whichever of the three ERP users typed it in. NULL creator + a token id
    # below = the employee filed it themselves via a self-service magic link (4f).
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    self_service_token_id: Optional[int] = Field(
        default=None, foreign_key="staff_access_tokens.id"
    )
    submitted_at: Optional[datetime] = None
    decided_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    decided_at: Optional[datetime] = None
    decision_note: Optional[str] = None
    cancelled_at: Optional[datetime] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
