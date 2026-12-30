"""
Staff / HR backend (Session 4a). Employees + employment contracts (versioned) +
documents (file upload) + communication log (append-only).

Tenant model: staff is strictly tenant-BOUND (not cross-tenant like CRM/Tasks).
A personnel record belongs to exactly one company; every endpoint filters by the
caller's active tenant and by-id access 404s on a tenant mismatch (anti-enumeration).
POPIA: employee data is sensitive PII — raw bank details / ID numbers are never logged.
"""
import csv
import io
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from sqlalchemy.exc import IntegrityError

from app.core import regional
from app.core.database import get_session
from app.core.security import hash_password, password_strength_errors
from app.api.v1.change_log import MAX_PAGE, ChangeLogPageOut, load_page
from app.api.v1.deps import Permissions, admin_user, current_user, require_jurisdiction, user_permissions
# FB6: giving an employee a login reuses the account plumbing rather than
# repeating it — one invitation implementation, one password policy.
from app.api.v1.users import issue_invitation
from app.models.annual_review import AnnualReview
from app.models.change_log import ChangeLogEntry
from app.models.communication_log import CommunicationLog, COMMUNICATION_LOG_TYPES
from app.models.employee import Employee, EMPLOYMENT_TYPES
from app.models.employee_document import EmployeeDocument, EMPLOYEE_DOCUMENT_TYPES
from app.models.employment_contract import EmploymentContract, CONTRACT_TYPES
from app.models.leave_policy import LeavePolicy
from app.models.leave_request import LeaveRequest
from app.models.leave_type import LeaveType
from app.models.onboarding_submission import OnboardingSubmission
from app.models.peak_season import PeakSeason
from app.models.person import Person
from app.models.proof_of_work_certificate import ProofOfWorkCertificate
from app.models.staff_inbox import StaffInboxItem
from app.models.staff_access_token import StaffAccessToken
from app.models.thirteenth_cheque import ThirteenthChequeDecision
from app.models.tenant import Tenant
from app.models.time_off_credit import TimeOffCredit, TimeOffRedemption
from app.models.user import User
from app.models.user_permission import UserTenantPermission
from app.services import (
    change_log,
    employee_updates,
    employment_end,
    identity_sync,
    leave_balance,
    onboarding_files,
    payroll_math,
    staff_onboarding,
    system_email,
)
from app.services.pdf import render_employee_information_form_pdf, render_employment_contract_pdf
from app.services.staff_documents import (
    delete_document_file,
    document_abs_path,
    save_employee_document,
    save_employee_photo,
)
from app.utils.workdays import tenant_working_days

# POPIA, restated because this module is where it bites: the log records WHAT
# happened and to which record id, never the contents. No names, no ID numbers,
# no bank details.
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/staff", tags=["staff"])


# ── Schemas ──────────────────────────────────────────────────────

class SkillAcquired(BaseModel):
    """One skill the employee learned here (Elton: tiling, flooring).

    Typed rather than a bare string list so the Proof of Work Certificate can print
    WHEN something was learned, and so a typo'd key fails loudly on write instead of
    surfacing as a missing line on the certificate months later.
    """
    model_config = ConfigDict(extra="forbid")
    skill: str = PydField(min_length=1)
    acquired_on: Optional[date] = None
    note: Optional[str] = None


class EmployeeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = PydField(min_length=1)
    last_name: str = PydField(min_length=1)
    employment_type: str
    tenant_id: Optional[int] = None          # default: creator's active tenant
    id_number: Optional[str] = None
    tax_number: Optional[str] = None
    sars_income_tax_ref: Optional[str] = None
    uif_reference_no: Optional[str] = None
    work_permit_required: bool = False
    work_permit_number: Optional[str] = None
    work_permit_expires: Optional[date] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    marital_status: Optional[str] = None
    nationality: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_account_holder: Optional[str] = None
    uif_contributor: bool = True
    paye_applicable: bool = False
    position: Optional[str] = None
    hire_date: Optional[date] = None
    working_hours_per_day: Optional[Decimal] = None
    working_days_per_week: Optional[int] = None
    salary_amount: Optional[Decimal] = None
    hourly_rate: Optional[Decimal] = None
    daily_rate: Optional[Decimal] = None
    onedrive_folder_url: Optional[str] = None
    skills_acquired: list[SkillAcquired] = PydField(default_factory=list)
    crm_person_id: Optional[int] = None
    user_account_id: Optional[int] = None


class EmployeeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: Optional[str] = PydField(default=None, min_length=1)
    last_name: Optional[str] = PydField(default=None, min_length=1)
    employment_type: Optional[str] = None
    id_number: Optional[str] = None
    tax_number: Optional[str] = None
    sars_income_tax_ref: Optional[str] = None
    uif_reference_no: Optional[str] = None
    work_permit_required: Optional[bool] = None
    work_permit_number: Optional[str] = None
    work_permit_expires: Optional[date] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    marital_status: Optional[str] = None
    nationality: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    emergency_contact_relationship: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_account_holder: Optional[str] = None
    uif_contributor: Optional[bool] = None
    paye_applicable: Optional[bool] = None
    position: Optional[str] = None
    hire_date: Optional[date] = None
    working_hours_per_day: Optional[Decimal] = None
    working_days_per_week: Optional[int] = None
    salary_amount: Optional[Decimal] = None
    hourly_rate: Optional[Decimal] = None
    daily_rate: Optional[Decimal] = None
    onedrive_folder_url: Optional[str] = None
    # None = leave untouched; [] = deliberately clear the list (exclude_unset in the
    # PATCH handler keeps those two apart).
    skills_acquired: Optional[list[SkillAcquired]] = None
    is_active: Optional[bool] = None
    crm_person_id: Optional[int] = None
    user_account_id: Optional[int] = None


class EmployeeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    first_name: str
    last_name: str
    employment_type: str
    id_number: Optional[str]
    tax_number: Optional[str]
    sars_income_tax_ref: Optional[str]
    uif_reference_no: Optional[str]
    work_permit_required: bool
    work_permit_number: Optional[str]
    work_permit_expires: Optional[date]
    date_of_birth: Optional[date]
    gender: Optional[str]
    marital_status: Optional[str]
    nationality: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    email: Optional[str]
    emergency_contact_name: Optional[str]
    emergency_contact_phone: Optional[str]
    emergency_contact_relationship: Optional[str]
    bank_name: Optional[str]
    bank_account_number: Optional[str]
    bank_branch_code: Optional[str]
    bank_account_holder: Optional[str]
    uif_contributor: bool
    paye_applicable: bool
    position: Optional[str]
    hire_date: Optional[date]
    working_hours_per_day: Optional[Decimal]
    working_days_per_week: Optional[int]
    salary_amount: Optional[Decimal]
    hourly_rate: Optional[Decimal]
    daily_rate: Optional[Decimal]
    onedrive_folder_url: Optional[str]
    skills_acquired: list[SkillAcquired]
    is_active: bool
    last_working_day: Optional[date]
    employment_end_date: Optional[date]
    termination_reason: Optional[str]
    crm_person_id: Optional[int]
    user_account_id: Optional[int]
    #: Whether a photo is on file (D67). The stored PATH is deliberately not
    #: exposed — it is a location inside the private staff area, and the only way
    #: to the image is GET /staff/employees/{id}/photo, which checks the tenant.
    has_photo: bool
    created_at: datetime
    updated_at: datetime


class CrmPersonLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    crm_person_id: int
    result: str  # "created" | "matched" (by email) | "linked" (was already set)


class PayrollLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    name: str
    position: Optional[str]
    monthly: Decimal
    # Where the figure comes from: "monthly_salary" is the stored snapshot,
    # "hourly_rate"/"daily_rate" are derived via the information-form formula
    # (payroll_math) — worth surfacing, because a derived figure is an estimate.
    basis: str


class PayrollMissingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    name: str


class PayrollSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    tenant_name: str
    # NI-4: the company's currency — every figure below is in it.
    currency: str
    total_monthly: Decimal
    lines: list[PayrollLineOut]
    # Active employees with no rate on file at all — shown, not silently
    # dropped: a wage bill that quietly misses people is worse than none.
    missing: list[PayrollMissingOut]


class ContractCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: date
    end_date: Optional[date] = None
    contract_type: str = "indefinite"        # see CONTRACT_TYPES
    reports_to: Optional[str] = None
    department: Optional[str] = None
    duties: list[str] = PydField(default_factory=list)
    summer_hours: Optional[str] = None
    winter_hours: Optional[str] = None
    thirteenth_cheque_eligible: bool = False
    salary_amount: Optional[Decimal] = None
    hourly_rate: Optional[Decimal] = None
    daily_rate: Optional[Decimal] = None
    content_pdf_path: Optional[str] = None
    signed_at: Optional[datetime] = None


class ContractUpdate(BaseModel):
    """Corrections to an UNSIGNED contract version. No version/employee_id here — a
    correction never moves a contract to another person or renumbers the chain."""
    model_config = ConfigDict(extra="forbid")
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    contract_type: Optional[str] = None
    reports_to: Optional[str] = None
    department: Optional[str] = None
    duties: Optional[list[str]] = None
    summer_hours: Optional[str] = None
    winter_hours: Optional[str] = None
    thirteenth_cheque_eligible: Optional[bool] = None
    salary_amount: Optional[Decimal] = None
    hourly_rate: Optional[Decimal] = None
    daily_rate: Optional[Decimal] = None
    content_pdf_path: Optional[str] = None
    signed_at: Optional[datetime] = None


class RatePreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly: Optional[Decimal]
    hourly: Optional[Decimal]
    daily: Optional[Decimal]
    hours_per_day: Decimal
    days_per_week: int
    uses_default_hours: bool      # true = no working_hours_per_day given
    uses_default_days: bool       # true = no working_days_per_week given
    hours_look_like_weekly: bool  # true = hours_per_day >= 16, probably a week's hours
    formula: Optional[str]


class ContractOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    version: int
    start_date: date
    end_date: Optional[date]
    contract_type: str
    reports_to: Optional[str]
    department: Optional[str]
    duties: list[str]
    summer_hours: Optional[str]
    winter_hours: Optional[str]
    thirteenth_cheque_eligible: bool
    salary_amount: Optional[Decimal]
    hourly_rate: Optional[Decimal]
    daily_rate: Optional[Decimal]
    content_pdf_path: Optional[str]
    superseded_by_id: Optional[int]
    signed_at: Optional[datetime]
    uploaded_at: datetime
    uploaded_by_user_id: Optional[int]


class CommunicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    log_type: str
    body: str = PydField(min_length=1)


class CommunicationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    author_user_id: int
    log_type: str
    body: str
    created_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    doc_type: str
    filename: str
    # NULL for link documents — the UI keys "download vs. open link" off external_url.
    mime_type: Optional[str]
    size_bytes: Optional[int]
    external_url: Optional[str]
    uploaded_at: datetime
    uploaded_by_user_id: Optional[int]
    description: Optional[str]
    #: The leave request this document belongs to, when it is a signed leave sheet
    #: (2026-08-19). NULL for everything else. One row, two surfaces: the
    #: Documents tab lists it like any other document, the request shows it as
    #: its signed copy.
    leave_request_id: Optional[int]


class DocumentLinkCreate(BaseModel):
    """A document as a LINK into the shared OneDrive workspace (4e) — the preferred
    form; uploads remain until the picker's end-to-end test has passed (Session 6)."""
    model_config = ConfigDict(extra="forbid")
    doc_type: str
    external_url: str = PydField(min_length=1)
    filename: str = PydField(min_length=1)   # display name, usually the picked file's name
    description: Optional[str] = None
    #: Optional: attach this to one of the employee's leave requests. Set from
    #: BOTH surfaces — the Documents tab's picker and the button on the request
    #: itself — because both write the same row, so there is only one write path
    #: to get right.
    leave_request_id: Optional[int] = None


# ── Helpers ──────────────────────────────────────────────────────

def _require_hire_date(employment_type: str, hire_date: Optional[date]) -> None:
    """Every leave cycle is anchored to hire_date (Session 4d, decision D5), so
    an employee with quotas cannot be without one — the balance would have
    nothing to derive from. Casuals/contractors carry no quotas and may omit it.
    """
    if hire_date is None and employment_type not in leave_balance.QUOTA_EXEMPT_EMPLOYMENT_TYPES:
        raise HTTPException(
            400,
            f"hire_date is required for '{employment_type}' employees — leave cycles "
            "are counted from it. Only casual/contractor may omit it.",
        )


async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    """Load an employee scoped to the caller's active tenant. A cross-tenant id
    404s (not 403) — anti-enumeration, so a tenant can't probe another's headcount."""
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


async def _document_in_tenant(session: AsyncSession, doc_id: int, user: User) -> tuple[EmployeeDocument, Employee]:
    doc = await session.get(EmployeeDocument, doc_id)
    if not doc:
        raise HTTPException(404, "Document not found")
    emp = await _require_employee(session, doc.employee_id, user)  # 404 if cross-tenant
    return doc, emp


async def _validate_links(
    session: AsyncSession,
    crm_person_id,
    user_account_id,
    *,
    tenant_id: Optional[int] = None,
    employee_id: Optional[int] = None,
) -> None:
    # Existence-only checks. crm_person_id is cross-tenant by design (CRM), so no
    # tenant check; user_account_id likewise just needs to point at a real account.
    if crm_person_id is not None and not await session.get(Person, crm_person_id):
        raise HTTPException(404, "Linked CRM person not found")
    if user_account_id is not None and not await session.get(User, user_account_id):
        raise HTTPException(404, "Linked user account not found")

    # One login must not back two files of the SAME company (2026-08-07). It may
    # back one per company — `permission_loading` reads `employee_ids` as a list
    # precisely because the same human can be employed by tenant A and tenant B — but
    # two files at one company would make "my page" ambiguous: `/me` would
    # resolve to whichever row came back first, and the leave balance shown would
    # be a coin flip. The check is scoped to the tenant for that reason and not
    # out of caution.
    if user_account_id is not None and tenant_id is not None:
        query = select(Employee).where(
            Employee.user_account_id == user_account_id,
            Employee.tenant_id == tenant_id,
        )
        if employee_id is not None:
            query = query.where(Employee.id != employee_id)
        clash = (await session.exec(query)).first()
        if clash is not None:
            raise HTTPException(
                409,
                f"That login already belongs to the personnel record of "
                f"{clash.first_name} {clash.last_name} at this company.",
            )


async def _require_own_leave_request(
    session: AsyncSession, leave_request_id: Optional[int], employee_id: int
) -> None:
    """A document may only be attached to a leave request of the SAME person.

    Without this the field would be a way to hang Chantel's sick note off Elton's
    request — not a leak (the document still lives in Elton's file and Staff is
    class 4), but a record that says something untrue about a person's absences.
    404 rather than 403 on a foreign id, like every by-id path in this module:
    the caller learns nothing about whether it exists.
    """
    if leave_request_id is None:
        return
    req = await session.get(LeaveRequest, leave_request_id)
    if req is None or req.employee_id != employee_id:
        raise HTTPException(404, "Leave request not found for this employee")


def _jsonable_skills(data: dict) -> dict:
    """Render skills_acquired down to JSON primitives before it hits JSONB.

    model_dump() keeps `acquired_on` as a date object, which asyncpg cannot encode
    into JSONB — it raises "Object of type date is not JSON serializable" on write.
    Only this one field needs it; dumping the whole payload in json mode would also
    stringify hire_date and the Decimals, which the ORM columns want as real types.
    """
    skills = data.get("skills_acquired")
    if skills is not None:
        data["skills_acquired"] = [
            SkillAcquired(**s).model_dump(mode="json") if isinstance(s, dict) else s.model_dump(mode="json")
            for s in skills
        ]
    return data


def _employee_out(emp: Employee) -> EmployeeOut:
    # photo_path is dropped rather than renamed: EmployeeOut forbids extras, so a
    # new column on the model would otherwise break every staff endpoint at once
    # — which is the useful half of extra="forbid" doing its job.
    return EmployeeOut(**emp.model_dump(exclude={"photo_path"}), has_photo=bool(emp.photo_path))


def _contract_out(c: EmploymentContract) -> ContractOut:
    return ContractOut(**c.model_dump())


# ── Employee CRUD ────────────────────────────────────────────────

@router.get("/employees", response_model=list[EmployeeOut])
async def list_employees(
    search: Optional[str] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    employment_type: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    query = select(Employee).where(Employee.tenant_id == user.default_tenant_id)
    if is_active is not None:
        query = query.where(Employee.is_active == is_active)
    if employment_type:
        query = query.where(Employee.employment_type == employment_type)
    if search:
        q = f"%{search}%"
        query = query.where(or_(
            Employee.first_name.ilike(q),
            Employee.last_name.ilike(q),
            Employee.email.ilike(q),
            Employee.position.ilike(q),
        ))
    result = await session.exec(query.order_by(Employee.last_name, Employee.first_name))
    return [_employee_out(e) for e in result.all()]


@router.post("/employees", response_model=EmployeeOut, status_code=201)
async def create_employee(
    body: EmployeeCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Record a new employee. Needs `staff: manage`.

    `current_user` rather than `admin_user` since the 2026-09-18 permission round
    (see `leave.decide_request`): hiring is the staff module's own verb. Note what
    did NOT move with it — `POST /employees/{id}/login` below stays admin-only,
    because that one creates a LOGIN, and handing out accounts is user management
    however staff-shaped the screen around it looks. Deleting an employee stays
    admin-only too; `manage` holders deactivate.
    """
    if body.employment_type not in EMPLOYMENT_TYPES:
        raise HTTPException(400, f"Invalid employment_type. Allowed: {EMPLOYMENT_TYPES}")
    _require_hire_date(body.employment_type, body.hire_date)
    tenant_id = body.tenant_id if body.tenant_id is not None else user.default_tenant_id
    if not await session.get(Tenant, tenant_id):
        raise HTTPException(404, "Tenant not found")
    await _validate_links(
        session, body.crm_person_id, body.user_account_id, tenant_id=tenant_id
    )

    data = _jsonable_skills(body.model_dump())
    # Recording an employee FROM a login (2026-08-07): the contact card that
    # login already has is the one this file belongs to. Derived here rather than
    # trusted from the request, because the alternative is silent and expensive —
    # `ensure_crm_person` would fall through to its email match, and an employee
    # whose personnel address differs from the login address would end up with a
    # SECOND contact card. Two cards for one colleague is the drift this session
    # is about, arriving through the door it was supposed to close.
    if data.get("user_account_id") is not None and data.get("crm_person_id") is None:
        account = await session.get(User, data["user_account_id"])
        if account is not None and account.person_id is not None:
            data["crm_person_id"] = account.person_id

    emp = Employee(**{k: v for k, v in data.items() if k != "tenant_id"}, tenant_id=tenant_id)
    session.add(emp)
    await session.flush()  # emp.id is needed by the CRM link and the tasks below

    # 4g integrations, same transaction as the employee row: the CRM contact
    # card (Employee tag, employer badge) and the onboarding tasks. An employee
    # that exists without them would be exactly the silent drift this session
    # was scoped to prevent.
    tenant = await session.get(Tenant, tenant_id)
    await staff_onboarding.ensure_crm_person(session, emp, user.id)
    # A MATCHED or pre-linked card keeps its own contact fields (ensure_crm_person
    # only fills a card it creates), so what HR just typed would sit next to an
    # older address on the card from the first minute. Push it across: the file
    # was filled in seconds ago, the card possibly years.
    await identity_sync.push_from_employee(session, emp)
    owner_id = await staff_onboarding.resolve_task_owner(session, tenant, user.id)
    await staff_onboarding.create_onboarding_tasks(session, emp, owner_id)

    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


@router.get("/employees/{employee_id}", response_model=EmployeeOut)
async def get_employee(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return _employee_out(await _require_employee(session, employee_id, user))


@router.put("/employees/{employee_id}", response_model=EmployeeOut)
async def update_employee(
    employee_id: int,
    body: EmployeeUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    updates = _jsonable_skills(body.model_dump(exclude_unset=True))
    if "employment_type" in updates and updates["employment_type"] not in EMPLOYMENT_TYPES:
        raise HTTPException(400, f"Invalid employment_type. Allowed: {EMPLOYMENT_TYPES}")
    # Check the resulting state, not the patch: switching a casual to permanent
    # without sending hire_date must fail just as hard as clearing it.
    _require_hire_date(
        updates.get("employment_type", emp.employment_type),
        updates.get("hire_date", emp.hire_date),
    )
    if updates.get("is_active") and employment_end.has_ended(emp):
        # The next tick would switch the record off again without a word.
        raise HTTPException(
            409,
            f"The employment ended on {emp.employment_end_date.isoformat()}. "
            "Undo the end of employment to reactivate this record.",
        )
    if "user_account_id" in updates and updates["user_account_id"] != emp.user_account_id:
        # Admin-only, unlike the rest of this endpoint (FB6). Linking a login to
        # a personnel record hands THAT login the /me area of THIS file — own
        # leave, own documents, own bank details. A staff:manage holder can read
        # all of it already, so this is not about what they see; it is about
        # granting access to somebody else, which is the admin verb everywhere
        # in this app (D45, and the same reason `PUT /users/{id}/permissions`
        # is admin-only).
        if user.role != "admin":
            raise HTTPException(403, "Only an admin can link a login to a personnel record")
    if "crm_person_id" in updates or "user_account_id" in updates:
        await _validate_links(
            session,
            updates.get("crm_person_id", emp.crm_person_id),
            updates.get("user_account_id", emp.user_account_id),
            tenant_id=emp.tenant_id,
            employee_id=emp.id,
        )
    # The write itself — change log, values, updated_at, CRM mirror and the
    # permit follow-up — lives in employee_updates so the onboarding transfer
    # path (Session 26) runs the identical five steps instead of its own copy.
    # The validation ABOVE stays here: it is about fields no new hire proposes.
    await employee_updates.apply_employee_updates(session, emp, updates, user)
    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


@router.post("/employees/{employee_id}/crm-person", response_model=CrmPersonLinkOut)
async def link_crm_person(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Create or link the CRM person for an EXISTING employee — the backfill
    path for records that predate 4g's automatic sync (new employees get their
    CRM person at creation). Idempotent: an already-linked employee just gets
    its tag re-asserted and reports "linked"."""
    emp = await _require_employee(session, employee_id, user)
    person, how = await staff_onboarding.ensure_crm_person(session, emp, user.id)
    await session.commit()
    return CrmPersonLinkOut(crm_person_id=person.id, result=how)


class EmployeeCandidateOut(BaseModel):
    """A login that could be the person behind a new personnel record, with
    everything already known about them (2026-08-07)."""

    model_config = ConfigDict(extra="forbid")
    user_id: int
    name: str
    email: str
    #: The contact card behind that login (D52), when it has one. Sent so the new
    #: record links to THAT card instead of matching or minting a second one.
    crm_person_id: Optional[int]
    #: Prefill, best value first: the contact card is the maintained one, the
    #: login's own columns are the fallback for an account that never opened its
    #: profile.
    first_name: str
    last_name: str
    phone: Optional[str]
    address: Optional[str]
    date_of_birth: Optional[date]
    position: Optional[str]
    #: Already recorded at the ACTIVE company — the UI offers these as a link to
    #: the existing file rather than as a candidate, because a second file for
    #: one person at one company is what `_validate_links` refuses.
    employee_id_here: Optional[int]
    #: A record at this company that is plainly the same person (same email) but
    #: carries NO login link. Found while measuring this feature: a colleague and
    #: a colleague are exactly this case — accounts and personnel files, never linked
    #: (the open point at the end of FB6). Without this field they show up as
    #: fresh candidates, and one click makes a SECOND personnel record for
    #: somebody who already has one. The duplicate check cannot catch it, because
    #: on the data there is nothing to catch: no link, no clash.
    unlinked_employee_id_here: Optional[int]
    #: …and at the other one, which is legitimate (same human, two employers) but
    #: worth saying out loud before somebody records a duplicate by accident.
    also_employed_at: list[int]


@router.get("/employee-candidates", response_model=list[EmployeeCandidateOut])
async def employee_candidates(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Logins that a new personnel record can be started from.

    The gap this closes, in the operator’s words: *"jeder user hat auch my profile und
    open your contact card, also einen crm eintrag. Bei new employee soll also
    ein nutzer gewählt werden können, und bereits ausgefüllte personaldaten dann
    logischerweise auch übernommen werden."* Until now the New-employee form was
    a blank sheet even for a colleague whose name, address, phone and birthday
    were already in the system twice.

    **`staff: manage`, like `POST /employees` itself** — the door it stays behind
    is the same one, which is the part that matters; the 2026-09-18 permission
    round moved BOTH off `admin_user` together. The explicit check below is not
    optional here: this is a GET, so the method rule in `require_module` derives
    "view", and a read-only Staff holder has no business with a per-account
    assembly of every login's name, address, phone and birthday. Same override as
    `employee_change_log` and `staff_onboarding_review`.

    Service accounts and deactivated logins are excluded: neither can be an
    employee, and offering them is an invitation to link the the bot bot to a
    personnel file.
    """
    if not perms.has("staff", "manage"):
        raise HTTPException(
            403, "Listing employee candidates needs full Staff access, not read-only"
        )

    rows = (await session.exec(
        select(User).where(User.role != "service", User.is_active == True)  # noqa: E712
        .order_by(User.name)
    )).all()

    persons = {
        p.id: p
        for p in (await session.exec(
            select(Person).where(Person.id.in_([u.person_id for u in rows if u.person_id]))  # type: ignore[union-attr]
        )).all()
    } if any(u.person_id for u in rows) else {}

    employees = (await session.exec(
        select(Employee).where(Employee.user_account_id != None)  # noqa: E711
    )).all()
    # Records at the ACTIVE company with no login yet, by email — the "a colleague"
    # case above. Keyed lower-case because one side was typed by an admin and the
    # other by whoever filled in the staff sheet.
    unlinked_here = {
        (e.email or "").lower(): e.id
        for e in (await session.exec(
            select(Employee).where(
                Employee.tenant_id == user.default_tenant_id,
                Employee.user_account_id == None,  # noqa: E711
                Employee.email != None,  # noqa: E711
            )
        )).all()
        if e.email
    }

    out: list[EmployeeCandidateOut] = []
    for account in rows:
        person = persons.get(account.person_id) if account.person_id else None
        first, last = ("", account.name)
        if person is not None:
            first, last = person.first_name, person.last_name
        else:
            parts = account.name.strip().split()
            first, last = (parts[0], " ".join(parts[1:])) if len(parts) > 1 else ("", account.name)
        mine = [e for e in employees if e.user_account_id == account.id]
        out.append(EmployeeCandidateOut(
            user_id=account.id,
            name=account.name,
            email=account.email,
            crm_person_id=account.person_id,
            first_name=first,
            last_name=last,
            phone=(person.phone if person and person.phone else account.phone),
            address=person.address if person else None,
            date_of_birth=person.birthday if person else None,
            position=account.job_title,
            employee_id_here=next(
                (e.id for e in mine if e.tenant_id == user.default_tenant_id), None
            ),
            unlinked_employee_id_here=unlinked_here.get(account.email.lower()),
            also_employed_at=[
                e.tenant_id for e in mine if e.tenant_id != user.default_tenant_id
            ],
        ))
    return out


class IdentityDiffRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str
    label: str
    kind: str            # "shared" | "email" | "bank"
    file_value: Optional[str]
    card_value: Optional[str]
    resolvable: bool
    note: Optional[str]


class IdentityDiffOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    crm_person_id: Optional[int]
    rows: list[IdentityDiffRow]


class IdentityResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: field -> "file" (the personnel file's value wins) | "card" (the contact
    #: card's value wins). Bank rows clear the card either way.
    choices: dict[str, str]


@router.get("/employees/{employee_id}/identity-diff", response_model=IdentityDiffOut)
async def employee_identity_diff(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Where this file and its contact card still disagree.

    Empty for everything recorded since the write-through went in; the seven
    records that predate it are the reason this exists. the operator’s choice at the
    scope sync, over a migration that picks a winner: *"Hinweis mit
    Ein-Klick-Angleich"* — nothing is overwritten without somebody seeing both
    values first.
    """
    emp = await _require_employee(session, employee_id, user)
    person = await session.get(Person, emp.crm_person_id) if emp.crm_person_id else None
    return IdentityDiffOut(
        crm_person_id=emp.crm_person_id,
        rows=[IdentityDiffRow(**row) for row in identity_sync.compare(person, emp)],
    )


@router.post("/employees/{employee_id}/identity-diff", response_model=IdentityDiffOut)
async def resolve_employee_identity_diff(
    employee_id: int,
    body: IdentityResolveIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Settle the differences, one decision per field. Returns what is left."""
    emp = await _require_employee(session, employee_id, user)
    if emp.crm_person_id is None:
        raise HTTPException(400, "This record has no contact card to reconcile with.")
    person = await session.get(Person, emp.crm_person_id)
    if person is None:
        raise HTTPException(404, "The linked contact card no longer exists.")

    allowed = (
        set(identity_sync.EMPLOYEE_TO_PERSON)
        | {"email"}
        | {e for _, e in identity_sync.BANK_FIELDS}
    )
    for field, choice in body.choices.items():
        if field not in allowed:
            raise HTTPException(400, f"Not a reconcilable field: {field}")
        if choice not in identity_sync.RESOLUTIONS:
            raise HTTPException(
                400, f"Choice must be one of {identity_sync.RESOLUTIONS}, got {choice!r}"
            )

    # The bank block is the only part of this that lands in the change log: it is
    # in TRACKED_EMPLOYEE_FIELDS, and "who moved the account number, and from
    # what" is exactly the question that table exists for (24-PRE-2).
    pending = {
        field: (
            getattr(person, {e: p for p, e in identity_sync.BANK_FIELDS}[field])
            if field in {e for _, e in identity_sync.BANK_FIELDS} and choice == "card"
            else getattr(emp, field)
        )
        for field, choice in body.choices.items()
        if field != "email"
    }
    change_log.record_employee_changes(session, employee=emp, updates=pending, actor=user)

    try:
        await identity_sync.resolve(session, emp, person, body.choices)
    except ValueError as exc:
        # The service raises this for a choice that is well-formed but would
        # destroy something (an email the card needs). 400 with its own wording:
        # the reader has to know WHICH of their four rows was refused and why.
        await session.rollback()
        raise HTTPException(400, str(exc))
    emp.updated_at = datetime.utcnow()
    person.updated_at = datetime.utcnow()
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        # `employees.email` is unique per company: adopting the card's address
        # can collide with a colleague's file. Say which field, not "could not
        # save" — the reconcile screen has four rows and the reader cannot guess.
        raise HTTPException(
            409,
            "That email is already on another personnel record at this company. "
            "Change it there first, or pick the other value.",
        )
    await session.refresh(emp)
    await session.refresh(person)
    return IdentityDiffOut(
        crm_person_id=emp.crm_person_id,
        rows=[IdentityDiffRow(**row) for row in identity_sync.compare(person, emp)],
    )


class EmployeeLoginCreate(BaseModel):
    """Give an employee a login, from their own personnel record (FB6)."""

    model_config = ConfigDict(extra="forbid")
    #: Defaults to the address on the record. Required when it has none —
    #: `employees.email` is optional and two of the operator’s records have no address.
    email: Optional[str] = None
    #: Exactly one of the two, same rule as `POST /users`.
    password: Optional[str] = None
    send_invitation: bool = False


class EmployeeLoginOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    email: str
    #: "created" — a new account · "matched" — an account with that address
    #: already existed and was linked · "linked" — it was already this record's.
    result: str


@router.post("/employees/{employee_id}/login", response_model=EmployeeLoginOut)
async def create_employee_login(
    employee_id: int,
    body: EmployeeLoginCreate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Create (or adopt) the login for THIS employee and link it (FB6).

    the operator, testing the FB6 walkthrough on a record with no account: *"Dort kann
    ich login-account verlinken, aber es sind nur die anderen user zur auswahl.
    Wie ist hier der angedachte weg?"* There was none. The picker added earlier
    in this session can only link an account that already exists, so for the
    four records without one the honest answer was "go to Settings, create a
    user, come back" — two screens, and the create form says nothing about
    personnel records.

    Modelled on `POST /employees/{id}/crm-person` directly above, which solves
    the same shape of problem (a record that should have a counterpart and does
    not) and sits three lines away in the same tab.

    **Admin-only**, like the link itself (D184): this hands somebody a way into
    the /me area of this file. And `role_preset="employee"` with no modules is
    the deny-by-default position from D45/D47 — the account sees its own record
    and nothing else until an admin decides otherwise.
    """
    emp = await _require_employee(session, employee_id, user)

    if emp.user_account_id is not None:
        existing = await session.get(User, emp.user_account_id)
        if existing is not None:
            return EmployeeLoginOut(
                user_id=existing.id, email=existing.email, result="linked"
            )

    email = (body.email or emp.email or "").strip().lower()
    if not email:
        raise HTTPException(
            400,
            "This record has no email address. Add one, or type the address the "
            "login should use.",
        )

    # Adopt rather than duplicate — the same choice D168 made for company cards.
    # a colleague and a colleague already have accounts; running this on their records
    # must link those, not fail on the unique constraint or mint a second one.
    found = (await session.exec(select(User).where(User.email == email))).first()
    if found is not None:
        emp.user_account_id = found.id
        emp.updated_at = datetime.utcnow()
        session.add(emp)
        await session.commit()
        return EmployeeLoginOut(user_id=found.id, email=found.email, result="matched")

    if body.send_invitation == bool(body.password):
        raise HTTPException(
            400, "Either set a password or send an invitation, not both and not neither"
        )
    if body.password:
        errors = password_strength_errors(body.password)
        if errors:
            raise HTTPException(400, f"Password needs: {', '.join(errors)}")
    if body.send_invitation:
        # Before the account exists, exactly as `POST /users` does it: an
        # invitation that fails to send otherwise leaves a login nobody can use
        # and nobody was told about.
        email_config = await system_email.resolve(session)
        if not email_config.configured:
            raise HTTPException(
                400,
                "Cannot send an invitation: "
                + system_email.describe_unconfigured(email_config),
            )

    account = User(
        email=email,
        name=f"{emp.first_name} {emp.last_name}".strip(),
        role="user",
        # The company of the RECORD, not the admin's active one: a tenant B
        # personnel file must not produce an tenant A login because of where the
        # admin happened to be standing.
        default_tenant_id=emp.tenant_id,
        password_hash=hash_password(body.password) if body.password else None,
        role_preset="employee",
    )
    session.add(account)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "A user with this email already exists")
    await session.refresh(account)

    # No module rows on purpose (preset `employee` is an empty dict): the whole
    # world of this account is /me, which the link below opens.
    session.add(UserTenantPermission(user_id=account.id, tenant_id=emp.tenant_id))
    emp.user_account_id = account.id
    emp.updated_at = datetime.utcnow()
    session.add(emp)
    await session.commit()

    if body.send_invitation:
        await issue_invitation(session, account, user)
    return EmployeeLoginOut(user_id=account.id, email=account.email, result="created")


@router.delete("/employees/{employee_id}", status_code=204)
async def delete_employee(
    employee_id: int,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    # Hard delete is admin-only (destructive PII). Regular users deactivate via
    # PUT is_active=False. Clean up ALL the employee's owned children in the same
    # transaction — they only ever belong to this employee, so a hard delete
    # removes them too. (4a covered documents/contracts/log; the leave module,
    # reviews, 13th-cheque, POWC and 4f access tokens were missed as they were
    # added — a delete on an employee with any of those hit an FK error. Fixed
    # in 4f. Deletion order matters: leave_requests reference access tokens,
    # tokens reference reviews.)
    emp = await _require_employee(session, employee_id, user)
    docs = (await session.exec(
        select(EmployeeDocument).where(EmployeeDocument.employee_id == employee_id)
    )).all()
    for d in docs:
        if d.file_path is not None:        # link documents have no file on disk
            delete_document_file(d.file_path)
        await session.delete(d)
    for c in (await session.exec(
        select(EmploymentContract).where(EmploymentContract.employee_id == employee_id)
    )).all():
        c.superseded_by_id = None  # break the self-FK chain before deleting the rows
        session.add(c)
    await session.flush()
    for c in (await session.exec(
        select(EmploymentContract).where(EmploymentContract.employee_id == employee_id)
    )).all():
        await session.delete(c)
    for log in (await session.exec(
        select(CommunicationLog).where(CommunicationLog.employee_id == employee_id)
    )).all():
        await session.delete(log)
    # 4h: redemptions reference both a credit and a leave request of this
    # employee — they must go before either side of that pair.
    credits = (await session.exec(
        select(TimeOffCredit).where(TimeOffCredit.employee_id == employee_id)
    )).all()
    credit_ids = [c.id for c in credits]
    if credit_ids:
        for redemption in (await session.exec(
            select(TimeOffRedemption).where(
                TimeOffRedemption.credit_id.in_(credit_ids)  # type: ignore[attr-defined]
            )
        )).all():
            await session.delete(redemption)
        await session.flush()
    for credit in credits:
        await session.delete(credit)
    await session.flush()
    # Session 26: an onboarding submission hangs off BOTH the employee and a
    # staff access token, so it has to go before the tuple loop below reaches
    # StaffAccessToken. It gets its own block rather than a place in that loop
    # for the same reason EmployeeDocument has one: the loop cannot run a side
    # effect per row, and each submission owns a directory of photos on disk.
    # Deleting only the rows would leave ID and bank-card images behind in every
    # backup, on a record somebody just asked to be erased.
    for sub in (await session.exec(
        select(OnboardingSubmission).where(
            OnboardingSubmission.employee_id == employee_id
        )
    )).all():
        onboarding_files.purge_submission_files(sub.id)
        await session.delete(sub)   # onboarding_photos follows via CASCADE
    await session.flush()
    for model in (LeaveRequest, StaffAccessToken, AnnualReview, LeavePolicy,
                  ThirteenthChequeDecision, ProofOfWorkCertificate):
        for row in (await session.exec(
            select(model).where(model.employee_id == employee_id)
        )).all():
            await session.delete(row)
        await session.flush()  # respect FK order between these child tables
    # A kiosk item is NOT the employee's — it is an unauthenticated submission
    # that a human still has to triage, and `matched_employee_id` is explicitly
    # "a name-match SUGGESTION, never an auto-assignment". So it is CLEARED, not
    # deleted: the submission survives its suggestion.
    #
    # Found during the cutover (Session 24-CUT) when a hard delete died on
    # `staff_inbox_items_matched_employee_id_fkey`. It is the same gap 4f closed
    # for the other child tables, on the one that was missed — and it bites in
    # normal use too, not just in a script: deleting an employee who ever had a
    # kiosk submission matched to them returned a 500.
    for item in (await session.exec(
        select(StaffInboxItem).where(StaffInboxItem.matched_employee_id == employee_id)
    )).all():
        item.matched_employee_id = None
        session.add(item)
    await session.flush()

    # The two things that never had a foreign key, and were therefore the two
    # things this function left behind (FB10 Teil 2b, the operator’s test employee).
    #
    # `contact_id` on a task is deliberately NOT an FK, so the database could
    # not cascade the onboarding tasks away and nothing complained — the tasks
    # simply outlived the person they were about. The CRM contact stays (a
    # contact is worth keeping either way), but the "Employee" tag is a claim
    # about the present and stops being true here.
    removed_tasks = await staff_onboarding.delete_onboarding_tasks(session, emp)
    untagged = await staff_onboarding.remove_employee_tag(session, emp.crm_person_id)
    await session.flush()

    await session.delete(emp)
    await session.commit()
    logger.info(
        "Employee %s deleted by user %s (%d open auto-task(s) removed, "
        "employee tag removed: %s)",
        employee_id, user.id, removed_tasks, untagged,
    )


# ── Photo ────────────────────────────────────────────────────────
# D67 (the operator, 2026-07-27), built in Session 16. Three routes rather than a
# field on the employee payload, because an image is bytes and the rest of the
# record is JSON.
#
# The photo is served by an authenticated endpoint, NOT from the public
# /media mount that user avatars use. An avatar is a face its owner published
# inside the app; this is a field of someone else's personnel file, in the module
# that also holds ID numbers, bank details and sick leave. `has_photo` on the
# employee payload tells the UI whether to request it at all.


@router.post("/employees/{employee_id}/photo", response_model=EmployeeOut)
async def upload_employee_photo(
    employee_id: int,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    emp.photo_path = await save_employee_photo(employee_id, file, emp.photo_path)
    emp.updated_at = datetime.utcnow()
    session.add(emp)
    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


@router.get("/employees/{employee_id}/photo")
async def get_employee_photo(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    if not emp.photo_path:
        raise HTTPException(404, "No photo on file")
    path = document_abs_path(emp.photo_path)
    if not path.exists():
        raise HTTPException(404, "Photo file missing on disk")
    return FileResponse(path)


@router.delete("/employees/{employee_id}/photo", response_model=EmployeeOut)
async def delete_employee_photo(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    emp = await _require_employee(session, employee_id, user)
    if emp.photo_path:
        delete_document_file(emp.photo_path)
    emp.photo_path = None
    emp.updated_at = datetime.utcnow()
    session.add(emp)
    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


# ── Documents ────────────────────────────────────────────────────

@router.post("/employees/{employee_id}/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    employee_id: int,
    file: UploadFile = File(...),
    doc_type: str = Form(...),
    description: Optional[str] = Form(default=None),
    leave_request_id: Optional[int] = Form(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    if doc_type not in EMPLOYEE_DOCUMENT_TYPES:
        raise HTTPException(400, f"Invalid doc_type. Allowed: {EMPLOYEE_DOCUMENT_TYPES}")
    # Checked BEFORE the file is written: a rejected link must not leave bytes on
    # disk that no row points at.
    await _require_own_leave_request(session, leave_request_id, employee_id)
    rel_path, filename, mime_type, size = await save_employee_document(employee_id, file)
    doc = EmployeeDocument(
        employee_id=employee_id,
        doc_type=doc_type,
        file_path=rel_path,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size,
        uploaded_by_user_id=user.id,
        description=description,
        leave_request_id=leave_request_id,
    )
    session.add(doc)
    await session.commit()
    await session.refresh(doc)
    return DocumentOut(**doc.model_dump(exclude={"file_path"}))


@router.post("/employees/{employee_id}/documents/link", response_model=DocumentOut, status_code=201)
async def add_document_link(
    employee_id: int,
    body: DocumentLinkCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """A personnel document as an OneDrive link — no bytes touch the server (4e)."""
    await _require_employee(session, employee_id, user)
    if body.doc_type not in EMPLOYEE_DOCUMENT_TYPES:
        raise HTTPException(400, f"Invalid doc_type. Allowed: {EMPLOYEE_DOCUMENT_TYPES}")
    # http(s) only: this renders as a clickable target for all three users, and a
    # javascript:/file: value stored here would come back as a stored-XSS/local-path
    # surprise. Same rule a pasted link gets.
    if not (body.external_url.startswith("https://") or body.external_url.startswith("http://")):
        raise HTTPException(400, "external_url must be an http(s) link")
    await _require_own_leave_request(session, body.leave_request_id, employee_id)

    doc = EmployeeDocument(
        employee_id=employee_id,
        doc_type=body.doc_type,
        filename=body.filename,
        external_url=body.external_url,
        uploaded_by_user_id=user.id,
        description=body.description,
        leave_request_id=body.leave_request_id,
    )
    session.add(doc)
    await session.commit()
    await session.refresh(doc)
    return DocumentOut(**doc.model_dump(exclude={"file_path"}))


@router.get("/employees/{employee_id}/documents", response_model=list[DocumentOut])
async def list_documents(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    result = await session.exec(
        select(EmployeeDocument)
        .where(EmployeeDocument.employee_id == employee_id)
        .order_by(EmployeeDocument.uploaded_at.desc())
    )
    return [DocumentOut(**d.model_dump(exclude={"file_path"})) for d in result.all()]


@router.get("/documents/{doc_id}/download")
async def download_document(
    doc_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    doc, _ = await _document_in_tenant(session, doc_id, user)
    if doc.file_path is None:
        # Link document — there is nothing on this server to download. The client
        # opens external_url directly.
        raise HTTPException(409, "This is a linked document — open its OneDrive link instead")
    path = document_abs_path(doc.file_path)
    if not path.exists():
        raise HTTPException(404, "Document file missing on disk")
    return FileResponse(path, media_type=doc.mime_type, filename=doc.filename)


@router.delete("/documents/{doc_id}", status_code=204)
async def delete_document(
    doc_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    doc, _ = await _document_in_tenant(session, doc_id, user)
    if doc.file_path is not None:          # link documents have no file on disk
        delete_document_file(doc.file_path)
    await session.delete(doc)
    await session.commit()


# ── Employment contracts (versioned) ─────────────────────────────

@router.post("/employees/{employee_id}/contracts", response_model=ContractOut, status_code=201)
async def create_contract(
    employee_id: int,
    body: ContractCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    if body.contract_type not in CONTRACT_TYPES:
        raise HTTPException(400, f"contract_type must be one of {', '.join(CONTRACT_TYPES)}")
    # Contract clause 3 prints as one of two checkboxes, and the two are mutually
    # exclusive on paper: fixed term expires on a date, indefinite runs until notice.
    # Reject the contradiction here rather than render a contract that says both.
    if body.contract_type == "fixed_term" and body.end_date is None:
        raise HTTPException(400, "A fixed_term contract needs an end_date")
    if body.contract_type == "indefinite" and body.end_date is not None:
        raise HTTPException(400, "An indefinite contract cannot have an end_date")

    # The current contract (if any) is the one not yet superseded; the new version
    # supersedes it. A salary raise is just a new version — that's the history trail.
    current = (await session.exec(
        select(EmploymentContract).where(
            EmploymentContract.employee_id == employee_id,
            EmploymentContract.superseded_by_id == None,  # noqa: E711
        ).order_by(EmploymentContract.version.desc())
    )).first()
    next_version = (current.version + 1) if current else 1

    # Derive the rate lines from the monthly salary when they were not given
    # (the operator 2026-07-17). Only fills gaps — an explicitly sent rate always wins,
    # because a negotiated rate is a fact, not something to recompute. The form
    # normally sends all three (it runs the same calculation live), so this is the
    # belt-and-braces path for an API caller that sends only a monthly figure.
    hourly_rate, daily_rate = body.hourly_rate, body.daily_rate
    if body.salary_amount and hourly_rate is None and daily_rate is None:
        emp = await session.get(Employee, employee_id)
        hours, days = await _rate_inputs(session, emp)
        result = payroll_math.compute_rates(
            basis="monthly", amount=body.salary_amount, hours_per_day=hours, days_per_week=days,
            currency=regional.effective_currency(await session.get(Tenant, emp.tenant_id)),
        )
        if result:
            hourly_rate, daily_rate = result["hourly"], result["daily"]

    contract = EmploymentContract(
        employee_id=employee_id,
        version=next_version,
        start_date=body.start_date,
        end_date=body.end_date,
        contract_type=body.contract_type,
        reports_to=body.reports_to,
        department=body.department,
        duties=body.duties,
        summer_hours=body.summer_hours,
        winter_hours=body.winter_hours,
        thirteenth_cheque_eligible=body.thirteenth_cheque_eligible,
        salary_amount=body.salary_amount,
        hourly_rate=hourly_rate,
        daily_rate=daily_rate,
        content_pdf_path=body.content_pdf_path,
        signed_at=body.signed_at,
        uploaded_by_user_id=user.id,
    )
    session.add(contract)
    await session.flush()  # assign contract.id before linking the predecessor to it
    if current:
        current.superseded_by_id = contract.id
        session.add(current)
    await session.commit()
    await session.refresh(contract)
    return _contract_out(contract)


@router.get("/employees/{employee_id}/contracts", response_model=list[ContractOut])
async def list_contracts(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    result = await session.exec(
        select(EmploymentContract)
        .where(EmploymentContract.employee_id == employee_id)
        .order_by(EmploymentContract.version)
    )
    return [_contract_out(c) for c in result.all()]


@router.put("/employees/{employee_id}/contracts/{contract_id}", response_model=ContractOut)
async def update_contract(
    employee_id: int,
    contract_id: int,
    body: ContractUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Correct a contract version that has NOT been signed yet.

    Why this exists at all, given the version chain is the audit trail: a version that
    nobody has signed is a draft being prepared, not a record of what was agreed. Before
    4e the only way to add a duty or the working hours to an existing record was to
    create a NEW version — which claims the terms changed when all that happened is that
    a field was filled in.

    Once signed_at is set, the document is a fact and stays frozen: a real change is a
    new version, exactly as before (same reasoning as invoices — see Session 2a).
    """
    emp = await _require_employee(session, employee_id, user)
    contract = await session.get(EmploymentContract, contract_id)
    if not contract or contract.employee_id != employee_id:
        raise HTTPException(404, "Contract not found")
    if contract.signed_at is not None:
        raise HTTPException(
            409,
            "This contract version is signed and cannot be edited — add a new version instead",
        )
    if contract.superseded_by_id is not None:
        raise HTTPException(
            409, "This contract version was superseded — edit the current version instead"
        )

    updates = body.model_dump(exclude_unset=True)
    # Check the RESULTING state, not the patch: switching to fixed_term without sending
    # an end_date must fail just as hard as clearing the end_date on a fixed_term one.
    contract_type = updates.get("contract_type", contract.contract_type)
    end_date = updates.get("end_date", contract.end_date)
    if contract_type not in CONTRACT_TYPES:
        raise HTTPException(400, f"contract_type must be one of {', '.join(CONTRACT_TYPES)}")
    if contract_type == "fixed_term" and end_date is None:
        raise HTTPException(400, "A fixed_term contract needs an end_date")
    if contract_type == "indefinite" and end_date is not None:
        raise HTTPException(400, "An indefinite contract cannot have an end_date")

    # Before the setattr loop, same as the employee path. The tenant is passed in
    # rather than read off the contract: a contract has no company of its own,
    # it inherits the employee's — and that employee was just loaded to authorise
    # this request.
    change_log.record_contract_changes(
        session, contract=contract, tenant_id=emp.tenant_id, updates=updates, actor=user
    )
    for field, value in updates.items():
        setattr(contract, field, value)
    session.add(contract)
    await session.commit()
    await session.refresh(contract)
    return _contract_out(contract)


async def _rate_inputs(session: AsyncSession, emp: Employee) -> tuple[Optional[Decimal], int]:
    """(hours_per_day, days_per_week) for the rate calculation. Prefers the employee's
    own figures; days falls back to the tenant's configured working week (tenant B may
    run six days), hours to the company standard handled downstream."""
    if emp.working_days_per_week:
        days = emp.working_days_per_week
    else:
        tenant = await session.get(Tenant, emp.tenant_id)
        days = len(tenant_working_days(tenant))
    return emp.working_hours_per_day, days


@router.get("/employees/{employee_id}/rate-preview", response_model=RatePreviewOut)
async def rate_preview(
    employee_id: int,
    amount: Decimal = Query(gt=0),
    basis: str = Query(pattern="^(monthly|hourly|daily)$"),
    hours_per_day: Optional[Decimal] = Query(default=None, gt=0),
    days_per_week: Optional[int] = Query(default=None, ge=1, le=7),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Given ONE rate (monthly, hourly or daily) work out the other two for THIS
    employee. Enter any of the three, get the others — the contract form's live widget.

    Lives in the backend, not the form, because the inputs are backend facts: the
    employee's hours per day and working week. Duplicating the formula in the frontend
    is how the contract and the information form would drift to different rates for the
    same person. hours_per_day / days_per_week may be overridden per call (the form lets
    you edit them before saving); otherwise the employee's own values are used.
    """
    emp = await _require_employee(session, employee_id, user)
    emp_hours, emp_days = await _rate_inputs(session, emp)
    hours = hours_per_day if hours_per_day is not None else emp_hours
    days = days_per_week if days_per_week is not None else emp_days

    result = payroll_math.compute_rates(
        basis=basis, amount=amount, hours_per_day=hours, days_per_week=days,
        currency=regional.effective_currency(await session.get(Tenant, emp.tenant_id)),
    )
    if not result:
        raise HTTPException(400, "Rate cannot be computed from these inputs")
    return RatePreviewOut(
        monthly=result["monthly"],
        hourly=result["hourly"],
        daily=result["daily"],
        hours_per_day=result["hours_per_day"],
        days_per_week=result["days_per_week"],
        uses_default_hours=hours is None,
        uses_default_days=days_per_week is None and not emp.working_days_per_week,
        hours_look_like_weekly=result["hours_look_like_weekly"],
        formula=result["formula"],
    )


@router.get("/employees/{employee_id}/information-form/pdf")
async def information_form_pdf(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The Employee Information & Registration Form — the sheet the accountant needs
    for SARS/UIF registration. Rendered live, never persisted.

    POPIA: this is the single densest concentration of an employee's personal data in
    the system (ID number, bank details, permit). It carries the confidentiality banner
    the original scan has, and nothing here is ever logged.
    """
    emp = await _require_employee(session, employee_id, user)
    tenant = await session.get(Tenant, emp.tenant_id)
    require_jurisdiction(tenant, "The employee information form")
    pdf_bytes = await run_in_threadpool(
        render_employee_information_form_pdf, emp, tenant, len(tenant_working_days(tenant))
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'inline; filename="employee-information-form-{emp.last_name.lower()}.pdf"'
        },
    )


@router.get("/employees/{employee_id}/contracts/{contract_id}/pdf")
async def contract_pdf(
    employee_id: int,
    contract_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The printable employment contract (Session 4e). Both tenants render from one
    template; the company details come from the tenants table like the invoice PDF.

    Rendered live, never persisted: the file that matters is the SIGNED copy, and that
    lives in OneDrive with contract.content_pdf_path pointing at it (4e storage
    decision — link, not upload).
    """
    emp = await _require_employee(session, employee_id, user)
    contract = await session.get(EmploymentContract, contract_id)
    # Not just "does it exist" — a contract id from another employee's history must
    # not render under this employee's name.
    if not contract or contract.employee_id != employee_id:
        raise HTTPException(404, "Contract not found")

    tenant = await session.get(Tenant, emp.tenant_id)
    require_jurisdiction(tenant, "The employment contract")
    leave_types = (await session.exec(
        select(LeaveType).where(LeaveType.tenant_id == emp.tenant_id)
    )).all()
    peak_seasons = (await session.exec(
        select(PeakSeason).where(PeakSeason.tenant_id == emp.tenant_id)
        .order_by(PeakSeason.start_month, PeakSeason.start_day)
    )).all()

    # WeasyPrint is synchronous — same sync-in-async pragma as the invoice PDFs.
    pdf_bytes = await run_in_threadpool(
        render_employment_contract_pdf,
        contract, emp, tenant, list(leave_types),
        tenant_working_days(tenant), list(peak_seasons),
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'inline; filename="employment-contract-{emp.last_name.lower()}-v{contract.version}.pdf"'
        },
    )


# ── Communication log (APPEND-ONLY) ──────────────────────────────
# Deliberately GET + POST only. No PUT/DELETE route exists — a mutating request to
# this collection path 405s, which is the append-only guarantee. Corrections are new
# entries, never edits (audit-trail integrity).

@router.post("/employees/{employee_id}/communications", response_model=CommunicationOut, status_code=201)
async def add_communication(
    employee_id: int,
    body: CommunicationCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    if body.log_type not in COMMUNICATION_LOG_TYPES:
        raise HTTPException(400, f"Invalid log_type. Allowed: {COMMUNICATION_LOG_TYPES}")
    log = CommunicationLog(
        employee_id=employee_id,
        author_user_id=user.id,
        log_type=body.log_type,
        body=body.body,
    )
    session.add(log)
    await session.commit()
    await session.refresh(log)
    return CommunicationOut(**log.model_dump())


@router.get("/employees/{employee_id}/communications", response_model=list[CommunicationOut])
async def list_communications(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    await _require_employee(session, employee_id, user)
    result = await session.exec(
        select(CommunicationLog)
        .where(CommunicationLog.employee_id == employee_id)
        .order_by(CommunicationLog.created_at.desc())
    )
    return [CommunicationOut(**log.model_dump()) for log in result.all()]


# ── SARS CSV export ──────────────────────────────────────────────

# Column set chosen by judgement (Session 4c, the operator’s scope-sync choice "relevant
# fields, generic CSV") — no accountant sample existed. If SARS/the accountant
# needs a different layout, adjust here; the data all lives on Employee.
#
# This is a convenience hand-off for the accountant, NOT a SARS submission format.
# Decision 2026-07-16: no EMP501/IRP5/e@syFile export is built here — payroll tax
# filing is regulated, liability-bearing work that the accountant's payroll software
# does. (SARS's AA88 "third party appointment" CSV spec is unrelated: it covers SARS
# instructing an employer to garnish an employee's salary for outstanding tax debt.)
# Rationale + sources: docs/ROADMAP-STAFF-PHASE2.md, section 0.
SARS_EXPORT_COLUMNS = [
    "employee_id", "last_name", "first_name", "id_number", "tax_number",
    "work_permit_number", "position", "employment_type", "hire_date",
    "salary_amount", "hourly_rate", "daily_rate", "is_active",
]


@router.get("/export/sars")
async def export_sars_csv(
    year: Optional[int] = Query(default=None, ge=2020, le=2100),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """CSV of the active tenant's employees for the accountant's SARS filing
    (strictly class-4 tenant-bound — no ?tenant= escape). `year` filters out
    employees hired only after that year; employees without a hire_date are
    always included. Leavers stay in, marked by `is_active`: they were paid for part
    of the tax year, and the accountant decides which return they belong on."""
    require_jurisdiction(
        await session.get(Tenant, user.default_tenant_id), "The SARS export"
    )
    year = year or date.today().year
    query = select(Employee).where(Employee.tenant_id == user.default_tenant_id)
    result = await session.exec(query.order_by(Employee.last_name, Employee.first_name))
    employees = [
        e for e in result.all()
        if e.hire_date is None or e.hire_date <= date(year, 12, 31)
    ]

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(SARS_EXPORT_COLUMNS)
    for e in employees:
        writer.writerow([
            e.id, e.last_name, e.first_name, e.id_number or "", e.tax_number or "",
            e.work_permit_number or "", e.position or "", e.employment_type,
            e.hire_date.isoformat() if e.hire_date else "",
            e.salary_amount if e.salary_amount is not None else "",
            e.hourly_rate if e.hourly_rate is not None else "",
            e.daily_rate if e.daily_rate is not None else "",
            "yes" if e.is_active else "no",
        ])

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="sars-staff-export-{year}.csv"'},
    )


# ── Payroll summary (Finance tile, Session 4g) ───────────────────

@router.get("/payroll/summary", response_model=PayrollSummaryOut)
async def payroll_summary(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Monthly wage bill of the ACTIVE tenant, for the Finance payroll tile.

    Strictly class-4 tenant-bound: this endpoint deliberately ignores the
    finance module's tenant A/tenant B/Both selector. Salary data never crosses
    tenants — the tile always shows the active company and says so in its
    label. (Adding a ?tenant= escape here would be a third cross-tenant
    exception; the two that exist are documented in CLAUDE.md section 4.)

    Per employee, monthly = the stored salary snapshot, or derived from the
    hourly/daily rate via the information-form formula (payroll_math) — the
    same arithmetic the contract and the form print, so the tile can never
    disagree with the documents. No payroll calculation beyond that: PAYE/UIF
    deductions stay with the accountant.
    """
    tenant = await session.get(Tenant, user.default_tenant_id)
    result = await session.exec(
        select(Employee)
        .where(Employee.tenant_id == user.default_tenant_id, Employee.is_active == True)  # noqa: E712
        .order_by(Employee.last_name, Employee.first_name)
    )
    lines: list[PayrollLineOut] = []
    missing: list[PayrollMissingOut] = []
    total = Decimal("0")
    for e in result.all():
        name = f"{e.first_name} {e.last_name}"
        monthly: Optional[Decimal] = None
        basis = ""
        if e.salary_amount is not None and e.salary_amount > 0:
            monthly, basis = e.salary_amount, "monthly_salary"
        else:
            hours, days = await _rate_inputs(session, e)
            if e.hourly_rate is not None and e.hourly_rate > 0:
                monthly = payroll_math.monthly_from_hourly(e.hourly_rate, hours, days)
                basis = "hourly_rate"
            elif e.daily_rate is not None and e.daily_rate > 0:
                rates = payroll_math.compute_rates(
                    basis="daily", amount=e.daily_rate,
                    hours_per_day=hours, days_per_week=days,
                    currency="",  # only the monthly figure is used, never the formula
                )
                if rates:
                    monthly, basis = rates["monthly"], "daily_rate"
        if monthly is None:
            missing.append(PayrollMissingOut(employee_id=e.id, name=name))
        else:
            total += monthly
            lines.append(PayrollLineOut(
                employee_id=e.id, name=name, position=e.position,
                monthly=monthly, basis=basis,
            ))
    return PayrollSummaryOut(
        tenant_id=tenant.id,
        tenant_name=tenant.display_name or tenant.name,
        currency=regional.effective_currency(tenant),
        total_monthly=total,
        lines=lines,
        missing=missing,
    )


# ── Change log (24-PRE-2) ────────────────────────────────────────

@router.get("/employees/{employee_id}/change-log", response_model=ChangeLogPageOut)
async def employee_change_log(
    employee_id: int,
    limit: int = Query(default=50, ge=1, le=MAX_PAGE),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Who changed this person's bank details, ID number, pay or contract terms.

    Two gates, and the second one is the point. `_require_employee` gives the
    tenant boundary (a foreign company's id 404s, like everywhere in Staff). The
    explicit `manage` check overrides what the router-level dependency derived
    from the HTTP method: a GET normally needs `view`, and that default is wrong
    for this table because it holds the values that USED to be in a personnel
    file. A view-only account can already read the CURRENT bank details; it has
    no reason to also read every previous one.
    """
    emp = await _require_employee(session, employee_id, user)
    if not perms.has("staff", "manage"):
        raise HTTPException(
            403, "Reading the change log needs full Staff access, not read-only"
        )
    return await load_page(
        session,
        # employee_id, not entity_id: a contract entry is ABOUT this person but
        # carries the contract's id, and the personnel file wants both kinds.
        # The tenant condition is redundant after _require_employee and is kept
        # anyway — an unconditional scope is one forgotten branch cheaper than a
        # clever one (app/core/permissions.tenant_scope says the same).
        conditions=[
            ChangeLogEntry.employee_id == emp.id,
            ChangeLogEntry.tenant_id == emp.tenant_id,
        ],
        limit=limit,
        offset=offset,
    )


# ── Cross-module search ──────────────────────────────────────────

@router.get("/search", response_model=list[EmployeeOut])
async def search_staff(
    q: str = Query(min_length=1),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Search employees in the active tenant by name / email / position, plus by the
    filename of any of their uploaded documents."""
    like = f"%{q}%"
    doc_emp_ids = select(EmployeeDocument.employee_id).where(EmployeeDocument.filename.ilike(like))
    result = await session.exec(
        select(Employee)
        .where(
            Employee.tenant_id == user.default_tenant_id,
            or_(
                Employee.first_name.ilike(like),
                Employee.last_name.ilike(like),
                Employee.email.ilike(like),
                Employee.position.ilike(like),
                Employee.id.in_(doc_emp_ids),
            ),
        )
        .order_by(Employee.last_name, Employee.first_name)
    )
    return [_employee_out(e) for e in result.all()]
