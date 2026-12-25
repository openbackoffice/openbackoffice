"""
Employee self-service via magic link (Session 4f) — UNAUTHENTICATED routes.

An employee opens /self/{token} (sent to them via WhatsApp/mail by one of the
three ERP users) and runs exactly one HR process without a login: file a leave
request, or fill in their annual-review preparation. THE TOKEN IS THE IDENTITY —
there is no user, no session, no tenant switch. Everything derives from the
employee the token was minted for.

Threat model (why this is stricter than the kiosk): the kiosk writes into a
review inbox a human triages; these routes write into the REAL leave workflow
and the REAL review record. Hardening:

- 256-bit token (secrets.token_urlsafe(32)), only sha256 stored, unique-indexed
  lookup — unknown tokens 404 with no detail (nothing to enumerate).
- Hard expiry (default 48h), revocable, single-use: the FINAL submission consumes
  the token (scope-sync 2026-07-19). Viewing and saving a review-prep draft do
  not — multi-sitting prep works, a leaked link still dies on first use.
- Writes are confined to the token's OWN employee: a leave request for
  token.employee_id, or the three employee_* prep fields of the review the token
  was pinned to. Manager-side review input is never readable here (release gate).
- Context exposes first name + own leave balance only (scope-sync 2026-07-19) —
  never bank/ID/salary PII.
- Per-IP rate limit on every route. LAN-only is NOT a security argument here:
  a WhatsApp'd link leaves the LAN by definition.
- Sanity bounds on dates/field lengths so the public form cannot flood the
  approval queue with nonsense.
"""
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1 import self_common, self_onboarding
from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.annual_review import AnnualReview
from app.models.leave_request import LeaveRequest
from app.models.leave_type import ACCRUAL_CREDIT_BASED, LeaveType
from app.models.staff_access_token import StaffAccessToken
from app.models.tenant import Tenant
from app.models.user import User
from app.services import leave_workflow, notifications, system_email
from app.api.v1.leave import BalanceOut, build_balance_out
from app.utils.workdays import count_workdays, sast_today, tenant_working_days

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/self", tags=["self-service"])

# ── Rate limiting ────────────────────────────────────────────────
# Generous enough for a human filling a form, tight enough to blunt scripted
# probing. Its own bucket, deliberately: a busy Saturday at the till must not be
# able to lock this form out (see app/core/rate_limit.py).
rate_limit = FixedWindowRateLimiter(max_requests=30, window_seconds=60)


# ── Schemas ──────────────────────────────────────────────────────

class SelfLeaveTypeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    code: str
    name_display: str


class SelfRequestOut(BaseModel):
    """One of the employee's own pending/upcoming requests — shown so they don't
    double-file. Deliberately minimal."""
    model_config = ConfigDict(extra="forbid")
    leave_type_name: str
    start_date: date
    end_date: date
    workdays_count: Decimal
    status: str


class SelfLeaveContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    types: list[SelfLeaveTypeOut]
    balance: BalanceOut               # own balance incl. derivation (scope-sync: yes)
    upcoming_requests: list[SelfRequestOut]


class SelfReviewContext(BaseModel):
    """The employee's OWN prep fields only — manager input stays behind the
    release gate and is never exposed on a public route."""
    model_config = ConfigDict(extra="forbid")
    year: int
    employee_highlights: Optional[str]
    employee_lowlights: Optional[str]
    employee_general: Optional[str]


class SelfContextOut(BaseModel):
    """state != 'active' carries no employee data at all — a dead link reveals
    nothing beyond (for 'used') which kind of process it once was, so the page
    can say 'already submitted'.

    That rule got MORE important in Session 26, not less. A used token never
    expires (`_resolve` checks `used_at` before `expires_at`), so a forwarded
    spent link lives forever — and an onboarding submission holds an ID number
    and a bank account. Anything purpose-specific therefore hangs off one of the
    three nested blocks below, which are only ever filled on the active path.
    """
    model_config = ConfigDict(extra="forbid")
    state: str                        # active | used | expired | revoked
    purpose: Optional[str] = None
    employee_first_name: Optional[str] = None
    company_name: Optional[str] = None
    expires_at: Optional[datetime] = None
    leave: Optional[SelfLeaveContext] = None
    review: Optional[SelfReviewContext] = None
    onboarding: Optional[self_onboarding.SelfOnboardingContext] = None


class SelfLeavePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_id: int
    start_date: date
    end_date: date
    half_day: bool = False            # 4h: single-day time_off_in_lieu only


class SelfLeavePreviewOut(BaseModel):
    """Dry-run so the form can show live feedback before submitting. Blocking
    problems come back as a message (not an HTTP error) — the form stays usable."""
    model_config = ConfigDict(extra="forbid")
    workdays_count: Optional[Decimal]
    blocking_error: Optional[str]
    peak_season_conflict: bool
    accrual_shortfall_days: Optional[Decimal]


class SelfLeaveSubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_id: int
    start_date: date
    end_date: date
    half_day: bool = False            # 4h: single-day time_off_in_lieu only
    reason: Optional[str] = PydField(default=None, max_length=2000)


class SelfLeaveReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_name: str
    start_date: date
    end_date: date
    workdays_count: Decimal
    half_day: bool = False
    status: str


class SelfReviewPrepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_highlights: Optional[str] = PydField(default=None, max_length=5000)
    employee_lowlights: Optional[str] = PydField(default=None, max_length=5000)
    employee_general: Optional[str] = PydField(default=None, max_length=5000)


class SelfReviewReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int
    completed: bool


# ── Token resolution ─────────────────────────────────────────────
# Moved to self_common in Session 26, when the onboarding wizard became a second
# module of /self routes. The aliases keep the call sites below reading as they
# always have; the rule itself now has exactly one home (see self_common.py for
# why the state ORDER matters).

_resolve = self_common.resolve_token
_require_active = self_common.require_active_token


def _self_workdays(
    start: date, end: date, half_day: bool, lt: LeaveType, working_days: set[int],
) -> tuple[Optional[Decimal], Optional[str]]:
    """(workdays, error) — mirrors the authed flow's half-day rules (4h), with
    problems as text so the preview can show them without an HTTP error."""
    if half_day and lt.accrual_mode != ACCRUAL_CREDIT_BASED:
        return None, "Half days are only available for time off in lieu"
    if half_day and start != end:
        return None, "A half day must start and end on the same day"
    workdays = Decimal(count_workdays(start, end, working_days))
    if workdays == 0:
        return Decimal(0), "This range contains no working days (weekend/public holidays only)"
    if half_day:
        workdays = Decimal("0.5")
    return workdays, None


def _check_date_bounds(start: date, end: date) -> Optional[str]:
    """Sanity rails for a public form — the authed on-behalf flow has no such
    caps, but there a trusted user is typing."""
    if end < start:
        return "End date must be on or after the start date"
    today = sast_today()
    if (end - start).days > 90:
        return "Please keep one request under 90 days — for longer absences talk to the office"
    if start < today - timedelta(days=60):
        return "Start date is too far in the past — please talk to the office"
    if start > today + timedelta(days=550):
        return "Start date is too far in the future — please talk to the office"
    return None


# ── Routes ───────────────────────────────────────────────────────

@router.get("/{raw_token}", response_model=SelfContextOut, dependencies=[Depends(rate_limit)])
async def self_context(
    raw_token: str,
    session: AsyncSession = Depends(get_session),
):
    token, state, employee = await _resolve(session, raw_token)
    if state != "active":
        return SelfContextOut(
            state=state,
            purpose=token.purpose if state == "used" else None,
        )

    tenant = await session.get(Tenant, employee.tenant_id)
    if not tenant:
        raise HTTPException(404, "This link is not valid")

    out = SelfContextOut(
        state="active",
        purpose=token.purpose,
        employee_first_name=employee.first_name,
        company_name=tenant.display_name,
        expires_at=token.expires_at,
    )

    if token.purpose == "leave_request":
        types = (await session.exec(
            select(LeaveType).where(LeaveType.tenant_id == tenant.id).order_by(LeaveType.id)
        )).all()
        today = sast_today()
        upcoming = (await session.exec(
            select(LeaveRequest, LeaveType)
            .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)  # type: ignore[arg-type]
            .where(
                LeaveRequest.employee_id == employee.id,
                LeaveRequest.status.in_(["submitted", "approved"]),  # type: ignore[attr-defined]
                LeaveRequest.end_date >= today,
            )
            .order_by(LeaveRequest.start_date)
        )).all()
        out.leave = SelfLeaveContext(
            types=[SelfLeaveTypeOut(id=t.id, code=t.code, name_display=t.name_display) for t in types],
            balance=await build_balance_out(session, employee, tenant, today),
            upcoming_requests=[
                SelfRequestOut(
                    leave_type_name=lt.name_display,
                    start_date=req.start_date,
                    end_date=req.end_date,
                    workdays_count=req.workdays_count,
                    status=req.status,
                )
                for req, lt in upcoming
            ],
        )
    elif token.purpose == "review_prep":  # annual_review_id is pinned at creation
        review = await session.get(AnnualReview, token.annual_review_id)
        if not review or review.status == "completed":
            # Review deleted or already held — the link has nothing left to do.
            return SelfContextOut(state="revoked")
        out.review = SelfReviewContext(
            year=review.year,
            employee_highlights=review.employee_highlights,
            employee_lowlights=review.employee_lowlights,
            employee_general=review.employee_general,
        )
    elif token.purpose == "onboarding":
        out.onboarding = await self_onboarding.build_context(session, token, employee)
    else:
        # An explicit dispatch rather than the else-chain this used to be. With
        # two purposes `else` meant review_prep; with three it would have meant
        # "review_prep, plus anything anyone adds later" — a new purpose would
        # have fallen silently into the wrong branch and served the wrong context.
        # An unknown purpose is a bug, and it says so instead of guessing.
        logger.error("Unknown token purpose %r on token %s", token.purpose, token.id)
        raise HTTPException(404, "This link is not valid")
    return out


@router.post("/{raw_token}/leave-preview", response_model=SelfLeavePreviewOut, dependencies=[Depends(rate_limit)])
async def self_leave_preview(
    raw_token: str,
    body: SelfLeavePreviewIn,
    session: AsyncSession = Depends(get_session),
):
    """Everything the submit would validate, as a dry run — blocking problems come
    back as text so the form can show them live."""
    _, employee, tenant = await _require_active(session, raw_token, "leave_request")
    lt = await session.get(LeaveType, body.leave_type_id)
    if not lt or lt.tenant_id != tenant.id:
        raise HTTPException(404, "Leave type not found")

    bounds_error = _check_date_bounds(body.start_date, body.end_date)
    if bounds_error:
        return SelfLeavePreviewOut(
            workdays_count=None, blocking_error=bounds_error,
            peak_season_conflict=False, accrual_shortfall_days=None,
        )
    working_days = tenant_working_days(tenant)
    workdays, wd_error = _self_workdays(
        body.start_date, body.end_date, body.half_day, lt, working_days
    )
    if wd_error:
        return SelfLeavePreviewOut(
            workdays_count=workdays, blocking_error=wd_error,
            peak_season_conflict=False, accrual_shortfall_days=None,
        )

    probe = LeaveRequest(
        employee_id=employee.id, leave_type_id=lt.id,
        start_date=body.start_date, end_date=body.end_date,
        workdays_count=workdays, half_day=body.half_day,
    )
    try:
        warnings = await leave_workflow.run_submit_checks(
            session, probe, employee, lt, working_days
        )
    except HTTPException as exc:  # quota/overlap — a message here, not an error
        return SelfLeavePreviewOut(
            workdays_count=workdays, blocking_error=str(exc.detail),
            peak_season_conflict=False, accrual_shortfall_days=None,
        )
    return SelfLeavePreviewOut(
        workdays_count=workdays, blocking_error=None,
        peak_season_conflict=warnings.peak_season,
        accrual_shortfall_days=warnings.accrual_shortfall,
    )


@router.post("/{raw_token}/leave-request", response_model=SelfLeaveReceipt, status_code=201, dependencies=[Depends(rate_limit)])
async def self_leave_submit(
    raw_token: str,
    body: SelfLeaveSubmitIn,
    session: AsyncSession = Depends(get_session),
):
    """Create + submit in one step, consume the token, notify the tenant's HR
    user. The request lands in the same approval queue as on-behalf ones."""
    token, employee, tenant = await _require_active(session, raw_token, "leave_request")
    lt = await session.get(LeaveType, body.leave_type_id)
    if not lt or lt.tenant_id != tenant.id:
        raise HTTPException(404, "Leave type not found")
    bounds_error = _check_date_bounds(body.start_date, body.end_date)
    if bounds_error:
        raise HTTPException(400, bounds_error)
    working_days = tenant_working_days(tenant)
    workdays, wd_error = _self_workdays(
        body.start_date, body.end_date, body.half_day, lt, working_days
    )
    if wd_error:
        raise HTTPException(400, wd_error)

    req = LeaveRequest(
        employee_id=employee.id,
        leave_type_id=lt.id,
        start_date=body.start_date,
        end_date=body.end_date,
        workdays_count=workdays,
        half_day=body.half_day,
        reason=body.reason,
        created_by_user_id=None,          # no user — employee-filed
        self_service_token_id=token.id,   # audit trail: which link produced it
    )
    warnings = await leave_workflow.run_submit_checks(
        session, req, employee, lt, working_days
    )
    req.peak_season_conflict = warnings.peak_season
    req.accrual_shortfall_days = warnings.accrual_shortfall
    now = datetime.utcnow()
    req.status = "submitted"
    req.submitted_at = now

    token.used_at = now                   # single-use: this submission consumes the link
    session.add(req)
    session.add(token)
    await session.commit()

    notify_user = await notifications.resolve_hr_notify_user(session, tenant)
    if notify_user:
        # smtplib is synchronous — keep it off the event loop. Fire-and-log:
        # the submission is already committed, mail failure must not undo it.
        await run_in_threadpool(
            notifications.send_leave_request_submitted,
            notify_user,
            f"{employee.first_name} {employee.last_name}",
            tenant.display_name,
            lt.name_display,
            req.start_date,
            req.end_date,
            req.workdays_count,
            req.peak_season_conflict,
            req.accrual_shortfall_days,
            await system_email.resolve(session),
        )
    return SelfLeaveReceipt(
        leave_type_name=lt.name_display,
        start_date=req.start_date,
        end_date=req.end_date,
        workdays_count=req.workdays_count,
        half_day=req.half_day,
        status=req.status,
    )


async def _require_open_review(
    session: AsyncSession, token: StaffAccessToken
) -> AnnualReview:
    review = await session.get(AnnualReview, token.annual_review_id)
    if not review or review.employee_id != token.employee_id:
        raise HTTPException(404, "This link is not valid")
    if review.status == "completed":
        raise HTTPException(409, "This review has already been completed — nothing left to prepare")
    return review


def _apply_prep_fields(review: AnnualReview, body: SelfReviewPrepIn) -> None:
    # exclude_unset: an omitted field keeps its saved draft value, an explicit
    # null clears it — matches the authed PATCH semantics.
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(review, field, value)
    review.updated_at = datetime.utcnow()


@router.patch("/{raw_token}/review-prep", response_model=SelfReviewReceipt, dependencies=[Depends(rate_limit)])
async def self_review_prep_save(
    raw_token: str,
    body: SelfReviewPrepIn,
    session: AsyncSession = Depends(get_session),
):
    """Save a draft WITHOUT consuming the token — prep over several sittings is
    the normal case (scope-sync 2026-07-19)."""
    token, _, _ = await _require_active(session, raw_token, "review_prep")
    review = await _require_open_review(session, token)
    _apply_prep_fields(review, body)
    session.add(review)
    await session.commit()
    return SelfReviewReceipt(year=review.year, completed=False)


@router.post("/{raw_token}/review-prep/complete", response_model=SelfReviewReceipt, dependencies=[Depends(rate_limit)])
async def self_review_prep_complete(
    raw_token: str,
    body: SelfReviewPrepIn,
    session: AsyncSession = Depends(get_session),
):
    """Final submission: save, release the employee side to the manager, consume
    the token, notify."""
    token, employee, tenant = await _require_active(session, raw_token, "review_prep")
    review = await _require_open_review(session, token)
    _apply_prep_fields(review, body)
    review.employee_input_released = True   # "I'm done — hand it to my manager"
    token.used_at = datetime.utcnow()
    session.add(review)
    session.add(token)
    await session.commit()

    notify_user = await notifications.resolve_hr_notify_user(session, tenant)
    if notify_user:
        await run_in_threadpool(
            notifications.send_review_prep_completed,
            notify_user,
            f"{employee.first_name} {employee.last_name}",
            tenant.display_name,
            review.year,
            employee.id,
            await system_email.resolve(session),
        )
    return SelfReviewReceipt(year=review.year, completed=True)
