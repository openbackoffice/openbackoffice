"""
Self-service link management (Session 4f) — the AUTHENTICATED side.

One of the three ERP users mints a magic link for an employee here, sends it
themselves via WhatsApp/mail (no auto-mail to employees — scope decision
2026-07-16), and can see/revoke outstanding links. The plaintext link exists
exactly once, in the creation response — only its sha256 lands in the DB.

Strictly tenant-bound (class 4) like the rest of the staff module: employees of
another tenant 404. Any authenticated user may mint links — same trust model as
admin-on-behalf leave requests.
"""
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.security import generate_reset_token, hash_reset_token
from app.api.v1 import self_onboarding
from app.api.v1.deps import current_user
from app.models.annual_review import AnnualReview
from app.models.employee import Employee
from app.models.onboarding_submission import OFFICE_PREFILL_FIELDS, OnboardingSubmission
from app.models.staff_access_token import TOKEN_PURPOSES, StaffAccessToken
from app.models.user import User

router = APIRouter(prefix="/staff", tags=["staff-self-service-links"])

DEFAULT_EXPIRES_HOURS = 48  # the operator: "gültig z.B. 2 Tage"


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: str
    # None -> DEFAULT_EXPIRES_HOURS, resolved in the handler (module attribute so
    # tests can patch it — same pattern as auth.PASSWORD_RESET_EXPIRES_HOURS).
    expires_hours: Optional[int] = PydField(default=None, ge=1, le=168)
    # review_prep only: which review the link is for. Pinned at creation so the
    # link keeps meaning one thing even if another review gets opened later.
    review_id: Optional[int] = None
    # onboarding only (Session 26): does this link carry a skills check? Pinned
    # for the same reason as review_id — HR ticks it for the role in front of
    # them and the link keeps meaning that. There is no role master to derive it
    # from; `position` is free text.
    include_competency_check: bool = False


class TokenCreatedOut(BaseModel):
    """The ONLY response that ever contains the usable link."""
    model_config = ConfigDict(extra="forbid")
    id: int
    purpose: str
    url: str
    expires_at: datetime


class TokenOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    purpose: str
    annual_review_id: Optional[int]
    #: NULL for the two older purposes. Listed so HR can tell two onboarding
    #: links apart — "did the one I sent have the skills check?" is otherwise
    #: unanswerable, and the plaintext link is gone by then.
    include_competency_check: Optional[bool]
    state: str                       # active | used | expired | revoked
    expires_at: datetime
    used_at: Optional[datetime]
    revoked_at: Optional[datetime]
    created_by_user_id: int
    created_at: datetime


def _state(t: StaffAccessToken) -> str:
    if t.revoked_at:
        return "revoked"
    if t.used_at:
        return "used"
    if datetime.utcnow() > t.expires_at:
        return "expired"
    return "active"


def _token_out(t: StaffAccessToken) -> TokenOut:
    return TokenOut(
        id=t.id, purpose=t.purpose, annual_review_id=t.annual_review_id,
        include_competency_check=t.include_competency_check,
        state=_state(t), expires_at=t.expires_at, used_at=t.used_at,
        revoked_at=t.revoked_at, created_by_user_id=t.created_by_user_id,
        created_at=t.created_at,
    )


async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


@router.post("/employees/{employee_id}/access-tokens", response_model=TokenCreatedOut, status_code=201)
async def create_access_token(
    employee_id: int,
    body: TokenCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    if not emp.is_active:
        raise HTTPException(400, "Employee is inactive — no self-service links")
    if body.purpose not in TOKEN_PURPOSES:
        raise HTTPException(400, f"Invalid purpose. Allowed: {TOKEN_PURPOSES}")

    review_id: Optional[int] = None
    if body.purpose == "review_prep":
        if body.review_id is None:
            raise HTTPException(400, "review_id is required for a review_prep link")
        review = await session.get(AnnualReview, body.review_id)
        if not review or review.employee_id != emp.id:
            raise HTTPException(404, "Review not found")
        if review.status == "completed":
            raise HTTPException(409, "This review is completed — nothing left to prepare")
        review_id = review.id
    elif body.review_id is not None:
        raise HTTPException(400, "review_id only applies to review_prep links")
    if body.include_competency_check and body.purpose != "onboarding":
        raise HTTPException(400, "A skills check only applies to onboarding links")

    submission: Optional[OnboardingSubmission] = None
    if body.purpose == "onboarding":
        submission = await self_onboarding.open_submission_for(session, emp.id)
        if submission is not None and submission.status == "submitted":
            # The one case that needs a decision from a human first. Handing out a
            # new link here would let the new hire overwrite answers that HR is
            # in the middle of reading.
            raise HTTPException(
                409, "This person has already submitted their details — review that first"
            )
        if submission is None:
            # Pre-fill the handful of fields the office already knows, marked as
            # coming from the office. Without this the new hire retypes the name
            # HR just entered — and the row would be missing from the review
            # table entirely, so "unchanged, from the office" would look the same
            # as "never asked".
            #
            # Only on CREATION. A returned submission keeps whatever is in it;
            # re-seeding would undo a correction the person had already made.
            prefill = {
                field: getattr(emp, field)
                for field in OFFICE_PREFILL_FIELDS
                if getattr(emp, field, None)
            }
            submission = OnboardingSubmission(
                tenant_id=emp.tenant_id,
                employee_id=emp.id,
                payload=prefill,
                payload_origin={field: "office" for field in prefill},
            )
            session.add(submission)
            await session.flush()          # need the id to point the token at it

    raw = generate_reset_token()  # 256-bit urlsafe — same generator as password reset
    hours = body.expires_hours if body.expires_hours is not None else DEFAULT_EXPIRES_HOURS
    token = StaffAccessToken(
        employee_id=emp.id,
        purpose=body.purpose,
        annual_review_id=review_id,
        include_competency_check=body.include_competency_check if body.purpose == "onboarding" else None,
        token_hash=hash_reset_token(raw),
        expires_at=datetime.utcnow() + timedelta(hours=hours),
        created_by_user_id=user.id,
    )
    session.add(token)

    if submission is not None:
        await session.flush()              # need the token id
        # AT MOST ONE live onboarding link per person, enforced in this same
        # transaction. Nothing deduplicates links for the other two purposes and
        # nothing needs to — a second leave link is a second leave request. Here
        # a second link would point at the SAME submission, so two people (or the
        # same person on two devices) could be typing into one draft, and
        # revoking the one HR remembers would leave the other alive.
        #
        # Revoking rather than deleting: the old link falls into the state
        # machine that already exists — context GET says "revoked", writes 410 —
        # instead of needing an error code nobody has seen before.
        for stale in (await session.exec(
            select(StaffAccessToken).where(
                StaffAccessToken.employee_id == emp.id,
                StaffAccessToken.purpose == "onboarding",
                StaffAccessToken.id != token.id,
                StaffAccessToken.used_at.is_(None),      # type: ignore[union-attr]
                StaffAccessToken.revoked_at.is_(None),   # type: ignore[union-attr]
            )
        )).all():
            stale.revoked_at = datetime.utcnow()
            session.add(stale)
        # Re-point at the freshest link. The submission keeps whatever the new
        # hire had already typed — an expired link must not cost them the half
        # hour they spent on their phone.
        submission.token_id = token.id
        submission.updated_at = datetime.utcnow()
        session.add(submission)

    await session.commit()
    await session.refresh(token)
    return TokenCreatedOut(
        id=token.id,
        purpose=token.purpose,
        url=f"{settings.frontend_base_url}/self/{raw}",
        expires_at=token.expires_at,
    )


@router.get("/employees/{employee_id}/access-tokens", response_model=list[TokenOut])
async def list_access_tokens(
    employee_id: int,
    purpose: Optional[str] = None,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    query = select(StaffAccessToken).where(StaffAccessToken.employee_id == employee_id)
    if purpose:
        query = query.where(StaffAccessToken.purpose == purpose)
    tokens = (await session.exec(query.order_by(StaffAccessToken.created_at.desc()))).all()
    return [_token_out(t) for t in tokens]


@router.post("/access-tokens/{token_id}/revoke", response_model=TokenOut)
async def revoke_access_token(
    token_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    token = await session.get(StaffAccessToken, token_id)
    if not token:
        raise HTTPException(404, "Link not found")
    await _require_employee(session, token.employee_id, user)  # 404 if cross-tenant
    if token.used_at:
        raise HTTPException(409, "Link was already used — nothing to revoke")
    if not token.revoked_at:
        token.revoked_at = datetime.utcnow()
        session.add(token)
        await session.commit()
        await session.refresh(token)
    return _token_out(token)
