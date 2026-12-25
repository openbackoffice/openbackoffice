"""
Checklists around a booking.

Until GS-1 every new confirmed stay got the resolved booking templates
instantiated automatically (generate-on-event). the operator’s review round
(2026-10-08) ended that: "bei Checklist hat es je Gast eine ellenlange Liste.
Ist eher kontraproduktiv, dann wird das nie genutzt und ignoriert. Reicht, wenn
bei Rentals diese Listen abrufbar sind." A list is now attached to a stay BY
HAND (POST /bookings/{id}/checklists), and the automatic path with its
unit > building > default resolution is gone. What a stay needs every time —
meter readings, indemnity status, the inventory sheet — sits on the booking
itself.

Due dates are derived from the template anchors (check_in/check_out +
offset_days). When the booking dates move, OPEN items are re-anchored;
completed items keep their history. Cancelling a booking removes its open
items (nothing left to do) and keeps completed ones (they happened).
"""
import logging
from datetime import timedelta
from typing import Optional

from sqlalchemy import or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import Booking
from app.models.checklist import (
    ChecklistItem,
    ChecklistTemplate,
    ChecklistTemplateItem,
)
from app.models.property import Property
from app.services import property_tree

logger = logging.getLogger(__name__)

#: The two item kinds that ask someone to walk out and read a prepaid meter.
METER_KINDS = ("meter_reading_start", "meter_reading_end")


async def _reads_a_meter(session: AsyncSession, property_id: Optional[int]) -> bool:
    """Whether this unit is read per guest at all (OWN-ELEC, 2026-12-21).

    The meter NUMBER on the unit is the switch: the operator’s studios draw their
    electricity through our own connection now, so no stay is metered any
    more — but an operator with prepaid meters keeps the feature by filling
    the number in. The EFFECTIVE value decides (`property_tree`), so a meter
    on the building's wall switches its units on, which is the common case:
    one meter, several apartments under one roof.
    """
    if property_id is None:
        return False
    prop = await session.get(Property, property_id)
    if prop is None:
        return False
    values, _ = await property_tree.effective_property(session, prop)
    number = values.get("electricity_meter_number")
    return bool(number and str(number).strip())

# The default flow seeded once per system (idempotent by template name).
# Only the -2d prep offset is the operator’s fixed requirement; everything else is a
# starting point he edits in the template settings instead of in code.
DEFAULT_TEMPLATE_NAME = "Guest stay — default"
DEFAULT_TEMPLATE_ITEMS: list[dict] = [
    {"title": "Prepare unit for guest", "kind": "generic",
     "anchor": "check_in", "offset_days": -2, "sort_order": 0},
    {"title": "Read electricity meter (before guest)", "kind": "meter_reading_start",
     "anchor": "check_in", "offset_days": 0, "sort_order": 1},
    {"title": "Read electricity meter (after guest)", "kind": "meter_reading_end",
     "anchor": "check_out", "offset_days": 0, "sort_order": 2},
    {"title": "Clean and reset unit", "kind": "generic",
     "anchor": "check_out", "offset_days": 0, "sort_order": 3},
]


async def seed_default_template(session: AsyncSession) -> tuple[ChecklistTemplate, bool]:
    """Idempotent: creates the default template once (matched by name among the
    property-independent templates). Returns (template, created)."""
    existing = (await session.exec(
        select(ChecklistTemplate).where(
            ChecklistTemplate.property_id == None,  # noqa: E711
            ChecklistTemplate.name == DEFAULT_TEMPLATE_NAME,
        )
    )).first()
    if existing:
        return existing, False

    template = ChecklistTemplate(property_id=None, name=DEFAULT_TEMPLATE_NAME)
    session.add(template)
    await session.flush()
    for item in DEFAULT_TEMPLATE_ITEMS:
        session.add(ChecklistTemplateItem(template_id=template.id, **item))
    logger.info("Checklist seed: default template created (id %s)", template.id)
    return template, True


def _due_date(booking: Booking, anchor: Optional[str], offset_days: int):
    if anchor == "check_in":
        return booking.check_in + timedelta(days=offset_days)
    if anchor == "check_out":
        return booking.check_out + timedelta(days=offset_days)
    return None


async def instantiate_template_for_booking(
    session: AsyncSession, booking: Booking, template: ChecklistTemplate
) -> list[ChecklistItem]:
    """Materialise ONE booking template's items for a stay — used by the
    automatic instantiation above and by the attach-later endpoint (test round
    #23/#25: existing bookings must be able to pick up a list created after
    them). Adds to the session; the caller commits."""
    template_items = (await session.exec(
        select(ChecklistTemplateItem)
        .where(ChecklistTemplateItem.template_id == template.id)
        .order_by(ChecklistTemplateItem.sort_order)
    )).all()
    # OWN-ELEC: a reminder to read a meter that does not exist is a chore that
    # can only ever be ticked off as a lie. Dropped at instantiation, not in
    # the template, so the template stays the operator's and a unit that gains
    # a meter number gets its reminders back on the next stay.
    if not await _reads_a_meter(session, booking.property_id):
        template_items = [t for t in template_items if t.kind not in METER_KINDS]
    items = [
        ChecklistItem(
            property_id=booking.property_id,
            booking_id=booking.id,
            template_item_id=t_item.id,
            title=t_item.title,
            kind=t_item.kind,
            # List-name snapshot — survives template edits (which null the
            # provenance link); the UI groups by it.
            group_name=template.name,
            due_date=_due_date(booking, t_item.anchor, t_item.offset_days),
            sort_order=t_item.sort_order,
        )
        for t_item in template_items
    ]
    for item in items:
        session.add(item)
    return items


async def reanchor_open_items(session: AsyncSession, booking: Booking) -> int:
    """Booking dates moved: recompute due dates of OPEN template-born items.
    Ad-hoc items (no template link) keep whatever due date a human gave them."""
    rows = (await session.exec(
        select(ChecklistItem, ChecklistTemplateItem)
        .join(ChecklistTemplateItem, ChecklistItem.template_item_id == ChecklistTemplateItem.id)  # type: ignore[arg-type]
        .where(
            ChecklistItem.booking_id == booking.id,
            ChecklistItem.completed_at == None,  # noqa: E711
        )
    )).all()
    for item, t_item in rows:
        item.due_date = _due_date(booking, t_item.anchor, t_item.offset_days)
        session.add(item)
    return len(rows)


async def remove_open_items(session: AsyncSession, booking_id: int) -> int:
    """Booking cancelled (or hard-deleted): open items disappear, completed
    items stay as history. Returns how many were removed."""
    rows = (await session.exec(
        select(ChecklistItem).where(
            ChecklistItem.booking_id == booking_id,
            ChecklistItem.completed_at == None,  # noqa: E711
        )
    )).all()
    for item in rows:
        await session.delete(item)
    return len(rows)


# ── Standalone rounds (finetuning round 1, 2026-07-21) ───────────

def _add_months(day, months: int):
    """Calendar-month addition, clamped to the target month's last day."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last_day = [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
                31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return day.replace(year=year, month=month, day=min(day.day, last_day))


async def start_round(
    session: AsyncSession, template: ChecklistTemplate, property_id: int, due_date=None,
) -> list[ChecklistItem]:
    """Materialise one round of a STANDALONE list ON a given property: live
    items (booking_id NULL) grouped under the template name. The property is
    passed explicitly, not read off the template — a "Default — all properties"
    standalone template (property_id NULL) runs on EVERY property, so the round
    belongs to the property it was started on, not to the template. Anchors/
    offsets are a booking concept and ignored here. Caller commits."""
    template_items = (await session.exec(
        select(ChecklistTemplateItem)
        .where(ChecklistTemplateItem.template_id == template.id)
        .order_by(ChecklistTemplateItem.sort_order)
    )).all()
    items = [
        ChecklistItem(
            property_id=property_id,
            booking_id=None,
            template_item_id=t_item.id,
            title=t_item.title,
            kind=t_item.kind,
            group_name=template.name,
            due_date=due_date,
            sort_order=t_item.sort_order,
        )
        for t_item in template_items
    ]
    for item in items:
        session.add(item)
    return items


async def ensure_recurring_rounds(session: AsyncSession, property_id: int) -> int:
    """Recurrence on completion, materialised lazily on read (no scheduler —
    same pattern as recurring tasks and lazy leave policies): for every
    standalone template with an interval, if at least one round ran and the
    latest is FULLY completed, start the next one due <last due + interval>.
    The FIRST round is always started by a human (a deliberate starting
    point). Adds to the session; the caller commits. Returns rounds created."""
    # Property-specific AND "Default — all properties" standalone templates —
    # a default recurring list recurs on every property it was started on.
    templates = (await session.exec(
        select(ChecklistTemplate).where(
            or_(
                ChecklistTemplate.property_id == property_id,
                ChecklistTemplate.property_id == None,  # noqa: E711
            ),
            ChecklistTemplate.kind == "standalone",
            ChecklistTemplate.recurrence_months != None,  # noqa: E711
        )
    )).all()

    created = 0
    for template in templates:
        rows = (await session.exec(
            select(ChecklistItem).where(
                ChecklistItem.property_id == property_id,
                ChecklistItem.booking_id == None,  # noqa: E711
                ChecklistItem.group_name == template.name,
            )
        )).all()
        if not rows:
            continue                          # never started — human's call
        if any(r.completed_at is None for r in rows):
            continue                          # a round is still open
        last_due = max((r.due_date for r in rows if r.due_date), default=None)
        if last_due is None:
            last_due = max(r.completed_at for r in rows).date()
        next_due = _add_months(last_due, template.recurrence_months)
        await start_round(session, template, property_id=property_id, due_date=next_due)
        created += 1
        logger.info(
            "Checklist recurrence: started round '%s' (property %s) due %s",
            template.name, property_id, next_due,
        )
    return created
