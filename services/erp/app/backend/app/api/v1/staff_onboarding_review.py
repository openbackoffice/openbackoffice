"""
The HR side of the onboarding link (Session 26) — AUTHENTICATED routes.

A new hire's submission is a PROPOSAL. This module is where a person looks at it
and decides, field by field, what becomes part of the personnel record. Nothing
here is automatic: there is no "accept all" that runs without a click, no
threshold on the skills check, and no path by which the public routes reach
`employees`.

THREE OUTCOMES, AND THE MIDDLE ONE IS THE POINT
-----------------------------------------------
- **Apply**  — transfer the ticked fields, keep the ticked photos, delete the
  rest, close the process.
- **Return** — send it back for correction, keeping everything. This is the
  common real case: an account number one digit short, a permit photo too dark
  to read. Without it the only ways out of a submitted state would be "accept
  wrong data" or "reject and delete everything they typed", and the second one
  means somebody re-photographs their ID book because of a typo.
- **Reject** — the end of the process, WITH deletion. Payload emptied, skills
  result nulled, photo files removed.

WHY THE MANAGE CHECKS ARE EXPLICIT
----------------------------------
The router-level gate derives the required level from the HTTP METHOD: a GET
needs `view`. That default is wrong for two routes here, for the same reason it
was wrong for the change log (staff.py, 24-PRE-2): a submission detail carries an
ID number, bank details and a skills result, and the photo stream is a picture of
an ID book. A read-only Staff account has no reason to see either. So both do
what `employee_change_log` does — take `Permissions` and check `manage` inside
the handler.

WHY THERE IS A SEPARATE STATUS ROUTE
------------------------------------
Because those two 403s are absolute, and the file still has to tell a read-only
user that an onboarding link is out. `GET .../onboarding/status` is that: dates,
a state, and two counters. No payload, no photos, no score. It is the one place
this module deviates from the five routes the session prompt listed, and the
deviation is what makes "the card renders for all four states" and "view-only
gets 403 on the detail" both true at once.
"""
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, current_user, user_permissions
from app.api.v1.self_onboarding import (
    NON_COLUMN_FIELDS,
    ONBOARDING_FIELDS,
    PERMIT_FIELDS,
    REQUIRED_FIELDS,
    coerce_for_column,
)
from app.core.database import get_session
from app.models.employee import Employee
from app.models.employee_document import EmployeeDocument
from app.models.onboarding_submission import (
    PHOTO_KIND_TO_DOC_TYPE,
    OnboardingPhoto,
    OnboardingSubmission,
)
from app.models.staff_access_token import StaffAccessToken
from app.models.user import User
from app.services import employee_updates, onboarding_files, staff_documents

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/staff", tags=["staff-onboarding-review"])


# ── Schemas ──────────────────────────────────────────────────────

class OnboardingPhotoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str
    content_type: str
    size_bytes: int
    created_at: datetime
    #: False for bank_card. The card photo exists so OCR can read four fields off
    #: it; filing it would be one MORE copy of bank PII in the personnel record,
    #: which is the opposite of what D15 asks for.
    can_adopt: bool


class OnboardingFieldOut(BaseModel):
    """One row of the comparison table: what they sent, what is on file."""
    model_config = ConfigDict(extra="forbid")
    field: str
    submitted: Optional[str]
    current: Optional[str]
    differs: bool
    #: False for `banking_on_paper` — a note to HR, not a column. Shown, never
    #: transferable.
    transferable: bool
    #: office | scan | typed | None (drafts from before the provenance column).
    #:
    #: The row that makes the difference between "they corrected the spelling"
    #: and "OCR read a blurry photo". Without it the table says "they entered X"
    #: for all three cases, which is true and useless.
    origin: Optional[str]


class OnboardingStatusOut(BaseModel):
    """Dates and counters only — safe for a read-only Staff account."""
    model_config = ConfigDict(extra="forbid")
    exists: bool
    status: Optional[str] = None            # draft | submitted | applied | rejected
    submitted_at: Optional[datetime] = None
    reviewed_at: Optional[datetime] = None
    reviewed_by_user_id: Optional[int] = None
    #: State of the newest onboarding link, so the card can say "expired" without
    #: anyone having to open the links panel.
    link_state: Optional[str] = None        # active | used | expired | revoked
    link_expires_at: Optional[datetime] = None
    required_filled: int = 0
    required_total: int = 0
    photo_count: int = 0
    has_competency_result: bool = False


class OnboardingDetailOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    status: str
    submitted_at: Optional[datetime]
    review_note: Optional[str]
    fields: list[OnboardingFieldOut]
    photos: list[OnboardingPhotoOut]
    #: Raw, as stored. `sections` holds correct/total per scored section; there is
    #: no key for `writing` and there never will be.
    competency_result: Optional[dict]
    ocr_scan_count: int


class PhotoDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    action: Literal["adopt", "discard"]


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[str] = PydField(default_factory=list)
    #: Photos not named here are discarded. Silence means "no", deliberately:
    #: the failure mode of the other default is ID photos accumulating on disk
    #: because a checkbox went unnoticed.
    photos: list[PhotoDecision] = PydField(default_factory=list)


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Mandatory. A rejection or a return without a reason is a message the
    #: recipient cannot act on — and for a return the note IS the instruction.
    note: str = PydField(min_length=1, max_length=2000)


class OnboardingActionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    applied_fields: list[str] = PydField(default_factory=list)
    adopted_photos: int = 0


# ── Helpers ──────────────────────────────────────────────────────

async def _require_employee(
    session: AsyncSession, employee_id: int, user: User
) -> Employee:
    """404 on a foreign tenant — the anti-enumeration answer the whole Staff
    module gives, not 403."""
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


def _require_manage(perms: Permissions) -> None:
    """See the module docstring: the method rule derives `view` for a GET, and
    that is the wrong level for an ID number and a photo of an ID book."""
    if not perms.has("staff", "manage"):
        raise HTTPException(
            403, "Reading an onboarding submission needs full Staff access, not read-only"
        )


async def _latest_submission(
    session: AsyncSession, employee_id: int
) -> Optional[OnboardingSubmission]:
    """The open one if there is one, otherwise the most recent closed one — the
    card has something to say in all four states."""
    return (await session.exec(
        select(OnboardingSubmission)
        .where(OnboardingSubmission.employee_id == employee_id)
        .order_by(OnboardingSubmission.id.desc())  # type: ignore[union-attr]
    )).first()


async def _require_submitted(
    session: AsyncSession, employee_id: int
) -> OnboardingSubmission:
    """Apply, reject and return all need a submission that is waiting.

    Without this, an apply clicked while the new hire is still typing would
    transfer a half-filled draft AND delete the photos they had just uploaded.
    """
    submission = await _latest_submission(session, employee_id)
    if submission is None:
        raise HTTPException(404, "No onboarding submission for this employee")
    if submission.status != "submitted":
        raise HTTPException(
            409, f"This submission is '{submission.status}' — nothing to act on"
        )
    return submission


async def _revoke_open_links(session: AsyncSession, employee_id: int) -> None:
    """Close every live onboarding link for this person.

    Called when a submission stops being open. Without it the new hire's link
    would keep pointing at a purged or transferred submission: the context GET
    would answer 200 with an empty payload and every write would 409 about a
    process that no longer exists.
    """
    for token in (await session.exec(
        select(StaffAccessToken).where(
            StaffAccessToken.employee_id == employee_id,
            StaffAccessToken.purpose == "onboarding",
            StaffAccessToken.used_at.is_(None),      # type: ignore[union-attr]
            StaffAccessToken.revoked_at.is_(None),   # type: ignore[union-attr]
        )
    )).all():
        token.revoked_at = datetime.utcnow()
        session.add(token)


def _as_text(value) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _build_field_rows(submission: OnboardingSubmission, emp: Employee) -> list[OnboardingFieldOut]:
    payload = submission.payload or {}
    origin = submission.payload_origin or {}
    rows: list[OnboardingFieldOut] = []
    for field in ONBOARDING_FIELDS:
        if field not in payload:
            continue
        submitted = _as_text(payload.get(field))
        transferable = field not in NON_COLUMN_FIELDS
        current = _as_text(getattr(emp, field, None)) if transferable else None
        rows.append(OnboardingFieldOut(
            field=field,
            submitted=submitted,
            current=current,
            differs=transferable and submitted != current,
            transferable=transferable,
            origin=origin.get(field),
        ))
    return rows


# ── Routes ───────────────────────────────────────────────────────

@router.get("/employees/{employee_id}/onboarding/status", response_model=OnboardingStatusOut)
async def onboarding_status(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Dates and counters. `view` is enough — nothing here is personal data."""
    await _require_employee(session, employee_id, user)
    submission = await _latest_submission(session, employee_id)
    if submission is None:
        return OnboardingStatusOut(exists=False, required_total=len(REQUIRED_FIELDS))

    payload = submission.payload or {}
    filled = sum(
        1 for f in REQUIRED_FIELDS
        if payload.get(f) not in (None, "") and str(payload.get(f)).strip()
    )
    photos = (await session.exec(
        select(OnboardingPhoto).where(OnboardingPhoto.submission_id == submission.id)
    )).all()

    link_state: Optional[str] = None
    link_expires: Optional[datetime] = None
    token = (await session.exec(
        select(StaffAccessToken)
        .where(
            StaffAccessToken.employee_id == employee_id,
            StaffAccessToken.purpose == "onboarding",
        )
        .order_by(StaffAccessToken.created_at.desc())  # type: ignore[union-attr]
    )).first()
    if token:
        link_expires = token.expires_at
        if token.revoked_at:
            link_state = "revoked"
        elif token.used_at:
            link_state = "used"
        elif datetime.utcnow() > token.expires_at:
            link_state = "expired"
        else:
            link_state = "active"

    return OnboardingStatusOut(
        exists=True,
        status=submission.status,
        submitted_at=submission.submitted_at,
        reviewed_at=submission.reviewed_at,
        reviewed_by_user_id=submission.reviewed_by_user_id,
        link_state=link_state,
        link_expires_at=link_expires,
        required_filled=filled,
        required_total=len(REQUIRED_FIELDS),
        photo_count=len(photos),
        has_competency_result=bool(submission.competency_result),
    )


@router.get("/employees/{employee_id}/onboarding", response_model=OnboardingDetailOut)
async def onboarding_detail(
    employee_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What they entered, next to what is on file. Manage only."""
    emp = await _require_employee(session, employee_id, user)
    _require_manage(perms)
    submission = await _latest_submission(session, employee_id)
    if submission is None:
        raise HTTPException(404, "No onboarding submission for this employee")
    photos = (await session.exec(
        select(OnboardingPhoto)
        .where(OnboardingPhoto.submission_id == submission.id)
        .order_by(OnboardingPhoto.id)
    )).all()
    return OnboardingDetailOut(
        id=submission.id,
        status=submission.status,
        submitted_at=submission.submitted_at,
        review_note=submission.review_note,
        fields=_build_field_rows(submission, emp),
        photos=[
            OnboardingPhotoOut(
                id=p.id, kind=p.kind, content_type=p.content_type,
                size_bytes=p.size_bytes, created_at=p.created_at,
                can_adopt=p.kind in PHOTO_KIND_TO_DOC_TYPE,
            )
            for p in photos
        ],
        competency_result=submission.competency_result,
        ocr_scan_count=submission.ocr_scan_count,
    )


@router.get("/employees/{employee_id}/onboarding/photos/{photo_id}")
async def onboarding_photo(
    employee_id: int,
    photo_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Stream one photo. Manage only, and never from a public mount."""
    await _require_employee(session, employee_id, user)
    _require_manage(perms)
    submission = await _latest_submission(session, employee_id)
    photo = await session.get(OnboardingPhoto, photo_id)
    if not submission or not photo or photo.submission_id != submission.id:
        raise HTTPException(404, "Photo not found")
    return FileResponse(
        onboarding_files.photo_abs_path(photo.file_path), media_type=photo.content_type
    )


@router.post("/employees/{employee_id}/onboarding/apply", response_model=OnboardingActionOut)
async def apply_onboarding(
    employee_id: int,
    body: ApplyIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Transfer the ticked fields into the personnel record, keep the ticked
    photos, delete everything else.

    The write goes through `employee_updates.apply_employee_updates` — the same
    function the PUT handler calls — so the change log sees it and the CRM card
    gets the shared contact fields. A direct setattr here would be a second,
    quieter way to change a bank account number.
    """
    emp = await _require_employee(session, employee_id, user)
    submission = await _require_submitted(session, employee_id)
    payload = submission.payload or {}

    unknown = [f for f in body.fields if f not in ONBOARDING_FIELDS]
    if unknown:
        raise HTTPException(400, f"Not onboarding fields: {', '.join(unknown)}")
    absent = [f for f in body.fields if f not in payload]
    if absent:
        raise HTTPException(400, f"Not in this submission: {', '.join(absent)}")

    # `banking_on_paper` has no column. Filtered rather than rejected: HR ticking
    # every row is the normal gesture, and it must not fail because one of the
    # rows is a note. Passing it through would not reliably raise either — it
    # would set an attribute that never persists, and HR would believe something
    # was transferred that is written nowhere.
    updates = {
        f: coerce_for_column(f, payload[f])
        for f in body.fields
        if f not in NON_COLUMN_FIELDS
    }

    if updates.get("work_permit_required") and not all(
        updates.get(f) or getattr(emp, f, None) for f in PERMIT_FIELDS
    ):
        raise HTTPException(
            400, "A work permit is required — transfer the permit number and expiry too"
        )

    if "email" in updates and updates["email"] and updates["email"] != emp.email:
        # The personnel table has UNIQUE(tenant_id, email). Today's PUT does not
        # check it and returns a 500 on collision; this path has to do better,
        # because "two people, one address" is a realistic typo when HR typed one
        # of them and the new hire the other.
        clash = (await session.exec(
            select(Employee).where(
                Employee.tenant_id == emp.tenant_id,
                Employee.email == updates["email"],
                Employee.id != emp.id,
            )
        )).first()
        if clash:
            raise HTTPException(
                409, "email: another employee of this company already uses that address"
            )

    if updates:
        await employee_updates.apply_employee_updates(session, emp, updates, user)

    decisions = {p.id: p.action for p in body.photos}
    photos = (await session.exec(
        select(OnboardingPhoto).where(OnboardingPhoto.submission_id == submission.id)
    )).all()
    adopted = 0
    for photo in photos:
        doc_type = PHOTO_KIND_TO_DOC_TYPE.get(photo.kind)
        if decisions.get(photo.id) == "adopt" and doc_type:
            source = onboarding_files.photo_abs_path(photo.file_path)
            dest_dir = staff_documents.STAFF_DOCS_DIR / str(emp.id)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / source.name
            source.replace(dest)
            session.add(EmployeeDocument(
                employee_id=emp.id,
                doc_type=doc_type,
                filename=f"{photo.kind}-{source.name}",
                file_path=str(dest.relative_to(staff_documents.DATA_DIR)),
                mime_type=photo.content_type,
                size_bytes=photo.size_bytes,
                uploaded_by_user_id=user.id,
                description="From the onboarding form",
            ))
            adopted += 1
        await session.delete(photo)

    # The corridor is emptied whatever was ticked: whatever was adopted has been
    # MOVED out already, so anything left here is by definition something nobody
    # wanted in the file.
    onboarding_files.purge_submission_files(submission.id)

    now = datetime.utcnow()
    submission.status = "applied"
    submission.reviewed_by_user_id = user.id
    submission.reviewed_at = now
    submission.updated_at = now
    session.add(submission)
    await _revoke_open_links(session, employee_id)
    await session.commit()
    return OnboardingActionOut(
        status="applied", applied_fields=sorted(updates.keys()), adopted_photos=adopted
    )


@router.post("/employees/{employee_id}/onboarding/reject", response_model=OnboardingActionOut)
async def reject_onboarding(
    employee_id: int,
    body: NoteIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """End the process AND delete its content.

    What survives is that it happened: status, note, who and when. What does not
    survive is anything the person entered — payload emptied, skills result
    nulled, photo files removed. Leaving `competency_result` behind would mean the
    writing sample of a rejected applicant outliving everything else about them,
    in clear text, indefinitely.
    """
    await _require_employee(session, employee_id, user)
    submission = await _require_submitted(session, employee_id)

    for photo in (await session.exec(
        select(OnboardingPhoto).where(OnboardingPhoto.submission_id == submission.id)
    )).all():
        await session.delete(photo)
    onboarding_files.purge_submission_files(submission.id)

    now = datetime.utcnow()
    submission.payload = {}
    submission.competency_result = None
    submission.status = "rejected"
    submission.review_note = body.note
    submission.reviewed_by_user_id = user.id
    submission.reviewed_at = now
    submission.updated_at = now
    session.add(submission)
    await _revoke_open_links(session, employee_id)
    await session.commit()
    return OnboardingActionOut(status="rejected")


@router.post("/employees/{employee_id}/onboarding/return", response_model=OnboardingActionOut)
async def return_onboarding(
    employee_id: int,
    body: NoteIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Send it back for correction. Keeps EVERYTHING.

    The note is shown on the wizard's welcome screen ("The office asked you to
    check: …"). The submission goes back to `draft`, which is what lets HR mint a
    fresh link straight afterwards — the mint path refuses only on `submitted`.
    """
    await _require_employee(session, employee_id, user)
    submission = await _require_submitted(session, employee_id)

    now = datetime.utcnow()
    submission.status = "draft"
    submission.submitted_at = None
    submission.review_note = body.note
    submission.reviewed_by_user_id = user.id
    submission.reviewed_at = now
    submission.updated_at = now
    session.add(submission)
    # The link that carried the submission is spent (submitting consumed it), so
    # there is normally nothing to revoke. Doing it anyway keeps one rule instead
    # of two: a submission leaving `submitted` closes its links, and HR issues a
    # new one.
    await _revoke_open_links(session, employee_id)
    await session.commit()
    return OnboardingActionOut(status="draft")
