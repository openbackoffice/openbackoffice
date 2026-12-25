"""The housekeeping page of a stay — UNAUTHENTICATED routes (HK-1).

Whoever cleans scans the QR on the week sheet (or on the booking page) and
lands on `/hk/{token}`, which reads and ticks through these two endpoints.
THE TOKEN IS THE IDENTITY; see `services/housekeeping_links.py` for how it is
made and why it expires three days after check-out.

Threat model, next to its neighbours: the pay page lets a guest start a
payment, the receipt page reads a document. This page WRITES, but only the
one thing a cleaner does anyway — tick an item of this stay, or untick one
that was ticked through a link. An item an ERP user ticked stays ticked here
(their tick is the record; the link cannot erase it). Nothing else is on the
response: no guest name or contact, no amounts, no ids beyond the items'.

Behind the rentals module switch like the pay page; per-IP rate limit like
every public surface. Mounted under `/housekeeping`, not `/public`, because
Caddy closes `/api/v1/public/*` to the internet (SEC-E-03) and this page is
meant to work on mobile data.
"""
from datetime import date, datetime, time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.booking import DEFAULT_ARRIVAL_TIME, DEFAULT_DEPARTURE_TIME, Booking
from app.models.checklist import ChecklistItem
from app.models.inventory import PropertyInventoryItem
from app.models.property import Property
from app.models.user import User
from app.services import booking_bitcoin, housekeeping_links

router = APIRouter(prefix="/housekeeping", tags=["housekeeping-public"])

# A cleaner ticks a dozen items in a few minutes, and two people on the same
# farm wifi share an address. Roomy, but a bound.
rate_limit = FixedWindowRateLimiter(
    max_requests=120,
    window_seconds=60,
    message="Too many requests — please wait a minute and try again",
)

_NOT_FOUND = "This housekeeping link is not valid any more"


class HkItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    kind: str
    group_name: Optional[str]
    due_date: Optional[date]
    done: bool
    done_by: Optional[str]
    #: False for a tick an ERP user made — the link may not undo it.
    can_untick: bool


class HkInventoryLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: str
    name: str
    quantity: Optional[str]


class HkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_name: str
    check_in: date
    check_out: date
    nights: int
    #: HK-1b: agreed times, or the house rule when *_set is false.
    arrival_time: time
    arrival_time_set: bool
    departure_time: time
    departure_time_set: bool
    guests_count: Optional[int]
    valid_until: date
    items: list[HkItemOut]
    inventory: list[HkInventoryLine]


class HkTickIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    done: bool
    #: Who ticked it — typed once on the phone and remembered there.
    name: str = PydField(min_length=1, max_length=60)


async def _resolve(session: AsyncSession, token: str) -> tuple[Booking, Property]:
    booking_id = housekeeping_links.booking_id_of(token)
    booking = await session.get(Booking, booking_id) if booking_id else None
    if not booking or not housekeeping_links.usable(booking, booking_bitcoin.local_today()):
        raise HTTPException(404, _NOT_FOUND)
    prop = await session.get(Property, booking.property_id)
    if not prop:
        raise HTTPException(404, _NOT_FOUND)
    return booking, prop


async def _out(session: AsyncSession, booking: Booking, prop: Property) -> HkOut:
    items = (await session.exec(
        select(ChecklistItem)
        .where(ChecklistItem.booking_id == booking.id)
        .order_by(ChecklistItem.due_date, ChecklistItem.sort_order, ChecklistItem.id)
    )).all()
    user_ids = {i.completed_by_user_id for i in items if i.completed_by_user_id}
    names: dict[int, str] = {}
    if user_ids:
        users = (await session.exec(select(User).where(User.id.in_(user_ids)))).all()  # type: ignore[attr-defined]
        # First name only: the cleaner needs "a colleague did it", not an account.
        names = {u.id: (u.name or "").split(" ")[0] or "Office" for u in users}
    inventory = (await session.exec(
        select(PropertyInventoryItem)
        .where(PropertyInventoryItem.property_id == prop.id)
        .order_by(PropertyInventoryItem.sort_order, PropertyInventoryItem.id)
    )).all()
    return HkOut(
        unit_name=prop.name,
        check_in=booking.check_in,
        check_out=booking.check_out,
        nights=(booking.check_out - booking.check_in).days,
        arrival_time=booking.arrival_time or DEFAULT_ARRIVAL_TIME,
        arrival_time_set=booking.arrival_time is not None,
        departure_time=booking.departure_time or DEFAULT_DEPARTURE_TIME,
        departure_time_set=booking.departure_time is not None,
        guests_count=booking.guests_count,
        valid_until=housekeeping_links.valid_until(booking),
        items=[
            HkItemOut(
                id=i.id, title=i.title, kind=i.kind, group_name=i.group_name,
                due_date=i.due_date, done=i.completed_at is not None,
                done_by=(
                    names.get(i.completed_by_user_id) if i.completed_by_user_id
                    else i.completed_by_name
                ),
                can_untick=i.completed_by_user_id is None,
            )
            for i in items
        ],
        inventory=[
            HkInventoryLine(section=r.section, name=r.name, quantity=r.quantity)
            for r in inventory
        ],
    )


@router.get("/{token}", response_model=HkOut, dependencies=[Depends(rate_limit)])
async def housekeeping_page(token: str, session: AsyncSession = Depends(get_session)):
    """First open attaches the housekeeping list when the stay has none yet
    (scope sync 2026-10-16). Idempotent: the second open finds the items and
    writes nothing."""
    booking, prop = await _resolve(session, token)
    if await housekeeping_links.ensure_list(session, booking):
        await session.commit()
    return await _out(session, booking, prop)


@router.post("/{token}/items/{item_id}", response_model=HkOut, dependencies=[Depends(rate_limit)])
async def tick_item(
    token: str,
    item_id: int,
    body: HkTickIn,
    session: AsyncSession = Depends(get_session),
):
    booking, prop = await _resolve(session, token)
    item = await session.get(ChecklistItem, item_id)
    # The item must belong to THIS stay — the token is a key to one stay's
    # list, not to every item id one can count up to.
    if not item or item.booking_id != booking.id:
        raise HTTPException(404, "Item not found")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Please enter your name")
    if body.done and item.completed_at is None:
        item.completed_at = datetime.utcnow()
        item.completed_by_user_id = None
        item.completed_by_name = name
    elif not body.done and item.completed_at is not None:
        if item.completed_by_user_id is not None:
            raise HTTPException(409, "The office ticked this one; ask them to reopen it")
        item.completed_at = None
        item.completed_by_name = None
    session.add(item)
    await session.commit()
    return await _out(session, booking, prop)
