"""Employee self-service for people who HAVE a login (Session 12, D46/D47).

Session 4a assumed an employee is a pure HR record without a login, and 4b
(kiosk) plus 4f (magic link) exist because of that assumption. Session 12
revises it: `employees.user_account_id` may now point at a user, and that user
gets this area. **The magic link and the kiosk stay** (D46) — not everyone has a
device or an account, and a paper-and-QR path remains the low-barrier fallback.

WHY A SEPARATE ROUTER INSTEAD OF FILTERING /staff (D47): the self-access rule is
row-level ("owner == me"), not module-level, and retro-fitting it onto ~40 staff
endpoints means ~40 chances to forget a filter — on the module holding the most
sensitive PII in the system, including health information in leave requests.
Here there is no route that COULD serve someone else's record: every path names
an employee id and `_own_employee()` refuses anything outside
`perms.employee_ids`, which is derived from the database, not from the request.

Consequently this router carries NO module dependency (see router.py): holding
the staff module is neither required nor sufficient. A colleague with full Staff
access sees other people's files through /staff; their OWN leave still runs
through here.

Exposed: own name, company, position, own leave balance, own leave requests, own
review preparation, and since FB6 the own MASTER DATA and the own DOCUMENTS.
NOT exposed: salary and rates, contracts, other employees, or the manager side
of an unreleased review.

**What FB6 changed and why it is not a widening of D47.** the operator found a fresh
`employee` account and "nichts self-service-ähnliches" on it. Two of the three
things he expected were missing: own documents entirely, own master data all but
the header line. Both are the employee's OWN row, so the module boundary does
not move — `_own_employee` is still the only gate, and a foreign id is still a
404. What DID move is the line inside the record: own bank and ID fields are now
readable HERE (the operator’s call, "inkl. eigener Bank-/ID-Daten" — they are that
person's own numbers), while salary, rates and contract history stay in the
personnel file. Everything is read-only: a correction goes through HR, so the
page says so instead of offering a field that would silently disagree with the
signed paperwork.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core.database import get_session
from app.core.permissions import Permissions
from app.models.annual_review import AnnualReview
from app.models.employee import Employee
from app.models.employee_document import EmployeeDocument
from app.models.leave_request import LeaveRequest
from app.models.leave_type import LeaveType
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import current_user, user_permissions
from app.api.v1.leave import BalanceOut, build_balance_out
from app.api.v1.self_service import _check_date_bounds, _self_workdays
from app.services import identity_sync, leave_workflow, notifications, system_email
from app.services.staff_documents import document_abs_path
from app.utils.workdays import sast_today, tenant_working_days

router = APIRouter(prefix="/me", tags=["me"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class MyEmployeeOut(BaseModel):
    """The employee's view of their own record. Compare with StaffEmployeeOut:
    no bank details, no ID number, no tax references, no salary."""

    model_config = ConfigDict(extra="forbid")
    employee_id: int
    tenant_id: int
    company_name: str
    first_name: str
    last_name: str
    position: Optional[str]
    employment_type: str
    hire_date: Optional[date]
    is_active: bool


class MyProfileOut(BaseModel):
    """The employee's own master data (FB6).

    A SEPARATE endpoint rather than more fields on `MyEmployeeOut`: the list is
    fetched on every visit to build the company switch, and bank and ID numbers
    should travel when someone opens their profile, not on every page load.

    Compare with `StaffEmployeeOut`: no salary, no hourly/daily rate, no
    contract history, no notes — those answer "what does this person cost and
    what has been agreed", which is the personnel file's job, not the
    employee's own view.
    """

    model_config = ConfigDict(extra="forbid")
    employee_id: int
    company_name: str
    #: NI-4: whether the company registers employees for SARS/UIF — the two
    #: fields are shown only then.
    tax_registrations: bool
    # Person
    first_name: str
    last_name: str
    date_of_birth: Optional[date]
    gender: Optional[str]
    marital_status: Optional[str]
    nationality: Optional[str]
    # Contact
    address: Optional[str]
    phone: Optional[str]
    email: Optional[str]
    # Employment
    position: Optional[str]
    employment_type: str
    hire_date: Optional[date]
    working_hours_per_day: Optional[Decimal]
    working_days_per_week: Optional[int]
    # Identity and registration — the employee's OWN numbers (the operator, FB6).
    id_number: Optional[str]
    tax_number: Optional[str]
    sars_income_tax_ref: Optional[str]
    uif_reference_no: Optional[str]
    work_permit_required: bool
    work_permit_number: Optional[str]
    work_permit_expires: Optional[date]
    # Salary account
    bank_name: Optional[str]
    bank_account_number: Optional[str]
    bank_branch_code: Optional[str]
    bank_account_holder: Optional[str]


class MyDocumentOut(BaseModel):
    """One document from the own personnel file (FB6).

    `file_path` is excluded exactly as `DocumentOut` excludes it — the path is
    an internal detail and the download runs through an endpoint that resolves
    it. `uploaded_by_user_id` is left out too: who filed a document is
    administrative context, and this list is the employee's own view.
    """

    model_config = ConfigDict(extra="forbid")
    id: int
    doc_type: str
    filename: str
    mime_type: Optional[str]
    size_bytes: Optional[int]
    external_url: Optional[str]
    uploaded_at: datetime
    description: Optional[str]


class MyLeaveTypeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    code: str
    name_display: str


class MyRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    leave_type_name: str
    start_date: date
    end_date: date
    workdays_count: Decimal
    half_day: bool
    status: str
    decision_note: Optional[str] = None


class MyLeaveContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    types: list[MyLeaveTypeOut]
    balance: BalanceOut
    requests: list[MyRequestOut]


class MyLeavePreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_id: int
    start_date: date
    end_date: date
    half_day: bool = False


class MyLeavePreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workdays_count: Optional[Decimal]
    blocking_error: Optional[str]
    peak_season_conflict: bool
    accrual_shortfall_days: Optional[Decimal]


class MyLeaveSubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_id: int
    start_date: date
    end_date: date
    half_day: bool = False
    reason: Optional[str] = PydField(default=None, max_length=2000)


class MyReviewOut(BaseModel):
    """Own prep always; the manager side only once released (4g release gate).

    `manager_input_withheld` mirrors `employee_input_withheld` on the staff side:
    the UI must be able to say "your manager has not shared their notes yet"
    instead of rendering empty boxes that look like the manager wrote nothing.
    """

    model_config = ConfigDict(extra="forbid")
    id: int
    year: int
    status: str
    employee_highlights: Optional[str]
    employee_lowlights: Optional[str]
    employee_general: Optional[str]
    employee_input_released: bool
    manager_highlights: Optional[str]
    manager_lowlights: Optional[str]
    manager_general: Optional[str]
    manager_input_withheld: bool


class MyReviewPrepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_highlights: Optional[str] = PydField(default=None, max_length=5000)
    employee_lowlights: Optional[str] = PydField(default=None, max_length=5000)
    employee_general: Optional[str] = PydField(default=None, max_length=5000)


# ── Ownership ────────────────────────────────────────────────────────────────

async def _own_employee(
    employee_id: int, perms: Permissions, session: AsyncSession
) -> tuple[Employee, Tenant]:
    """The single row-level gate of this module.

    404 rather than 403 on a foreign id: whether employee 7 exists is not
    something a self-service login should be able to probe. Note what is NOT
    consulted here — the caller's active tenant. An employee's own record is
    theirs regardless of which company they happen to be switched to, and it is
    the only record they can reach either way.
    """
    if employee_id not in perms.employee_ids:
        raise HTTPException(404, "Not found")
    employee = await session.get(Employee, employee_id)
    # The `is_active` half is redundant since FB6 — `perms.employee_ids` filters
    # on it now — and it stays anyway: this is the row-level gate of the whole
    # module, and a gate that trusts its caller to have filtered is one refactor
    # away from not being a gate. The redundancy is the cheap half.
    if not employee or not employee.is_active:
        raise HTTPException(404, "Not found")
    tenant = await session.get(Tenant, employee.tenant_id)
    if not tenant:
        raise HTTPException(404, "Not found")
    return employee, tenant


# ── Routes ───────────────────────────────────────────────────────────────────

@router.get("/staff", response_model=list[MyEmployeeOut])
async def my_staff_records(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Which personnel records this login IS. Usually one; two if the same person
    is employed by both companies, which the UI renders as a company switch."""
    out: list[MyEmployeeOut] = []
    for employee_id in perms.employee_ids:
        employee = await session.get(Employee, employee_id)
        if not employee or not employee.is_active:
            continue
        tenant = await session.get(Tenant, employee.tenant_id)
        out.append(
            MyEmployeeOut(
                employee_id=employee.id,
                tenant_id=employee.tenant_id,
                company_name=tenant.display_name if tenant else "",
                first_name=employee.first_name,
                last_name=employee.last_name,
                position=employee.position,
                employment_type=employee.employment_type,
                hire_date=employee.hire_date,
                is_active=employee.is_active,
            )
        )
    return out


def _my_profile_out(employee: Employee, tenant: Tenant) -> MyProfileOut:
    """One shape, two routes — the GET and the contact PATCH both answer with the
    whole profile, so the page never has to merge a partial response into what it
    already had."""
    package = jurisdictions.of_tenant(tenant)
    return MyProfileOut(
        employee_id=employee.id,
        company_name=tenant.display_name,
        tax_registrations=bool(package and package.tax_registrations),
        **employee.model_dump(
            include={
                "first_name", "last_name", "date_of_birth", "gender",
                "marital_status", "nationality", "address", "phone", "email",
                "position", "employment_type", "hire_date",
                "working_hours_per_day", "working_days_per_week",
                "id_number", "tax_number", "sars_income_tax_ref",
                "uif_reference_no", "work_permit_required",
                "work_permit_number", "work_permit_expires",
                "bank_name", "bank_account_number", "bank_branch_code",
                "bank_account_holder",
            }
        ),
    )


@router.get("/staff/{employee_id}/profile", response_model=MyProfileOut)
async def my_profile(
    employee_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Own master data, read-only (FB6).

    Read-only is the decision, not a shortcut: these fields print on the
    contract, the SARS export and the information form, so an employee editing
    their own bank account here would change where salary goes without anyone
    approving it. The screen says where to go instead.
    """
    employee, tenant = await _own_employee(employee_id, perms, session)
    return _my_profile_out(employee, tenant)


class MyContactUpdateIn(BaseModel):
    """The two fields an employee may correct about themselves (2026-08-07).

    Deliberately two, and the boundary is not squeamishness — it is which
    document a wrong value ends up on:

    * `address` and `phone` are how the company reaches them. Nobody else can
      know these better than the person themself, and the previous read-only
      screen meant an employee who moved had to ask HR and then hope.
    * The bank block stays with HR (FB6's reasoning holds and this session does
      not touch it): it is where salary GOES, and a self-service field would let
      a hijacked login redirect a wage without anyone approving it.
    * `date_of_birth`, ID and tax numbers stay with HR because they print on the
      SARS and UIF forms — a correction there is a paperwork event, not a
      preference.
    """

    model_config = ConfigDict(extra="forbid")
    address: Optional[str] = None
    phone: Optional[str] = None


@router.patch("/staff/{employee_id}/contact", response_model=MyProfileOut)
async def update_my_contact(
    employee_id: int,
    body: MyContactUpdateIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Correct own address and phone — and have it land everywhere at once.

    This is the half of the operator’s 2026-08-07 point that faces the employee: *"wenn
    jemand seine adresse … ändert, muss dies konsequent durchgezogen werden"*.
    The write goes into the personnel file, and `identity_sync` carries it to the
    contact card, to the login row the signature renders from, and to a second
    personnel file if this person also works for the other company. There is no
    version of this that only some screens see.

    Still `_own_employee`-gated, so the module boundary D47 drew does not move: a
    foreign employee id is a 404 here exactly as it is on every other route in
    this file.
    """
    employee, tenant = await _own_employee(employee_id, perms, session)
    updates = body.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(employee, field, value.strip() or None if isinstance(value, str) else value)
    employee.updated_at = datetime.utcnow()
    session.add(employee)
    await identity_sync.push_from_employee(session, employee, updates.keys())
    await session.commit()
    await session.refresh(employee)
    return _my_profile_out(employee, tenant)


@router.get("/staff/{employee_id}/documents", response_model=list[MyDocumentOut])
async def my_documents(
    employee_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The documents of the OWN personnel file (FB6).

    The whole file, not a subset: what an employer keeps about someone is
    theirs to see, and picking which types to hide would be a policy decision
    nobody made. Filed documents are contracts, ID copies, certificates and
    signed leave forms — the papers people actually come asking for.
    """
    employee, _ = await _own_employee(employee_id, perms, session)
    rows = (await session.exec(
        select(EmployeeDocument)
        .where(EmployeeDocument.employee_id == employee.id)
        .order_by(EmployeeDocument.uploaded_at.desc())
    )).all()
    return [
        MyDocumentOut(**doc.model_dump(
            include={
                "id", "doc_type", "filename", "mime_type", "size_bytes",
                "external_url", "uploaded_at", "description",
            }
        ))
        for doc in rows
    ]


@router.get("/staff/{employee_id}/documents/{doc_id}/download")
async def my_document_download(
    employee_id: int,
    doc_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Download one own document.

    Its own route rather than the staff one: `/staff/documents/{id}/download`
    hangs off the staff module, which an employee login does not hold, and
    loosening that gate would open every file to it. The id is checked against
    THIS record — a document of a colleague is a 404, like every foreign id
    here (D47).
    """
    employee, _ = await _own_employee(employee_id, perms, session)
    doc = await session.get(EmployeeDocument, doc_id)
    if doc is None or doc.employee_id != employee.id:
        raise HTTPException(404, "Not found")
    if doc.file_path is None:
        # Link document (D166) — nothing on this server. Same answer the staff
        # route gives, so the client can treat both the same way.
        raise HTTPException(409, "This is a linked document — open its OneDrive link instead")
    path = document_abs_path(doc.file_path)
    if not path.exists():
        raise HTTPException(404, "Document file missing on disk")
    return FileResponse(path, media_type=doc.mime_type, filename=doc.filename)


@router.get("/staff/{employee_id}/leave", response_model=MyLeaveContextOut)
async def my_leave_context(
    employee_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    employee, tenant = await _own_employee(employee_id, perms, session)
    types = (await session.exec(
        select(LeaveType).where(LeaveType.tenant_id == tenant.id).order_by(LeaveType.id)
    )).all()
    rows = (await session.exec(
        select(LeaveRequest, LeaveType)
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)  # type: ignore[arg-type]
        .where(LeaveRequest.employee_id == employee.id)
        .order_by(LeaveRequest.start_date.desc())  # type: ignore[attr-defined]
    )).all()
    return MyLeaveContextOut(
        types=[
            MyLeaveTypeOut(id=t.id, code=t.code, name_display=t.name_display) for t in types
        ],
        balance=await build_balance_out(session, employee, tenant, sast_today()),
        requests=[
            MyRequestOut(
                id=req.id,
                leave_type_name=lt.name_display,
                start_date=req.start_date,
                end_date=req.end_date,
                workdays_count=req.workdays_count,
                half_day=req.half_day,
                status=req.status,
                decision_note=req.decision_note,
            )
            for req, lt in rows
        ],
    )


@router.post("/staff/{employee_id}/leave-preview", response_model=MyLeavePreviewOut)
async def my_leave_preview(
    employee_id: int,
    body: MyLeavePreviewIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Dry run, identical rules to the magic-link preview — blocking problems come
    back as text so the form can show them live instead of erroring."""
    employee, tenant = await _own_employee(employee_id, perms, session)
    lt = await session.get(LeaveType, body.leave_type_id)
    if not lt or lt.tenant_id != tenant.id:
        raise HTTPException(404, "Leave type not found")

    bounds_error = _check_date_bounds(body.start_date, body.end_date)
    if bounds_error:
        return MyLeavePreviewOut(
            workdays_count=None, blocking_error=bounds_error,
            peak_season_conflict=False, accrual_shortfall_days=None,
        )
    working_days = tenant_working_days(tenant)
    workdays, wd_error = _self_workdays(
        body.start_date, body.end_date, body.half_day, lt, working_days
    )
    if wd_error:
        return MyLeavePreviewOut(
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
    except HTTPException as exc:
        return MyLeavePreviewOut(
            workdays_count=workdays, blocking_error=str(exc.detail),
            peak_season_conflict=False, accrual_shortfall_days=None,
        )
    return MyLeavePreviewOut(
        workdays_count=workdays, blocking_error=None,
        peak_season_conflict=warnings.peak_season,
        accrual_shortfall_days=warnings.accrual_shortfall,
    )


@router.post("/staff/{employee_id}/leave-requests", response_model=MyRequestOut, status_code=201)
async def my_leave_submit(
    employee_id: int,
    body: MyLeaveSubmitIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """File and submit in one step. Lands in the same approval queue as an
    on-behalf request, and runs the same checks — a login must not become a way
    around the quota engine. Unlike the magic link there is nothing to consume:
    a login is not single-use, so the employee may file again tomorrow."""
    employee, tenant = await _own_employee(employee_id, perms, session)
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
        # The employee filed it themselves, with a login this time. Recorded as
        # the creating user so the audit trail shows who typed it, which the
        # magic-link path cannot do (no user there).
        created_by_user_id=user.id,
    )
    warnings = await leave_workflow.run_submit_checks(
        session, req, employee, lt, working_days
    )
    req.peak_season_conflict = warnings.peak_season
    req.accrual_shortfall_days = warnings.accrual_shortfall
    req.status = "submitted"
    req.submitted_at = datetime.utcnow()
    session.add(req)
    await session.commit()
    await session.refresh(req)

    notify_user = await notifications.resolve_hr_notify_user(session, tenant)
    if notify_user:
        # smtplib is synchronous — keep it off the event loop, and never let a
        # mail failure undo an already-committed submission.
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
    return MyRequestOut(
        id=req.id,
        leave_type_name=lt.name_display,
        start_date=req.start_date,
        end_date=req.end_date,
        workdays_count=req.workdays_count,
        half_day=req.half_day,
        status=req.status,
        decision_note=req.decision_note,
    )


@router.post("/staff/{employee_id}/leave-requests/{request_id}/cancel", response_model=MyRequestOut)
async def my_leave_cancel(
    employee_id: int,
    request_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Withdraw one's own request while it is still waiting for a decision.

    Deliberately limited to `submitted`: cancelling an APPROVED absence releases
    balance and, for time off in lieu, credits — that is the approver's call and
    stays in the staff module where the audit trail lives.
    """
    employee, _ = await _own_employee(employee_id, perms, session)
    req = await session.get(LeaveRequest, request_id)
    if not req or req.employee_id != employee.id:
        raise HTTPException(404, "Not found")
    if req.status != "submitted":
        raise HTTPException(
            409, "Only a request that is still awaiting a decision can be withdrawn here"
        )
    req.status = "cancelled"
    req.cancelled_at = datetime.utcnow()
    session.add(req)
    await session.commit()
    await session.refresh(req)
    lt = await session.get(LeaveType, req.leave_type_id)
    return MyRequestOut(
        id=req.id,
        leave_type_name=lt.name_display if lt else "",
        start_date=req.start_date,
        end_date=req.end_date,
        workdays_count=req.workdays_count,
        half_day=req.half_day,
        status=req.status,
        decision_note=req.decision_note,
    )


def _my_review_out(review: AnnualReview) -> MyReviewOut:
    """Apply the release gate in the employee's direction.

    The mirror image of what 4g does for the manager: unreleased manager notes
    are nulled on the SERVER, not hidden in the UI.
    """
    withheld = not review.manager_input_released
    return MyReviewOut(
        id=review.id,
        year=review.year,
        status=review.status,
        employee_highlights=review.employee_highlights,
        employee_lowlights=review.employee_lowlights,
        employee_general=review.employee_general,
        employee_input_released=review.employee_input_released,
        manager_highlights=None if withheld else review.manager_highlights,
        manager_lowlights=None if withheld else review.manager_lowlights,
        manager_general=None if withheld else review.manager_general,
        manager_input_withheld=withheld,
    )


@router.get("/staff/{employee_id}/reviews", response_model=list[MyReviewOut])
async def my_reviews(
    employee_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    employee, _ = await _own_employee(employee_id, perms, session)
    rows = (await session.exec(
        select(AnnualReview)
        .where(AnnualReview.employee_id == employee.id)
        .order_by(AnnualReview.year.desc())  # type: ignore[attr-defined]
    )).all()
    return [_my_review_out(r) for r in rows]


@router.patch("/staff/{employee_id}/reviews/{review_id}", response_model=MyReviewOut)
async def my_review_prep_save(
    employee_id: int,
    review_id: int,
    body: MyReviewPrepIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Save prep notes. Only the three employee_* fields are writable here — the
    schema forbids extras, so a crafted payload cannot reach a rating."""
    employee, _ = await _own_employee(employee_id, perms, session)
    review = await session.get(AnnualReview, review_id)
    if not review or review.employee_id != employee.id:
        raise HTTPException(404, "Not found")
    if review.status == "completed":
        raise HTTPException(409, "This review has already been completed")
    if review.employee_input_released:
        raise HTTPException(
            409, "Your notes have already been shared with your manager and can no longer be edited"
        )
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(review, field, value)
    review.updated_at = datetime.utcnow()
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return _my_review_out(review)


@router.post("/staff/{employee_id}/reviews/{review_id}/release", response_model=MyReviewOut)
async def my_review_prep_release(
    employee_id: int,
    review_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """"I am done — hand my notes to my manager." One-way, like the magic-link
    completion: releasing is what makes the notes readable on the staff side."""
    employee, tenant = await _own_employee(employee_id, perms, session)
    review = await session.get(AnnualReview, review_id)
    if not review or review.employee_id != employee.id:
        raise HTTPException(404, "Not found")
    if review.status == "completed":
        raise HTTPException(409, "This review has already been completed")
    if review.employee_input_released:
        raise HTTPException(409, "Your notes have already been shared")
    review.employee_input_released = True
    review.updated_at = datetime.utcnow()
    session.add(review)
    await session.commit()
    await session.refresh(review)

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
    return _my_review_out(review)
