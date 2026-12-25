"""Projects — the grouping behind the task board (Session 22-A).

Gated on the DASHBOARD module, not on Collaboration, and that is deliberate:
these endpoints read and write tasks, and tasks have lived on the dashboard key
since the 2026-07-14 UI consolidation. Gating the board on Collaboration would
have meant a user could be handed the channels module and quietly gain a second
door onto everyone's task list.

Tenant semantics follow tasks: cross-tenant list, `tenant_id` as a badge chosen
at create. See models/project.py.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed_or_global,
    current_user,
    tenant_scope_or_global,
    user_permissions,
)
from app.core.database import get_session
from app.models.project import Project
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User

router = APIRouter(prefix="/projects", tags=["projects"])


class ProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=1, max_length=120)
    description: Optional[str] = None
    #: Badge; omitted defaults to the creator's active company, an explicit null
    #: means the project belongs to no single company (D138).
    tenant_id: Optional[int] = None


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = PydField(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    tenant_id: Optional[int] = None
    archived: Optional[bool] = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    #: None = no single company (D138).
    tenant_id: Optional[int]
    name: str
    description: Optional[str]
    created_by_user_id: Optional[int]
    created_at: datetime
    archived_at: Optional[datetime]
    open_task_count: int
    done_task_count: int


async def _task_counts(
    project_ids: list[int], user: User, perms: Permissions, session: AsyncSession
) -> dict[int, tuple[int, int]]:
    """Open/done task counts per project, counting only tasks the caller sees.

    Private tasks belong to their owner even when they sit in a shared project —
    a count that included them would leak how much someone is carrying.
    """
    if not project_ids:
        return {}
    query = (
        select(
            Task.project_id,
            func.count(),
            func.count(Task.completed_at),
        )
        .where(
            Task.project_id.in_(project_ids),  # type: ignore[attr-defined]
            tenant_scope_or_global(Task, perms),
            (Task.visibility == "company") | (Task.owner_user_id == user.id),
        )
        .group_by(Task.project_id)
    )
    rows = (await session.exec(query)).all()
    return {row[0]: (int(row[1]) - int(row[2]), int(row[2])) for row in rows}


def _project_out(project: Project, counts: tuple[int, int]) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        tenant_id=project.tenant_id,
        name=project.name,
        description=project.description,
        created_by_user_id=project.created_by_user_id,
        created_at=project.created_at,
        archived_at=project.archived_at,
        open_task_count=counts[0],
        done_task_count=counts[1],
    )


async def _resolve_tenant_id(
    body_tenant_id: Optional[int],
    user: User,
    perms: Permissions,
    session: AsyncSession,
    *,
    explicit: bool = False,
) -> Optional[int]:
    """Company for a project, or None for one that belongs to neither (D138).

    `explicit` distinguishes "the client sent null" from "the client said
    nothing" — see the same helper in tasks.py for why that has to be told
    rather than inferred.
    """
    if explicit and body_tenant_id is None:
        return None
    tenant_id = body_tenant_id if body_tenant_id is not None else user.default_tenant_id
    if tenant_id is None:
        return None
    if not await session.get(Tenant, tenant_id):
        raise HTTPException(404, "Company not found")
    if not perms.may_use_tenant(tenant_id):
        raise HTTPException(403, "You do not have access to this company")
    return tenant_id


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    include_archived: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    query = select(Project).where(tenant_scope_or_global(Project, perms))
    if not include_archived:
        query = query.where(Project.archived_at == None)  # noqa: E711
    projects = (await session.exec(query.order_by(Project.name))).all()
    counts = await _task_counts([p.id for p in projects], user, perms, session)
    return [_project_out(p, counts.get(p.id, (0, 0))) for p in projects]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(
    body: ProjectIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant_id = await _resolve_tenant_id(
        body.tenant_id, user, perms, session,
        explicit="tenant_id" in body.model_fields_set,
    )
    project = Project(
        tenant_id=tenant_id,
        name=body.name.strip(),
        description=body.description,
        created_by_user_id=user.id,
    )
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return _project_out(project, (0, 0))


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    assert_tenant_allowed_or_global(project.tenant_id, perms)
    counts = await _task_counts([project_id], user, perms, session)
    return _project_out(project, counts.get(project_id, (0, 0)))


@router.put("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    assert_tenant_allowed_or_global(project.tenant_id, perms)

    updates = body.model_dump(exclude_unset=True)
    archived = updates.pop("archived", None)
    if "tenant_id" in updates:
        # exclude_unset means the client sent the field, so null is deliberate.
        updates["tenant_id"] = await _resolve_tenant_id(
            updates["tenant_id"], user, perms, session, explicit=True
        )
    for field, value in updates.items():
        setattr(project, field, value)
    if archived is not None:
        project.archived_at = datetime.utcnow() if archived else None

    session.add(project)
    await session.commit()
    await session.refresh(project)
    counts = await _task_counts([project_id], user, perms, session)
    return _project_out(project, counts.get(project_id, (0, 0)))


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Delete the grouping, keep the work.

    Tasks are detached rather than deleted — the same call every other delete in
    this codebase makes (see `delete_task` detaching its recurrence children).
    Losing a folder must never lose what was in it.
    """
    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    assert_tenant_allowed_or_global(project.tenant_id, perms)
    tasks = (await session.exec(select(Task).where(Task.project_id == project_id))).all()
    for task in tasks:
        task.project_id = None
        session.add(task)
    await session.delete(project)
    await session.commit()
