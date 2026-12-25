"""
Bookings: manual capture (the only path to real guest details — feeds carry
none) plus whatever the iCal sync maintains. Cross-tenant like properties.

Overlap policy: WARN, never block (peak-season precedent) — a double booking
across two platforms is exactly what the team must SEE. The warning is
computed on create/update/detail responses, never persisted.

Status transitions kept deliberately loose (3 trusted users): PUT switches
confirmed ↔ blocked ↔ completed; cancelling goes through POST /cancel so the
cleanups (open checklist items, derived utility costs) always run; DELETE is
admin-only for capture mistakes and refuses while manual ledger entries
reference the booking.
"""
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    admin_user,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.booking import (
    BED_SETUPS, BOOKING_CHANNEL_SUGGESTIONS, DEFAULT_ARRIVAL_TIME, DEFAULT_DEPARTURE_TIME, Booking,
)
from app.models.checklist import ChecklistItem, ChecklistTemplate
from app.models.guest_message import GuestMessageSend
from app.models.property import Property
from app.models.property_ledger import PropertyLedgerEntry
from app.models.user import User
from app.services import (
    booking_bitcoin, booking_checklists, guest_crm, housekeeping_links, indemnity, mail_crm_link,
    phone_links, property_finance, property_tree, rental_followups, rental_payments,
)
from app.api.v1.properties import ChecklistItemOut, checklist_items_out

router = APIRouter(prefix="/bookings", tags=["bookings"])

CREATE_STATUSES = ["confirmed", "blocked"]
UPDATE_STATUSES = ["confirmed", "blocked", "completed"]


# ── Schemas ──────────────────────────────────────────────────────

class BookingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_id: int
    check_in: date
    check_out: date
    # HK-1b: agreed times; None = the house rule (15:00 in, 10:00 out).
    arrival_time: Optional[time] = None
    departure_time: Optional[time] = None
    # confirmed = a stay (gets checklists); blocked = own maintenance/personal
    # block. Imported sources exist only via the sync endpoint.
    status: str = "confirmed"
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    guest_phone: Optional[str] = None
    guests_count: Optional[int] = PydField(default=None, ge=1)
    channel: Optional[str] = None            # free text, see BOOKING_CHANNEL_SUGGESTIONS
    guest_chat_url: Optional[str] = None
    platform_ref: Optional[str] = None
    # RENT-FIN-0: Booking.com reservation no. / Airbnb code (Booking.channel_ref).
    channel_ref: Optional[str] = PydField(default=None, max_length=40)
    notes: Optional[str] = None
    # What the guest pays for the stay — derives an auto income ledger entry.
    booking_value: Optional[Decimal] = PydField(default=None, ge=0)
    # RENT-FIN-1: who takes the money (rental_payment.COLLECTIONS) and, for
    # own_invoice, the Finance invoice. What was paid is no longer typed here:
    # it is the payment rows (`amount_prepaid` was retired, see BookingOut).
    collection: Optional[str] = None
    invoice_id: Optional[int] = None
    electricity_meter_start: Optional[Decimal] = PydField(default=None, ge=0)
    electricity_meter_end: Optional[Decimal] = PydField(default=None, ge=0)
    # RENT-FIN-3: the guest's answer to the bed question (BED_SETUPS; None =
    # not answered) and the off switch for the automatic studio mail and the
    # payment follow-ups.
    bed_setup: Optional[str] = None
    auto_followups_off: bool = False


class BookingUpdate(BaseModel):
    """Partial update (exclude_unset) — the everyday case is typing in one
    meter reading or the guest's email after the fact."""
    model_config = ConfigDict(extra="forbid")
    check_in: Optional[date] = None
    check_out: Optional[date] = None
    arrival_time: Optional[time] = None
    departure_time: Optional[time] = None
    status: Optional[str] = None
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    guest_phone: Optional[str] = None
    guests_count: Optional[int] = PydField(default=None, ge=1)
    channel: Optional[str] = None
    guest_chat_url: Optional[str] = None
    platform_ref: Optional[str] = None
    # RENT-FIN-0: Booking.com reservation no. / Airbnb code (Booking.channel_ref).
    channel_ref: Optional[str] = PydField(default=None, max_length=40)
    notes: Optional[str] = None
    booking_value: Optional[Decimal] = PydField(default=None, ge=0)
    # RENT-FIN-1: who takes the money (rental_payment.COLLECTIONS) and, for
    # own_invoice, the Finance invoice. What was paid is no longer typed here:
    # it is the payment rows (`amount_prepaid` was retired, see BookingOut).
    collection: Optional[str] = None
    invoice_id: Optional[int] = None
    electricity_meter_start: Optional[Decimal] = PydField(default=None, ge=0)
    electricity_meter_end: Optional[Decimal] = PydField(default=None, ge=0)
    # RENT-FIN-3: "" or None clears the answer; the switch cannot be null.
    bed_setup: Optional[str] = None
    auto_followups_off: Optional[bool] = None


class BookingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    property_name: Optional[str] = None
    guest_name: Optional[str]
    guest_email: Optional[str]
    guest_phone: Optional[str]
    guests_count: Optional[int]
    check_in: date
    check_out: date
    arrival_time: Optional[time] = None
    departure_time: Optional[time] = None
    #: HK-1b: what to show - the agreed time or the house rule.
    arrival_time_effective: time = DEFAULT_ARRIVAL_TIME
    departure_time_effective: time = DEFAULT_DEPARTURE_TIME
    nights: int
    source: str
    status: str
    channel: Optional[str]
    guest_chat_url: Optional[str]
    platform_ref: Optional[str]
    channel_ref: Optional[str] = None
    ical_uid: Optional[str]
    ical_summary: Optional[str]
    booking_value: Optional[Decimal]
    #: DERIVED since RENT-FIN-1: what the guest paid outside BTCPay, from the
    #: payment rows (rental_payments.paid_by_guest). Read-only; GS-BTC and
    #: older clients keep reading it under its old name.
    amount_prepaid: Optional[Decimal]
    collection: Optional[str] = None
    invoice_id: Optional[int] = None
    electricity_meter_start: Optional[Decimal]
    electricity_meter_end: Optional[Decimal]
    notes: Optional[str]
    crm_person_id: Optional[int]
    # True once a human edited an imported booking — the sync then only follows
    # date moves and never touches status/summary or auto-cancels it.
    user_modified: bool
    # Session 9: guest-communication activation (off | full_series | custom).
    # The detail card loads full per-touchpoint status via /automation.
    automation_mode: str
    automation_touchpoints: list[str]
    cancelled_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    # Computed, never persisted: other confirmed/blocked bookings of the same
    # property sharing at least one night.
    overlap_warning: bool = False
    overlapping_booking_ids: list[int] = []
    # D70 (14-C): how THIS save matched the guest to a CRM person — "email" |
    # "phone" | "name" | "created", or None when nothing ran. Response-only:
    # the basis is a property of the save, not of the booking, so it is never
    # stored. The UI warns on "name", the one case that can silently merge two
    # same-named guests.
    guest_match_basis: Optional[str] = None
    # GS-1: when the guest's online indemnity was submitted, if one is matched
    # to this stay — the check-in view's "Indemnity confirmed" badge. Detail
    # (version, signature, who travels) via /bookings/{id}/guest-site.
    indemnity_confirmed_at: Optional[datetime] = None
    # GUEST-COMM-2: wa.me link built from guest_phone, or None when the number
    # is missing or written nationally (no country code). Computed, so a
    # corrected number is a corrected link on the next read.
    guest_whatsapp_url: Optional[str] = None
    # RENT-FIN-1: the payment status in words (list only; the booking page
    # loads the full picture from /bookings/{id}/payments).
    payment_status: Optional[str] = None
    payment_status_text: Optional[str] = None
    # RENT-FIN-3: the bed answer, the off switch, and whether the unit's bed
    # can be split at all (only then does the booking show the bed setup).
    bed_setup: Optional[str] = None
    auto_followups_off: bool = False
    bed_can_be_split: bool = False


# ── Helpers ──────────────────────────────────────────────────────

async def _require_booking(
    session: AsyncSession, booking_id: int, perms: Permissions
) -> Booking:
    """Central by-id gate for bookings — the company comes from the property the
    booking hangs off (bookings carry no tenant_id of their own)."""
    booking = await session.get(Booking, booking_id)
    if not booking:
        raise HTTPException(404, "Booking not found")
    prop = await session.get(Property, booking.property_id)
    if not prop:
        raise HTTPException(404, "Booking not found")
    assert_tenant_allowed(prop.tenant_id, perms)
    return booking


def _clean_guest_email(value: Optional[str]) -> Optional[str]:
    """Blank means none; anything else must look like an address. Refused here,
    with the value in the message, rather than by the mail server at send time,
    where it surfaced behind Cloudflare as a bare 502 (booking 44, 2026-10-11).
    A plain string detail on purpose: the booking forms show string details and
    replace Pydantic's error list with a generic sentence."""
    email = (value or "").strip()
    if not email:
        return None
    if not guest_crm.looks_like_email(email):
        raise HTTPException(
            422, f"Guest email \"{email}\" is not an email address (name@domain.tld)"
        )
    return email


def _clean_bed_setup(value: Optional[str]) -> Optional[str]:
    """RENT-FIN-3: blank means not answered; anything else one of BED_SETUPS."""
    setup = (value or "").strip().lower()
    if not setup:
        return None
    if setup not in BED_SETUPS:
        raise HTTPException(422, f"bed_setup must be one of: {', '.join(BED_SETUPS)}")
    return setup


def _clean_channel_ref(value: Optional[str]) -> Optional[str]:
    """Blank means none; inner spaces go ("5482 049 101" as copied from the
    extranet), because the relay address carries the number without them."""
    ref = re.sub(r"\s+", "", value or "")
    return ref or None


async def _check_collection(
    session: AsyncSession, tenant_id: int, collection: Optional[str], invoice_id: Optional[int],
) -> None:
    """RENT-FIN-1: a known collection, and an invoice of the booking's OWN
    company — an invoice id of the other company would make its payments
    count for this stay (the tenant axis, CLAUDE.md §4)."""
    from app.models.rental_payment import COLLECTIONS

    if collection is not None and collection not in COLLECTIONS:
        raise HTTPException(422, f"collection must be one of: {', '.join(COLLECTIONS)}")
    if invoice_id is not None and not await rental_payments.invoice_of_tenant(
        session, invoice_id, tenant_id
    ):
        raise HTTPException(422, "Invoice not found in this company")


def _validate_dates(check_in: date, check_out: date) -> None:
    if check_out <= check_in:
        raise HTTPException(422, "check_out must be after check_in (at least one night)")


def _validate_meters(booking: Booking) -> None:
    # PREPAID meters count DOWN (remaining credit): the end reading must not
    # exceed the start reading — guests rarely generate electricity.
    for start, end, label in (
        (booking.electricity_meter_start, booking.electricity_meter_end, "electricity"),
    ):
        if start is not None and end is not None and end > start:
            raise HTTPException(
                422,
                f"{label} end reading is above the start reading — prepaid meters "
                "count down (start = credit at check-in, end = credit at check-out)",
            )


async def _find_overlaps(
    session: AsyncSession, booking: Booking
) -> list[int]:
    """Same property, occupying statuses, sharing a night. check_out is
    exclusive, so back-to-back turnover is NOT an overlap."""
    rows = (await session.exec(
        select(Booking.id).where(
            Booking.property_id == booking.property_id,
            Booking.id != booking.id,
            Booking.status.in_(["confirmed", "blocked"]),  # type: ignore[attr-defined]
            Booking.check_in < booking.check_out,
            Booking.check_out > booking.check_in,
        )
    )).all()
    return list(rows)


async def _booking_out(
    session: AsyncSession, booking: Booking, *,
    with_overlaps: bool = False, property_name: Optional[str] = None,
    guest_match_basis: Optional[str] = None,
    indemnity_map: Optional[dict] = None,
) -> BookingOut:
    overlaps = await _find_overlaps(session, booking) if with_overlaps else []
    if indemnity_map is None:
        indemnity_map = await indemnity.confirmed_for_bookings(session, [booking.id])
    confirmed = indemnity_map.get(booking.id)
    unit = await session.get(Property, booking.property_id)
    return BookingOut(
        **booking.model_dump(exclude={"created_by_user_id", "amount_prepaid"}),
        amount_prepaid=await rental_payments.paid_by_guest(session, booking),
        property_name=property_name,
        nights=(booking.check_out - booking.check_in).days,
        overlap_warning=bool(overlaps),
        overlapping_booking_ids=overlaps,
        guest_match_basis=guest_match_basis,
        indemnity_confirmed_at=(
            (confirmed.submitted_at or confirmed.created_at) if confirmed else None
        ),
        guest_whatsapp_url=phone_links.whatsapp_url(booking.guest_phone),
        bed_can_be_split=bool(unit and unit.bed_can_be_split),
        arrival_time_effective=booking.arrival_time or DEFAULT_ARRIVAL_TIME,
        departure_time_effective=booking.departure_time or DEFAULT_DEPARTURE_TIME,
    )


# ── Routes ───────────────────────────────────────────────────────

@router.get("", response_model=list[BookingOut])
async def list_bookings(
    property_id: Optional[int] = Query(default=None),
    status: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Cross-tenant like the whole rentals module, but only across the companies
    # the caller holds (Session 12) — the join already has Property in scope.
    query = (
        select(Booking, Property.name)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(tenant_scope(Property, perms))
    )
    if property_id is not None:
        query = query.where(Booking.property_id == property_id)
    if status:
        query = query.where(Booking.status == status)
    if source:
        query = query.where(Booking.source == source)
    # Window semantics: a booking touches [date_from, date_to] when it occupies
    # at least one night inside it (check_out exclusive).
    if date_from:
        query = query.where(Booking.check_out > date_from)
    if date_to:
        query = query.where(Booking.check_in <= date_to)
    rows = (await session.exec(query.order_by(Booking.check_in.desc(), Booking.id.desc()))).all()  # type: ignore[attr-defined]
    confirmed = await indemnity.confirmed_for_bookings(session, [b.id for b, _ in rows])
    today = booking_bitcoin.local_today()
    out = []
    for b, prop_name in rows:
        item = await _booking_out(session, b, property_name=prop_name, indemnity_map=confirmed)
        if b.status != "blocked":
            money = await rental_payments.money_for(session, b, today)
            item.payment_status, item.payment_status_text = money.status, money.status_text
        out.append(item)
    return out


@router.post("", response_model=BookingOut, status_code=201)
async def create_booking(
    body: BookingIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await session.get(Property, body.property_id)
    if not prop:
        raise HTTPException(404, "Property not found")
    assert_tenant_allowed(prop.tenant_id, perms)
    if not prop.is_active:
        raise HTTPException(400, "Property is deactivated — reactivate it first")
    # A building is a container and is never booked; bookable is whatever has no
    # children (Session RS, A.5).
    if await property_tree.has_children(session, prop.id):
        raise HTTPException(
            422, "This building has units — book the unit, not the building"
        )
    if body.status not in CREATE_STATUSES:
        raise HTTPException(422, f"status must be one of: {', '.join(CREATE_STATUSES)}")
    _validate_dates(body.check_in, body.check_out)
    body.guest_email = _clean_guest_email(body.guest_email)
    body.channel_ref = _clean_channel_ref(body.channel_ref)
    body.bed_setup = _clean_bed_setup(body.bed_setup)
    await _check_collection(session, prop.tenant_id, body.collection, body.invoice_id)

    booking = Booking(
        **body.model_dump(),
        source="manual",
        created_by_user_id=user.id,
    )
    _validate_meters(booking)
    session.add(booking)
    await session.flush()

    # GS-1 review round (the operator, 2026-10-08): no checklist is attached
    # automatically any more — "bei Checklist hat es je Gast eine ellenlange
    # Liste. Ist eher kontraproduktiv, dann wird das nie genutzt." The lists
    # live under Rentals and are attached to a stay by hand when wanted.
    _, match_basis = await guest_crm.ensure_guest_person(session, booking, prop, user.id)
    await property_finance.recalc_derived_entries(session, booking, prop)
    # RENT-FIN-0: the guest's Booking.com messages may already be in the inbox.
    if booking.channel_ref:
        await mail_crm_link.link_relay_mails(session, [booking.channel_ref])

    await session.commit()
    await session.refresh(booking)
    return await _booking_out(
        session, booking, with_overlaps=True, property_name=prop.name,
        guest_match_basis=match_basis,
    )


# Literal route BEFORE /{booking_id} (registration order, architecture.md rule).
@router.get("/channels", response_model=list[str])
async def booking_channel_suggestions(user: User = Depends(current_user)):
    """Suggestions only — channel is free text (property-type pattern)."""
    return BOOKING_CHANNEL_SUGGESTIONS


# ── HK-1: the week sheet and the housekeeping link ──────────────

#: Channels whose guests pay the platform, not us — an "open amount" there is
#: the platform's payout, not something to chase at check-in.
PLATFORM_CHANNELS = {"airbnb", "booking_com"}


class WeekStayOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    property_id: int
    property_name: str
    guest_name: Optional[str]
    guests_count: Optional[int]
    guest_phone: Optional[str]
    guest_email: Optional[str]
    #: The QR on the sheet: WhatsApp from the number, else the platform thread.
    chat_url: Optional[str]
    channel: Optional[str]
    platform_ref: Optional[str]
    check_in: date
    check_out: date
    nights: int
    #: HK-1b: the agreed time, or the house rule when *_set is false.
    arrival_time: time
    arrival_time_set: bool
    departure_time: time
    departure_time_set: bool
    #: Direct bookings only (the operator: "bei Direktbuchungen"); None = nothing to
    #: collect or no value captured.
    open_amount: Optional[Decimal]
    currency: str
    notes: Optional[str]
    #: RENT-FIN-3: the unit's bed can be split, and what the guest asked for
    #: (None = not answered: the sheet says "not confirmed (double)").
    bed_can_be_split: bool = False
    bed_setup: Optional[str] = None
    checklist_open: int
    checklist_total: int
    housekeeping_url: str
    housekeeping_valid_until: date


class WeekOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date            # last day of the week, inclusive
    stays: list[WeekStayOut]


class HousekeepingLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    valid_until: date


@router.get("/week", response_model=WeekOut)
async def week_outlook(
    start: Optional[date] = Query(default=None, description="Monday of the week; default: this week"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The Monday sheet (the operator 2026-10-16): who, where, how long, contact,
    what is still open. A stay is on it when it is in a unit at any point of
    the week INCLUDING its departure day — a Monday check-out is Monday's
    cleaning, although the stay holds no night of the new week.

    Read-only: the housekeeping list attaches when its link is first opened,
    not when the sheet is printed."""
    today = booking_bitcoin.local_today()
    week_start = start or (today - timedelta(days=today.weekday()))
    week_end = week_start + timedelta(days=6)
    rows = (await session.exec(
        select(Booking, Property.name, Property.bed_can_be_split)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(tenant_scope(Property, perms))
        .where(Booking.status.in_(["confirmed", "completed"]))  # type: ignore[attr-defined]
        .where(Booking.check_in <= week_end, Booking.check_out >= week_start)
        .order_by(Booking.check_in, Property.name, Booking.id)
    )).all()
    ids = [b.id for b, _, _ in rows]
    counts: dict[int, tuple[int, int]] = {}
    if ids:
        for booking_id, total, done in (await session.exec(
            select(
                ChecklistItem.booking_id,
                func.count(ChecklistItem.id),
                func.count(ChecklistItem.completed_at),
            )
            .where(ChecklistItem.booking_id.in_(ids))  # type: ignore[union-attr]
            .group_by(ChecklistItem.booking_id)
        )).all():
            counts[booking_id] = (total, done)
    stays = []
    for booking, prop_name, splittable in rows:
        currency, _, _ = await booking_bitcoin.currency_of(session, booking)
        direct = (booking.channel or "").strip().lower() not in PLATFORM_CHANNELS
        owed = await booking_bitcoin.open_amount(session, booking) if direct else None
        total, done = counts.get(booking.id, (0, 0))
        stays.append(WeekStayOut(
            booking_id=booking.id, property_id=booking.property_id, property_name=prop_name,
            guest_name=booking.guest_name, guests_count=booking.guests_count,
            guest_phone=booking.guest_phone, guest_email=booking.guest_email,
            chat_url=phone_links.whatsapp_url(booking.guest_phone) or booking.guest_chat_url,
            channel=booking.channel, platform_ref=booking.platform_ref,
            check_in=booking.check_in, check_out=booking.check_out,
            nights=(booking.check_out - booking.check_in).days,
            arrival_time=booking.arrival_time or DEFAULT_ARRIVAL_TIME,
            arrival_time_set=booking.arrival_time is not None,
            departure_time=booking.departure_time or DEFAULT_DEPARTURE_TIME,
            departure_time_set=booking.departure_time is not None,
            open_amount=owed if owed and owed > 0 else None, currency=currency,
            notes=booking.notes, checklist_open=total - done, checklist_total=total,
            bed_can_be_split=bool(splittable), bed_setup=booking.bed_setup,
            housekeeping_url=housekeeping_links.public_url(booking.id),
            housekeeping_valid_until=housekeeping_links.valid_until(booking),
        ))
    return WeekOut(start=week_start, end=week_end, stays=stays)


@router.get("/{booking_id}", response_model=BookingOut)
async def get_booking(
    booking_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    prop = await session.get(Property, booking.property_id)
    return await _booking_out(
        session, booking, with_overlaps=True, property_name=prop.name if prop else None
    )


@router.put("/{booking_id}", response_model=BookingOut)
async def update_booking(
    booking_id: int,
    body: BookingUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    if booking.status == "cancelled":
        raise HTTPException(409, "Booking is cancelled — no edits")
    prop = await session.get(Property, booking.property_id)

    changes = body.model_dump(exclude_unset=True)
    # Only when the address is part of THIS save: a stored bad address must
    # not block typing in a meter reading on the same booking.
    if "guest_email" in changes:
        changes["guest_email"] = _clean_guest_email(changes["guest_email"])
    if "channel_ref" in changes:
        changes["channel_ref"] = _clean_channel_ref(changes["channel_ref"])
    if "bed_setup" in changes:
        changes["bed_setup"] = _clean_bed_setup(changes["bed_setup"])
    if "auto_followups_off" in changes and changes["auto_followups_off"] is None:
        raise HTTPException(422, "auto_followups_off must be true or false")
    if "collection" in changes or "invoice_id" in changes:
        await _check_collection(
            session, prop.tenant_id, changes.get("collection", booking.collection),
            changes.get("invoice_id", booking.invoice_id),
        )
    new_status = changes.get("status")
    if new_status is not None and new_status not in UPDATE_STATUSES:
        raise HTTPException(
            422,
            f"status must be one of: {', '.join(UPDATE_STATUSES)} "
            "(cancel via POST /bookings/{id}/cancel)",
        )
    was_status = booking.status
    old_check_in, old_check_out = booking.check_in, booking.check_out

    # The building guard on PUT, narrowed on purpose (Session RS, A.5).
    #
    # `BookingUpdate` carries no property_id — a booking cannot be moved between
    # properties. So the only thing a blanket check here could catch is a
    # booking that was ALREADY on this property when it gained units, and
    # rejecting that would be precisely the retroactive check A.5 rules out:
    # every existing stay would become uneditable, down to typing in a meter
    # reading. On the production data that is 16 bookings on `the town
    # Escape`.
    #
    # What is still a fresh booking of a building is turning an owner block into
    # a stay, because that is where checklists and guest automation start. So
    # only that transition is refused.
    if (new_status == "confirmed" and was_status != "confirmed"
            and await property_tree.has_children(session, booking.property_id)):
        raise HTTPException(
            422, "This building has units — book the unit, not the building"
        )

    for key, value in changes.items():
        setattr(booking, key, value)
    _validate_dates(booking.check_in, booking.check_out)
    _validate_meters(booking)
    booking.updated_at = datetime.utcnow()
    # First manual edit of an imported booking: the human owns it from here on —
    # the sync stops touching status/summary and never auto-cancels it.
    # RENT-FIN-3: noting the guest's bed answer or switching follow-ups off is
    # not taking the stay over; the feed keeps following it.
    if booking.source != "manual" and changes.keys() - {"bed_setup", "auto_followups_off"}:
        booking.user_modified = True
    session.add(booking)

    # Same reconciliation the iCal import applies (one rulebook):
    if was_status != booking.status:
        if booking.status == "blocked" and was_status == "confirmed":
            await booking_checklists.remove_open_items(session, booking.id)
    if (old_check_in, old_check_out) != (booking.check_in, booking.check_out):
        await booking_checklists.reanchor_open_items(session, booking)

    _, match_basis = await guest_crm.ensure_guest_person(session, booking, prop, user.id)
    await property_finance.recalc_derived_entries(session, booking, prop)
    # RENT-FIN-0: a reservation number typed in now, or a guest who only now
    # got a CRM person, links the Booking.com messages that are already here.
    if booking.channel_ref:
        await mail_crm_link.link_relay_mails(session, [booking.channel_ref])
    # RENT-FIN-3: switching follow-ups off, a new arrival day or a new status
    # moves the payment steps at once, not at the next 10-minute pass.
    if changes.keys() & {"auto_followups_off", "status", "check_in", "collection", "booking_value"}:
        await rental_followups.sync_one(session, booking)

    await session.commit()
    await session.refresh(booking)
    return await _booking_out(
        session, booking, with_overlaps=True, property_name=prop.name,
        guest_match_basis=match_basis,
    )


@router.post("/{booking_id}/cancel", response_model=BookingOut)
async def cancel_booking(
    booking_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The stay is not happening: open checklist items disappear (completed
    ones stay as history), derived utility costs are removed. Manual ledger
    entries stay — cancellation fees etc. are real money and the user's call."""
    booking = await _require_booking(session, booking_id, perms)
    if booking.status == "cancelled":
        raise HTTPException(409, "Booking is already cancelled")
    prop = await session.get(Property, booking.property_id)
    booking.status = "cancelled"
    booking.cancelled_at = datetime.utcnow()
    booking.updated_at = booking.cancelled_at
    # A deliberate cancel of an imported booking must survive the next sync
    # (the feed still lists the event and would otherwise reactivate it).
    if booking.source != "manual":
        booking.user_modified = True
    session.add(booking)
    await booking_checklists.remove_open_items(session, booking.id)
    await property_finance.remove_auto_entries(session, booking.id)
    # RENT-FIN-3: open payment steps close with their tasks.
    await rental_followups.sync_one(session, booking)
    await session.commit()
    await session.refresh(booking)
    return await _booking_out(session, booking, property_name=prop.name if prop else None)


@router.delete("/{booking_id}", status_code=204)
async def delete_booking(
    booking_id: int,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Hard delete for capture mistakes. Refuses while MANUAL ledger entries
    reference the booking (they are real money — detach or delete them first);
    derived entries and checklist items go with the booking."""
    booking = await _require_booking(session, booking_id, perms)
    manual_entry = (await session.exec(
        select(PropertyLedgerEntry.id).where(
            PropertyLedgerEntry.booking_id == booking_id,
            PropertyLedgerEntry.is_auto == False,  # noqa: E712
        ).limit(1)
    )).first()
    if manual_entry:
        raise HTTPException(
            409, "Manual ledger entries reference this booking — remove or detach them first"
        )
    # GS-BTC: a Bitcoin invoice is money too, even an unpaid one (it can still
    # be paid, D2). The booking stays; the pay links go with a capture mistake.
    from app.models.booking_payment import BookingPayLink, BookingPayment

    if (await session.exec(
        select(BookingPayment.id).where(BookingPayment.booking_id == booking_id).limit(1)
    )).first():
        raise HTTPException(
            409, "Bitcoin invoices exist for this booking. Cancel the booking instead of deleting it"
        )
    # RENT-FIN-1: same for every other payment. Its links, mail reads and
    # check-list items only point here and let go on their own (SET NULL).
    from app.models.rental_payment import RentalPaymentAllocation

    if (await session.exec(
        select(RentalPaymentAllocation.id)
        .where(RentalPaymentAllocation.booking_id == booking_id).limit(1)
    )).first():
        raise HTTPException(
            409, "Payments are recorded for this booking. Cancel the booking instead of deleting it"
        )
    for pay_link in (await session.exec(
        select(BookingPayLink).where(BookingPayLink.booking_id == booking_id)
    )).all():
        await session.delete(pay_link)
    await property_finance.remove_auto_entries(session, booking_id)
    for item in (await session.exec(
        select(ChecklistItem).where(ChecklistItem.booking_id == booking_id)
    )).all():
        await session.delete(item)
    # Session 9: the guest-automation send log dies with its booking (the Sent
    # mail records in the mail module keep the actual audit trail).
    for send in (await session.exec(
        select(GuestMessageSend).where(GuestMessageSend.booking_id == booking_id)
    )).all():
        await session.delete(send)
    # No ORM relationships configured → no delete-order topology in the flush;
    # push the child deletes out before the booking row goes.
    await session.flush()
    await session.delete(booking)
    await session.commit()


@router.get("/{booking_id}/checklist", response_model=list[ChecklistItemOut])
async def booking_checklist(
    booking_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _require_booking(session, booking_id, perms)
    items = (await session.exec(
        select(ChecklistItem)
        .where(ChecklistItem.booking_id == booking_id)
        .order_by(ChecklistItem.due_date, ChecklistItem.sort_order, ChecklistItem.id)
    )).all()
    return await checklist_items_out(session, list(items))


@router.get("/{booking_id}/housekeeping-link", response_model=HousekeepingLinkOut)
async def housekeeping_link(
    booking_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The stay's no-login checklist link (HK-1) for the QR on the booking
    page. Derived, so asking twice gives the same link; nothing is written."""
    booking = await _require_booking(session, booking_id, perms)
    if booking.status not in ("confirmed", "completed"):
        raise HTTPException(409, "Only real stays have a housekeeping link")
    return HousekeepingLinkOut(
        url=housekeeping_links.public_url(booking.id),
        valid_until=housekeeping_links.valid_until(booking),
    )


class AttachChecklistIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: int


@router.post("/{booking_id}/checklists", response_model=list[ChecklistItemOut], status_code=201)
async def attach_checklist(
    booking_id: int,
    body: AttachChecklistIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Attach a booking-flow list to a stay. Since GS-1 the ONLY way a list
    reaches a stay — nothing is instantiated automatically any more (the operator’s
    review round, 2026-10-08). Dues derive from the template anchors against
    this booking's dates.

    Available: the global lists, the unit's own and its BUILDING's. The
    building stage was missing here and nobody noticed while lists arrived on
    their own; the picker offered a building's list that this route then
    refused (found by the GS-1 test rewrite)."""
    booking = await _require_booking(session, booking_id, perms)
    if booking.status not in ("confirmed", "completed"):
        raise HTTPException(409, "Only real stays carry checklists")
    template = await session.get(ChecklistTemplate, body.template_id)
    prop = await session.get(Property, booking.property_id)
    available = property_tree.template_property_ids(prop) if prop else [booking.property_id]
    if (not template or template.kind != "booking"
            or (template.property_id is not None and template.property_id not in available)):
        raise HTTPException(422, "template_id is not a booking flow available to this property")
    already = (await session.exec(
        select(ChecklistItem).where(
            ChecklistItem.booking_id == booking_id,
            ChecklistItem.group_name == template.name,
        ).limit(1)
    )).first()
    if already:
        raise HTTPException(409, "This list is already attached to the booking")
    items = await booking_checklists.instantiate_template_for_booking(session, booking, template)
    await session.commit()
    for item in items:
        await session.refresh(item)
    return await checklist_items_out(session, items)


class RemoveChecklistOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    removed: int
    #: Ticked items of the list stay as the record of what was done.
    kept_done: int


@router.delete("/{booking_id}/checklists", response_model=RemoveChecklistOut)
async def remove_checklist(
    booking_id: int,
    name: str = Query(..., min_length=1, description="The list's name, as the booking groups it"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Take one attached list off a stay (GUEST-COMM-2): its OPEN items go, its
    ticked ones stay — the same rule a cancellation applies.

    Made for the lists that arrived on their own before GS-1 switched that off
    (59 open items on four bookings on 2026-10-14, the newest from 05.10.), and
    kept because attaching the wrong list is an everyday slip. By list name and
    not by template: the name is the snapshot the booking groups by, and a
    template edit nulls the provenance link. Ad-hoc items carry no name and are
    not reachable here; they are deleted one by one."""
    await _require_booking(session, booking_id, perms)
    items = (await session.exec(
        select(ChecklistItem).where(
            ChecklistItem.booking_id == booking_id,
            ChecklistItem.group_name == name,
        )
    )).all()
    if not items:
        raise HTTPException(404, f"No list named \"{name}\" on this booking")
    removed = 0
    for item in items:
        if item.completed_at is None:
            await session.delete(item)
            removed += 1
    await session.commit()
    return RemoveChecklistOut(removed=removed, kept_done=len(items) - removed)


# ── Bitcoin (GS-BTC) ─────────────────────────────────────────────

class BookingBitcoinPaymentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    status: str
    list_amount: Decimal
    discount_amount: Decimal
    amount: Decimal
    amount_sats: Optional[int]
    methods: str
    remote_status: Optional[str]
    flag: Optional[str]
    created_at: datetime
    settled_at: Optional[datetime]
    #: BTCPay's own invoice page (LAN, BTCPay login), like the till's day-end.
    invoice_url: Optional[str]


class BookingBitcoinOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: None = Bitcoin can be offered; else why not, in the team's words.
    problem: Optional[str]
    currency: str
    booking_value: Optional[Decimal]
    amount_prepaid: Optional[Decimal]
    open_amount: Decimal
    bitcoin_amount: Decimal
    discount_amount: Decimal
    discount_label: Optional[str]
    lightning: bool
    #: open | awaiting_payment | confirming | paid | nothing_due
    stage: str
    paid_amount: Decimal
    link_url: Optional[str]
    #: The last day the current link works; without a link, the window a link
    #: made today would get (GS-2: N days from making it, capped at arrival).
    link_valid_until: date
    #: False once the arrival day is over or the stay is not confirmed.
    link_usable: bool
    #: GS-2: a link exists but its days ran out before arrival. "New link"
    #: gives a fresh window; cancelling the stay frees the calendar.
    link_expired: bool
    payments: list[BookingBitcoinPaymentOut]


class BookingBitcoinLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: True = revoke the current link and issue a new one.
    renew: bool = False


async def _bitcoin_out(session: AsyncSession, booking: Booking) -> BookingBitcoinOut:
    from app.services import bitcoin_pricing, booking_bitcoin, btcpay

    st = await booking_bitcoin.state(session, booking)
    link = await booking_bitcoin.active_link(session, booking.id)
    usable = booking_bitcoin._link_usable(booking)
    days = await booking_bitcoin.link_valid_days(session)
    alive = link is not None and booking_bitcoin.link_alive(booking, link, days)
    payments = await booking_bitcoin.payments_of(session, booking.id)
    return BookingBitcoinOut(
        problem=booking_bitcoin.bitcoin_available(),
        currency=st.currency,
        booking_value=booking.booking_value,
        amount_prepaid=await rental_payments.paid_by_guest(session, booking),
        open_amount=st.open_amount,
        bitcoin_amount=st.price.amount,
        discount_amount=st.price.discount,
        discount_label=bitcoin_pricing.label(st.price.percent) if st.price.has_discount else None,
        lightning=st.lightning,
        stage=st.stage,
        paid_amount=st.paid_amount,
        link_url=booking_bitcoin.public_url(link) if alive else None,
        link_valid_until=booking_bitcoin.valid_until(booking, link, days),
        link_usable=usable,
        link_expired=usable and link is not None and not alive,
        payments=[
            BookingBitcoinPaymentOut(
                id=p.id, status=p.status, list_amount=p.list_amount,
                discount_amount=p.discount_amount, amount=p.amount, amount_sats=p.amount_sats,
                methods=p.methods, remote_status=p.remote_status, flag=p.flag,
                created_at=p.created_at, settled_at=p.settled_at,
                invoice_url=btcpay.invoice_admin_url(p.invoice_id),
            )
            for p in payments
        ],
    )


@router.get("/{booking_id}/bitcoin", response_model=BookingBitcoinOut)
async def get_booking_bitcoin(
    booking_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What is open, what Bitcoin costs, the guest link (if one exists) and every
    invoice so far. Reads only: the link is made by the POST below or when a
    guest mail first uses {{bitcoin_pay_url}} / {{bitcoin_offer}}."""
    booking = await _require_booking(session, booking_id, perms)
    return await _bitcoin_out(session, booking)


@router.post("/{booking_id}/bitcoin/link", response_model=BookingBitcoinOut)
async def make_booking_bitcoin_link(
    booking_id: int,
    body: BookingBitcoinLinkIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Create the guest's pay link, or with `renew` replace it (the old one is
    dead at once — for a link sent to the wrong person)."""
    from app.services import booking_bitcoin

    booking = await _require_booking(session, booking_id, perms)
    if not booking_bitcoin._link_usable(booking):
        raise HTTPException(409, "A pay link only exists for a confirmed stay, up to the arrival day")
    prop = await session.get(Property, booking.property_id)
    if body.renew:
        await booking_bitcoin.renew_link(session, booking, prop.tenant_id, user.id)
        await session.commit()
    else:
        await booking_bitcoin.ensure_link(session, booking, prop.tenant_id, user.id)
    return await _bitcoin_out(session, booking)
