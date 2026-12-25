from datetime import datetime, timedelta
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlmodel import select, func
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.services.task_scheduling import effective_due_date
from app.models.task import Task
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    current_user,
    tenant_scope_or_global,
    user_permissions,
)

router = APIRouter(prefix="/cockpit", tags=["cockpit"])


class CockpitOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks_due_soon: list[dict]
    tasks_overdue: list[dict]
    open_tasks_total: int


@router.get("", response_model=CockpitOut)
async def cockpit(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    now = datetime.utcnow()
    in_14d = now + timedelta(days=14)

    # Cross-tenant, consistent with the tasks list + calendar (consolidated
    # onto the cockpit 2026-07-14). Visibility still applies, and since
    # Session 12 so do the companies this user holds.
    base = select(Task).where(
        Task.completed_at == None,  # noqa: E711
        (Task.visibility == "company") | (Task.owner_user_id == user.id),
        tenant_scope_or_global(Task, perms),
    )

    # Bucketed in Python on the EFFECTIVE due date (2026-07-25): a payroll
    # reminder due Saturday the 24th has to be actioned on the Friday, so it
    # must count as overdue from Saturday, not from Monday. Task volume in a
    # three-user setup makes fetching the open set cheaper than teaching SQL the
    # weekend rule. Ordering still keys off the effective date for the same
    # reason the buckets do.
    open_tasks = (await session.exec(base)).all()
    total = len(open_tasks)

    dated = [
        (t, effective_due_date(t.due_date, t.shift_weekend_to_friday))
        for t in open_tasks
        if t.due_date is not None
    ]
    dated.sort(key=lambda pair: pair[1])

    tasks_soon = [(t, due) for t, due in dated if now <= due <= in_14d]
    tasks_overdue = [(t, due) for t, due in dated if due < now]

    def task_to_dict(t: Task, due: datetime) -> dict:
        return {
            "id": t.id,
            "title": t.title,
            # The date the task is ACTED on, which is what a cockpit list is
            # for. `shift_weekend_to_friday` tells a client whether this was
            # moved; the nominal date lives on GET /tasks.
            "due_date": due.isoformat(),
            "visibility": t.visibility,
        }

    return CockpitOut(
        tasks_due_soon=[task_to_dict(t, due) for t, due in tasks_soon],
        tasks_overdue=[task_to_dict(t, due) for t, due in tasks_overdue],
        open_tasks_total=total,
    )
