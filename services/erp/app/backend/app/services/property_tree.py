"""
The building/unit tree over `properties` (Session RS, 2026-08-15).

ONE rule carries the whole block: a building is a container and is never
booked; bookable is whatever has no children. A house rented out as a whole is
therefore itself a unit — possibly next to the apartments under the same root.

Exactly TWO levels. That is enforced in the API layer (a parent must itself have
`parent_id IS NULL`), and everything here relies on it: `root_of` does ONE
lookup rather than walking, and no function in this module can loop.

Three jobs live here:

1. **Inheritance** — five fields a unit takes from its building when it leaves
   them empty (`INHERITED_FIELDS`). Not on the model, because the model has no
   session and the root has to be read.
2. **The finance scope** — which property ids a ROI or ledger view covers. Both
   are kept per BUILDING, and `finance_scope()` is the single place that says so.
3. **The shape questions** the guards ask: has this property children, is it a
   unit.
"""
from typing import Optional, Sequence

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.property import Property

#: The five fields a unit inherits from its building when its own value is
#: empty. They describe the PLACE, and the place is the building:
#: where it stands, how to drive there, the house guide, and the prepaid meter
#: that sits on the wall of the building.
#:
#: Everything else deliberately does NOT inherit, because there is one listing
#: per rentable unit: name, description, type, bedrooms, max_guests, the two
#: listing URLs, the two iCal feed URLs, is_active.
#:
#: `property_links` and `property_files` do not inherit either — they stay where
#: they were created. Left open on purpose in Session RS.
INHERITED_FIELDS: tuple[str, ...] = (
    "address",
    "google_maps_url",
    "guest_booklet_url",
    "electricity_meter_number",
    "electricity_price_per_kwh",
)


#: The colour tokens a unit can carry in the calendars (GS-2), in the order of
#: the validated categorical set (docs/design-system.md → Data colour). The
#: frontend maps each to its hex and its chip ramp (`lib/calendarColors.ts`).
#: The ORDER is the automatic fallback (`id % 8`), the same rule the booking
#: calendar used before GS-2, so a unit without a colour keeps the one it had.
CALENDAR_COLORS: tuple[str, ...] = (
    "blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red",
)


def calendar_color(prop: Property, root: Optional[Property]) -> str:
    """The unit's own colour, else its building's, else the automatic one.

    NOT one of INHERITED_FIELDS on purpose: those replace the unit's value in
    `PropertyOut`, and the edit form would then save the building's colour as
    the unit's own. Here the own value and the effective one travel apart.
    Same company rule as `effective_values`: nothing crosses a broken tree."""
    if prop.calendar_color in CALENDAR_COLORS:
        return prop.calendar_color
    if (
        root is not None and root.id != prop.id and root.tenant_id == prop.tenant_id
        and root.calendar_color in CALENDAR_COLORS
    ):
        return root.calendar_color
    return CALENDAR_COLORS[(prop.id or 0) % len(CALENDAR_COLORS)]


def _is_empty(value) -> bool:
    """Blank string counts as empty, so a field cleared in the UI inherits
    again rather than shadowing the building with "" forever."""
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


# ── Shape ────────────────────────────────────────────────────────

async def child_ids(session: AsyncSession, property_id: int) -> list[int]:
    return list((await session.exec(
        select(Property.id).where(Property.parent_id == property_id)  # type: ignore[arg-type]
    )).all())


async def has_children(session: AsyncSession, property_id: int) -> bool:
    return (await session.exec(
        select(Property.id).where(Property.parent_id == property_id).limit(1)  # type: ignore[arg-type]
    )).first() is not None


async def root_of(session: AsyncSession, prop: Property) -> Optional[Property]:
    """The building this unit belongs to, or None when `prop` IS a root.

    Reads with `session.get`, which bypasses `_require_property` — deliberately.
    The caller has already been authorised for `prop`; this function must not
    assume the WRITE paths kept the tenant invariant, which is why
    `effective_values` re-checks the company before inheriting anything.
    """
    if prop.parent_id is None:
        return None
    return await session.get(Property, prop.parent_id)


# ── Inheritance ──────────────────────────────────────────────────

def effective_values(
    prop: Property, root: Optional[Property]
) -> tuple[dict, list[str]]:
    """(effective values for INHERITED_FIELDS, names actually inherited).

    The tenant check here is the LAST line of the three that guard the company
    boundary (the other two sit on POST and PUT). A unit whose building somehow
    belongs to another company inherits nothing at all: it returns its own
    (empty) values and an empty `inherited_fields`. Leaking an address across
    companies through a broken tree would be silent, and silence is the whole
    problem with this class of bug.
    """
    values = {field: getattr(prop, field) for field in INHERITED_FIELDS}
    if root is None or root.id == prop.id or root.tenant_id != prop.tenant_id:
        return values, []

    inherited: list[str] = []
    for field in INHERITED_FIELDS:
        if _is_empty(values[field]) and not _is_empty(getattr(root, field)):
            values[field] = getattr(root, field)
            inherited.append(field)
    return values, inherited


async def effective_property(
    session: AsyncSession, prop: Property
) -> tuple[dict, list[str]]:
    """`effective_values` for callers that hold only the property."""
    return effective_values(prop, await root_of(session, prop))


# ── Finance scope (A.4) ──────────────────────────────────────────

async def finance_scope(
    session: AsyncSession, prop: Property
) -> tuple[Property, list[int]]:
    """(the building the figures belong to, every property id they cover).

    ROI and ledger are reported PER BUILDING, and this is the only place that
    decides it. The reason it is not optional: `property_finance.
    recalc_derived_entries` writes every automatic row with
    `booking.property_id`, and bookings only ever sit on leaves — so in a
    building with units, practically ALL income and electricity cost lands on a
    child. A building that aggregated the ROI but not the ledger would show
    six-figure tiles above an empty list, with "Net result = income - expenses"
    printed underneath and not adding up.

    For a standalone property (no parent, no children — which is every property
    before this session) it returns `(prop, [prop.id])`: exactly today's
    behaviour.
    """
    root = await root_of(session, prop)
    scope = root if root is not None and root.tenant_id == prop.tenant_id else prop
    return scope, [scope.id] + await child_ids(session, scope.id)


# ── Template resolution (A.3b) ───────────────────────────────────

def template_property_ids(prop: Property) -> list[int]:
    """The property ids a template lookup for this property may match, most
    specific FIRST: the leaf, then its building. `None` (global) is added by the
    callers, which is where the third stage of the fallback lives.

    Without this, templates pinned to a BUILDING stop applying the moment its
    apartments become children — no error, no message, just a different mail,
    because both lookups fall back to the global default.
    """
    if prop.parent_id is None:
        return [prop.id]
    return [prop.id, prop.parent_id]


async def load_roots_and_children(
    session: AsyncSession, props: Sequence[Property]
) -> tuple[dict[int, Property], dict[int, list[int]]]:
    """Preload for LIST responses: (roots by id, child ids by parent id).

    One select for the roots and one for the children, both over the whole page
    — a lookup per property is exactly the n+1 that `inherited_fields` and
    `child_ids` exist to avoid.
    """
    parent_ids = {p.parent_id for p in props if p.parent_id is not None}
    own_ids = [p.id for p in props if p.id is not None]

    roots: dict[int, Property] = {p.id: p for p in props if p.parent_id is None}
    missing = parent_ids - set(roots)
    if missing:
        for row in (await session.exec(
            select(Property).where(Property.id.in_(missing))  # type: ignore[attr-defined]
        )).all():
            roots[row.id] = row

    children: dict[int, list[int]] = {}
    if own_ids:
        rows = (await session.exec(
            select(Property.id, Property.parent_id).where(
                Property.parent_id.in_(own_ids)  # type: ignore[attr-defined]
            )
        )).all()
        for child_id, parent_id in rows:
            children.setdefault(parent_id, []).append(child_id)
    return roots, children
