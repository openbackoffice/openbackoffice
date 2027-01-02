"""
Rentals: properties, their files, the asset-local ledger, ROI, iCal sync.

CROSS-TENANT like the CRM (scope-sync 2026-07-20, the operator): rentals operate
under tenant B while historic costs ran through tenant A, and the team maintains
them together — tenant_id is a badge (chosen at create, default = active
company), lists show everything, by-id access checks existence only. No 404
anti-enumeration here; deliberately NOT class 4. UI module name: "Rentals".

Route order: literal paths (/types, /roi/summary, /files/…, /ledger/…) are
registered BEFORE /{property_id} — FastAPI matches in registration order and
the int type-check happens after route selection (architecture.md rule).
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField, field_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    admin_user,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.config import settings
from app.core.database import get_session
from app.models.booking import Booking
from app.models.checklist import ChecklistItem, ChecklistTemplate, ChecklistTemplateItem
from app.models.guest_message import GuestMessageTemplate
from app.models.inventory import PropertyInventoryItem
from app.models.property import (
    PROPERTY_FILE_KINDS,
    PROPERTY_TYPE_SUGGESTIONS,
    Property,
    PropertyFile,
    PropertyLink,
)
from app.models.property_ledger import (
    LEDGER_CATEGORIES,
    LEDGER_ENTRY_TYPES,
    PropertyLedgerEntry,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.services import (
    booking_checklists,
    ical_import,
    property_files,
    property_finance,
    property_tree,
)
from app.services import guest_site, instance_arming

router = APIRouter(prefix="/properties", tags=["properties"])


# ── Schemas ──────────────────────────────────────────────────────

class PropertyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=1)
    tenant_id: Optional[int] = None          # badge; default = active company
    #: The building this unit belongs to; None = standalone/root. Validated by
    #: `_validate_parent` BEFORE the row is added (Session RS).
    parent_id: Optional[int] = None
    type: Optional[str] = None
    description: Optional[str] = None
    address: Optional[str] = None
    google_maps_url: Optional[str] = None
    bedrooms: Optional[int] = PydField(default=None, ge=0)
    max_guests: Optional[int] = PydField(default=None, ge=1)
    listing_url_airbnb: Optional[str] = None
    listing_url_booking: Optional[str] = None
    ical_url_airbnb: Optional[str] = None
    ical_url_booking: Optional[str] = None
    guest_booklet_url: Optional[str] = None
    #: GS-1: the unit's slug on the guest site ("mountain-view-studio");
    #: "" or None clears it. Validated by `_clean_guest_slug`.
    guest_slug: Optional[str] = None
    #: GS-2: one of `property_tree.CALENDAR_COLORS`; "" or None = inherit /
    #: automatic. Anything else is a 422, not a silent fallback.
    calendar_color: Optional[str] = None
    electricity_meter_number: Optional[str] = None
    electricity_price_per_kwh: Optional[Decimal] = PydField(default=None, ge=0)
    #: RENT-FIN-3: the unit's bed can be a double or two singles. Its guests
    #: get the pre-arrival mail with the bed question, automatically.
    bed_can_be_split: bool = False

    @field_validator("calendar_color")
    @classmethod
    def _known_color(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        value = value.strip().lower()
        if value not in property_tree.CALENDAR_COLORS:
            raise ValueError(f"calendar_color must be one of: {', '.join(property_tree.CALENDAR_COLORS)}")
        return value


class GuestLinksOut(BaseModel):
    """The guest-site pages of one unit in one language (GS-1)."""
    model_config = ConfigDict(extra="forbid")
    language: str
    guest_folder: str
    indemnity: str


class PropertyUpdate(PropertyIn):
    name: Optional[str] = PydField(default=None, min_length=1)
    is_active: Optional[bool] = None
    bed_can_be_split: Optional[bool] = None


class PropertyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    parent_id: Optional[int]
    #: Which of the five inheritable fields in this response came from the
    #: BUILDING rather than from the unit itself, so the UI can mark them as
    #: inherited instead of presenting them as the unit's own data.
    inherited_fields: list[str] = []
    #: The units under this property. Empty means "bookable"; non-empty means
    #: "this is a building" — the role is derived from the tree, never stored.
    child_ids: list[int] = []
    name: str
    type: Optional[str]
    description: Optional[str]
    address: Optional[str]
    google_maps_url: Optional[str]
    bedrooms: Optional[int]
    max_guests: Optional[int]
    listing_url_airbnb: Optional[str]
    listing_url_booking: Optional[str]
    #: Learned from a payout statement, never typed.
    booking_com_ref: Optional[str]
    ical_url_airbnb: Optional[str]
    ical_url_booking: Optional[str]
    guest_booklet_url: Optional[str]
    guest_slug: Optional[str] = None
    #: GS-1: the unit's guest-site links in English (the master-data view);
    #: a booking resolves them in its guest's language. None without a slug.
    guest_links: Optional[GuestLinksOut] = None
    #: The unit's own colour (None = not set) and the one the calendars use:
    #: own, else the building's, else automatic (GS-2).
    calendar_color: Optional[str] = None
    calendar_color_effective: str
    electricity_meter_number: Optional[str]
    electricity_price_per_kwh: Optional[Decimal]
    bed_can_be_split: bool = False
    is_active: bool
    created_at: datetime
    updated_at: datetime


class PropertyFileOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    kind: str
    filename: str
    mime_type: str
    size_bytes: int
    uploaded_at: datetime
    uploaded_by_user_id: Optional[int]


class PropertyLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = PydField(min_length=1)
    url: str = PydField(min_length=1)
    # 'general' (Files tab) or 'booking_admin' (master data, reservation admin).
    category: str = "general"


class PropertyLinkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Optional[str] = PydField(default=None, min_length=1)
    url: Optional[str] = PydField(default=None, min_length=1)


class PropertyLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    label: str
    url: str
    category: str
    created_at: datetime


class LedgerEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_type: str
    category: str
    amount: Decimal = PydField(gt=0)
    entry_date: date
    booking_id: Optional[int] = None
    note: Optional[str] = None


class LedgerEntryUpdate(BaseModel):
    """entry_type is deliberately immutable (prompt point 9: the user picks it
    consciously — CapEx vs. OpEx changes the ROI math); delete + recreate."""
    model_config = ConfigDict(extra="forbid")
    category: Optional[str] = None
    amount: Optional[Decimal] = PydField(default=None, gt=0)
    entry_date: Optional[date] = None
    booking_id: Optional[int] = None
    note: Optional[str] = None


class LedgerEntryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    booking_id: Optional[int]
    entry_type: str
    category: str
    amount: Decimal
    entry_date: date
    note: Optional[str]
    is_auto: bool
    #: Set when this entry books a paid incoming invoice (FB10, IMP3), so the
    #: Finance tab can link back to the document instead of showing an amount
    #: with no provenance. Out-only — the assignment is made from the invoice.
    incoming_invoice_id: Optional[int]
    created_by_user_id: Optional[int]
    created_at: datetime


class RoiOut(BaseModel):
    """All raw sums included so the UI can show the derivation (4d precedent)."""
    model_config = ConfigDict(extra="forbid")
    total_investment: Decimal
    total_income: Decimal
    total_expense: Decimal
    net_result: Decimal
    roi_pct: Optional[Decimal]
    first_investment_date: Optional[date]
    years_elapsed: Optional[Decimal]
    annualized_roi_pct: Optional[Decimal]


class PropertyRoiOut(RoiOut):
    property_id: int
    property_name: str
    is_active: bool


class PropertyRoiScopeOut(RoiOut):
    """`GET /properties/{id}/roi` — the figures plus WHOSE figures they are.

    ROI is kept per building (A.4), so asking a unit answers with its building's
    numbers. Without naming the scope, the unit page would show a total that
    silently belongs to something else.

    `RoiOut` itself stays untouched: it is also the type of `totals` in
    /roi/summary, where a property field would have no meaning.
    """
    model_config = ConfigDict(extra="forbid")
    scope_property_id: int
    scope_property_name: str


class RoiSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[PropertyRoiOut]
    totals: RoiOut


class SyncResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    created: int
    updated: int
    cancelled: int
    skipped: int
    errors: list[str]


class ChecklistItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = PydField(min_length=1)
    booking_id: Optional[int] = None
    # Ad-hoc items may join an existing list (group); NULL = "General".
    group_name: Optional[str] = None
    due_date: Optional[date] = None
    sort_order: int = 0


class ChecklistItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    booking_id: Optional[int]
    title: str
    kind: str
    group_name: Optional[str]
    due_date: Optional[date]
    sort_order: int
    completed_by_user_id: Optional[int]
    completed_by_name: Optional[str]
    completed_at: Optional[datetime]
    created_at: datetime


class StartRoundIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: int
    due_date: Optional[date] = None


# ── Helpers ──────────────────────────────────────────────────────

async def _require_property(
    session: AsyncSession, property_id: int, perms: Permissions
) -> Property:
    """Central by-id gate for the whole rentals module.

    Files, ledger entries and checklists all hang off a property, so checking
    the company once here covers them: there is no path into property-bound
    rentals data that does not pass through this function.
    """
    prop = await session.get(Property, property_id)
    if not prop:
        raise HTTPException(404, "Property not found")
    assert_tenant_allowed(prop.tenant_id, perms)
    return prop


def _property_out(
    prop: Property, root: Optional[Property], children: list[int], guest_base: str,
) -> PropertyOut:
    """Build the response from PRELOADED tree data (Session RS).

    Pure on purpose: the list route loads every root and every child in two
    selects before the loop and passes the maps in. Looking them up per property
    would be exactly the n+1 that `inherited_fields` and `child_ids` exist to
    avoid. `guest_base` (the guest site, NI-1 instance value) the same way.
    """
    values, inherited = property_tree.effective_values(prop, root)
    data = prop.model_dump(exclude={"created_by_user_id"})
    data.update(values)
    return PropertyOut(
        **data, inherited_fields=inherited, child_ids=sorted(children),
        guest_links=guest_links_out(prop.guest_slug, "en", guest_base),
        calendar_color_effective=property_tree.calendar_color(prop, root),
    )


def guest_links_out(slug: Optional[str], language: str, base: str) -> Optional[GuestLinksOut]:
    links = guest_site.links_for(slug, language, base=base)
    if links is None:
        return None
    return GuestLinksOut(
        language=language, guest_folder=links.guest_folder, indemnity=links.indemnity,
    )


async def _clean_guest_slug(
    session: AsyncSession, raw: Optional[str], property_id: Optional[int]
) -> Optional[str]:
    """Normalise and check a guest slug: lower case, the website's shape, and
    not already used by another unit (two units cannot share a guest folder,
    and an indemnity naming the slug must find exactly one)."""
    slug = (raw or "").strip().lower()
    if not slug:
        return None
    if not guest_site.SLUG_PATTERN.match(slug):
        raise HTTPException(
            422, "Guest slug: lower-case letters, digits and single hyphens, e.g. mountain-view-studio"
        )
    taken = (await session.exec(
        select(Property.id).where(Property.guest_slug == slug)
    )).all()
    if any(pid != property_id for pid in taken):
        raise HTTPException(409, f"Guest slug '{slug}' is already used by another unit")
    return slug


async def _load_property_out(session: AsyncSession, prop: Property) -> PropertyOut:
    """`_property_out` for the three single-property routes, which have one row
    and can afford the two lookups."""
    return _property_out(
        prop,
        await property_tree.root_of(session, prop),
        await property_tree.child_ids(session, prop.id),
        await guest_site.base_url(session),
    )


async def _validate_tree(
    session: AsyncSession,
    *,
    property_id: Optional[int],
    tenant_id: int,
    parent_id: Optional[int],
) -> None:
    """The four invariants of the building/unit tree (Session RS, A.2).

    Takes the PROSPECTIVE state rather than the row, so PUT can check before it
    mutates anything — a rejected change must not leave a half-updated property
    in the session.

    Each invariant gets its own 422 in plain words: all four are reachable from
    the "Belongs to building" picker, and one shared "Not allowed" would leave
    the user guessing which of them they hit.
    """
    # The child side of the company boundary is checked even without a parent:
    # a building that changes company would otherwise leave its units behind.
    if property_id is not None:
        kids = await property_tree.child_ids(session, property_id)
        if kids:
            if parent_id is not None:
                # (iv) a property that already has units cannot become one
                raise HTTPException(
                    422,
                    "This property has units of its own — move or delete them "
                    "before putting it under a building",
                )
            stale = (await session.exec(
                select(Property.id).where(
                    Property.id.in_(kids),               # type: ignore[attr-defined]
                    Property.tenant_id != tenant_id,
                ).limit(1)
            )).first()
            if stale is not None:
                raise HTTPException(
                    422,
                    "This building has units in another company — move the units "
                    "first, or they would end up separated from their building",
                )

    if parent_id is None:
        return

    # (i) self-reference
    if property_id is not None and parent_id == property_id:
        raise HTTPException(422, "A property cannot be its own building")

    parent = await session.get(Property, parent_id)
    if parent is None:
        raise HTTPException(422, "Unknown building")

    # (ii) exactly two levels
    if parent.parent_id is not None:
        raise HTTPException(
            422,
            "That property is itself a unit — a building cannot sit under another "
            "building (units are exactly one level deep)",
        )

    # (iii) the company boundary
    if parent.tenant_id != tenant_id:
        raise HTTPException(
            422, "A unit and its building must belong to the same company"
        )


def _ledger_out(entry: PropertyLedgerEntry) -> LedgerEntryOut:
    return LedgerEntryOut(**entry.model_dump(exclude={"updated_at"}))


def _validate_category(entry_type: str, category: str) -> None:
    if entry_type not in LEDGER_ENTRY_TYPES:
        raise HTTPException(422, f"entry_type must be one of: {', '.join(LEDGER_ENTRY_TYPES)}")
    allowed = LEDGER_CATEGORIES[entry_type]
    if category not in allowed:
        raise HTTPException(
            422, f"category for {entry_type} must be one of: {', '.join(allowed)}"
        )


def _roi_out(summary: property_finance.RoiSummary) -> RoiOut:
    return RoiOut(
        total_investment=summary.total_investment,
        total_income=summary.total_income,
        total_expense=summary.total_expense,
        net_result=summary.net_result,
        roi_pct=summary.roi_pct,
        first_investment_date=summary.first_investment_date,
        years_elapsed=summary.years_elapsed,
        annualized_roi_pct=summary.annualized_roi_pct,
    )


async def checklist_items_out(
    session: AsyncSession, items: list[ChecklistItem]
) -> list[ChecklistItemOut]:
    """Shared with the bookings router — resolves completer names so the UI can
    say WHO already did it (the point of shared completion)."""
    user_ids = {i.completed_by_user_id for i in items if i.completed_by_user_id}
    names: dict[int, str] = {}
    if user_ids:
        users = (await session.exec(select(User).where(User.id.in_(user_ids)))).all()  # type: ignore[attr-defined]
        names = {u.id: u.name for u in users}
    return [
        ChecklistItemOut(
            **item.model_dump(exclude={"template_item_id", "created_by_user_id", "completed_by_name"}),
            # HK-1: a tick through the housekeeping link carries a typed name
            # and no user; it is marked so nobody mistakes it for a login.
            completed_by_name=(
                names.get(item.completed_by_user_id) if item.completed_by_user_id
                else (f"{item.completed_by_name} (link)" if item.completed_by_name else None)
            ),
        )
        for item in items
    ]


# ── Collection + literal routes (before /{property_id}) ─────────

@router.get("", response_model=list[PropertyOut])
async def list_properties(
    search: Optional[str] = Query(default=None),
    type: Optional[str] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    tenant: Optional[int] = Query(default=None, description="badge filter, not a view scope"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Cross-tenant by design (module docstring): the ?tenant= param is a badge
    # filter, not a view scope. Which companies the caller may see at all is a
    # separate, always-applied clause (Session 12).
    query = select(Property).where(tenant_scope(Property, perms))
    if search:
        query = query.where(Property.name.ilike(f"%{search}%"))  # type: ignore[attr-defined]
    if type:
        query = query.where(Property.type == type)
    if is_active is not None:
        query = query.where(Property.is_active == is_active)
    if tenant is not None:
        query = query.where(Property.tenant_id == tenant)
    props = (await session.exec(query.order_by(Property.name))).all()
    # Two selects for the whole page, then a pure call per row (Session RS).
    roots, children = await property_tree.load_roots_and_children(session, props)
    guest_base = await guest_site.base_url(session)
    return [
        _property_out(p, roots.get(p.parent_id), children.get(p.id, []), guest_base)
        for p in props
    ]


@router.post("", response_model=PropertyOut, status_code=201)
async def create_property(
    body: PropertyIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant_id = body.tenant_id or user.default_tenant_id
    if not await session.get(Tenant, tenant_id):
        raise HTTPException(422, "Unknown tenant")
    if not perms.may_use_tenant(tenant_id):
        raise HTTPException(403, "You do not have access to this company")
    prop = Property(
        **body.model_dump(exclude={"tenant_id", "guest_slug"}),
        guest_slug=await _clean_guest_slug(session, body.guest_slug, None),
        tenant_id=tenant_id,
        created_by_user_id=user.id,
    )
    # The tree invariants run BEFORE the row reaches the session, so a rejected
    # parent never leaves a half-created property behind.
    await _validate_tree(
        session, property_id=None, tenant_id=tenant_id, parent_id=body.parent_id
    )
    session.add(prop)
    await session.commit()
    await session.refresh(prop)
    return await _load_property_out(session, prop)


@router.get("/types", response_model=list[str])
async def property_type_suggestions(user: User = Depends(current_user)):
    """Suggestions only — type is free text (scope-sync: the inventory will
    grow beyond today's values)."""
    return PROPERTY_TYPE_SUGGESTIONS


@router.get("/roi/summary", response_model=RoiSummaryOut)
async def roi_summary(
    tenant: Optional[int] = Query(default=None, description="badge filter"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Aggregate ROI across all properties (inactive included — their history
    stays part of the truth), plus the same math per property."""
    query = select(Property).where(tenant_scope(Property, perms))
    if tenant is not None:
        query = query.where(Property.tenant_id == tenant)
    props = (await session.exec(query.order_by(Property.name))).all()

    # ONE row per building, subtree aggregated — units do not get a row of their
    # own (Session RS, A.4). A building and its units are one investment; two
    # rows would invite reading them as two.
    _, children = await property_tree.load_roots_and_children(session, props)
    items = []
    for prop in props:
        if prop.parent_id is not None:
            continue
        summary = await property_finance.aggregate_roi(
            session, [prop.id] + children.get(prop.id, [])
        )
        items.append(PropertyRoiOut(
            property_id=prop.id, property_name=prop.name, is_active=prop.is_active,
            **_roi_out(summary).model_dump(),
        ))
    # `totals` stays a FLAT list over every property, including the units that
    # were skipped above. That is correct and counts nothing twice: each ledger
    # entry carries exactly one property_id and therefore appears exactly once
    # in the union. Summing the per-building figures instead would give the same
    # number today and break the day a unit is ever reachable without its
    # building. Do not "fix" this into a sum over `items`.
    totals = await property_finance.aggregate_roi(session, [p.id for p in props])
    return RoiSummaryOut(items=items, totals=_roi_out(totals))


@router.get("/files/{file_id}/download")
async def download_property_file(
    file_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(PropertyFile, file_id)
    if not row:
        raise HTTPException(404, "File not found")
    # Files/links/ledger rows are addressed by their own id, so the company
    # check has to come from their parent property (Session 12).
    await _require_property(session, row.property_id, perms)
    path = property_files.file_abs_path(row.file_path)
    if not path.exists():
        raise HTTPException(404, "File missing on disk")
    return FileResponse(path, media_type=row.mime_type, filename=row.filename)


@router.delete("/files/{file_id}", status_code=204)
async def delete_property_file(
    file_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(PropertyFile, file_id)
    if not row:
        raise HTTPException(404, "File not found")
    await _require_property(session, row.property_id, perms)
    property_files.delete_file(row.file_path)
    await session.delete(row)
    await session.commit()


@router.patch("/links/{link_id}", response_model=PropertyLinkOut)
async def update_property_link(
    link_id: int,
    body: PropertyLinkUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    link = await session.get(PropertyLink, link_id)
    if not link:
        raise HTTPException(404, "Link not found")
    await _require_property(session, link.property_id, perms)
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(link, key, value)
    session.add(link)
    await session.commit()
    await session.refresh(link)
    return PropertyLinkOut(**link.model_dump(exclude={"created_by_user_id"}))


@router.delete("/links/{link_id}", status_code=204)
async def delete_property_link(
    link_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    link = await session.get(PropertyLink, link_id)
    if not link:
        raise HTTPException(404, "Link not found")
    await _require_property(session, link.property_id, perms)
    await session.delete(link)
    await session.commit()


@router.patch("/ledger/{entry_id}", response_model=LedgerEntryOut)
async def update_ledger_entry(
    entry_id: int,
    body: LedgerEntryUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(PropertyLedgerEntry, entry_id)
    if not entry:
        raise HTTPException(404, "Ledger entry not found")
    await _require_property(session, entry.property_id, perms)
    if entry.is_auto:
        raise HTTPException(
            409,
            "This entry is derived from meter readings — correct the readings "
            "on the booking instead",
        )
    changes = body.model_dump(exclude_unset=True)
    if "category" in changes:
        _validate_category(entry.entry_type, changes["category"])
    if "booking_id" in changes and changes["booking_id"] is not None:
        booking = await session.get(Booking, changes["booking_id"])
        if not booking or booking.property_id != entry.property_id:
            raise HTTPException(422, "booking_id does not belong to this property")
    for key, value in changes.items():
        setattr(entry, key, value)
    entry.updated_at = datetime.utcnow()
    session.add(entry)
    await session.commit()
    await session.refresh(entry)
    return _ledger_out(entry)


@router.delete("/ledger/{entry_id}", status_code=204)
async def delete_ledger_entry(
    entry_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(PropertyLedgerEntry, entry_id)
    if not entry:
        raise HTTPException(404, "Ledger entry not found")
    await _require_property(session, entry.property_id, perms)
    if entry.is_auto:
        raise HTTPException(
            409,
            "This entry is derived from meter readings — clear the readings "
            "on the booking to remove it",
        )
    await session.delete(entry)
    await session.commit()


# ── Single property ──────────────────────────────────────────────

@router.get("/{property_id}", response_model=PropertyOut)
async def get_property(
    property_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _load_property_out(
        session, await _require_property(session, property_id, perms)
    )


@router.put("/{property_id}", response_model=PropertyOut)
async def update_property(
    property_id: int,
    body: PropertyUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _require_property(session, property_id, perms)
    changes = body.model_dump(exclude_unset=True)
    if "tenant_id" in changes and changes["tenant_id"] is not None:
        if not await session.get(Tenant, changes["tenant_id"]):
            raise HTTPException(422, "Unknown tenant")
        # create_property has had this check since Session 12; here it was
        # missing, so a badge change could hand a property to a company the
        # caller does not hold (Session RS).
        if not perms.may_use_tenant(changes["tenant_id"]):
            raise HTTPException(403, "You do not have access to this company")

    # Validate the PROSPECTIVE state before touching the row. A company change
    # can break the tree from either side, so this runs whenever tenant_id or
    # parent_id is in play — not only when a parent is being set.
    if "tenant_id" in changes or "parent_id" in changes:
        await _validate_tree(
            session,
            property_id=prop.id,
            tenant_id=changes.get("tenant_id") or prop.tenant_id,
            parent_id=changes["parent_id"] if "parent_id" in changes else prop.parent_id,
        )

    if "guest_slug" in changes:
        changes["guest_slug"] = await _clean_guest_slug(
            session, changes["guest_slug"], prop.id
        )
    for key, value in changes.items():
        if key in ("tenant_id", "bed_can_be_split") and value is None:
            continue                          # badge stays; None only means "unset field"
        setattr(prop, key, value)
    prop.updated_at = datetime.utcnow()
    session.add(prop)
    await session.commit()
    await session.refresh(prop)
    return await _load_property_out(session, prop)


@router.delete("/{property_id}", status_code=204)
async def delete_property(
    property_id: int,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Hard delete for capture mistakes only — refuses while booking/ledger
    history exists (deactivate instead). Cleans up files, checklists, and
    property-pinned templates."""
    prop = await _require_property(session, property_id, perms)
    has_booking = (await session.exec(
        select(Booking.id).where(Booking.property_id == property_id).limit(1)
    )).first()
    has_ledger = (await session.exec(
        select(PropertyLedgerEntry.id).where(PropertyLedgerEntry.property_id == property_id).limit(1)
    )).first()
    if has_booking or has_ledger:
        raise HTTPException(
            409, "Property has bookings or ledger history — deactivate it instead"
        )
    # Units come first (Session RS, A.6). The cascade below knows every
    # dependent table by hand because migration e7a2c5f19d84 declares no
    # ondelete anywhere — without this check, deleting a building would hit a
    # foreign-key error from the database instead of a sentence the user can act
    # on.
    if await property_tree.has_children(session, property_id):
        raise HTTPException(
            409, "Property has units — delete or reassign them first"
        )

    for row in (await session.exec(
        select(PropertyFile).where(PropertyFile.property_id == property_id)
    )).all():
        property_files.delete_file(row.file_path)
        await session.delete(row)
    for link in (await session.exec(
        select(PropertyLink).where(PropertyLink.property_id == property_id)
    )).all():
        await session.delete(link)
    # GS-1: the unit's inventory list is master data of the unit, nothing else
    # points at it.
    for inv in (await session.exec(
        select(PropertyInventoryItem).where(PropertyInventoryItem.property_id == property_id)
    )).all():
        await session.delete(inv)
    for item in (await session.exec(
        select(ChecklistItem).where(ChecklistItem.property_id == property_id)
    )).all():
        await session.delete(item)
    # No ORM relationships configured → flush between the levels, or the
    # parent DELETEs can run before their children's.
    for template in (await session.exec(
        select(ChecklistTemplate).where(ChecklistTemplate.property_id == property_id)
    )).all():
        for t_item in (await session.exec(
            select(ChecklistTemplateItem).where(ChecklistTemplateItem.template_id == template.id)
        )).all():
            await session.delete(t_item)
        await session.flush()
        await session.delete(template)
    # Session 9: property-pinned guest email overrides die with the property
    # (other properties keep using the global default set).
    for guest_tpl in (await session.exec(
        select(GuestMessageTemplate).where(GuestMessageTemplate.property_id == property_id)
    )).all():
        await session.delete(guest_tpl)
    await session.flush()
    await session.delete(prop)
    await session.commit()


# ── Files ────────────────────────────────────────────────────────

@router.post("/{property_id}/files", response_model=PropertyFileOut, status_code=201)
async def upload_property_file(
    property_id: int,
    kind: str = Form(...),
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _require_property(session, property_id, perms)
    if kind not in PROPERTY_FILE_KINDS:
        raise HTTPException(400, "kind must be: plan (photos live in linked OneDrive folders)")
    rel_path, filename, mime, size = await property_files.save_property_file(
        prop.id, kind, file
    )
    row = PropertyFile(
        property_id=prop.id, kind=kind, file_path=rel_path,
        filename=filename, mime_type=mime, size_bytes=size,
        uploaded_by_user_id=user.id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return PropertyFileOut(**row.model_dump(exclude={"file_path"}))


@router.get("/{property_id}/files", response_model=list[PropertyFileOut])
async def list_property_files(
    property_id: int,
    kind: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _require_property(session, property_id, perms)
    query = select(PropertyFile).where(PropertyFile.property_id == property_id)
    if kind:
        query = query.where(PropertyFile.kind == kind)
    rows = (await session.exec(query.order_by(PropertyFile.uploaded_at))).all()
    return [PropertyFileOut(**r.model_dump(exclude={"file_path"})) for r in rows]


# ── External links (OneDrive folders etc.) ───────────────────────

@router.get("/{property_id}/links", response_model=list[PropertyLinkOut])
async def list_property_links(
    property_id: int,
    category: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _require_property(session, property_id, perms)
    query = select(PropertyLink).where(PropertyLink.property_id == property_id)
    if category:
        query = query.where(PropertyLink.category == category)
    rows = (await session.exec(
        query.order_by(PropertyLink.created_at, PropertyLink.id)
    )).all()
    return [PropertyLinkOut(**r.model_dump(exclude={"created_by_user_id"})) for r in rows]


@router.post("/{property_id}/links", response_model=PropertyLinkOut, status_code=201)
async def create_property_link(
    property_id: int,
    body: PropertyLinkIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _require_property(session, property_id, perms)
    if body.category not in ("general", "booking_admin"):
        raise HTTPException(422, "category must be 'general' or 'booking_admin'")
    link = PropertyLink(
        property_id=prop.id, label=body.label, url=body.url,
        category=body.category, created_by_user_id=user.id,
    )
    session.add(link)
    await session.commit()
    await session.refresh(link)
    return PropertyLinkOut(**link.model_dump(exclude={"created_by_user_id"}))


# ── iCal sync ────────────────────────────────────────────────────

@router.post(
    "/{property_id}/sync-ical", response_model=list[SyncResultOut],
    dependencies=[Depends(instance_arming.require_request("feeds"))],
)
async def sync_ical(
    property_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Manual refresh of every configured feed (no scheduler). A failing feed
    reports its error in-line instead of failing the other platform's sync.

    Off unless ICAL_SYNC_ENABLED (GS-1): bookings arrive from the NightsBridge
    mails, and the two sources together produce exactly the ghost blocks the
    switch-off was meant to end."""
    if not settings.ical_sync_enabled:
        raise HTTPException(
            409,
            "The calendar feed sync is switched off: bookings now arrive from the "
            "NightsBridge booking mails.",
        )
    prop = await _require_property(session, property_id, perms)
    # The feeds belong to the unit — one listing per rentable unit (Session RS,
    # A.5). Deliberately NOT run across all children instead: that would be a
    # second, unrequested feature, and a sync that silently covered other
    # properties is worse than one that refuses.
    if await property_tree.has_children(session, prop.id):
        raise HTTPException(
            422, "This building has units — sync the unit's feed, not the building"
        )
    if not prop.ical_url_airbnb and not prop.ical_url_booking:
        raise HTTPException(400, "No iCal feed URL configured on this property")
    results = await ical_import.sync_property(session, prop)
    await session.commit()
    return [SyncResultOut(**r.__dict__) for r in results]


# ── Ledger + ROI ─────────────────────────────────────────────────

@router.get("/{property_id}/ledger", response_model=list[LedgerEntryOut])
async def list_ledger(
    property_id: int,
    entry_type: Optional[str] = Query(default=None),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    booking_id: Optional[int] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _require_property(session, property_id, perms)
    # Widened to the whole building (Session RS, A.4) — and this is the normal
    # case, not an edge one: `recalc_derived_entries` writes every automatic row
    # with `booking.property_id`, and bookings only sit on leaves. Without the
    # widening a building would show ROI tiles over six-figure sums above a list
    # with zero rows.
    _, scope_ids = await property_tree.finance_scope(session, prop)
    query = select(PropertyLedgerEntry).where(
        PropertyLedgerEntry.property_id.in_(scope_ids)  # type: ignore[attr-defined]
    )
    if entry_type:
        query = query.where(PropertyLedgerEntry.entry_type == entry_type)
    if date_from:
        query = query.where(PropertyLedgerEntry.entry_date >= date_from)
    if date_to:
        query = query.where(PropertyLedgerEntry.entry_date <= date_to)
    if booking_id:
        query = query.where(PropertyLedgerEntry.booking_id == booking_id)
    rows = (await session.exec(
        query.order_by(PropertyLedgerEntry.entry_date.desc(), PropertyLedgerEntry.id.desc())  # type: ignore[attr-defined]
    )).all()
    return [_ledger_out(r) for r in rows]


@router.post("/{property_id}/ledger", response_model=LedgerEntryOut, status_code=201)
async def create_ledger_entry(
    property_id: int,
    body: LedgerEntryIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    prop = await _require_property(session, property_id, perms)
    _validate_category(body.entry_type, body.category)
    if body.booking_id is not None:
        booking = await session.get(Booking, body.booking_id)
        if not booking or booking.property_id != prop.id:
            raise HTTPException(422, "booking_id does not belong to this property")
    entry = PropertyLedgerEntry(
        property_id=prop.id,
        booking_id=body.booking_id,
        entry_type=body.entry_type,
        category=body.category,
        amount=body.amount,
        entry_date=body.entry_date,
        note=body.note,
        is_auto=False,
        created_by_user_id=user.id,
    )
    session.add(entry)
    await session.commit()
    await session.refresh(entry)
    return _ledger_out(entry)


@router.get("/{property_id}/roi", response_model=PropertyRoiScopeOut)
async def property_roi(
    property_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """ROI of the BUILDING this property belongs to (Session RS, A.4).

    Asking a unit answers with its building's figures and names the scope, so
    the caller can tell whose number it is. The unit branch has no UI consumer
    after A.7 — the finance tab lives on the building — and exists only so that
    a direct call on /properties/{unit}/roi does not return a misleading zero.
    Do not build a display on it.
    """
    prop = await _require_property(session, property_id, perms)
    scope, scope_ids = await property_tree.finance_scope(session, prop)
    summary = await property_finance.aggregate_roi(session, scope_ids)
    return PropertyRoiScopeOut(
        scope_property_id=scope.id,
        scope_property_name=scope.name,
        **_roi_out(summary).model_dump(),
    )


# ── Property checklist (standalone + booking items) ──────────────

@router.get("/{property_id}/checklist", response_model=list[ChecklistItemOut])
async def property_checklist(
    property_id: int,
    booking_id: Optional[int] = Query(default=None),
    standalone_only: bool = Query(default=False),
    open_only: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _require_property(session, property_id, perms)
    # Recurrence on completion, materialised lazily on read (auto-overdue
    # pattern): a fully completed recurring round spawns the next one here.
    if await booking_checklists.ensure_recurring_rounds(session, property_id):
        await session.commit()
    query = select(ChecklistItem).where(ChecklistItem.property_id == property_id)
    if booking_id is not None:
        query = query.where(ChecklistItem.booking_id == booking_id)
    if standalone_only:
        query = query.where(ChecklistItem.booking_id == None)  # noqa: E711
    if open_only:
        query = query.where(ChecklistItem.completed_at == None)  # noqa: E711
    items = (await session.exec(
        query.order_by(ChecklistItem.due_date, ChecklistItem.sort_order, ChecklistItem.id)
    )).all()
    return await checklist_items_out(session, list(items))


@router.post("/{property_id}/checklist", response_model=ChecklistItemOut, status_code=201)
async def add_checklist_item(
    property_id: int,
    body: ChecklistItemIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Ad-hoc item — standalone by default, attached to a stay when booking_id
    is given."""
    prop = await _require_property(session, property_id, perms)
    if body.booking_id is not None:
        booking = await session.get(Booking, body.booking_id)
        if not booking or booking.property_id != prop.id:
            raise HTTPException(422, "booking_id does not belong to this property")
    item = ChecklistItem(
        property_id=prop.id,
        booking_id=body.booking_id,
        title=body.title,
        group_name=body.group_name,
        due_date=body.due_date,
        sort_order=body.sort_order,
        created_by_user_id=user.id,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return (await checklist_items_out(session, [item]))[0]


@router.post("/{property_id}/checklist/rounds", response_model=list[ChecklistItemOut], status_code=201)
async def start_checklist_round(
    property_id: int,
    body: StartRoundIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Start a round of a STANDALONE list (maintenance, amenities check) — the
    first round is always a deliberate human action; recurrence takes over
    afterwards. Refuses while a round of the same list is still open."""
    prop = await _require_property(session, property_id, perms)
    template = await session.get(ChecklistTemplate, body.template_id)
    # A "Default — all properties" standalone template (property_id NULL) runs
    # on every property, so it is valid here too — only a template pinned to a
    # DIFFERENT property is rejected. Since Session RS a template pinned to this
    # unit's BUILDING counts as available too (A.3b); note the condition is
    # NEGATED, so the building id joins the allowed set.
    allowed_ids: tuple = (None, *property_tree.template_property_ids(prop))
    if (not template or template.kind != "standalone"
            or template.property_id not in allowed_ids):
        raise HTTPException(422, "template_id is not a standalone list available to this property")
    open_items = (await session.exec(
        select(ChecklistItem).where(
            ChecklistItem.property_id == property_id,
            ChecklistItem.booking_id == None,  # noqa: E711
            ChecklistItem.group_name == template.name,
            ChecklistItem.completed_at == None,  # noqa: E711
        ).limit(1)
    )).first()
    if open_items:
        raise HTTPException(409, "A round of this list is still open — finish it first")
    items = await booking_checklists.start_round(
        session, template, property_id=property_id, due_date=body.due_date
    )
    await session.commit()
    for item in items:
        await session.refresh(item)
    return await checklist_items_out(session, items)
