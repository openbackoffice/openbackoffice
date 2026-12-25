import calendar
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, field_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.permissions import MODULES
from app.services import trash
from app.services.task_scheduling import effective_due_date
from app.models.task import (
    BOARD_COLUMNS,
    CONTACT_TYPES as TASK_CONTACT_TYPES,
    DONE_COLUMN,
    TASK_STAGES,
    Task,
)
from app.models.person import Person
from app.models.company import Company
from app.models.project import Project
from app.models.tenant import Tenant
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed_or_global,
    current_user,
    tenant_scope_or_global,
    user_permissions,
)

router = APIRouter(prefix="/tasks", tags=["tasks"])

# The board's own router, on the same prefix but wired to the BOARD module in
# router.py (D137, 22-B feedback round). Two routers rather than one because the
# house rule is a single `require_module()` per router — the alternative is a
# per-endpoint check, which is exactly the "gated in twelve different ways"
# failure Session 12 exists to prevent.
#
# It must be INCLUDED BEFORE `router`: FastAPI matches in registration order, so
# `GET /tasks/board` has to be seen before `GET /tasks/{task_id}` or the id route
# swallows it (architecture.md rule).
board_router = APIRouter(prefix="/tasks", tags=["board"])

VISIBILITY_VALUES = {"private", "company"}
# Re-exported rather than redefined: the vocabulary moved to models/task.py in
# FB8 (a second writer needed it and must not import the API layer). The name
# stays here so the field validators below and any importer keep working.
CONTACT_TYPES = set(TASK_CONTACT_TYPES)
# Board vocabulary (Session 22-A). The API accepts "done" as a stage although
# the column does not store it: dropping a card in Done means completing the
# task, so it is translated into `completed_at` and travels the normal
# completion path (recurring tasks spawn their next instance, as ever). One
# vocabulary for the client, one fact in the database.
STAGE_VALUES = set(BOARD_COLUMNS)
BOARD_LABELS = {
    "todo": "To do",
    "doing": "In progress",
    "blocked": "Blocked",
    DONE_COLUMN: "Done",
}
# How far back the Done column reaches. Without a window it would grow forever
# and the board would become a task archive with three usable columns.
DEFAULT_DONE_WINDOW_DAYS = 14
# monthly/quarterly/yearly repeat every 1/3/12 months; 'custom' repeats every
# `recurrence_interval` days. (daily/weekly dropped 2026-07-14 — no use case.)
RECURRENCE_VALUES = {"monthly", "quarterly", "yearly", "custom"}


def _tz_naive(value: Optional[datetime]) -> Optional[datetime]:
    """tasks.due_date/completed_at are TIMESTAMP WITHOUT TIME ZONE, but JS
    `Date.toISOString()` (used by the frontend) sends a trailing `Z` — Pydantic
    parses that into a tz-aware datetime, which asyncpg then rejects when
    binding to a naive column. Normalize to naive UTC at the API boundary so
    any client (frontend, the bot, curl) can send either form."""
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _add_months(dt: datetime, months: int) -> datetime:
    """Add whole months, clamping the day when the target month is shorter
    (31 Jan + 1 month -> 28/29 Feb)."""
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _advance_date(dt: datetime, recurrence: str, interval: int) -> Optional[datetime]:
    """Next occurrence of a recurring task. Returns None for one-offs."""
    if recurrence == "custom":
        return dt + timedelta(days=max(1, interval))
    if recurrence == "monthly":
        return _add_months(dt, 1)
    if recurrence == "quarterly":
        return _add_months(dt, 3)
    if recurrence == "yearly":
        return _add_months(dt, 12)
    return None


async def _resolve_tenant_id(
    body_tenant_id: Optional[int],
    user: User,
    session: AsyncSession,
    perms: Optional[Permissions] = None,
    *,
    explicit: bool = False,
) -> Optional[int]:
    """Company for a new/updated task: an explicit choice, or the active one.

    Tasks are cross-tenant (decision 2026-07-14) — `tenant_id` is a visible
    badge, not a view filter — and since the 22-B feedback round (D138) it may
    also be NULL, meaning the task is not a matter of one company.

    That makes `None` ambiguous, so the caller has to say which None it means.
    `explicit` comes from Pydantic's `model_fields_set`: a client that SENT
    `tenant_id: null` wants no company, a client that omitted the field wants
    the default. Guessing from the value alone would make "no company"
    unsayable, because it looks exactly like "not specified".

    With `perms` given, a named company must be one the caller may work in
    (Session 12). NULL needs no such check: it names no company to be denied.
    """
    if explicit and body_tenant_id is None:
        return None
    tenant_id = body_tenant_id if body_tenant_id is not None else user.default_tenant_id
    if tenant_id is None:
        # An account with no active company, not asking for one: that is the
        # no-company case too, rather than a 404 on `Tenant(None)`.
        return None
    if not await session.get(Tenant, tenant_id):
        raise HTTPException(404, "Tenant not found")
    if perms is not None and not perms.may_use_tenant(tenant_id):
        raise HTTPException(403, "You do not have access to this company")
    return tenant_id


async def _resolve_owner_id(body_owner_id: Optional[int], user: User, session: AsyncSession) -> int:
    """Owner for a new task: explicit assignee or the creator (default). Any user
    may assign a task to any teammate (the operator 2026-07-15) — small trusted team."""
    if body_owner_id is None:
        return user.id
    if not await session.get(User, body_owner_id):
        raise HTTPException(404, "Assignee not found")
    return body_owner_id


def _resolve_tenant_filter(tenant: Optional[str]) -> Optional[int]:
    """Maps ?tenant= to a tenant_id filter. Tasks default to cross-tenant, so
    no param (or 'all') means no filter; a numeric id narrows to one company."""
    if tenant is None or tenant == "all":
        return None
    if not tenant.isdigit():
        raise HTTPException(400, "tenant must be a tenant id or 'all'")
    return int(tenant)


async def _validate_project(
    session: AsyncSession, project_id: Optional[int], perms: Permissions
) -> None:
    """A task may only be filed under a project of a company the caller holds."""
    if project_id is None:
        return
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(422, "Project not found")
    assert_tenant_allowed_or_global(project.tenant_id, perms)


async def _validate_contact(session: AsyncSession, contact_id: Optional[int], contact_type: Optional[str]) -> None:
    """contact_id + contact_type must be set together and reference a real
    contact. Existence check only, not a tenant check — CRM is cross-tenant."""
    if contact_id is None and contact_type is None:
        return
    if (contact_id is None) != (contact_type is None):
        raise HTTPException(422, "contact_id and contact_type must be set together")
    if contact_type == "person" and not await session.get(Person, contact_id):
        raise HTTPException(422, "Linked person not found")
    if contact_type == "company" and not await session.get(Company, contact_id):
        raise HTTPException(422, "Linked company not found")


def _validate_recurrence_state(recurrence: Optional[str], due_date: Optional[datetime]) -> None:
    if recurrence and due_date is None:
        raise HTTPException(422, "A recurring task needs a due date to recur from.")


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    recurring_pattern: Optional[str] = None
    recurrence: Optional[str] = None
    recurrence_interval: int = 1
    links: list[str] = []
    visibility: str = "company"
    tenant_id: Optional[int] = None  # default: creator's active tenant
    owner_user_id: Optional[int] = None  # default: creator (see _resolve_owner_id)
    contact_id: Optional[int] = None
    contact_type: Optional[str] = None
    module: Optional[str] = None
    shift_weekend_to_friday: bool = False
    project_id: Optional[int] = None
    stage: str = "todo"

    @field_validator("stage")
    @classmethod
    def _check_stage(cls, v: str) -> str:
        # Open lanes only at create: "done" is a completion, and a task that is
        # finished before it exists is a note, not a task.
        if v not in TASK_STAGES:
            raise ValueError(f"stage must be one of {sorted(TASK_STAGES)}")
        return v

    @field_validator("module")
    @classmethod
    def _check_module(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in MODULES:
            raise ValueError(f"module must be one of {sorted(MODULES)}")
        return v

    @field_validator("due_date")
    @classmethod
    def _normalize_due_date(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _tz_naive(v)

    @field_validator("visibility")
    @classmethod
    def _check_visibility(cls, v: str) -> str:
        if v not in VISIBILITY_VALUES:
            raise ValueError(f"visibility must be one of {sorted(VISIBILITY_VALUES)}")
        return v

    @field_validator("contact_type")
    @classmethod
    def _check_contact_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in CONTACT_TYPES:
            raise ValueError(f"contact_type must be one of {sorted(CONTACT_TYPES)}")
        return v

    @field_validator("recurrence")
    @classmethod
    def _check_recurrence(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RECURRENCE_VALUES:
            raise ValueError(f"recurrence must be one of {sorted(RECURRENCE_VALUES)}")
        return v

    @field_validator("recurrence_interval")
    @classmethod
    def _check_interval(cls, v: int) -> int:
        if v < 1:
            raise ValueError("recurrence_interval must be >= 1")
        return v


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = None
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    recurring_pattern: Optional[str] = None
    recurrence: Optional[str] = None
    recurrence_interval: Optional[int] = None
    links: Optional[list[str]] = None
    visibility: Optional[str] = None
    tenant_id: Optional[int] = None
    owner_user_id: Optional[int] = None  # reassign to another teammate
    contact_id: Optional[int] = None
    contact_type: Optional[str] = None
    module: Optional[str] = None
    shift_weekend_to_friday: Optional[bool] = None
    project_id: Optional[int] = None
    #: One of TASK_STAGES, or "done" — see STAGE_VALUES.
    stage: Optional[str] = None

    @field_validator("stage")
    @classmethod
    def _check_stage(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in STAGE_VALUES:
            raise ValueError(f"stage must be one of {sorted(STAGE_VALUES)}")
        return v

    @field_validator("module")
    @classmethod
    def _check_module(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in MODULES:
            raise ValueError(f"module must be one of {sorted(MODULES)}")
        return v

    @field_validator("due_date", "completed_at")
    @classmethod
    def _normalize_dates(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _tz_naive(v)

    @field_validator("visibility")
    @classmethod
    def _check_visibility(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in VISIBILITY_VALUES:
            raise ValueError(f"visibility must be one of {sorted(VISIBILITY_VALUES)}")
        return v

    @field_validator("contact_type")
    @classmethod
    def _check_contact_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in CONTACT_TYPES:
            raise ValueError(f"contact_type must be one of {sorted(CONTACT_TYPES)}")
        return v

    @field_validator("recurrence")
    @classmethod
    def _check_recurrence(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RECURRENCE_VALUES:
            raise ValueError(f"recurrence must be one of {sorted(RECURRENCE_VALUES)}")
        return v

    @field_validator("recurrence_interval")
    @classmethod
    def _check_interval(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v < 1:
            raise ValueError("recurrence_interval must be >= 1")
        return v


class TaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    #: None = not a matter of one company (D138).
    tenant_id: Optional[int]
    owner_user_id: int
    owner_name: Optional[str]
    title: str
    description: Optional[str]
    due_date: Optional[datetime]
    # The date this task should actually surface on — `due_date` pulled back off
    # a weekend when the task asks for it (payroll on the 24th moves to the
    # Friday before). Derived, never stored; see services/task_scheduling.py.
    effective_due_date: Optional[datetime]
    completed_at: Optional[datetime]
    recurring_pattern: Optional[str]
    recurrence: Optional[str]
    recurrence_interval: int
    recurrence_parent_id: Optional[int]
    links: list[str]
    visibility: str
    contact_id: Optional[int]
    contact_type: Optional[str]
    contact_name: Optional[str]
    # Set when this task was born from a CRM note's follow-up date (Session 10).
    # Read-only marker — the notes API manages the link, task clients can't.
    crm_note_id: Optional[int]
    module: Optional[str]
    shift_weekend_to_friday: bool
    project_id: Optional[int]
    project_name: Optional[str]
    #: The lane this task sits in. "done" whenever `completed_at` is set —
    #: derived on the way out, never stored (see models/task.py).
    stage: str
    created_at: datetime


async def _task_out(task: Task, session: AsyncSession) -> TaskOut:
    contact_name = None
    if task.contact_id and task.contact_type == "person":
        p = await session.get(Person, task.contact_id)
        contact_name = f"{p.first_name} {p.last_name}" if p else None
    elif task.contact_id and task.contact_type == "company":
        c = await session.get(Company, task.contact_id)
        contact_name = c.name if c else None
    owner = await session.get(User, task.owner_user_id)
    owner_name = owner.name if owner else None
    project_name = None
    if task.project_id:
        project = await session.get(Project, task.project_id)
        project_name = project.name if project else None
    return TaskOut(
        project_id=task.project_id,
        project_name=project_name,
        stage=DONE_COLUMN if task.completed_at is not None else task.stage,
        id=task.id, tenant_id=task.tenant_id, owner_user_id=task.owner_user_id,
        owner_name=owner_name,
        title=task.title, description=task.description, due_date=task.due_date,
        effective_due_date=effective_due_date(task.due_date, task.shift_weekend_to_friday),
        completed_at=task.completed_at, recurring_pattern=task.recurring_pattern,
        recurrence=task.recurrence, recurrence_interval=task.recurrence_interval,
        recurrence_parent_id=task.recurrence_parent_id, links=task.links or [],
        visibility=task.visibility, contact_id=task.contact_id, contact_type=task.contact_type,
        contact_name=contact_name, crm_note_id=task.crm_note_id,
        module=task.module, shift_weekend_to_friday=task.shift_weekend_to_friday,
        created_at=task.created_at,
    )


@router.get("", response_model=list[TaskOut])
async def list_tasks(
    owner_me: bool = False,
    due_before: Optional[datetime] = None,
    tenant: Optional[str] = Query(default=None, description="tenant id or 'all' (default: all tenants)"),
    contact_id: Optional[int] = Query(default=None),
    contact_type: Optional[str] = Query(default=None),
    module: Optional[str] = Query(
        default=None,
        description="only tasks belonging to this module surface, e.g. 'staff'",
    ),
    recurring_only: bool = Query(
        default=False, description="only tasks that repeat (the reminders view)"
    ),
    include_completed: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Tasks are cross-tenant (decision 2026-07-14): the default view spans both
    # companies; ?tenant=<id> narrows to one. Visibility still applies — private
    # tasks are only ever visible to their owner. Session 12: "both companies"
    # means both companies THIS USER holds.
    query = select(Task).where(tenant_scope_or_global(Task, perms))
    tenant_filter = _resolve_tenant_filter(tenant)
    if tenant_filter is not None:
        query = query.where(Task.tenant_id == tenant_filter)

    if owner_me:
        query = query.where(Task.owner_user_id == user.id)
    else:
        query = query.where(
            (Task.visibility == "company") | (Task.owner_user_id == user.id)
        )

    if contact_id is not None:
        query = query.where(Task.contact_id == contact_id)
    if contact_type is not None:
        query = query.where(Task.contact_type == contact_type)

    # The Staff → Reminders tab asks for module='staff' + recurring_only. Note
    # this filters the TASK's own marker, not the caller's rights: `module` here
    # says where a task was created, while the right to read it comes from the
    # Tasks router gate plus visibility, exactly as before.
    if module is not None:
        if module not in MODULES:
            raise HTTPException(400, f"module must be one of {sorted(MODULES)}")
        query = query.where(Task.module == module)
    if recurring_only:
        query = query.where(Task.recurrence != None)  # noqa: E711
    if not include_completed and (module is not None or recurring_only):
        # Only for the filtered views. The plain task feed still returns
        # completed rows — the dashboard renders them struck through and the
        # frontend has always relied on that.
        query = query.where(Task.completed_at == None)  # noqa: E711

    if due_before:
        query = query.where(Task.due_date <= due_before)

    result = await session.exec(query.order_by(Task.due_date))
    return [await _task_out(t, session) for t in result.all()]


@router.post("", response_model=TaskOut, status_code=201)
async def create_task(
    body: TaskCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    _validate_recurrence_state(body.recurrence, body.due_date)
    await _validate_contact(session, body.contact_id, body.contact_type)
    await _validate_project(session, body.project_id, perms)
    tenant_id = await _resolve_tenant_id(
        body.tenant_id, user, session, perms,
        explicit="tenant_id" in body.model_fields_set,
    )
    owner_id = await _resolve_owner_id(body.owner_user_id, user, session)
    data = body.model_dump(exclude={"tenant_id", "owner_user_id"})
    task = Task(
        tenant_id=tenant_id,
        owner_user_id=owner_id,
        **data,
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)
    return await _task_out(task, session)


class BoardColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    tasks: list[TaskOut]


class BoardOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[BoardColumn]
    #: How far back the Done column reaches, so the UI can say so.
    done_window_days: int


# On , so this and the card move below hang on the BOARD module
# instead of DASHBOARD (D137). Still registered before /{task_id} — see the
# router include order in router.py.
@board_router.get("/board", response_model=BoardOut)
async def task_board(
    project_id: Optional[int] = Query(default=None, description="one project, or all"),
    tenant: Optional[str] = Query(default=None, description="tenant id or 'all'"),
    owner_me: bool = Query(default=False),
    done_window_days: int = Query(default=DEFAULT_DONE_WINDOW_DAYS, ge=1, le=365),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The same tasks as `GET /tasks`, arranged in lanes.

    A VIEW, not a second store: identical tenant scope, identical visibility
    rule. The only thing the board adds is the Done window — completed tasks
    fall out of it after `done_window_days`, or the last column would slowly
    become the whole history.
    """
    query = select(Task).where(tenant_scope_or_global(Task, perms))
    tenant_filter = _resolve_tenant_filter(tenant)
    if tenant_filter is not None:
        query = query.where(Task.tenant_id == tenant_filter)
    if owner_me:
        query = query.where(Task.owner_user_id == user.id)
    else:
        query = query.where(
            (Task.visibility == "company") | (Task.owner_user_id == user.id)
        )
    if project_id is not None:
        project = await session.get(Project, project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
        assert_tenant_allowed_or_global(project.tenant_id, perms)
        query = query.where(Task.project_id == project_id)

    cutoff = datetime.utcnow() - timedelta(days=done_window_days)
    query = query.where(
        (Task.completed_at == None) | (Task.completed_at >= cutoff)  # noqa: E711
    )

    tasks = (await session.exec(query.order_by(Task.due_date))).all()
    lanes: dict[str, list[TaskOut]] = {key: [] for key in BOARD_COLUMNS}
    for task in tasks:
        out = await _task_out(task, session)
        lanes.setdefault(out.stage, []).append(out)
    return BoardOut(
        columns=[
            BoardColumn(key=key, label=BOARD_LABELS[key], tasks=lanes.get(key, []))
            for key in BOARD_COLUMNS
        ],
        done_window_days=done_window_days,
    )


class BoardMove(BaseModel):
    """What a board card may change about a task, and nothing else.

    This schema IS the boundary that makes `board` a real permission key rather
    than a half one (D137). Moving a card is a write on a task, so a board-only
    account has to be able to write something — but only the two fields a board
    is about. Title, due date, owner, visibility and company stay behind
    `dashboard`, which is why "New task" and the card editor disappear for such
    an account instead of failing when used.
    """

    model_config = ConfigDict(extra="forbid")
    #: One of TASK_STAGES, or "done" — same vocabulary as PUT /tasks/{id}.
    stage: Optional[str] = None
    project_id: Optional[int] = None

    @field_validator("stage")
    @classmethod
    def _check_stage(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in STAGE_VALUES:
            raise ValueError(f"stage must be one of {sorted(STAGE_VALUES)}")
        return v


@board_router.put("/{task_id}/board", response_model=TaskOut)
async def move_task_on_board(
    task_id: int,
    body: BoardMove,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Move a card between lanes or projects.

    Deliberately NOT a thin alias for `PUT /tasks/{id}`: it accepts two fields,
    so holding `board` can never turn into holding the task editor.

    Everything else about a move is the same fact as everywhere else — "done" is
    translated into `completed_at`, and a recurring task therefore spawns its
    next instance when it is dragged into Done, exactly as when it is ticked off
    (D135). That shared path is the reason this endpoint reuses the helpers
    below rather than writing its own completion logic.
    """
    task = await session.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    assert_tenant_allowed_or_global(task.tenant_id, perms)
    if task.visibility == "private" and task.owner_user_id != user.id:
        raise HTTPException(403, "Not your task")
    if task.owner_user_id != user.id and user.role != "admin":
        raise HTTPException(403, "Not your task")

    updates = body.model_dump(exclude_unset=True)
    if "project_id" in updates:
        await _validate_project(session, updates["project_id"], perms)
        task.project_id = updates["project_id"]

    was_completed = task.completed_at is not None
    stage = updates.get("stage")
    if stage is not None:
        if stage == DONE_COLUMN:
            if task.completed_at is None:
                task.completed_at = datetime.utcnow()
        else:
            task.stage = stage
            task.completed_at = None

    session.add(task)
    await session.commit()
    await session.refresh(task)

    if not was_completed and task.completed_at is not None:
        await _spawn_next_recurrence(task, session)

    return await _task_out(task, session)


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Cross-tenant by-id access (decision 2026-07-14): existence + visibility,
    # no ACTIVE-tenant check. Private tasks stay owner-only. Session 12 adds the
    # rights axis: a company the caller does not hold reads as "not found".
    task = await session.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    assert_tenant_allowed_or_global(task.tenant_id, perms)
    if task.visibility == "private" and task.owner_user_id != user.id:
        raise HTTPException(403, "Not your task")
    return await _task_out(task, session)


async def _spawn_next_recurrence(task: Task, session: AsyncSession) -> None:
    """Create the follow-up instance of a just-completed recurring task
    (generate-on-complete). No-op if it has no recurrence or no due date."""
    if not task.recurrence or task.due_date is None:
        return
    next_due = _advance_date(task.due_date, task.recurrence, task.recurrence_interval)
    if next_due is None:
        return
    session.add(Task(
        tenant_id=task.tenant_id,
        owner_user_id=task.owner_user_id,
        title=task.title,
        description=task.description,
        due_date=next_due,
        recurring_pattern=task.recurring_pattern,
        recurrence=task.recurrence,
        recurrence_interval=task.recurrence_interval,
        recurrence_parent_id=task.recurrence_parent_id or task.id,
        links=list(task.links or []),
        visibility=task.visibility,
        contact_id=task.contact_id,
        contact_type=task.contact_type,
        # Carried forward, or the second payroll reminder would lose both its
        # Staff home and its weekend rule.
        module=task.module,
        shift_weekend_to_friday=task.shift_weekend_to_friday,
    ))


@router.put("/{task_id}", response_model=TaskOut)
async def update_task(
    task_id: int,
    body: TaskUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    task = await session.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    assert_tenant_allowed_or_global(task.tenant_id, perms)
    if task.owner_user_id != user.id and user.role != "admin":
        raise HTTPException(403, "Not your task")

    updates = body.model_dump(exclude_unset=True)
    # Popped before the generic setattr loop: "done" is not a storable stage.
    stage = updates.pop("stage", None)
    if "project_id" in updates:
        await _validate_project(session, updates["project_id"], perms)
    if "contact_id" in updates or "contact_type" in updates:
        await _validate_contact(
            session,
            updates.get("contact_id", task.contact_id),
            updates.get("contact_type", task.contact_type),
        )
    if "tenant_id" in updates:
        # Reaching this branch already means the client SENT the field
        # (exclude_unset), so an explicit null here is a deliberate "no company".
        updates["tenant_id"] = await _resolve_tenant_id(
            updates["tenant_id"], user, session, perms, explicit=True
        )
    if "owner_user_id" in updates:
        if updates["owner_user_id"] is None:
            del updates["owner_user_id"]  # explicit null = leave owner unchanged
        elif not await session.get(User, updates["owner_user_id"]):
            raise HTTPException(404, "Assignee not found")

    was_completed = task.completed_at is not None
    for field, value in updates.items():
        setattr(task, field, value)

    # Board move, translated into the one fact that exists (see STAGE_VALUES).
    # Applied AFTER the generic loop so it wins over an explicit completed_at in
    # the same request, and BEFORE the recurrence check below so dropping a card
    # in Done spawns the next instance exactly like ticking the checkbox does.
    if stage is not None:
        if stage == DONE_COLUMN:
            if task.completed_at is None:
                task.completed_at = datetime.utcnow()
        else:
            task.stage = stage
            task.completed_at = None

    _validate_recurrence_state(task.recurrence, task.due_date)

    # Spawn the next instance the moment a recurring task is first completed.
    if not was_completed and task.completed_at is not None:
        await _spawn_next_recurrence(task, session)

    session.add(task)
    await session.commit()
    await session.refresh(task)
    return await _task_out(task, session)


@router.delete("/{task_id}", status_code=204)
async def delete_task(
    task_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    task = await session.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    assert_tenant_allowed_or_global(task.tenant_id, perms)
    if task.owner_user_id != user.id and user.role != "admin":
        raise HTTPException(403, "Not your task")
    # Into the trash BEFORE the delete, or there is nothing left to copy (FB10).
    # the operator lost a task to a misread duplicate — two board cards with the same
    # title and different descriptions, and the board shows no descriptions.
    await trash.archive_task(session, task, user.id)
    # Detach any spawned follow-ups so the self-referential FK doesn't block
    # deleting a completed recurring parent.
    children = await session.exec(select(Task).where(Task.recurrence_parent_id == task_id))
    for child in children.all():
        child.recurrence_parent_id = None
        session.add(child)
    await session.delete(task)
    # Riding on an action that already writes, so the trash cannot grow without
    # being tidied — and so this needs no timer, no unit and no audit check.
    await trash.purge_expired(session)
    await session.commit()
