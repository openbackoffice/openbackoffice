"""
Employee reviews ("Jahresgespräch", Session 4b — rebuilt onto cycles in 4d).

Held on the employee's hire-date ANNIVERSARY (decision D1), not in December: the
anniversary is when the leave cycle turns over, and that is the only moment when
"carry unused days forward" has an unambiguous target. `year` stays the calendar
year the conversation happens in — a 12-month cycle has exactly one anniversary
per calendar year, so one review per employee per year still holds.

Both sides prepare highlights/lowlights/general independently (the employee side
comes in via the 4f magic link, or is entered on-behalf), release their input to
the other side, then discuss and complete in person. Since 4g the release gate is
REAL: an open review's un-released employee side is withheld from API responses
(see _review_out) — before that, the flag existed but filtered nothing, and the
"release" button was decorative. Completion records the negotiated outcome and is
the ONLY path that grants an annual-leave carry-over into the next cycle (default
at cycle end is forfeit).

The 13th cheque is NOT decided here — it moved to its own December round in 4d
(see thirteenth_cheque.py, decision D2).

Strictly tenant-bound (class 4), like the rest of the staff module.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.api.v1.deps import current_user
from app.models.annual_review import AnnualReview, RATING_SCALE
from app.models.employee import Employee
from app.models.leave_type import LeaveType
from app.models.tenant import Tenant
from app.models.user import User
from app.services import leave_balance, leave_cycles
from app.services.pdf import render_annual_review_pdf
from app.utils.workdays import tenant_working_days

router = APIRouter(prefix="/staff", tags=["staff-reviews"])


# ── Schemas ──────────────────────────────────────────────────────

class ReviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int = PydField(ge=2020, le=2100)


class ReviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_highlights: Optional[str] = None
    employee_lowlights: Optional[str] = None
    employee_general: Optional[str] = None
    manager_highlights: Optional[str] = None
    manager_lowlights: Optional[str] = None
    manager_general: Optional[str] = None
    # Employer-side rating (D9) — the Proof of Work Certificate reads it from here.
    # Validated against RATING_SCALE in the handler, like other vocabulary fields.
    punctuality: Optional[str] = None
    reliability: Optional[str] = None
    rating_note: Optional[str] = None
    document_url: Optional[str] = None
    employee_input_released: Optional[bool] = None
    manager_input_released: Optional[bool] = None


class ReviewComplete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    carry_over_days: Optional[Decimal] = PydField(default=None, ge=0)
    days_paid_out: Optional[Decimal] = PydField(default=None, ge=0)
    outcome_note: Optional[str] = None


class ReviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    year: int
    # The incoming cycle this review opens — where a carry-over lands.
    cycle_start: date
    cycle_end: date
    status: str
    employee_highlights: Optional[str]
    employee_lowlights: Optional[str]
    employee_general: Optional[str]
    manager_highlights: Optional[str]
    manager_lowlights: Optional[str]
    manager_general: Optional[str]
    punctuality: Optional[str]
    reliability: Optional[str]
    rating_note: Optional[str]
    document_url: Optional[str]
    employee_input_released: bool
    manager_input_released: bool
    # True = the employee prep fields above were withheld from THIS response
    # (review still open, employee side not released, no reveal requested).
    # The UI keys its covered card off this instead of guessing from nulls —
    # a released-but-empty side and a withheld side must not look the same.
    employee_input_withheld: bool = False
    carry_over_days: Optional[Decimal]
    days_paid_out: Optional[Decimal]
    outcome_note: Optional[str]
    completed_at: Optional[datetime]
    completed_by_user_id: Optional[int]
    created_at: datetime


# ── Helpers ──────────────────────────────────────────────────────

async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


async def _require_review(
    session: AsyncSession, review_id: int, user: User
) -> tuple[AnnualReview, Employee]:
    review = await session.get(AnnualReview, review_id)
    if not review:
        raise HTTPException(404, "Review not found")
    emp = await _require_employee(session, review.employee_id, user)
    return review, emp


def _review_out(r: AnnualReview, *, reveal_employee: bool = False) -> ReviewOut:
    """Serialize a review, WITHHOLDING the employee prep side while the review
    is open and that side has not been released (Session 4g — before this, the
    release button flipped a flag nobody enforced, and the manager could read
    the employee's notes in the network tab before writing their own: exactly
    the anchoring the two-step 4b design was meant to prevent).

    The manager side is never filtered here: the authed UI *is* the manager
    side (all three users are the employer), and the employee-facing paths —
    the self-service prep page and the review PDF — already gate it themselves.

    reveal_employee=True is the deliberate on-behalf path (an employee without
    a device dictates their side to a user): an explicit opt-in per request,
    not a leak — the gate exists to prevent accidental reading, not to hide
    data from equal-rights admins.
    """
    data = r.model_dump(exclude={"updated_at"})
    withheld = (
        r.status != "completed"
        and not r.employee_input_released
        and not reveal_employee
    )
    if withheld:
        data["employee_highlights"] = None
        data["employee_lowlights"] = None
        data["employee_general"] = None
    return ReviewOut(**data, employee_input_withheld=withheld)


def _review_cycle(emp: Employee, year: int) -> leave_cycles.LeaveCycle:
    """The leave cycle the review for `year` opens: the one starting on the
    employee's anniversary within that calendar year (D1)."""
    if emp.hire_date is None:
        raise HTTPException(
            400, "Employee has no hire date — the review cycle derives from it"
        )
    if year < emp.hire_date.year:
        raise HTTPException(
            400,
            f"{year} precedes the hire date ({emp.hire_date.isoformat()}) — no leave cycle starts then",
        )
    anniversary = leave_cycles.add_months(
        emp.hire_date, leave_cycles.ANNUAL_CYCLE_MONTHS * (year - emp.hire_date.year)
    )
    return leave_cycles.annual_cycle(emp.hire_date, anniversary)


# ── Routes ───────────────────────────────────────────────────────

@router.post("/employees/{employee_id}/reviews", response_model=ReviewOut, status_code=201)
async def create_review(
    employee_id: int,
    body: ReviewCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    existing = (await session.exec(
        select(AnnualReview).where(
            AnnualReview.employee_id == emp.id, AnnualReview.year == body.year
        )
    )).first()
    if existing:
        raise HTTPException(409, f"A review for {body.year} already exists for this employee")
    cycle = _review_cycle(emp, body.year)
    review = AnnualReview(
        employee_id=emp.id, year=body.year,
        cycle_start=cycle.start, cycle_end=cycle.end,
    )
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return _review_out(review)


@router.get("/employees/{employee_id}/reviews", response_model=list[ReviewOut])
async def list_reviews(
    employee_id: int,
    reveal_employee: bool = Query(default=False),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    result = await session.exec(
        select(AnnualReview)
        .where(AnnualReview.employee_id == employee_id)
        .order_by(AnnualReview.year.desc())
    )
    return [_review_out(r, reveal_employee=reveal_employee) for r in result.all()]


@router.get("/reviews/{review_id}", response_model=ReviewOut)
async def get_review(
    review_id: int,
    reveal_employee: bool = Query(default=False),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    review, _ = await _require_review(session, review_id, user)
    return _review_out(review, reveal_employee=reveal_employee)


@router.patch("/reviews/{review_id}", response_model=ReviewOut)
async def update_review(
    review_id: int,
    body: ReviewUpdate,
    # The on-behalf editor saves employee fields and needs them echoed back —
    # without this, the text someone just typed would come back as null.
    reveal_employee: bool = Query(default=False),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    review, _ = await _require_review(session, review_id, user)
    if review.status == "completed":
        raise HTTPException(409, "Completed reviews are read-only")
    data = body.model_dump(exclude_unset=True)
    for field in ("punctuality", "reliability"):
        value = data.get(field)
        if value is not None and value not in RATING_SCALE:
            raise HTTPException(
                400, f"{field} must be one of {', '.join(RATING_SCALE)}"
            )
    for field, value in data.items():
        setattr(review, field, value)
    review.updated_at = datetime.utcnow()
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return _review_out(review, reveal_employee=reveal_employee)


@router.get("/reviews/{review_id}/pdf")
async def review_pdf(
    review_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The review sheet for the conversation: printed, marked up, signed, filed.

    Rendered live from the DB, never persisted — the signed copy lives in OneDrive and
    is linked via review.document_url (4e storage decision: link, not upload).
    """
    review, emp = await _require_review(session, review_id, user)
    tenant = await session.get(Tenant, emp.tenant_id)
    completed_by = (
        await session.get(User, review.completed_by_user_id)
        if review.completed_by_user_id else None
    )
    # WeasyPrint is synchronous — same sync-in-async pragma as the other PDFs.
    pdf_bytes = await run_in_threadpool(
        render_annual_review_pdf, review, emp, tenant,
        completed_by.name if completed_by else None,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'inline; filename="annual-review-{emp.last_name.lower()}-{review.year}.pdf"'
        },
    )


@router.post("/reviews/{review_id}/complete", response_model=ReviewOut)
async def complete_review(
    review_id: int,
    body: ReviewComplete,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Close the review with its negotiated leave outcome. Needs `staff: manage`.

    `current_user` rather than `admin_user` since the 2026-09-18 permission round
    (see `leave.decide_request` for the reasoning): whoever SAT in the review is
    who closes it, and that is a staff-module verb, not a system-administration
    one. The method rule still requires "manage", so a read-only holder cannot.

    The carry-over moves days across the anniversary the review sits on: they are
    drawn from the OUTGOING cycle (the one just ending) and land in the INCOMING
    one (review.cycle_start, the cycle this review opens) — assumption A5. Days
    paid out are debited from the outgoing cycle instead: they were exchanged for
    money, so they must not also remain takeable.

    Validation: carry_over + days_paid_out can't exceed what is left in the
    outgoing cycle — both come out of the same unused-days pool.

    The 13th cheque is not part of this: see the December round (D2).
    """
    review, emp = await _require_review(session, review_id, user)
    if review.status == "completed":
        raise HTTPException(409, "Review already completed")

    days_granted = (body.carry_over_days or Decimal("0")) + (body.days_paid_out or Decimal("0"))
    if days_granted > 0:
        if leave_balance.is_quota_exempt(emp):
            raise HTTPException(400, "Employee is quota-exempt (casual/contractor) — no leave days to carry over")
        annual_type = (await session.exec(
            select(LeaveType).where(
                LeaveType.tenant_id == emp.tenant_id, LeaveType.code == "annual"
            )
        )).first()
        if not annual_type:
            raise HTTPException(400, "No 'annual' leave type configured for this tenant — seed leave types first")

        incoming = leave_cycles.annual_cycle(emp.hire_date, review.cycle_start)
        outgoing = leave_cycles.previous_cycle(
            emp.hire_date, incoming, leave_cycles.ANNUAL_CYCLE_MONTHS
        )
        if outgoing is None:
            raise HTTPException(
                400,
                f"The cycle starting {incoming.start.isoformat()} is this employee's first — "
                "there is no previous cycle to carry days over from",
            )

        tenant = await session.get(Tenant, emp.tenant_id)
        working_days = tenant_working_days(tenant)
        outgoing_policy = await leave_balance.get_or_create_policy(
            session, emp, annual_type, outgoing, working_days
        )
        remaining = leave_balance.remaining_days(outgoing_policy)
        if days_granted > remaining:
            raise HTTPException(
                400,
                f"carry_over_days + days_paid_out ({days_granted}) exceeds the days left in "
                f"the cycle ending {outgoing.end.isoformat()} ({remaining})",
            )
        if body.carry_over_days:
            incoming_policy = await leave_balance.get_or_create_policy(
                session, emp, annual_type, incoming, working_days
            )
            incoming_policy.carry_over_from_previous = body.carry_over_days
            incoming_policy.updated_at = datetime.utcnow()
            session.add(incoming_policy)
        if body.days_paid_out:
            outgoing_policy.used_days = outgoing_policy.used_days + body.days_paid_out
            outgoing_policy.updated_at = datetime.utcnow()
            session.add(outgoing_policy)

    review.carry_over_days = body.carry_over_days
    review.days_paid_out = body.days_paid_out
    review.outcome_note = body.outcome_note
    review.status = "completed"
    review.completed_at = datetime.utcnow()
    review.completed_by_user_id = user.id
    review.updated_at = review.completed_at
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return _review_out(review)
