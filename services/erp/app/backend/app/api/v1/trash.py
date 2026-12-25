"""
Trash: what was deleted, and the way back (FB10).

MODULE GATE — read this before adding a second table.
Registered under DASHBOARD, the same gate as `tasks.router`, because tasks are
the only thing that lands here today. The moment another module archives a row,
that gate becomes wrong: a dashboard-only login would read the label of a
deleted invoice. The registry in `services/trash.py` is the place that would
have to grow a per-table gate, and this docstring is the reminder that it must.

WHO SEES WHAT
Only what you deleted, unless you are an admin. That is not an extra rule — it
is the delete rule read backwards: `delete_task` already refuses unless you own
the task or you are an admin, so nobody else could have put it here. Tenant
scope is applied on top, tolerating NULL, because a task may belong to no
company (D138) and a strict `IN` would hide exactly those.
"""
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.deleted_row import DeletedRow
from app.models.user import User
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed_or_global,
    current_user,
    tenant_scope_or_global,
    user_permissions,
)
from app.services import trash

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/trash", tags=["trash"])


class TrashItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    table_name: str
    #: What it was called. Enough to recognise it without unpacking the payload.
    label: str
    original_id: int
    tenant_id: Optional[int]
    deleted_by_user_id: Optional[int]
    deleted_by_name: Optional[str]
    deleted_at: datetime
    #: False for a row whose table this build cannot put back. It is still
    #: LISTED — seeing that something was deleted is worth more than hiding it
    #: because the button would not work.
    restorable: bool
    #: A couple of fields worth showing in the list. For a task: the description
    #: that would have told the operator the two cards were not duplicates.
    preview: Optional[str]


class RestoreOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    restored_id: int
    #: What had to be adjusted on the way back ("its project no longer
    #: exists…"). Empty when it went back exactly as it was.
    notes: list[str]


def _preview(entry: DeletedRow) -> Optional[str]:
    if entry.table_name == "tasks":
        text = (entry.payload or {}).get("description")
        if isinstance(text, str) and text.strip():
            return text.strip()[:280]
    return None


@router.get("", response_model=list[TrashItemOut])
async def list_trash(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Everything still recoverable, newest first."""
    query = select(DeletedRow).where(tenant_scope_or_global(DeletedRow, perms))
    if user.role != "admin":
        query = query.where(DeletedRow.deleted_by_user_id == user.id)
    rows = (await session.exec(query.order_by(DeletedRow.deleted_at.desc()))).all()  # type: ignore[union-attr]

    names: dict[int, str] = {}
    for uid in {r.deleted_by_user_id for r in rows if r.deleted_by_user_id}:
        u = await session.get(User, uid)
        if u:
            names[uid] = u.name
    return [
        TrashItemOut(
            id=r.id,
            table_name=r.table_name,
            label=r.label,
            original_id=r.original_id,
            tenant_id=r.tenant_id,
            deleted_by_user_id=r.deleted_by_user_id,
            deleted_by_name=names.get(r.deleted_by_user_id or -1),
            deleted_at=r.deleted_at,
            restorable=r.table_name in trash.RESTORABLE,
            preview=_preview(r),
        )
        for r in rows
    ]


@router.post("/{entry_id}/restore", response_model=RestoreOut)
async def restore_entry(
    entry_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(DeletedRow, entry_id)
    if not entry:
        raise HTTPException(404, "Nothing to restore")
    assert_tenant_allowed_or_global(entry.tenant_id, perms)
    if user.role != "admin" and entry.deleted_by_user_id != user.id:
        # 404, not 403: the same anti-enumeration line the rest of the API draws.
        raise HTTPException(404, "Nothing to restore")

    try:
        restored_id, notes = await trash.restore(session, entry)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    logger.info("Trash: user %s restored entry %s as %s", user.id, entry_id, restored_id)
    return RestoreOut(restored_id=restored_id, notes=notes)


@router.delete("/{entry_id}", status_code=204)
async def forget_entry(
    entry_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Throw it away for good, before the retention window runs out.

    Deliberately available: a trash that can only be emptied by waiting is a
    place where something somebody wanted gone lingers for a month.
    """
    entry = await session.get(DeletedRow, entry_id)
    if not entry:
        raise HTTPException(404, "Nothing to forget")
    assert_tenant_allowed_or_global(entry.tenant_id, perms)
    if user.role != "admin" and entry.deleted_by_user_id != user.id:
        raise HTTPException(404, "Nothing to forget")
    await session.delete(entry)
    await session.commit()
    logger.info("Trash: user %s permanently removed entry %s", user.id, entry_id)
