"""The housekeeping plan — signed in, read-only (HK-2, 2026-12-25).

the operator: "ziel wäre, dass die den booking kalender und week sheets sehen können,
mit den booking notes, aber ohne finance, ohne den leuten mails schicken zu
können". Neither level of the Rentals key fits: "manage" sends guest mail, and
"view" still reads booking values, payments, the return per unit and every
guest's phone and address. So this is a key of its own (`housekeeping`) with ONE
route behind it, and the narrowness is in the response model:

  * what a cleaner plans by: unit, dates, times, guest name and count, beds,
    notes, and the link to the stay's checklist (HK-1)
  * NOT here, and therefore not in the network tab either: any amount, phone,
    email, chat link, booking channel or platform number

Whoever adds a field here hands it to everybody who cleans. The router has no
write route, so the level a user holds makes no difference: "manage" on this key
can do nothing "view" cannot. `test_hk2_housekeeping_plan.py` pins both.

Its own prefix rather than `/housekeeping`, because that one belongs to the
page WITHOUT a login, whose `/{token}` would swallow any path beside it.

Cross-tenant like the rest of rentals, and like there only across the companies
the caller holds.
"""
from datetime import date, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, user_permissions
from app.core.database import get_session
from app.core.permissions import tenant_scope
from app.models.booking import DEFAULT_ARRIVAL_TIME, DEFAULT_DEPARTURE_TIME, Booking
from app.models.property import Property
from app.services import booking_bitcoin, housekeeping_links, nightsbridge_mail, property_tree

router = APIRouter(prefix="/housekeeping-plan", tags=["housekeeping"])

#: The month view shows six weeks plus a day on either side; a bit over three
#: months is room to spare and still a bound.
MAX_WINDOW_DAYS = 100


class PlanUnitOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    calendar_color: str


class PlanStayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    property_name: str
    #: confirmed | completed | blocked. A cancelled stay is not in the plan.
    status: str
    guest_name: Optional[str]
    guests_count: Optional[int]
    check_in: date
    check_out: date
    nights: int
    #: The agreed time, or None: then the house rule in *_effective applies.
    arrival_time: Optional[time]
    arrival_time_effective: time
    departure_time: Optional[time]
    departure_time_effective: time
    bed_can_be_split: bool
    bed_setup: Optional[str]
    notes: Optional[str]
    #: The stay's checklist (HK-1); None once the link has expired, and for a
    #: blocked period, which has none.
    checklist_url: Optional[str]


class HousekeepingPlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date            # inclusive
    units: list[PlanUnitOut]
    stays: list[PlanStayOut]


@router.get("", response_model=HousekeepingPlanOut)
async def housekeeping_plan(
    start: Optional[date] = Query(default=None, description="First day; default: this week's Monday"),
    end: Optional[date] = Query(default=None, description="Last day, inclusive; default: six days after start"),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Every stay that touches the window, INCLUDING one that leaves on its
    first day: a Monday check-out is Monday's cleaning (the week-sheet rule)."""
    today = booking_bitcoin.local_today()
    first = start or (today - timedelta(days=today.weekday()))
    last = end or (first + timedelta(days=6))
    if last < first:
        raise HTTPException(422, "end must not be before start")
    if (last - first).days > MAX_WINDOW_DAYS:
        raise HTTPException(422, f"The window is limited to {MAX_WINDOW_DAYS} days")

    props = (await session.exec(
        select(Property).where(tenant_scope(Property, perms)).order_by(Property.name)
    )).all()
    roots, children = await property_tree.load_roots_and_children(session, props)
    rows = (await session.exec(
        select(Booking, Property)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(tenant_scope(Property, perms))
        .where(Booking.status.in_(["confirmed", "completed", "blocked"]))  # type: ignore[attr-defined]
        .where(Booking.check_in <= last, Booking.check_out >= first)
        .order_by(Booking.check_in, Property.name, Booking.id)
    )).all()
    booked = {b.property_id for b, _ in rows}
    return HousekeepingPlanOut(
        start=first,
        end=last,
        # Bookable units only (a building holds units, it is not cleaned as one);
        # a deactivated unit stays while a stay on it is in the window.
        units=[
            PlanUnitOut(
                id=p.id, name=p.name,
                calendar_color=property_tree.calendar_color(p, roots.get(p.parent_id)),
            )
            for p in props
            if p.id in booked or (p.is_active and not children.get(p.id))
        ],
        stays=[_stay_out(b, p, today) for b, p in rows],
    )


def _stay_out(booking: Booking, prop: Property, today: date) -> PlanStayOut:
    return PlanStayOut(
        id=booking.id,
        property_id=prop.id,
        property_name=prop.name,
        status=booking.status,
        guest_name=booking.guest_name,
        guests_count=booking.guests_count,
        check_in=booking.check_in,
        check_out=booking.check_out,
        nights=(booking.check_out - booking.check_in).days,
        arrival_time=booking.arrival_time,
        arrival_time_effective=booking.arrival_time or DEFAULT_ARRIVAL_TIME,
        departure_time=booking.departure_time,
        departure_time_effective=booking.departure_time or DEFAULT_DEPARTURE_TIME,
        bed_can_be_split=prop.bed_can_be_split,
        bed_setup=booking.bed_setup,
        notes=nightsbridge_mail.without_import_note(booking.notes),
        checklist_url=(
            housekeeping_links.public_url(booking.id)
            if housekeeping_links.usable(booking, today) else None
        ),
    )
