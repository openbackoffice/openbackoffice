"""
NightsBridge booking mails (GS-1): what became of each, and the review list.

Routes:
  GET    /booking-imports              default: what needs a human
  POST   /booking-imports/scan         read new NightsBridge mails now
  PATCH  /booking-imports/{id}         choose the unit, dismiss, or reopen
  GET    /booking-imports/aliases      NightsBridge names of a unit (RENT-MAIL-1)
  POST   /booking-imports/aliases      add one by hand
  DELETE /booking-imports/aliases/{id} forget one

Reading the list first runs the import pass (lazy, like the indemnity list).
Cross-tenant like rentals, filtered to the companies the caller holds; mounted
behind the rentals module.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.booking_mail import BookingMailImport, PropertyRoomAlias
from app.models.property import Property
from app.models.user import User
from app.services import nightsbridge_mail, property_tree

router = APIRouter(prefix="/booking-imports", tags=["booking-imports"])

REVIEW_STATUSES = ("unmatched", "unreadable")


class BookingImportOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    mail_id: Optional[int]
    kind: str
    status: str
    error: Optional[str]
    resolved_manually: bool
    nb_ref: Optional[str]
    source_label: Optional[str]
    ota_ref: Optional[str]
    room_name: Optional[str]
    property_id: Optional[int]
    property_name: Optional[str]
    arrival: Optional[date]
    departure: Optional[date]
    guest_name: Optional[str]
    guest_email: Optional[str]
    guest_phone: Optional[str]
    adults: Optional[int]
    total_amount: Optional[Decimal]
    #: GS-BTC: "Deposit amount" of the mail, and what it says was paid already.
    deposit_amount: Optional[Decimal] = None
    payment_info: Optional[str] = None
    booking_id: Optional[int]
    created_at: datetime


class BookingImportPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The unit this mail's booking belongs to (an unknown room name).
    property_id: Optional[int] = None
    #: Nothing to do — e.g. the cancelled stay was typed in by hand and has
    #: already been cancelled there.
    dismiss: bool = False
    #: RENT-MAIL-1: undo a dismiss. The mail is applied again at once — with
    #: the aliases learned since, a booking mail may now find its unit, and an
    #: existing stay with the same unit and dates is completed, not doubled.
    reopen: bool = False


class RoomAliasOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    name: str
    origin: str
    created_at: datetime


class RoomAliasIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_id: int
    name: str = Field(min_length=1, max_length=200)


async def _outs(session: AsyncSession, rows: list[BookingMailImport]) -> list[BookingImportOut]:
    ids = {r.property_id for r in rows if r.property_id}
    names = {
        p.id: p.name for p in (await session.exec(
            select(Property).where(Property.id.in_(ids))  # type: ignore[union-attr]
        )).all()
    } if ids else {}
    return [
        BookingImportOut(
            **r.model_dump(exclude={"tenant_id", "updated_at"}),
            property_name=names.get(r.property_id) if r.property_id else None,
        )
        for r in rows
    ]


@router.get("", response_model=list[BookingImportOut])
async def list_booking_imports(
    status: str = Query(default="review", description="review | all | <status>"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await nightsbridge_mail.ingest_pending(session)
    query = select(BookingMailImport).where(tenant_scope(BookingMailImport, perms))
    if status == "review":
        query = query.where(BookingMailImport.status.in_(REVIEW_STATUSES))  # type: ignore[attr-defined]
    elif status != "all":
        query = query.where(BookingMailImport.status == status)
    rows = (await session.exec(
        query.order_by(BookingMailImport.id.desc()).limit(200)  # type: ignore[union-attr]
    )).all()
    return await _outs(session, list(rows))


@router.post("/scan")
async def scan_booking_imports(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return await nightsbridge_mail.ingest_pending(session)


@router.patch("/{import_id}", response_model=BookingImportOut)
async def resolve_booking_import(
    import_id: int,
    body: BookingImportPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(BookingMailImport, import_id)
    if not row:
        raise HTTPException(404, "Import not found")
    assert_tenant_allowed(row.tenant_id, perms)

    if body.reopen:
        if row.status != "dismissed" or row.booking_id is not None:
            raise HTTPException(409, "Only a dismissed mail that made no booking can be reopened")
        row.status, row.resolved_manually, row.error = "unmatched", False, None
        await nightsbridge_mail.apply(session, row)
    elif row.status not in REVIEW_STATUSES:
        raise HTTPException(409, f"Already {row.status}; nothing to resolve")
    elif body.dismiss:
        row.status, row.resolved_manually = "dismissed", True
        row.updated_at = datetime.utcnow()
        session.add(row)
    elif body.property_id is not None:
        if row.kind != "new" or row.status == "unreadable":
            raise HTTPException(422, "Only a readable new booking can be given a unit")
        prop = await session.get(Property, body.property_id)
        if not prop:
            raise HTTPException(404, "Property not found")
        assert_tenant_allowed(prop.tenant_id, perms)
        if await property_tree.has_children(session, prop.id):
            raise HTTPException(422, "This building has units — choose the unit")
        row.property_id = prop.id
        row.resolved_manually = True
        # RENT-MAIL-1: the choice teaches the importer. The next mail naming
        # this room finds the unit on its own.
        await nightsbridge_mail.remember_alias(
            session, prop, row.room_name, origin="learned", user_id=user.id,
        )
        await nightsbridge_mail.apply(session, row)
    else:
        raise HTTPException(422, "Give a property_id, dismiss or reopen")
    await session.commit()
    await session.refresh(row)
    return (await _outs(session, [row]))[0]


# ── NightsBridge names of a unit (RENT-MAIL-1) ─────────────────────────────


def _alias_out(a: PropertyRoomAlias) -> RoomAliasOut:
    return RoomAliasOut(
        id=a.id, property_id=a.property_id, name=a.name, origin=a.origin, created_at=a.created_at,
    )


async def _property_for(session: AsyncSession, property_id: int, perms: Permissions) -> Property:
    prop = await session.get(Property, property_id)
    if not prop:
        raise HTTPException(404, "Property not found")
    assert_tenant_allowed(prop.tenant_id, perms)
    return prop


@router.get("/aliases", response_model=list[RoomAliasOut])
async def list_room_aliases(
    property_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _property_for(session, property_id, perms)
    rows = (await session.exec(
        select(PropertyRoomAlias)
        .where(PropertyRoomAlias.property_id == property_id)
        .order_by(PropertyRoomAlias.name)
    )).all()
    return [_alias_out(a) for a in rows]


@router.post("/aliases", response_model=RoomAliasOut, status_code=201)
async def add_room_alias(
    body: RoomAliasIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _property_for(session, body.property_id, perms)
    if await property_tree.has_children(session, prop.id):
        raise HTTPException(422, "A building is never booked; add the name to its unit")
    key = nightsbridge_mail.unit_key(body.name)
    if not key:
        raise HTTPException(422, "Enter the room name as NightsBridge writes it")
    if key == nightsbridge_mail.unit_key(prop.name):
        raise HTTPException(422, "That is already the unit's own name")
    taken = (await session.exec(
        select(PropertyRoomAlias).where(
            PropertyRoomAlias.tenant_id == prop.tenant_id, PropertyRoomAlias.name_key == key,
        )
    )).first()
    if taken is not None and taken.property_id != prop.id:
        other = await session.get(Property, taken.property_id)
        raise HTTPException(
            409, f"'{taken.name}' already belongs to {other.name if other else 'another unit'}; "
                 "remove it there first",
        )
    alias = await nightsbridge_mail.remember_alias(
        session, prop, body.name, origin="manual", user_id=user.id,
    )
    await session.commit()
    await session.refresh(alias)
    return _alias_out(alias)


@router.delete("/aliases/{alias_id}", status_code=204)
async def delete_room_alias(
    alias_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    alias = await session.get(PropertyRoomAlias, alias_id)
    if not alias:
        raise HTTPException(404, "Name not found")
    assert_tenant_allowed(alias.tenant_id, perms)
    await session.delete(alias)
    await session.commit()
