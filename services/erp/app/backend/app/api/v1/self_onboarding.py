"""
Employee onboarding wizard (Session 26) — UNAUTHENTICATED routes.

HR creates the personnel record (name, position, pay, contract) and sends an
onboarding link; the new hire opens it on their phone and completes their own
file. THE TOKEN IS THE IDENTITY, exactly as in 4f — no user, no session, no
tenant switch.

THE TWO PROMISES THIS MODULE KEEPS
----------------------------------
1. **Nothing here writes into `employees`.** Everything the new hire types lands
   in `onboarding_submissions.payload` as a PROPOSAL. HR transfers it field by
   field through the authenticated path, which is where the change log and the
   CRM mirror live. An unauthenticated route that could set a bank account
   number on a personnel record would be a different product.
2. **The public payload carries no company data about the person.** The context
   answers with what HR needs them to check (their name, their position, the
   company, the address HR has for them) and with what they typed themselves.
   Never salary, never the rates, never the bank details already on file, never
   any other field of the record. D15 in its onboarding reading: what they enter
   is theirs and visible; what the company holds about them is not.

The salary is confirmed the way it always was — on paper, with a signature under
the contract and the information form.

WHY THIS IS ITS OWN MODULE
--------------------------
The wizard is roughly as much surface as all of 4f put together, and
`self_service.py` carries a threat model that reads as one piece. The token
mechanics are NOT duplicated: both modules call `self_common`, which is the only
place that decides whether a link is alive.

RATE LIMITING GETS ITS OWN BUCKET
---------------------------------
`self_service.rate_limit` is 30 requests/60s per IP for the whole /self surface.
A leave request costs 2–4 of those; this wizard costs roughly 20 (context, a
PATCH per step, an upload, a scan, a retake) and an office WLAN is ONE address.
Sharing the bucket would mean the second person to fill in a form gets locked
out by the first. Same reasoning that gave the kiosk and the receipt page theirs.
"""
import logging
from datetime import date, datetime
from typing import Any, Final, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField, field_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1 import self_common
from app import jurisdictions
from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.employee import Employee
from app.models.onboarding_submission import (
    OPEN_STATUSES,
    PHOTO_KINDS,
    OnboardingPhoto,
    OnboardingSubmission,
)
from app.models.staff_access_token import StaffAccessToken
from app.models.tenant import Tenant
from app.services import ai_provider, identity_scanner, notifications, onboarding_files, system_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/self", tags=["self-service-onboarding"])

#: See the module docstring. 60/60s, not the 30 of the older surface.
rate_limit = FixedWindowRateLimiter(max_requests=60, window_seconds=60)

#: EXACTLY what a new hire may propose about themselves. Every key here is a
#: column of Employee — except `banking_on_paper`, which is a note to HR (see
#: below). Nothing outside this tuple can reach the database: the draft schema
#: forbids extras and the transfer path re-checks against this list.
ONBOARDING_FIELDS: Final[tuple[str, ...]] = (
    "first_name",
    "last_name",
    "date_of_birth",
    "gender",
    "marital_status",
    "nationality",
    "id_number",
    "tax_number",
    "sars_income_tax_ref",
    "uif_reference_no",
    "address",
    "phone",
    "email",
    "bank_name",
    "bank_account_number",
    "bank_branch_code",
    "bank_account_holder",
    "work_permit_required",
    "work_permit_number",
    "work_permit_expires",
    "emergency_contact_name",
    "emergency_contact_phone",
    "emergency_contact_relationship",
    "banking_on_paper",
)

#: The one payload key with no Employee column. It means "I will bring my bank
#: details to the office" and exists so that "no bank details" can be a
#: deliberate answer rather than an unfinished form. The transfer path filters it
#: out before writing — see `employee_updates.apply_employee_updates`.
NON_COLUMN_FIELDS: Final[tuple[str, ...]] = ("banking_on_paper",)

#: All four or none (F5, the operator 2026-08-12). Three quarters of a bank account is
#: not a payment instruction, it is a failed payment plus a phone call.
BANK_FIELDS: Final[tuple[str, ...]] = (
    "bank_name",
    "bank_account_number",
    "bank_branch_code",
    "bank_account_holder",
)

#: What must be filled before the new hire may submit (F5). `id_number` carries
#: SA ID *and* passport number — the model comments say so, and an "or passport"
#: rule would be two branches over one column.
REQUIRED_FIELDS: Final[tuple[str, ...]] = (
    "id_number",
    "date_of_birth",
    "address",
    "phone",
    "emergency_contact_name",
    "emergency_contact_phone",
)

#: Extra requirements when the person needs a work permit.
PERMIT_FIELDS: Final[tuple[str, ...]] = ("work_permit_number", "work_permit_expires")

#: Payload keys whose Employee column is a DATE.
#:
#: The payload is JSONB, so a date goes in as an ISO string and comes back out as
#: one. Handing that string to `setattr` puts a `str` where asyncpg expects
#: something with `.toordinal()`, and the transfer dies mid-write with a
#: DataError that names a codec rather than a field. `coerce_for_column` is the
#: crossing back, and it is applied in exactly one place — the transfer path.
DATE_FIELDS: Final[tuple[str, ...]] = ("date_of_birth", "work_permit_expires")

#: How the scanner's vocabulary maps onto payload keys. Applied SERVER-SIDE so
#: the wizard only ever knows payload names — one vocabulary in the browser, and
#: renaming a scanner field never becomes a frontend change.
SCAN_TO_PAYLOAD: Final[dict[str, str]] = {
    "surname": "last_name",
    "given_names": "first_name",
    "permit_number": "work_permit_number",
    "permit_expiry": "work_permit_expires",
    "account_number": "bank_account_number",
    "id_number": "id_number",
    "date_of_birth": "date_of_birth",
    "nationality": "nationality",
    "bank_name": "bank_name",
}

#: OCR calls one submission may make. Counts ATTEMPTS: a budget that only counts
#: successes is a budget an attacker never reaches.
MAX_OCR_SCANS: Final[int] = 10


# ── Schemas ──────────────────────────────────────────────────────
# Every string field carries an EXPLICIT max_length. The internal employee
# schemas have none (grep staff.py: zero hits) and that is fine there — a trusted
# user is typing. Here the sanity bounds are the same idea as the date rails in
# self_service.py: a public form must not be able to post a megabyte into a
# personnel proposal.

_SHORT = 120
_MEDIUM = 200
_LONG = 500


class OnboardingDraftIn(BaseModel):
    """One step's worth of answers. Everything optional — the wizard saves after
    every screen and a new hire is allowed to stop halfway and come back."""
    model_config = ConfigDict(extra="forbid")

    #: Field names in THIS request whose value the person accepted from a
    #: document scan rather than typing. Everything else that changed counts as
    #: typed — derived server-side by comparing against what is stored, so the
    #: client cannot claim a value was pre-filled by the office when it was not.
    #:
    #: The one thing a lying client could do is call its own typing a scan, which
    #: understates human intent rather than overstating it. On a route whose only
    #: actor is the person describing themselves, that is not worth a mechanism.
    accepted_from_scan: list[str] = PydField(default_factory=list, max_length=40)

    first_name: Optional[str] = PydField(default=None, max_length=_SHORT)
    last_name: Optional[str] = PydField(default=None, max_length=_SHORT)
    date_of_birth: Optional[date] = None
    gender: Optional[str] = PydField(default=None, max_length=40)
    marital_status: Optional[str] = PydField(default=None, max_length=40)
    nationality: Optional[str] = PydField(default=None, max_length=_SHORT)
    id_number: Optional[str] = PydField(default=None, max_length=60)
    tax_number: Optional[str] = PydField(default=None, max_length=60)
    sars_income_tax_ref: Optional[str] = PydField(default=None, max_length=60)
    uif_reference_no: Optional[str] = PydField(default=None, max_length=60)
    address: Optional[str] = PydField(default=None, max_length=_LONG)
    phone: Optional[str] = PydField(default=None, max_length=60)
    email: Optional[str] = PydField(default=None, max_length=_MEDIUM)
    bank_name: Optional[str] = PydField(default=None, max_length=_SHORT)
    bank_account_number: Optional[str] = PydField(default=None, max_length=60)
    bank_branch_code: Optional[str] = PydField(default=None, max_length=20)
    bank_account_holder: Optional[str] = PydField(default=None, max_length=_SHORT)
    work_permit_required: Optional[bool] = None
    work_permit_number: Optional[str] = PydField(default=None, max_length=60)
    work_permit_expires: Optional[date] = None
    emergency_contact_name: Optional[str] = PydField(default=None, max_length=_SHORT)
    emergency_contact_phone: Optional[str] = PydField(default=None, max_length=60)
    emergency_contact_relationship: Optional[str] = PydField(default=None, max_length=80)
    #: Not a column — a note to HR that the bank details are coming on paper.
    banking_on_paper: Optional[bool] = None

    @field_validator("date_of_birth")
    @classmethod
    def _sane_birth_date(cls, value: Optional[date]) -> Optional[date]:
        # Rails, not validation: the point is that a public form cannot post a
        # date that would look like data. Someone born in 1910 is not applying.
        if value is None:
            return value
        today = date.today()
        if value > today:
            raise ValueError("Date of birth cannot be in the future")
        if value.year < today.year - 100:
            raise ValueError("Please check the date of birth")
        return value

    @field_validator("work_permit_expires")
    @classmethod
    def _sane_permit_expiry(cls, value: Optional[date]) -> Optional[date]:
        if value is None:
            return value
        today = date.today()
        if value.year < today.year - 20 or value.year > today.year + 50:
            raise ValueError("Please check the permit expiry date")
        return value


class SelfOnboardingPhotoOut(BaseModel):
    """What the wizard is told about its own photos. Deliberately no path — the
    only way to the image is the stream route, which resolves it from the id."""
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str
    created_at: datetime


class SelfOnboardingContext(BaseModel):
    """The active-link payload, and the whole of it.

    Nested under `SelfContextOut.onboarding` rather than flattened, for the same
    reason `leave` and `review` are: a flat field would show up as `null` in
    every leave and review context and change their contract for no gain.
    """
    model_config = ConfigDict(extra="forbid")
    employee_first_name: str
    employee_last_name: str
    position: Optional[str]
    #: The contact address HR recorded — shown so they can correct a typo (F6).
    email: Optional[str]
    include_competency_check: bool
    #: Whether an OCR provider is configured at all. False hides the scan button
    #: rather than offering one that always degrades.
    scan_available: bool
    payload: dict
    #: {field: "office"|"scan"|"typed"} — lets the wizard say "the office has X,
    #: your ID says Y" instead of silently replacing X.
    payload_origin: dict
    photos: list[SelfOnboardingPhotoOut]
    #: Set after HR returned the submission for correction — shown on the welcome
    #: screen so the new hire knows what to look at.
    review_note: Optional[str] = None
    #: NI-4: the country of the company's jurisdiction ("South Africa"), for the
    #: ID and work-permit wording; null = none, and the wording stays generic.
    country: Optional[str] = None
    country_adjective: Optional[str] = None
    #: NI-4: whether the tax step asks for SARS/UIF numbers.
    tax_registrations: bool = False
    #: Only the raw ANSWERS of a half-finished skills check, never the scores.
    #: After a return the scores of the first attempt are already stored, and
    #: those are manage-only.
    competency_answers: Optional[list] = None


class OnboardingPhotoCreated(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str
    created_at: datetime


class OnboardingScanOut(BaseModel):
    """Always 200, never a 5xx.

    A scan is a convenience on top of a form that works without it. `recognized:
    false` with a reason is a usable answer; a 500 is a wizard that looks broken
    at the exact moment somebody is holding up their ID book. `reason` is also
    NOT 429 when the budget is spent — 429 is the rate limiter's word, and if the
    two shared it the wizard could not tell "wait a minute" from "never again"
    and would retry forever.
    """
    model_config = ConfigDict(extra="forbid")
    recognized: bool
    reason: Optional[str] = None          # unavailable | budget_exhausted | not_recognized | failed
    document_kind: Optional[str] = None
    #: Payload-shaped, ready to prefill. Only keys in ONBOARDING_FIELDS.
    fields: dict = PydField(default_factory=dict)
    confidence: Optional[str] = None
    #: Human-readable hints — a failed ID check digit says so HERE and never
    #: blocks anything. The person in front of the form knows their own number
    #: better than a checksum does.
    notes: list[str] = PydField(default_factory=list)


class OnboardingReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submitted: bool


def coerce_for_column(field: str, value: Any) -> Any:
    """Turn a stored JSON value back into what its Employee column expects.

    Only dates need it today; everything else in the whitelist is a string or a
    bool, which JSON round-trips unchanged. An unparseable date returns None
    rather than raising: the draft schema already validated it on the way in, so
    reaching here with junk means somebody edited the JSONB by hand, and a
    cleared field is a better outcome than a 500 in the middle of a transfer.
    """
    if field in DATE_FIELDS and isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            logger.warning("Unparseable stored date for %s: %r", field, value)
            return None
    return value


# ── Submission resolution ────────────────────────────────────────

async def open_submission_for(
    session: AsyncSession, employee_id: int
) -> Optional[OnboardingSubmission]:
    """The one live submission for this employee, if any.

    Looked up by employee and status, NOT through `token.submission_id`: a fresh
    link is re-pointed at an existing draft, so the token is the changing side of
    that relationship and the employee is the stable one.
    """
    return (await session.exec(
        select(OnboardingSubmission).where(
            OnboardingSubmission.employee_id == employee_id,
            OnboardingSubmission.status.in_(OPEN_STATUSES),  # type: ignore[attr-defined]
        )
    )).first()


async def _require_draft(
    session: AsyncSession, raw_token: str
) -> tuple[StaffAccessToken, Employee, Tenant, OnboardingSubmission]:
    """The gate on every onboarding WRITE route.

    The order is fixed and each step has its own status code:

        dead link            -> 410  (self_common; the link is finished)
        wrong purpose        -> 404  (self_common; opaque)
        submission not draft -> 409  ("already submitted")

    Which makes the answer to a SECOND submit with the same link a 410, not a
    409: the first submit consumed the token, so liveness fails before status is
    ever consulted. 409 carries only the other case — the link is still alive but
    HR has already closed the process, which happens when a link is re-issued and
    the old one lingers.
    """
    token, employee, tenant = await self_common.require_active_token(
        session, raw_token, "onboarding"
    )
    submission = await open_submission_for(session, employee.id)
    if submission is None:
        # An active onboarding link with no open submission is a broken
        # invariant, not a user story: minting always creates or re-points one,
        # and closing one revokes its links. Say the honest user-facing thing and
        # leave a trace, because it means something upstream stopped holding.
        logger.warning(
            "Active onboarding token %s for employee %s has no open submission",
            token.id, employee.id,
        )
        raise HTTPException(410, "This link is no longer active — please ask the office for a new one")
    if submission.status != "draft":
        raise HTTPException(409, "This has already been submitted — the office is reviewing it")
    return token, employee, tenant, submission


# ── Context (called from self_service.self_context) ──────────────

async def build_context(
    session: AsyncSession, token: StaffAccessToken, employee: Employee
) -> SelfOnboardingContext:
    """Everything an active onboarding link may reveal, and nothing else.

    Note what is NOT read off the employee: salary_amount, hourly_rate,
    daily_rate, the bank block, the ID number on file. Those are things the
    company knows about this person; the wizard shows what the person is being
    asked to confirm plus what they themselves typed.
    """
    submission = await open_submission_for(session, employee.id)
    photos: list[OnboardingPhoto] = []
    payload: dict = {}
    origin: dict = {}
    review_note: Optional[str] = None
    answers: Optional[list] = None
    if submission is not None:
        payload = dict(submission.payload or {})
        origin = dict(submission.payload_origin or {})
        review_note = submission.review_note
        photos = (await session.exec(
            select(OnboardingPhoto)
            .where(OnboardingPhoto.submission_id == submission.id)
            .order_by(OnboardingPhoto.id)
        )).all()
        # ONLY the answers sub-tree. Handing back `competency_result` minus
        # `correct_answer` would leak the scores of a first attempt after HR
        # returned the submission — and the score is manage-only.
        result = submission.competency_result or {}
        if isinstance(result.get("answers"), list):
            answers = result["answers"]

    config = await ai_provider.resolve(session, "ocr")
    package = jurisdictions.of_tenant(await session.get(Tenant, employee.tenant_id))
    return SelfOnboardingContext(
        employee_first_name=employee.first_name,
        employee_last_name=employee.last_name,
        position=employee.position,
        email=employee.email,
        include_competency_check=bool(token.include_competency_check),
        # `.configured` and not "base_url and model": a cloud provider whose key
        # was rotated away satisfies the latter and still raises AiNotConfigured,
        # which is exactly the case where the button must already be gone.
        scan_available=config.configured,
        payload=payload,
        payload_origin=origin,
        photos=[
            SelfOnboardingPhotoOut(id=p.id, kind=p.kind, created_at=p.created_at)
            for p in photos
        ],
        review_note=review_note,
        competency_answers=answers,
        country=package.name if package else None,
        country_adjective=package.adjective if package else None,
        tax_registrations=bool(package and package.tax_registrations),
    )


# ── Draft ────────────────────────────────────────────────────────

@router.patch("/{raw_token}/onboarding", response_model=OnboardingReceipt, dependencies=[Depends(rate_limit)])
async def save_onboarding_draft(
    raw_token: str,
    body: OnboardingDraftIn,
    session: AsyncSession = Depends(get_session),
):
    """Save a step. Does NOT consume the token (D14: only the final submission
    does), because filling this in over several sittings is the normal case —
    more so here than for a review prep, since it needs documents to hand."""
    _, _, _, submission = await _require_draft(session, raw_token)
    # mode="json" so dates land in JSONB as ISO strings rather than as objects
    # psycopg cannot serialise.
    changes = body.model_dump(exclude_unset=True, mode="json")
    from_scan = set(changes.pop("accepted_from_scan", []) or [])

    payload = dict(submission.payload or {})
    origin = dict(submission.payload_origin or {})
    for field, value in changes.items():
        # Provenance is derived from what MOVED, not from what the client says.
        # The wizard re-sends the whole draft on every step, so "present in the
        # body" means nothing; "different from what is stored" means a human
        # acted. An untouched office pre-fill keeps saying `office` all the way
        # through to the review table.
        if payload.get(field) != value:
            origin[field] = "scan" if field in from_scan else "typed"
        payload[field] = value

    submission.payload = payload
    submission.payload_origin = origin or None
    submission.updated_at = datetime.utcnow()
    session.add(submission)
    await session.commit()
    return OnboardingReceipt(submitted=False)


# ── Photos ───────────────────────────────────────────────────────

@router.post("/{raw_token}/onboarding/photos", response_model=OnboardingPhotoCreated, status_code=201, dependencies=[Depends(rate_limit)])
async def upload_onboarding_photo(
    raw_token: str,
    kind: str = Form(...),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
):
    _, _, _, submission = await _require_draft(session, raw_token)
    if kind not in PHOTO_KINDS:
        raise HTTPException(400, "Unknown photo type")
    existing = (await session.exec(
        select(OnboardingPhoto).where(OnboardingPhoto.submission_id == submission.id)
    )).all()
    if len(existing) >= onboarding_files.MAX_PHOTOS_PER_SUBMISSION:
        raise HTTPException(
            400,
            f"That is {onboarding_files.MAX_PHOTOS_PER_SUBMISSION} photos already — "
            "please delete one before adding another",
        )

    path, content_type, size = await onboarding_files.save_onboarding_photo(
        submission.id, file
    )
    photo = OnboardingPhoto(
        submission_id=submission.id,
        kind=kind,
        file_path=path,
        content_type=content_type,
        size_bytes=size,
    )
    session.add(photo)
    submission.updated_at = datetime.utcnow()
    session.add(submission)
    await session.commit()
    await session.refresh(photo)
    return OnboardingPhotoCreated(id=photo.id, kind=photo.kind, created_at=photo.created_at)


async def _own_photo(
    session: AsyncSession, submission: OnboardingSubmission, photo_id: int
) -> OnboardingPhoto:
    photo = await session.get(OnboardingPhoto, photo_id)
    # Scoped to THIS submission: a photo id from somebody else's wizard is not
    # found, it is not forbidden — the same anti-enumeration answer the rest of
    # the public surface gives.
    if not photo or photo.submission_id != submission.id:
        raise HTTPException(404, "Photo not found")
    return photo


@router.get("/{raw_token}/onboarding/photos/{photo_id}", dependencies=[Depends(rate_limit)])
async def stream_own_photo(
    raw_token: str,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    """The new hire looking at what they just took. Never a /media mount: this is
    a photograph of an ID document (staff_documents.py, same rule)."""
    _, _, _, submission = await _require_draft(session, raw_token)
    photo = await _own_photo(session, submission, photo_id)
    return FileResponse(
        onboarding_files.photo_abs_path(photo.file_path), media_type=photo.content_type
    )


@router.delete("/{raw_token}/onboarding/photos/{photo_id}", status_code=204, dependencies=[Depends(rate_limit)])
async def delete_own_photo(
    raw_token: str,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    """Retake: the file goes now, not at review time."""
    _, _, _, submission = await _require_draft(session, raw_token)
    photo = await _own_photo(session, submission, photo_id)
    onboarding_files.delete_photo_file(photo.file_path)
    await session.delete(photo)
    submission.updated_at = datetime.utcnow()
    session.add(submission)
    await session.commit()


# ── OCR ──────────────────────────────────────────────────────────

@router.post("/{raw_token}/onboarding/photos/{photo_id}/scan", response_model=OnboardingScanOut, dependencies=[Depends(rate_limit)])
async def scan_own_photo(
    raw_token: str,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    """Read a photographed document and hand back prefill values.

    Every failure mode is a 200 with `recognized: false` — see OnboardingScanOut.
    The counter increments FIRST and unconditionally, so a provider that fails
    ten times costs ten attempts rather than an unbounded number.
    """
    _, _, tenant, submission = await _require_draft(session, raw_token)
    photo = await _own_photo(session, submission, photo_id)
    package = jurisdictions.of_tenant(tenant)

    if submission.ocr_scan_count >= MAX_OCR_SCANS:
        return OnboardingScanOut(
            recognized=False,
            reason="budget_exhausted",
            notes=["Please type the remaining details in — the scanner is used up for this form."],
        )
    submission.ocr_scan_count += 1
    session.add(submission)
    await session.commit()

    config = await ai_provider.resolve(session, "ocr")
    if not config.configured:
        return OnboardingScanOut(recognized=False, reason="unavailable")

    data = onboarding_files.photo_abs_path(photo.file_path).read_bytes()
    try:
        scanned = await identity_scanner.scan_identity_document(
            data, f"{photo.id}.{photo.content_type.split('/')[-1]}", photo.kind, config,
            national_id_kind=package.national_id_kind if package else None,
        )
    except identity_scanner.IdentityScanNotConfigured:
        return OnboardingScanOut(recognized=False, reason="unavailable")
    except Exception:
        # Deliberately broad, and this is the one place in the module where that
        # is right. The promise is absolute — a scan NEVER 500s and never blocks
        # a submit — and the ways to fail are not all in one family: the service
        # raises IdentityScanError, `rasterize` raises DocumentScanError, the cap
        # raises AiInputTooLarge, and a provider that answers something nobody
        # anticipated raises whatever it likes. Narrowing this list would mean
        # the wizard breaks on the failure mode nobody thought of, in front of
        # somebody holding up their ID book.
        logger.exception("Onboarding scan failed for photo %s", photo.id)
        return OnboardingScanOut(recognized=False, reason="failed")

    if not scanned.is_recognized:
        return OnboardingScanOut(
            recognized=False,
            reason="not_recognized",
            notes=[n for n in [scanned.notes] if n],
        )

    fields: dict[str, Any] = {}
    for scan_key, payload_key in SCAN_TO_PAYLOAD.items():
        value = getattr(scanned, scan_key, None)
        if value is None:
            continue
        fields[payload_key] = value.isoformat() if isinstance(value, date) else value

    notes = list(scanned.warnings)
    if scanned.notes:
        notes.append(scanned.notes)
    return OnboardingScanOut(
        recognized=True,
        document_kind=scanned.document_kind,
        fields=fields,
        confidence=scanned.confidence,
        notes=notes,
    )


# ── Submit ───────────────────────────────────────────────────────

def missing_required(payload: dict) -> list[str]:
    """Which required answers are still blank (F5).

    Returned as a list rather than raising on the first one: somebody who is
    missing three things should learn that once, not three times.
    """
    def blank(key: str) -> bool:
        value = payload.get(key)
        return value is None or (isinstance(value, str) and not value.strip())

    missing = [f for f in REQUIRED_FIELDS if blank(f)]
    if payload.get("work_permit_required"):
        missing += [f for f in PERMIT_FIELDS if blank(f)]
    filled_bank = [f for f in BANK_FIELDS if not blank(f)]
    if filled_bank and len(filled_bank) < len(BANK_FIELDS):
        missing += [f for f in BANK_FIELDS if blank(f)]
    elif not filled_bank and not payload.get("banking_on_paper"):
        # "No bank details" has to be a deliberate answer, not an unfinished
        # form — otherwise the first payroll run is where it gets discovered.
        missing.append("bank_account_number")
    return missing


@router.post("/{raw_token}/onboarding/submit", response_model=OnboardingReceipt, dependencies=[Depends(rate_limit)])
async def submit_onboarding(
    raw_token: str,
    session: AsyncSession = Depends(get_session),
):
    """Hand it to the office: consume the link, score any skills check, notify HR.

    A submission that fails validation does NOT consume the token (D14) — the
    link has to survive being pressed too early, or the fix for a missing phone
    number is a phone call to the office.
    """
    token, employee, tenant, submission = await _require_draft(session, raw_token)
    payload = dict(submission.payload or {})
    missing = missing_required(payload)
    if missing:
        raise HTTPException(
            400, f"Please fill in: {', '.join(m.replace('_', ' ') for m in missing)}"
        )

    if token.include_competency_check:
        # Imported here rather than at module level: the competency routes import
        # this module for its schemas, and one of the two directions has to be
        # late. Scoring is the smaller side.
        from app.api.v1 import self_competency

        submission.competency_result = await self_competency.score_submission(
            session, submission
        )

    now = datetime.utcnow()
    submission.status = "submitted"
    submission.submitted_at = now
    submission.updated_at = now
    # Single-use: THIS is the moment that spends the link (D14).
    token.used_at = now
    session.add(submission)
    session.add(token)
    await session.commit()

    notify_user = await notifications.resolve_hr_notify_user(session, tenant)
    if notify_user:
        # smtplib is synchronous — keep it off the event loop. Fire-and-log: the
        # submission is committed, a mail failure must not undo it.
        await run_in_threadpool(
            notifications.send_onboarding_submitted,
            notify_user,
            f"{employee.first_name} {employee.last_name}",
            tenant.display_name,
            employee.id,
            len(submission.payload or {}),
            bool(token.include_competency_check),
            await system_email.resolve(session),
        )
    return OnboardingReceipt(submitted=True)
