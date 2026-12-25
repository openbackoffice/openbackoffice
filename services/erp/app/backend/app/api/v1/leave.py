"""
Leave / absence management (Session 4b, rebuilt onto hire-date cycles in 4d):
leave types + per-employee per-cycle policies (quota engine), leave requests with
a strict status workflow, peak seasons, and a printable request form for the
two-signature paper step.

Tenant model: strictly tenant-BOUND like the rest of the staff module (class 4,
architecture.md) — every endpoint scopes to the caller's active tenant, by-id
access to another tenant's data 404s. No ?tenant= escape.

On-behalf recording is the normal flow: employees have no logins, so any of the
three ERP users records and submits requests for them.

Approve/reject needs `staff: manage` — the module axis, like every other write
here. It was additionally gated on `role == "admin"` until the 2026-09-18
permission round; see `decide_request` for why that was wrong.

Still admin-only in this module, deliberately: leave TYPES, per-employee
POLICIES and PEAK SEASONS. Those configure what the quota engine computes rather
than operate it, and the operator kept them on the admin key in that same round.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import update as sa_update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.core.database import get_session
from app.api.v1.deps import admin_user, current_user
from app.models.employee import Employee
from app.models.employee_document import EmployeeDocument
from app.models.leave_policy import LeavePolicy
from app.models.leave_request import LEAVE_REQUEST_STATUSES, LeaveRequest
from app.models.leave_type import (
    ACCRUAL_CREDIT_BASED,
    ACCRUAL_CYCLE_12,
    ACCRUAL_CYCLE_36,
    ACCRUAL_MODES,
    ACCRUAL_UNTRACKED,
    LEAVE_TYPE_CODES,
    LeaveType,
)
from app.models.peak_season import PeakSeason
from app.models.tenant import Tenant
from app.models.time_off_credit import CREDIT_OCCASIONS, TimeOffCredit
from app.models.user import User
from app.services import leave_balance, leave_workflow, time_off_credits
from app.services.pdf import render_leave_request_pdf
from app.utils.workdays import (
    count_workdays,
    sast_today,
    tenant_working_days,
    WorkWeek,
)

router = APIRouter(prefix="/leave", tags=["leave"])

# ── Schemas ──────────────────────────────────────────────────────

class LeaveTypeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    name_display: str = PydField(min_length=1)
    default_days_per_cycle: Optional[Decimal] = None
    allow_negative_balance: bool = False
    accrual_mode: str = ACCRUAL_CYCLE_12


class LeaveTypeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_display: Optional[str] = PydField(default=None, min_length=1)
    default_days_per_cycle: Optional[Decimal] = None
    allow_negative_balance: Optional[bool] = None
    accrual_mode: Optional[str] = None


class LeaveTypeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    code: str
    name_display: str
    default_days_per_cycle: Optional[Decimal]
    allow_negative_balance: bool
    accrual_mode: str


class PolicyUpdate(BaseModel):
    """Per-employee quota override — quotas are contract-negotiable."""
    model_config = ConfigDict(extra="forbid")
    entitled_days: Optional[Decimal] = PydField(default=None, ge=0)
    carry_over_from_previous: Optional[Decimal] = PydField(default=None, ge=0)


class PolicyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    leave_type_id: int
    cycle_start: date
    cycle_end: date
    entitled_days: Decimal
    used_days: Decimal
    carry_over_from_previous: Decimal


class BalanceItemOut(BaseModel):
    """One leave type's balance AND its derivation.

    the operator’s transparency requirement: the tile must show how the remaining days
    were arrived at, not just the number. The frontend composes the sentence from
    these parts rather than parsing a prose string.
    """
    model_config = ConfigDict(extra="forbid")
    leave_type_id: int
    code: str
    name_display: str
    accrual_mode: str
    policy_id: Optional[int]                 # None until the row materialises
    # The employee's own cycle for this type — 12 months for most, 36 for sick.
    cycle_start: Optional[date]
    cycle_end: Optional[date]
    entitled_days: Decimal                   # the contractual base
    carry_over: Decimal                      # granted by an annual review only
    used_days: Decimal
    remaining_days: Optional[Decimal]        # None = not quota-checked
    # Why remaining_days is what it is: full_cycle | sick_accrual_cap |
    # family_qualifying | untracked | quota_exempt.
    accrual_basis: str
    accrual_cap: Optional[Decimal] = None    # sick, first 6 months: the 1/26 ceiling
    days_worked: Optional[int] = None        # sick, first 6 months: input to that ceiling
    available_from: Optional[date] = None    # family: start of eligibility
    low_balance_warning: bool = False
    # credit_based (4h) only — the tile's derivation is earned/redeemed/expired
    # instead of a cycle: entitled_days carries "earned", used_days "redeemed".
    credit_expired_days: Optional[Decimal] = None
    credit_count: Optional[int] = None
    next_credit_expiry: Optional[date] = None


class BalanceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    as_of: date                              # cycles are per employee, so a date, not a year
    hire_date: Optional[date]                # the anchor every cycle derives from
    quota_exempt: bool                       # casual/contractor: recorded, never quota-checked
    items: list[BalanceItemOut]


class LeaveRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    leave_type_id: int
    start_date: date
    end_date: date
    half_day: bool = False                   # 4h: single-day, time_off_in_lieu only
    reason: Optional[str] = None
    document_url: Optional[str] = None       # link to a signed sheet (OneDrive/scan)
    submit: bool = False                     # create + submit in one step
    # Backfill of pre-system leave sheets: lands directly as approved. Overlap is
    # still checked; the quota hard-block is skipped (reality happened).
    record_as_approved: bool = False


class LeaveRequestUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leave_type_id: Optional[int] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    half_day: Optional[bool] = None
    reason: Optional[str] = None
    # No `document_url` here either. Attaching the signed sheet is now a document
    # operation (`POST /staff/employees/{id}/documents/link` with a
    # `leave_request_id`), which is why it works on an APPROVED request — the
    # draft-only rule below is about the terms of the request, and a signed copy
    # arriving afterwards was never one of them. That confusion is what left
    # the operator unable to file two sheets he had in his hand.


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str                            # 'approve' | 'reject'
    note: Optional[str] = None


class LeaveRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    employee_name: str
    leave_type_id: int
    leave_type_code: str
    leave_type_name: str
    start_date: date
    end_date: date
    workdays_count: Decimal
    half_day: bool
    status: str
    reason: Optional[str]
    peak_season_conflict: bool
    accrual_shortfall_days: Optional[Decimal]   # annual taken ahead of accrual (D6)
    is_historic: bool
    # `document_url` is deliberately NOT here any more (2026-08-19). The signed
    # sheet lives in `employee_documents` with a `leave_request_id`, so it is one
    # row that shows up in the Documents tab AND on the request. Leaving the old
    # column in the response would have kept a second, unwritable copy visible —
    # exactly the drift the move was made to end.
    created_by_user_id: Optional[int]
    # Set when the employee filed it themselves via a 4f magic link (creator is
    # NULL then) — the approval queue shows this as "self-service".
    self_service_token_id: Optional[int]
    submitted_at: Optional[datetime]
    decided_by_user_id: Optional[int]
    decided_at: Optional[datetime]
    decision_note: Optional[str]
    cancelled_at: Optional[datetime]
    created_at: datetime


class AbsenceBlockOut(BaseModel):
    """Calendar view block — approved is firm, submitted is tentative."""
    model_config = ConfigDict(extra="forbid")
    request_id: int
    employee_id: int
    employee_name: str
    leave_type_code: str
    leave_type_name: str
    start_date: date
    end_date: date
    workdays_count: Decimal
    half_day: bool
    status: str


class PeakSeasonCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_display: str = PydField(min_length=1)
    start_month: int = PydField(ge=1, le=12)
    start_day: int = PydField(ge=1, le=31)
    end_month: int = PydField(ge=1, le=12)
    end_day: int = PydField(ge=1, le=31)
    block_types: list[str] = ["annual"]


class PeakSeasonUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_display: Optional[str] = PydField(default=None, min_length=1)
    start_month: Optional[int] = PydField(default=None, ge=1, le=12)
    start_day: Optional[int] = PydField(default=None, ge=1, le=31)
    end_month: Optional[int] = PydField(default=None, ge=1, le=12)
    end_day: Optional[int] = PydField(default=None, ge=1, le=31)
    block_types: Optional[list[str]] = None


class PeakSeasonOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    name_display: str
    start_month: int
    start_day: int
    end_month: int
    end_day: int
    block_types: list[str]


class TimeOffCreditCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    worked_on: date
    occasion: str                            # public_holiday | sunday
    days: Decimal = Decimal("1")             # flat 1:1; fractions for part days
    expires_on: Optional[date] = None        # default: worked_on + 12 months (D23)
    note: Optional[str] = None


class TimeOffCreditUpdate(BaseModel):
    """Everything is correctable while untouched; once redeemed against, only
    the note and the expiry (still >= the BCEA floor) stay editable."""
    model_config = ConfigDict(extra="forbid")
    worked_on: Optional[date] = None
    occasion: Optional[str] = None
    days: Optional[Decimal] = None
    expires_on: Optional[date] = None
    note: Optional[str] = None


class TimeOffCreditOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    worked_on: date
    occasion: str
    holiday_name: Optional[str]              # resolved server-side, never client-sent
    days: Decimal
    expires_on: date
    note: Optional[str]
    redeemed_days: Decimal
    remaining_days: Decimal
    expired: bool                            # past expiry with days still open
    created_by_user_id: int
    created_at: datetime


class TimeOffCreditSummaryOut(BaseModel):
    """The ledger position — same transparency contract as the balance tiles."""
    model_config = ConfigDict(extra="forbid")
    earned: Decimal
    redeemed: Decimal
    expired: Decimal
    open: Decimal
    credit_count: int
    next_expiry: Optional[date]


class TimeOffCreditListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    as_of: date
    items: list[TimeOffCreditOut]
    summary: TimeOffCreditSummaryOut


# ── Helpers ──────────────────────────────────────────────────────

async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    """Same strict class-4 scoping as staff.py: cross-tenant id -> 404."""
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


async def _require_leave_type(session: AsyncSession, leave_type_id: int, user: User) -> LeaveType:
    lt = await session.get(LeaveType, leave_type_id)
    if not lt or lt.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Leave type not found")
    return lt


async def _require_request(
    session: AsyncSession, request_id: int, user: User
) -> tuple[LeaveRequest, Employee]:
    req = await session.get(LeaveRequest, request_id)
    if not req:
        raise HTTPException(404, "Leave request not found")
    emp = await _require_employee(session, req.employee_id, user)  # 404 if cross-tenant
    return req, emp


def _validate_block_types(block_types: list[str]) -> None:
    invalid = [c for c in block_types if c not in LEAVE_TYPE_CODES]
    if invalid:
        raise HTTPException(400, f"Invalid leave type codes in block_types: {invalid}. Allowed: {LEAVE_TYPE_CODES}")


def _assert_code_mode_coupling(code: str, accrual_mode: str) -> None:
    """The workflow dispatches on accrual_mode, the UI on code — a
    time_off_in_lieu type on a cycle mode (or vice versa) would silently grow a
    policy quota nobody negotiated. Keep them locked together."""
    if (code == "time_off_in_lieu") != (accrual_mode == ACCRUAL_CREDIT_BASED):
        raise HTTPException(
            400,
            "code 'time_off_in_lieu' and accrual_mode 'credit_based' belong together"
            " — one without the other is a misconfiguration",
        )


def _request_out(req: LeaveRequest, emp: Employee, lt: LeaveType) -> LeaveRequestOut:
    return LeaveRequestOut(
        # `document_url` is excluded, not dropped from the table: the column is
        # empty after this session's migration and nothing reads or writes it.
        # `extra="forbid"` on the schema means forgetting this exclusion is a
        # loud failure rather than a silently resurrected second copy.
        **req.model_dump(exclude={"updated_at", "document_url"}),
        employee_name=f"{emp.first_name} {emp.last_name}",
        leave_type_code=lt.code,
        leave_type_name=lt.name_display,
    )


def _apply_warnings(req: LeaveRequest, warnings: leave_workflow.SubmitWarnings) -> None:
    """Advisory flags are stored on the request so the approval queue shows the
    same picture the submitter saw — neither of them blocks anything."""
    req.peak_season_conflict = warnings.peak_season
    req.accrual_shortfall_days = warnings.accrual_shortfall


async def _tenant_of(session: AsyncSession, user: User) -> Tenant:
    tenant = await session.get(Tenant, user.default_tenant_id)
    if not tenant:
        raise HTTPException(404, "Active tenant not found")
    return tenant


def _compute_workdays(start: date, end: date, tenant: Tenant, half_day: bool = False) -> Decimal:
    if end < start:
        raise HTTPException(400, "end_date must be on or after start_date")
    working_days = tenant_working_days(tenant)
    total = count_workdays(start, end, working_days)
    if total == 0:
        raise HTTPException(400, "Range contains no working days (weekend/public holidays only)")
    if half_day:
        if start != end:
            raise HTTPException(400, "Half-day requests must start and end on the same day")
        return Decimal("0.5")
    return Decimal(total)


def _assert_half_day_allowed(half_day: bool, lt: LeaveType) -> None:
    """4h: fractions exist to spend fractional credits. Quota types stay on
    whole days — the cycle segmentation counts in ints, extending it is a
    deliberate later step, not a side effect."""
    if half_day and lt.accrual_mode != ACCRUAL_CREDIT_BASED:
        raise HTTPException(
            400, "Half-day requests are currently only supported for time off in lieu"
        )


# ── Leave types ──────────────────────────────────────────────────

@router.get("/types", response_model=list[LeaveTypeOut])
async def list_leave_types(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    result = await session.exec(
        select(LeaveType).where(LeaveType.tenant_id == user.default_tenant_id).order_by(LeaveType.id)
    )
    return [LeaveTypeOut(**t.model_dump(exclude={"created_at"})) for t in result.all()]


@router.post("/types/seed-defaults", response_model=list[LeaveTypeOut])
async def seed_default_leave_types(
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Idempotent: creates the default types of the active company's
    jurisdiction that are missing (same pattern as /tags/seed-defaults).

    NI-4: the template is the package's (ZA: the BCEA set). A company without a
    jurisdiction has none — 409, and its leave types are created by hand."""
    tenant = await _tenant_of(session, user)
    package = jurisdictions.of_tenant(tenant)
    if package is None:
        raise HTTPException(
            409,
            "This company has no jurisdiction, so there are no statutory leave "
            "types to seed. Create the leave types by hand, or set a jurisdiction "
            "in Company settings.",
        )
    existing = {
        t.code for t in (await session.exec(
            select(LeaveType).where(LeaveType.tenant_id == user.default_tenant_id)
        )).all()
    }
    for spec in package.leave_type_template:
        if spec["code"] not in existing:
            session.add(LeaveType(tenant_id=user.default_tenant_id, **spec))
    await session.commit()
    result = await session.exec(
        select(LeaveType).where(LeaveType.tenant_id == user.default_tenant_id).order_by(LeaveType.id)
    )
    return [LeaveTypeOut(**t.model_dump(exclude={"created_at"})) for t in result.all()]


@router.post("/types", response_model=LeaveTypeOut, status_code=201)
async def create_leave_type(
    body: LeaveTypeCreate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    if body.code not in LEAVE_TYPE_CODES:
        raise HTTPException(400, f"Invalid code. Allowed: {LEAVE_TYPE_CODES}")
    if body.accrual_mode not in ACCRUAL_MODES:
        raise HTTPException(400, f"Invalid accrual_mode. Allowed: {ACCRUAL_MODES}")
    _assert_code_mode_coupling(body.code, body.accrual_mode)
    duplicate = (await session.exec(
        select(LeaveType).where(
            LeaveType.tenant_id == user.default_tenant_id, LeaveType.code == body.code
        )
    )).first()
    if duplicate:
        raise HTTPException(409, f"Leave type '{body.code}' already exists for this tenant")
    lt = LeaveType(tenant_id=user.default_tenant_id, **body.model_dump())
    session.add(lt)
    await session.commit()
    await session.refresh(lt)
    return LeaveTypeOut(**lt.model_dump(exclude={"created_at"}))


@router.patch("/types/{type_id}", response_model=LeaveTypeOut)
async def update_leave_type(
    type_id: int,
    body: LeaveTypeUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    lt = await _require_leave_type(session, type_id, user)
    updates = body.model_dump(exclude_unset=True)
    if updates.get("accrual_mode") is not None and updates["accrual_mode"] not in ACCRUAL_MODES:
        raise HTTPException(400, f"Invalid accrual_mode. Allowed: {ACCRUAL_MODES}")
    _assert_code_mode_coupling(lt.code, updates.get("accrual_mode", lt.accrual_mode))
    for field, value in updates.items():
        setattr(lt, field, value)
    session.add(lt)
    await session.commit()
    await session.refresh(lt)
    return LeaveTypeOut(**lt.model_dump(exclude={"created_at"}))


# ── Balance ──────────────────────────────────────────────────────

async def build_balance_out(
    session: AsyncSession, emp: Employee, tenant: Tenant, as_of: date
) -> BalanceOut:
    """Balance + derivation for every leave type of the employee's tenant.

    Module-level (not folded into the endpoint) because the self-service router
    (4f) renders the same balance for the employee themselves — token-scoped,
    no User in sight, so the tenant comes in explicitly."""
    working_days = tenant_working_days(tenant)
    types = (await session.exec(
        select(LeaveType).where(LeaveType.tenant_id == tenant.id).order_by(LeaveType.id)
    )).all()

    items: list[BalanceItemOut] = []
    for lt in types:
        if lt.accrual_mode == ACCRUAL_CREDIT_BASED:
            # 4h: no cycle, no policy — the tile derives from the credit ledger.
            # Quota-exempt employees (casual/contractor) never hold credits:
            # everything is priced into their rate.
            states = await time_off_credits.credit_states(session, emp.id)
            summary = time_off_credits.summarise(states, as_of)
            exempt = leave_balance.is_quota_exempt(emp)
            items.append(BalanceItemOut(
                leave_type_id=lt.id,
                code=lt.code,
                name_display=lt.name_display,
                accrual_mode=lt.accrual_mode,
                policy_id=None,
                cycle_start=None,
                cycle_end=None,
                entitled_days=summary.earned,      # "earned" in credit terms
                carry_over=Decimal("0"),
                used_days=summary.redeemed,
                remaining_days=None if exempt else summary.open,
                accrual_basis=(
                    leave_balance.BASIS_QUOTA_EXEMPT if exempt
                    else leave_balance.BASIS_CREDIT_BASED
                ),
                credit_expired_days=summary.expired,
                credit_count=summary.credit_count,
                next_credit_expiry=summary.next_expiry,
            ))
            continue
        avail = await leave_balance.availability(session, emp, lt, working_days, as_of)
        policy = (
            await leave_balance.get_policy(session, emp.id, lt.id, avail.cycle.start)
            if avail.cycle else None
        )
        items.append(BalanceItemOut(
            leave_type_id=lt.id,
            code=lt.code,
            name_display=lt.name_display,
            accrual_mode=lt.accrual_mode,
            policy_id=policy.id if policy else None,
            cycle_start=avail.cycle.start if avail.cycle else None,
            cycle_end=avail.cycle.end if avail.cycle else None,
            entitled_days=avail.entitled,
            carry_over=avail.carry_over,
            used_days=avail.used,
            remaining_days=avail.available,
            accrual_basis=avail.accrual_basis,
            accrual_cap=avail.accrual_cap,
            days_worked=avail.days_worked,
            available_from=avail.available_from,
            low_balance_warning=leave_balance.low_balance_warning(lt, avail.available),
        ))
    return BalanceOut(
        employee_id=emp.id, as_of=as_of, hire_date=emp.hire_date,
        quota_exempt=leave_balance.is_quota_exempt(emp), items=items,
    )


@router.get("/employees/{employee_id}/balance", response_model=BalanceOut)
async def employee_balance(
    employee_id: int,
    as_of: Optional[date] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """All leave types with their balance and derivation on the given date
    (default: today in Africa/Johannesburg).

    A date, not a year: each employee's cycles run from their own hire date, so
    "which cycle" is only answerable for a specific day. Computed on demand — no
    cycle-end cron.
    """
    emp = await _require_employee(session, employee_id, user)
    tenant = await _tenant_of(session, user)
    return await build_balance_out(session, emp, tenant, as_of or sast_today())


@router.patch("/policies/{policy_id}", response_model=PolicyOut)
async def update_policy(
    policy_id: int,
    body: PolicyUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    policy = await session.get(LeavePolicy, policy_id)
    if not policy:
        raise HTTPException(404, "Leave policy not found")
    await _require_employee(session, policy.employee_id, user)  # 404 if cross-tenant
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(policy, field, value)
    policy.updated_at = datetime.utcnow()
    session.add(policy)
    await session.commit()
    await session.refresh(policy)
    return PolicyOut(**policy.model_dump(exclude={"created_at", "updated_at"}))


@router.post("/employees/{employee_id}/policies/{type_id}", response_model=PolicyOut, status_code=201)
async def materialise_policy(
    employee_id: int,
    type_id: int,
    as_of: Optional[date] = Query(default=None),
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Materialise the policy row for employee+type+cycle so it can be edited
    (PATCH /leave/policies/{id}) before any request touched it. The cycle is the
    one containing `as_of` (default: today). Idempotent-ish: returns the existing
    row if present (200 semantics folded into 201 for simplicity — the row is
    guaranteed to exist afterwards)."""
    emp = await _require_employee(session, employee_id, user)
    if leave_balance.is_quota_exempt(emp):
        raise HTTPException(400, "Employee is quota-exempt (casual/contractor) — no policies apply")
    if emp.hire_date is None:
        raise HTTPException(400, "Employee has no hire date — leave cycles derive from it")
    lt = await _require_leave_type(session, type_id, user)
    cycle = leave_balance.cycle_for(emp, lt, as_of or sast_today())
    if cycle is None:
        raise HTTPException(400, f"'{lt.name_display}' is untracked — no policy applies")
    tenant = await _tenant_of(session, user)
    policy = await leave_balance.get_or_create_policy(
        session, emp, lt, cycle, tenant_working_days(tenant)
    )
    await session.commit()
    await session.refresh(policy)
    return PolicyOut(**policy.model_dump(exclude={"created_at", "updated_at"}))


# ── Requests ─────────────────────────────────────────────────────

@router.get("/requests", response_model=list[LeaveRequestOut])
async def list_requests(
    status: Optional[str] = Query(default=None),
    employee_id: Optional[int] = Query(default=None),
    date_from: Optional[date] = Query(default=None, alias="from"),
    date_to: Optional[date] = Query(default=None, alias="to"),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if status and status not in LEAVE_REQUEST_STATUSES:
        raise HTTPException(400, f"Invalid status. Allowed: {LEAVE_REQUEST_STATUSES}")
    # Tenant scope via join on the employee — requests carry no tenant_id of
    # their own; the employee's tenant is authoritative.
    query = (
        select(LeaveRequest, Employee, LeaveType)
        .join(Employee, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)  # type: ignore[arg-type]
        .where(Employee.tenant_id == user.default_tenant_id)
    )
    if status:
        query = query.where(LeaveRequest.status == status)
    if employee_id is not None:
        query = query.where(LeaveRequest.employee_id == employee_id)
    if date_from:
        query = query.where(LeaveRequest.end_date >= date_from)
    if date_to:
        query = query.where(LeaveRequest.start_date <= date_to)
    rows = (await session.exec(query.order_by(LeaveRequest.start_date.desc()))).all()
    return [_request_out(req, emp, lt) for req, emp, lt in rows]


@router.post("/requests", response_model=LeaveRequestOut, status_code=201)
async def create_request(
    body: LeaveRequestCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if body.submit and body.record_as_approved:
        raise HTTPException(400, "Choose either submit or record_as_approved, not both")
    emp = await _require_employee(session, body.employee_id, user)
    if not emp.is_active:
        raise HTTPException(400, "Employee is inactive — no new leave requests")
    lt = await _require_leave_type(session, body.leave_type_id, user)
    if lt.tenant_id != emp.tenant_id:
        raise HTTPException(400, "Leave type belongs to a different tenant than the employee")
    _assert_half_day_allowed(body.half_day, lt)
    tenant = await _tenant_of(session, user)
    workdays = _compute_workdays(body.start_date, body.end_date, tenant, body.half_day)

    req = LeaveRequest(
        employee_id=emp.id,
        leave_type_id=lt.id,
        start_date=body.start_date,
        end_date=body.end_date,
        workdays_count=workdays,
        half_day=body.half_day,
        reason=body.reason,
        created_by_user_id=user.id,
    )

    working_days = tenant_working_days(tenant)
    now = datetime.utcnow()
    if body.record_as_approved:
        # Historic backfill: overlap still checked, quota hard-block skipped.
        warnings = await leave_workflow.run_submit_checks(
            session, req, emp, lt, working_days, enforce_quota=False
        )
        _apply_warnings(req, warnings)
        req.is_historic = True
        req.status = "approved"
        req.submitted_at = now
        req.decided_at = now
        req.decided_by_user_id = user.id
        await leave_workflow.apply_approval(session, req, emp, lt, working_days)
    elif body.submit:
        _apply_warnings(req, await leave_workflow.run_submit_checks(
            session, req, emp, lt, working_days
        ))
        req.status = "submitted"
        req.submitted_at = now

    session.add(req)
    # The signed sheet a backfill comes with is stored as a DOCUMENT of the
    # personnel file, linked to this request (2026-08-19) — not as a column on
    # the request, which is what `document_url` used to be. The field on the way
    # IN stays, so the backfill form is unchanged; only where it lands moved, and
    # with it the second place the same file used to live.
    if body.document_url and body.document_url.strip():
        await session.flush()  # need req.id for the link
        session.add(EmployeeDocument(
            employee_id=emp.id,
            doc_type="leave_request",
            filename=f"Signed {lt.name_display} {req.start_date.isoformat()}.pdf",
            external_url=body.document_url.strip(),
            uploaded_by_user_id=user.id,
            leave_request_id=req.id,
        ))
    await session.commit()
    await session.refresh(req)
    return _request_out(req, emp, lt)


@router.get("/requests/{request_id}", response_model=LeaveRequestOut)
async def get_request(
    request_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    req, emp = await _require_request(session, request_id, user)
    lt = await session.get(LeaveType, req.leave_type_id)
    return _request_out(req, emp, lt)


@router.patch("/requests/{request_id}", response_model=LeaveRequestOut)
async def update_request(
    request_id: int,
    body: LeaveRequestUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Drafts are editable; everything after submit is read-only except via
    /decide and /cancel."""
    req, emp = await _require_request(session, request_id, user)
    if req.status != "draft":
        raise HTTPException(409, "Only draft requests are editable")
    updates = body.model_dump(exclude_unset=True)
    if "leave_type_id" in updates:
        lt = await _require_leave_type(session, updates["leave_type_id"], user)
        if lt.tenant_id != emp.tenant_id:
            raise HTTPException(400, "Leave type belongs to a different tenant than the employee")
    for field, value in updates.items():
        setattr(req, field, value)
    # Re-validate the half-day rules against the request's EFFECTIVE type and
    # dates — a type change away from time_off_in_lieu must not smuggle a
    # half-day flag along, and workdays follow the flag.
    effective_lt = await session.get(LeaveType, req.leave_type_id)
    _assert_half_day_allowed(req.half_day, effective_lt)
    if "start_date" in updates or "end_date" in updates or "half_day" in updates:
        tenant = await _tenant_of(session, user)
        req.workdays_count = _compute_workdays(
            req.start_date, req.end_date, tenant, req.half_day
        )
    req.updated_at = datetime.utcnow()
    session.add(req)
    await session.commit()
    await session.refresh(req)
    lt = await session.get(LeaveType, req.leave_type_id)
    return _request_out(req, emp, lt)


@router.delete("/requests/{request_id}", status_code=204)
async def delete_request(
    request_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Drafts only — everything past submit stays as an auditable record
    (withdraw via /cancel instead)."""
    req, _ = await _require_request(session, request_id, user)
    if req.status != "draft":
        raise HTTPException(409, "Only draft requests can be deleted — cancel instead")
    # Documents attached to it lose their subject, not their meaning: the signed
    # sheet is still a document of this personnel file. So the LINK is cleared
    # and the row stays — deleting somebody's filed paperwork because a draft was
    # discarded would be the more surprising of the two options, and the
    # foreign key has to be released either way.
    await session.exec(
        sa_update(EmployeeDocument)
        .where(EmployeeDocument.leave_request_id == req.id)
        .values(leave_request_id=None)
    )
    await session.delete(req)
    await session.commit()


@router.post("/requests/{request_id}/submit", response_model=LeaveRequestOut)
async def submit_request(
    request_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    req, emp = await _require_request(session, request_id, user)
    leave_workflow.assert_transition(req.status, "submitted")
    if not emp.is_active:
        raise HTTPException(400, "Employee is inactive — no new leave requests")
    lt = await session.get(LeaveType, req.leave_type_id)
    tenant = await _tenant_of(session, user)
    working_days = tenant_working_days(tenant)
    _apply_warnings(req, await leave_workflow.run_submit_checks(
        session, req, emp, lt, working_days
    ))
    req.status = "submitted"
    req.submitted_at = datetime.utcnow()
    req.updated_at = req.submitted_at
    session.add(req)
    await session.commit()
    await session.refresh(req)
    return _request_out(req, emp, lt)


@router.post("/requests/{request_id}/decide", response_model=LeaveRequestOut)
async def decide_request(
    request_id: int,
    body: DecisionIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Approve or reject a submitted request. Needs `staff: manage`.

    **This was `admin_user` until the 2026-09-18 permission round, and the change
    is the whole point of that round.** a colleague holds `full_access`, so the module
    axis said yes and `role == "admin"` said no — leaving him a leave screen whose
    only working button was "Withdraw". Deciding leave is what running the staff
    module IS; it is not a system-administration verb, and gating it on one made
    the Staff module a read-mostly surface for two of the three directors.

    The level comes from the method rule in `require_module("staff")`: POST needs
    "manage", so a `staff: view` holder still cannot decide anything. What is gone
    is only the SECOND, undocumented axis on top of it.
    """
    if body.decision not in ("approve", "reject"):
        raise HTTPException(400, "decision must be 'approve' or 'reject'")
    req, emp = await _require_request(session, request_id, user)
    target = "approved" if body.decision == "approve" else "rejected"
    leave_workflow.assert_transition(req.status, target)
    lt = await session.get(LeaveType, req.leave_type_id)

    if target == "approved":
        tenant = await _tenant_of(session, user)
        await leave_workflow.apply_approval(
            session, req, emp, lt, tenant_working_days(tenant)
        )
    req.status = target
    req.decided_at = datetime.utcnow()
    req.decided_by_user_id = user.id
    req.decision_note = body.note
    req.updated_at = req.decided_at
    session.add(req)
    await session.commit()
    await session.refresh(req)
    return _request_out(req, emp, lt)


@router.post("/requests/{request_id}/cancel", response_model=LeaveRequestOut)
async def cancel_request(
    request_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Withdraw a submitted request (no balance impact) or cancel an approved
    one (credits the days back)."""
    req, emp = await _require_request(session, request_id, user)
    leave_workflow.assert_transition(req.status, "cancelled")
    lt = await session.get(LeaveType, req.leave_type_id)
    if req.status == "approved":
        tenant = await _tenant_of(session, user)
        await leave_workflow.revert_approval(
            session, req, emp, lt, tenant_working_days(tenant)
        )
    req.status = "cancelled"
    req.cancelled_at = datetime.utcnow()
    req.updated_at = req.cancelled_at
    session.add(req)
    await session.commit()
    await session.refresh(req)
    return _request_out(req, emp, lt)


@router.get("/requests/{request_id}/pdf")
async def request_pdf(
    request_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Printable request form with signature lines for employee + employer
    (the paper step the operator wants for the personnel file). Rendered live from
    the DB, never persisted."""
    req, emp = await _require_request(session, request_id, user)
    lt = await session.get(LeaveType, req.leave_type_id)
    tenant = await _tenant_of(session, user)
    decided_by = await session.get(User, req.decided_by_user_id) if req.decided_by_user_id else None
    # WeasyPrint is synchronous — same sync-in-async pragma as invoice PDFs.
    pdf_bytes = await run_in_threadpool(
        render_leave_request_pdf, req, emp, lt, tenant,
        decided_by.name if decided_by else None,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="leave-request-{req.id}.pdf"'},
    )


# ── Absences calendar view ───────────────────────────────────────

@router.get("/absences", response_model=list[AbsenceBlockOut])
async def list_absences(
    date_from: date = Query(alias="from"),
    date_to: date = Query(alias="to"),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """All approved + submitted requests overlapping the window, as calendar
    blocks. Active tenant only — deliberately NO ?tenant= param (strict class-4
    tenant binding, scope-sync 2026-07-16)."""
    rows = (await session.exec(
        select(LeaveRequest, Employee, LeaveType)
        .join(Employee, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)  # type: ignore[arg-type]
        .where(
            Employee.tenant_id == user.default_tenant_id,
            LeaveRequest.status.in_(["submitted", "approved"]),  # type: ignore[attr-defined]
            LeaveRequest.start_date <= date_to,
            LeaveRequest.end_date >= date_from,
        )
        .order_by(LeaveRequest.start_date)
    )).all()
    return [
        AbsenceBlockOut(
            request_id=req.id,
            employee_id=emp.id,
            employee_name=f"{emp.first_name} {emp.last_name}",
            leave_type_code=lt.code,
            leave_type_name=lt.name_display,
            start_date=req.start_date,
            end_date=req.end_date,
            workdays_count=req.workdays_count,
            half_day=req.half_day,
            status=req.status,
        )
        for req, emp, lt in rows
    ]


# ── Time-off credits (Session 4h) ────────────────────────────────

def _credit_out(state: time_off_credits.CreditState, as_of: date) -> TimeOffCreditOut:
    c = state.credit
    return TimeOffCreditOut(
        id=c.id, employee_id=c.employee_id, worked_on=c.worked_on,
        occasion=c.occasion, holiday_name=c.holiday_name, days=c.days,
        expires_on=c.expires_on, note=c.note,
        redeemed_days=state.redeemed, remaining_days=state.remaining,
        expired=c.expires_on < as_of and state.remaining > 0,
        created_by_user_id=c.created_by_user_id, created_at=c.created_at,
    )


def _validate_credit_day(worked_on: date, occasion: str, week: WorkWeek) -> Optional[str]:
    """The claimed occasion must be true of the date — a credit is a legal
    record, not a free-text booking. Returns the resolved holiday name for
    public_holiday occasions (never client-supplied). The holidays are the
    company's jurisdiction's (NI-4); without one there are none to claim."""
    if occasion not in CREDIT_OCCASIONS:
        raise HTTPException(400, f"Invalid occasion. Allowed: {CREDIT_OCCASIONS}")
    if worked_on > sast_today():
        raise HTTPException(400, "Cannot credit work not yet done — record it on or after the day")
    if occasion == "public_holiday":
        if week.jurisdiction is None:
            raise HTTPException(
                400, "This company has no jurisdiction, so it has no public holidays to credit"
            )
        hols = week.holidays_in({worked_on.year})
        if worked_on not in hols:
            raise HTTPException(
                400,
                f"{worked_on.isoformat()} is not a public holiday in {week.jurisdiction.name}",
            )
        return hols[worked_on]
    if worked_on.weekday() != 6:
        raise HTTPException(400, f"{worked_on.isoformat()} is not a Sunday")
    return None


def _validate_credit_amounts(days: Decimal, expires_on: date, worked_on: date) -> None:
    error = time_off_credits.validate_days(days)
    if error:
        raise HTTPException(400, error)
    floor = time_off_credits.min_expiry(worked_on)
    if expires_on < floor:
        raise HTTPException(
            400,
            f"expires_on must be at least one month after the worked day "
            f"({floor.isoformat()} or later)",
        )


@router.get("/credits", response_model=TimeOffCreditListOut)
async def list_credits(
    employee_id: int = Query(),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The employee's credit ledger plus its summary — the leave tab's
    'Time-off credits' section and the tile derivation both read this."""
    emp = await _require_employee(session, employee_id, user)
    as_of = sast_today()
    states = await time_off_credits.credit_states(session, emp.id)
    return TimeOffCreditListOut(
        employee_id=emp.id,
        as_of=as_of,
        items=[_credit_out(s, as_of) for s in reversed(states)],  # newest first
        summary=TimeOffCreditSummaryOut(
            **time_off_credits.summarise(states, as_of).__dict__
        ),
    )


@router.post("/credits", response_model=TimeOffCreditOut, status_code=201)
async def create_credit(
    body: TimeOffCreditCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Record that an employee worked a public holiday/Sunday (admin-on-behalf —
    there is no attendance module). Flat 1:1 with fractions for part days (D22);
    expiry defaults to the twelve months clause 4.1 agrees in writing (D23)."""
    emp = await _require_employee(session, body.employee_id, user)
    if leave_balance.is_quota_exempt(emp):
        raise HTTPException(
            400,
            "Casual/contractor employees earn no time-off credits — "
            "holiday and Sunday work is priced into their rate",
        )
    holiday_name = _validate_credit_day(
        body.worked_on, body.occasion, tenant_working_days(await _tenant_of(session, user))
    )
    expires_on = body.expires_on or time_off_credits.default_expiry(body.worked_on)
    _validate_credit_amounts(body.days, expires_on, body.worked_on)
    duplicate = (await session.exec(
        select(TimeOffCredit).where(
            TimeOffCredit.employee_id == emp.id,
            TimeOffCredit.worked_on == body.worked_on,
        )
    )).first()
    if duplicate:
        raise HTTPException(
            409,
            f"A credit for {body.worked_on.isoformat()} already exists — "
            f"edit that one instead of capturing the day twice",
        )
    credit = TimeOffCredit(
        employee_id=emp.id,
        worked_on=body.worked_on,
        occasion=body.occasion,
        holiday_name=holiday_name,
        days=body.days,
        expires_on=expires_on,
        note=body.note,
        created_by_user_id=user.id,
    )
    session.add(credit)
    await session.commit()
    await session.refresh(credit)
    return _credit_out(
        time_off_credits.CreditState(credit=credit, redeemed=Decimal("0")), sast_today()
    )


@router.patch("/credits/{credit_id}", response_model=TimeOffCreditOut)
async def update_credit(
    credit_id: int,
    body: TimeOffCreditUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    credit = await session.get(TimeOffCredit, credit_id)
    if not credit:
        raise HTTPException(404, "Time-off credit not found")
    await _require_employee(session, credit.employee_id, user)  # 404 if cross-tenant
    updates = body.model_dump(exclude_unset=True)

    redemptions = await time_off_credits.redemptions_of_credit(session, credit.id)
    redeemed = sum((r.days for r in redemptions), Decimal("0"))
    if redeemed > 0 and any(f in updates for f in ("worked_on", "occasion", "days")):
        raise HTTPException(
            409,
            "This credit has been redeemed against — only note and expiry are "
            "still editable. Cancel the redeeming request(s) first.",
        )

    worked_on = updates.get("worked_on", credit.worked_on)
    occasion = updates.get("occasion", credit.occasion)
    if "worked_on" in updates or "occasion" in updates:
        credit.holiday_name = _validate_credit_day(
            worked_on, occasion, tenant_working_days(await _tenant_of(session, user))
        )
        duplicate = (await session.exec(
            select(TimeOffCredit).where(
                TimeOffCredit.employee_id == credit.employee_id,
                TimeOffCredit.worked_on == worked_on,
                TimeOffCredit.id != credit.id,
            )
        )).first()
        if duplicate:
            raise HTTPException(409, f"A credit for {worked_on.isoformat()} already exists")
    days = updates.get("days", credit.days)
    expires_on = updates.get("expires_on", credit.expires_on)
    _validate_credit_amounts(days, expires_on, worked_on)

    for field, value in updates.items():
        setattr(credit, field, value)
    credit.updated_at = datetime.utcnow()
    session.add(credit)
    await session.commit()
    await session.refresh(credit)
    return _credit_out(
        time_off_credits.CreditState(credit=credit, redeemed=redeemed), sast_today()
    )


@router.delete("/credits/{credit_id}", status_code=204)
async def delete_credit(
    credit_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Correcting a miscapture. Once redeemed against, the credit is part of an
    approved request's audit trail — cancel that request first."""
    credit = await session.get(TimeOffCredit, credit_id)
    if not credit:
        raise HTTPException(404, "Time-off credit not found")
    await _require_employee(session, credit.employee_id, user)
    redemptions = await time_off_credits.redemptions_of_credit(session, credit.id)
    if redemptions:
        raise HTTPException(
            409, "Credit has been redeemed against — cancel the redeeming request(s) first"
        )
    await session.delete(credit)
    await session.commit()


# ── Public holidays (calendar layer, Session 4g) ─────────────────

class HolidayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    holiday_date: date
    name: str
    # True for the compensatory Monday after a Sunday holiday (Public Holidays
    # Act 36 of 1994, §2(1)) — the day the operator discovered the business owes off.
    observed: bool


@router.get("/holidays", response_model=list[HolidayOut])
async def list_holidays(
    date_from: date = Query(alias="from"),
    date_to: date = Query(alias="to"),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The ACTIVE company's public holidays in the window, for the
    absence-calendar layer.

    Display only: count_workdays() has been subtracting these days (observed
    Mondays included) from every quota since 4b — what was missing is SEEING
    them, so nobody schedules staff onto a day the law already gave away.
    NI-4: whose holidays is the company's jurisdiction — the same answer the
    count uses, so the layer shows exactly the days that are not counted. A
    company without a jurisdiction gets an empty list.
    """
    if date_to < date_from:
        raise HTTPException(400, "'to' must not precede 'from'")
    if (date_to - date_from).days > 3 * 366:
        raise HTTPException(400, "Window too large — request at most three years")
    week = tenant_working_days(await session.get(Tenant, user.default_tenant_id))
    hols = week.holidays_in(range(date_from.year, date_to.year + 1))
    return sorted(
        (
            HolidayOut(holiday_date=d, name=n, observed="(observed)" in n.lower())
            for d, n in hols.items()
            if date_from <= d <= date_to
        ),
        key=lambda h: h.holiday_date,
    )


# ── Peak seasons ─────────────────────────────────────────────────

@router.get("/peak-seasons", response_model=list[PeakSeasonOut])
async def list_peak_seasons(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    result = await session.exec(
        select(PeakSeason).where(PeakSeason.tenant_id == user.default_tenant_id).order_by(PeakSeason.id)
    )
    return [PeakSeasonOut(**p.model_dump(exclude={"created_at"})) for p in result.all()]


@router.post("/peak-seasons", response_model=PeakSeasonOut, status_code=201)
async def create_peak_season(
    body: PeakSeasonCreate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    _validate_block_types(body.block_types)
    season = PeakSeason(tenant_id=user.default_tenant_id, **body.model_dump())
    session.add(season)
    await session.commit()
    await session.refresh(season)
    return PeakSeasonOut(**season.model_dump(exclude={"created_at"}))


@router.put("/peak-seasons/{season_id}", response_model=PeakSeasonOut)
async def update_peak_season(
    season_id: int,
    body: PeakSeasonUpdate,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    season = await session.get(PeakSeason, season_id)
    if not season or season.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Peak season not found")
    updates = body.model_dump(exclude_unset=True)
    if "block_types" in updates:
        _validate_block_types(updates["block_types"])
    for field, value in updates.items():
        setattr(season, field, value)
    session.add(season)
    await session.commit()
    await session.refresh(season)
    return PeakSeasonOut(**season.model_dump(exclude={"created_at"}))


@router.delete("/peak-seasons/{season_id}", status_code=204)
async def delete_peak_season(
    season_id: int,
    user: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    season = await session.get(PeakSeason, season_id)
    if not season or season.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Peak season not found")
    await session.delete(season)
    await session.commit()
