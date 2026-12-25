"""
Online indemnity and guest-site links per booking (GS-1).

Routes:
  GET   /indemnities                      review list (default: what needs a human)
  POST  /indemnities/scan                 read new submission mails now
  PATCH /indemnities/{id}                 assign a booking by hand, or release
  GET   /bookings/{booking_id}/guest-site language, the three links, indemnity state
  GET   /indemnity/settings               is the online indemnity switched on? (GS-IND-OFF)

Reading a list or a booking first runs `indemnity.ingest_pending` — the lazy,
no-scheduler pattern (see services/indemnity.py). Cross-tenant like rentals,
filtered to the companies the caller holds; the router sits behind the rentals
module.
"""
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.api.v1.properties import GuestLinksOut
from app.core.database import get_session
from app.core.timezone import business_today
from app.models.booking import Booking
from app.models.indemnity import IndemnitySubmission
from app.models.person import Person
from app.models.property import Property
from app.models.user import User
from app.services import guest_site, indemnity

router = APIRouter(tags=["indemnity"])

REVIEW_STATUSES = ("ambiguous", "unmatched", "unreadable")


class BookingRefOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_name: Optional[str]
    guest_name: Optional[str]
    check_in: date
    check_out: date
    status: str


class IndemnityOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    mail_id: Optional[int]
    status: str
    error: Optional[str]
    matched_manually: bool
    text_version: Optional[str]
    text_language: Optional[str]
    unit_slug: Optional[str]
    property_id: Optional[int]
    property_name: Optional[str]
    arrival: Optional[date]
    departure: Optional[date]
    guest_name: Optional[str]
    guest_email: Optional[str]
    guest_phone: Optional[str]
    adults: Optional[int]
    children: Optional[int]
    other_adults: Optional[str]
    indemnity_accepted: bool
    privacy_accepted: bool
    signature: Optional[str]
    submitted_at: Optional[datetime]
    #: Set once the 3-year retention blanked the personal fields.
    anonymized_at: Optional[datetime] = None
    person_id: Optional[int]
    booking: Optional[BookingRefOut]
    candidates: list[BookingRefOut]


class IndemnityAssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: None = hand it back to the automatic matcher.
    booking_id: Optional[int]


class GuestSiteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    #: 'en' | 'de' — from the linked CRM person, English without one.
    language: str
    language_source: str                      # "crm_person" | "default"
    guest_slug: Optional[str]
    links: Optional[GuestLinksOut]
    #: The matched submission, newest first-wins; None = nothing on file.
    indemnity: Optional[IndemnityOut]
    #: True from 3 days before arrival while nothing is on file — the moment
    #: the bell starts asking and the reminder button is offered.
    reminder_due: bool
    #: Submissions for this unit around this arrival that still need a human.
    open_reviews: int
    #: GS-IND-OFF: the installation switch. Off = the card offers no online
    #: indemnity link and no "no indemnity yet"; a matched one still shows.
    indemnity_online: bool


async def _booking_refs(
    session: AsyncSession, ids: list[int]
) -> dict[int, BookingRefOut]:
    if not ids:
        return {}
    rows = (await session.exec(
        select(Booking, Property.name)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(Booking.id.in_(ids))  # type: ignore[union-attr]
    )).all()
    return {
        b.id: BookingRefOut(
            id=b.id, property_name=name, guest_name=b.guest_name,
            check_in=b.check_in, check_out=b.check_out, status=b.status,
        )
        for b, name in rows
    }


async def _outs(
    session: AsyncSession, rows: list[IndemnitySubmission]
) -> list[IndemnityOut]:
    booking_ids = {r.booking_id for r in rows if r.booking_id}
    for r in rows:
        booking_ids.update(r.candidate_booking_ids or [])
    refs = await _booking_refs(session, list(booking_ids))
    prop_ids = {r.property_id for r in rows if r.property_id}
    names = {
        p.id: p.name for p in (await session.exec(
            select(Property).where(Property.id.in_(prop_ids))  # type: ignore[union-attr]
        )).all()
    } if prop_ids else {}
    return [
        IndemnityOut(
            **r.model_dump(exclude={
                "booking_id", "candidate_booking_ids", "created_at", "updated_at",
                "ip_address",
            }),
            property_name=names.get(r.property_id) if r.property_id else None,
            booking=refs.get(r.booking_id) if r.booking_id else None,
            candidates=[refs[i] for i in (r.candidate_booking_ids or []) if i in refs],
        )
        for r in rows
    ]


@router.get("/indemnities", response_model=list[IndemnityOut])
async def list_indemnities(
    status: str = Query(default="review", description="review | all | " + " | ".join(
        ["matched", "ambiguous", "unmatched", "test", "unreadable"]
    )),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await indemnity.ingest_pending(session)
    query = select(IndemnitySubmission).where(tenant_scope(IndemnitySubmission, perms))
    if status == "review":
        query = query.where(IndemnitySubmission.status.in_(REVIEW_STATUSES))  # type: ignore[attr-defined]
    elif status != "all":
        query = query.where(IndemnitySubmission.status == status)
    rows = (await session.exec(
        query.order_by(IndemnitySubmission.submitted_at.desc().nulls_last(),  # type: ignore[union-attr]
                       IndemnitySubmission.id.desc())  # type: ignore[union-attr]
    )).all()
    return await _outs(session, list(rows))


class IndemnitySettingsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The effective value (row, else environment), not the raw row: a screen
    #: that read `GET /settings` would show "off" for an installation whose
    #: environment says on and that has no row yet.
    online: bool


@router.get("/indemnity/settings", response_model=IndemnitySettingsOut)
async def indemnity_settings(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """GS-IND-OFF: whether guests confirm the indemnity online. Read by every
    screen that would otherwise offer the online form; changed in Settings ->
    Instance through the generic settings writer."""
    return IndemnitySettingsOut(online=await indemnity.online(session))


@router.post("/indemnities/scan")
async def scan_indemnities(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Same pass the list runs on read; for "I just saw the mail come in"."""
    return await indemnity.ingest_pending(session)


@router.patch("/indemnities/{submission_id}", response_model=IndemnityOut)
async def assign_indemnity(
    submission_id: int,
    body: IndemnityAssignIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    sub = await session.get(IndemnitySubmission, submission_id)
    if not sub:
        raise HTTPException(404, "Submission not found")
    assert_tenant_allowed(sub.tenant_id, perms)
    if sub.status in ("test", "unreadable"):
        raise HTTPException(422, f"A {sub.status} submission cannot be linked to a stay")
    booking = None
    if body.booking_id is not None:
        booking = await session.get(Booking, body.booking_id)
        prop = await session.get(Property, booking.property_id) if booking else None
        if not booking or not prop:
            raise HTTPException(404, "Booking not found")
        assert_tenant_allowed(prop.tenant_id, perms)
        if booking.status not in ("confirmed", "completed"):
            raise HTTPException(422, f"Cannot link to a {booking.status} booking")
    await indemnity.assign_booking(session, sub, booking)
    await session.commit()
    await session.refresh(sub)
    return (await _outs(session, [sub]))[0]


def _booking_links(
    slug: Optional[str], language: str, booking: Booking, person: Optional[Person], done: bool,
    base: str,
) -> Optional[GuestLinksOut]:
    links = guest_site.links_for(slug, language, base=base)
    if links is None:
        return None
    first = guest_site.first_name_of(booking.guest_name, person)
    links = guest_site.for_booking(links, booking.check_in, booking.check_out, first, done)
    return GuestLinksOut(language=language, guest_folder=links.guest_folder, indemnity=links.indemnity)


@router.get("/bookings/{booking_id}/guest-site", response_model=GuestSiteOut)
async def booking_guest_site(
    booking_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await session.get(Booking, booking_id)
    prop = await session.get(Property, booking.property_id) if booking else None
    if not booking or not prop:
        raise HTTPException(404, "Booking not found")
    assert_tenant_allowed(prop.tenant_id, perms)

    await indemnity.ingest_pending(session)
    booking = await session.get(Booking, booking_id)   # matching may have filled it

    person = await session.get(Person, booking.crm_person_id) if booking.crm_person_id else None
    language = guest_site.guest_language(person)
    confirmed = (await indemnity.confirmed_for_bookings(session, [booking_id])).get(booking_id)

    online = await indemnity.online(session)
    today = business_today()
    reminder_due = (
        online
        and confirmed is None
        and booking.status == "confirmed"
        and today >= booking.check_in - timedelta(days=indemnity.REMINDER_DAYS_BEFORE)
        and today <= booking.check_in
    )
    lo = booking.check_in - timedelta(days=indemnity.ARRIVAL_TOLERANCE_DAYS)
    hi = booking.check_in + timedelta(days=indemnity.ARRIVAL_TOLERANCE_DAYS)
    open_reviews = len((await session.exec(
        select(IndemnitySubmission.id).where(
            IndemnitySubmission.property_id == booking.property_id,
            IndemnitySubmission.status.in_(["ambiguous", "unmatched"]),  # type: ignore[attr-defined]
            IndemnitySubmission.arrival >= lo,
            IndemnitySubmission.arrival <= hi,
        )
    )).all())

    return GuestSiteOut(
        booking_id=booking_id,
        language=language,
        language_source="crm_person" if person is not None else "default",
        guest_slug=prop.guest_slug,
        # GS-2: the links as this stay's mails carry them (indemnity prefilled,
        # folder marked once confirmed), so a copy into WhatsApp matches.
        links=_booking_links(
            prop.guest_slug, language, booking, person, confirmed is not None,
            await guest_site.base_url(session),
        ),
        indemnity=(await _outs(session, [confirmed]))[0] if confirmed else None,
        reminder_due=reminder_due,
        open_reviews=open_reviews,
        indemnity_online=online,
    )
