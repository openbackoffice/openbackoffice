"""Subscribed calendars, the settings side (CAL-MULTI).

Personal ones belong to their owner; an admin neither sees nor counts them.
Shared ones are listed to whoever sees their events and changed by admins.

The stored address leaves through no route. A caller learns whether it works
(`error`), and replaces it by sending a new one.
"""
import asyncio
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed_or_global,
    current_user,
    user_permissions,
)
from app.core.database import get_session
from app.core.secrets import encrypt_calendar_url
from app.models.external_calendar import ExternalCalendar
from app.models.user import User
from app.services import external_calendars
from app.services.property_tree import CALENDAR_COLORS

router = APIRouter(prefix="/calendars", tags=["calendar"])

Scope = Literal["personal", "shared"]

#: Per person, and for the shared ones together. Every calendar is fetched when
#: a dashboard opens.
MAX_PER_SCOPE = 10


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("name", check_fields=False)
    @classmethod
    def _name(cls, value: Optional[str]) -> str:
        if not (value or "").strip():
            raise ValueError("Give the calendar a name.")
        return value.strip()  # type: ignore[union-attr]

    @field_validator("color", check_fields=False)
    @classmethod
    def _color(cls, value: Optional[str]) -> str:
        if value not in CALENDAR_COLORS:
            raise ValueError(f"Choose one of: {', '.join(CALENDAR_COLORS)}.")
        return value


class CalendarIn(_Fields):
    scope: Scope
    #: Shared only. None = for every company.
    tenant_id: Optional[int] = None
    name: str = Field(max_length=60)
    color: str = "violet"
    url: str = Field(max_length=2000)


class CalendarPatch(_Fields):
    """Only what is sent changes. `tenant_id: null` means every company."""
    tenant_id: Optional[int] = None
    name: Optional[str] = Field(default=None, max_length=60)
    color: Optional[str] = None
    active: bool = True
    url: Optional[str] = Field(default=None, max_length=2000)


class CalendarOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    scope: Scope
    tenant_id: Optional[int]
    name: str
    color: str
    active: bool
    #: Why it cannot be read at the moment. None = it can, or it is off.
    error: Optional[str]


async def _encrypted(url: Optional[str]) -> str:
    try:
        return encrypt_calendar_url(await external_calendars.check_address(url or ""))
    except external_calendars.CalendarAddressError as exc:
        raise HTTPException(422, str(exc))


async def _out(row: ExternalCalendar) -> CalendarOut:
    return CalendarOut(
        id=row.id, scope="shared" if row.owner_user_id is None else "personal",
        tenant_id=row.tenant_id, name=row.name, color=row.color, active=row.active,
        error=await external_calendars.check(row) if row.active else None,
    )


def _require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(403, "Only an admin can change shared calendars.")


async def _editable(
    session: AsyncSession, calendar_id: int, user: User, perms: Permissions
) -> ExternalCalendar:
    row = (await session.exec(
        select(ExternalCalendar).where(
            ExternalCalendar.id == calendar_id, external_calendars.visible(user, perms)
        )
    )).first()
    if row is None:
        # The same answer for "somebody else's" as for "does not exist".
        raise HTTPException(404, "Calendar not found")
    if row.owner_user_id is None:
        _require_admin(user)
    return row


@router.get("", response_model=list[CalendarOut])
async def list_calendars(
    scope: Scope = Query(),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    owner = ExternalCalendar.owner_user_id
    rows = (await session.exec(
        select(ExternalCalendar)
        .where(
            external_calendars.visible(user, perms),
            owner.is_(None) if scope == "shared" else owner.is_not(None),  # type: ignore[union-attr]
        )
        .order_by(ExternalCalendar.name, ExternalCalendar.id)
    )).all()
    return list(await asyncio.gather(*(_out(r) for r in rows)))


@router.post("", response_model=CalendarOut, status_code=201)
async def add_calendar(
    body: CalendarIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    if body.scope == "shared":
        _require_admin(user)
        assert_tenant_allowed_or_global(body.tenant_id, perms)
        owner_id = None
    else:
        if body.tenant_id is not None:
            raise HTTPException(422, "A personal calendar belongs to no company.")
        owner_id = user.id
    url_enc = await _encrypted(body.url)
    count = (await session.exec(
        select(func.count()).select_from(ExternalCalendar)
        .where(ExternalCalendar.owner_user_id == owner_id)
    )).one()
    if count >= MAX_PER_SCOPE:
        raise HTTPException(422, f"At most {MAX_PER_SCOPE} calendars. Remove one first.")
    row = ExternalCalendar(
        owner_user_id=owner_id, tenant_id=body.tenant_id, name=body.name,
        color=body.color, url_enc=url_enc,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _out(row)


@router.patch("/{calendar_id}", response_model=CalendarOut)
async def change_calendar(
    calendar_id: int,
    body: CalendarPatch,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    row = await _editable(session, calendar_id, user, perms)
    sent = body.model_dump(exclude_unset=True)
    if "tenant_id" in sent:
        if row.owner_user_id is not None:
            raise HTTPException(422, "A personal calendar belongs to no company.")
        assert_tenant_allowed_or_global(sent["tenant_id"], perms)
    if "url" in sent:
        sent["url_enc"] = await _encrypted(sent.pop("url"))
    for key, value in sent.items():
        setattr(row, key, value)
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    # Saving is also "try again now" for a calendar that just failed.
    external_calendars.clear_cache(row.id)
    return await _out(row)


@router.delete("/{calendar_id}", status_code=204)
async def remove_calendar(
    calendar_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    row = await _editable(session, calendar_id, user, perms)
    await session.delete(row)
    await session.commit()
    external_calendars.clear_cache(calendar_id)
