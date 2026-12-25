from datetime import date, datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.user import User
from app.api.v1.deps import Permissions, current_user, user_permissions
from app.services.calendar_aggregator import get_aggregated_calendar

router = APIRouter(prefix="/calendar", tags=["calendar"])


class CalendarEntryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: str
    entry_date: date
    time: Optional[str]
    title: str
    subtitle: Optional[str]
    link: Optional[str]
    done: bool
    #: A colour token: a booking's unit (GS-2), an external entry's calendar.
    color: Optional[str] = None
    #: CAL-BARS-1: last day a multi-day entry covers (inclusive); None = one day.
    end_date: Optional[date] = None
    #: The bar starts/ends at mid-day (bookings: afternoon arrival, morning departure).
    start_half: bool = False
    end_half: bool = False
    #: What a bar belongs to (`property-<id>`, `employee-<id>`), for stable lanes.
    group_key: Optional[str] = None
    #: `external` entries only: the subscribed calendar's name.
    calendar_name: Optional[str] = None


class SubscribedCalendarOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    color: str
    #: True = it could not be read; its events may be missing or a day old.
    failing: bool


class CalendarOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[CalendarEntryOut]
    #: The subscribed calendars this caller sees, for the colour key.
    calendars: list[SubscribedCalendarOut]


@router.get("", response_model=CalendarOut)
async def get_calendar(
    days: int = Query(default=30, ge=1, le=90),
    start: Optional[date] = Query(default=None, description="explicit range start (used with end)"),
    end: Optional[date] = Query(default=None, description="explicit range end (used with start)"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Two modes: a rolling window (`days` from today, used by the cockpit
    # summary) or an explicit [start, end] range (used by the calendar page's
    # month/week navigation). The 62-day cap covers a 6-week month grid.
    if start is not None or end is not None:
        if start is None or end is None:
            raise HTTPException(400, "start and end must be provided together")
        if end < start:
            raise HTTPException(400, "end must be on or after start")
        if (end - start).days > 62:
            raise HTTPException(400, "range too large (max 62 days)")
        range_start, range_end = start, end
    else:
        range_start = datetime.utcnow().date()
        range_end = range_start + timedelta(days=days)
    entries, feeds = await get_aggregated_calendar(
        session, user, perms, range_start, range_end
    )
    return CalendarOut(
        entries=[
            CalendarEntryOut(
                id=e.id, type=e.type, entry_date=e.entry_date, time=e.time,
                title=e.title, subtitle=e.subtitle, link=e.link, done=e.done, color=e.color,
                end_date=e.end_date, start_half=e.start_half, end_half=e.end_half,
                group_key=e.group_key, calendar_name=e.calendar_name,
            )
            for e in entries
        ],
        calendars=[
            SubscribedCalendarOut(
                id=f.calendar.id, name=f.calendar.name, color=f.calendar.color,
                failing=f.error is not None,
            )
            for f in feeds
        ],
    )
