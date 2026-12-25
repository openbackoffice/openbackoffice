"""The housekeeping link of a stay (HK-1, 2026-10-16).

the operator: "QR code zur checkliste oder ausgedruckt. wäre cool wenn dies ohne
login abhakbar ist". Scope sync: one link per STAY (not per unit, not a
housekeeping login), behind it a dedicated "Housekeeping turnover" list that
attaches itself to the stay if nothing is attached yet.

**The token is derived, not stored**: `<booking id>-<HMAC(secret key, id)>`.
It has to appear again and again — on the booking page and on every Monday's
week sheet — so a random token would need a table only to be looked up again,
and a database copy alone yields no working link either way. 22 characters of
URL-safe base64 are 132 bits; the id in front only routes the lookup.

**It expires by date, not by use**: valid until `VALID_DAYS_AFTER_CHECK_OUT`
days after departure. Derived from the booking at every request, so moving a
stay moves its link's lifetime with it. A cancelled stay has no link.

What the holder can do is deliberately narrow: read the unit's name, the
stay's dates and guest count, the checklist and the inventory list, and tick
or untick items of THIS stay. No guest name, no contact, no money — the link
gets forwarded to whoever cleans that day, and a printed sheet lies around.
"""
import base64
import hashlib
import hmac
import logging
from datetime import date, timedelta
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.booking import Booking
from app.models.checklist import ChecklistItem, ChecklistTemplate, ChecklistTemplateItem
from app.services import booking_checklists

logger = logging.getLogger(__name__)

VALID_DAYS_AFTER_CHECK_OUT = 3

TEMPLATE_NAME = "Housekeeping turnover"
# The cleaning half of "Guest stay — default" plus the inventory count; the
# office half (confirm arrival time, send directions, hand over keys) stays
# there. A starting point the operator edits under Rentals › Templates.
TEMPLATE_ITEMS: list[dict] = [
    {"title": "Prepare the unit: linen, towels, welcome tray", "anchor": "check_in", "offset_days": -1},
    {"title": "Check consumables: coffee, tea, soap, toilet paper", "anchor": "check_in", "offset_days": -1},
    {"title": "Test wifi and hot water", "anchor": "check_in", "offset_days": -1},
    {"title": "Check for belongings left behind", "anchor": "check_out", "offset_days": 0},
    {"title": "Count the inventory against the list", "kind": "inventory_check",
     "anchor": "check_out", "offset_days": 0},
    {"title": "Note any damage or anything to repair", "anchor": "check_out", "offset_days": 0},
    {"title": "Strip beds, wash linen and towels", "anchor": "check_out", "offset_days": 0},
    {"title": "Clean kitchen: fridge, surfaces, appliances, bin", "anchor": "check_out", "offset_days": 0},
    {"title": "Clean bathroom and restock", "anchor": "check_out", "offset_days": 0},
    {"title": "Clean bedroom and living area, make up beds", "anchor": "check_out", "offset_days": 0},
    {"title": "Restock consumables for the next guest", "anchor": "check_out", "offset_days": 0},
]

_MAC_CHARS = 22


def _mac(booking_id: int) -> str:
    digest = hmac.new(
        settings.secret_key.encode(), f"housekeeping:{booking_id}".encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()[:_MAC_CHARS]


def token_for(booking_id: int) -> str:
    return f"{booking_id}-{_mac(booking_id)}"


def public_url(booking_id: int) -> str:
    """Canonical external address, like receipt and pay links: the phone that
    scans the sheet is on mobile data, not on the office LAN."""
    return f"{settings.frontend_base_url}/hk/{token_for(booking_id)}"


def booking_id_of(token: str) -> Optional[int]:
    """The booking id a well-formed, correctly signed token names — or None.
    Constant-time comparison; the id alone proves nothing."""
    head, sep, mac = token.partition("-")
    if not sep or not head.isdigit() or len(head) > 12:
        return None
    booking_id = int(head)
    if not hmac.compare_digest(mac.encode(), _mac(booking_id).encode()):
        return None
    return booking_id


def valid_until(booking: Booking) -> date:
    return booking.check_out + timedelta(days=VALID_DAYS_AFTER_CHECK_OUT)


def usable(booking: Booking, today: date) -> bool:
    return booking.status in ("confirmed", "completed") and today <= valid_until(booking)


async def ensure_template(session: AsyncSession) -> ChecklistTemplate:
    """Idempotent by name among the global templates, like the default seed.
    A template the operator renamed is no longer found and a fresh one appears —
    the same rule the default template has lived with since session 5."""
    existing = (await session.exec(
        select(ChecklistTemplate).where(
            ChecklistTemplate.property_id == None,  # noqa: E711
            ChecklistTemplate.name == TEMPLATE_NAME,
        )
    )).first()
    if existing:
        return existing
    template = ChecklistTemplate(property_id=None, name=TEMPLATE_NAME, kind="booking")
    session.add(template)
    await session.flush()
    for order, item in enumerate(TEMPLATE_ITEMS):
        session.add(ChecklistTemplateItem(
            template_id=template.id, title=item["title"], kind=item.get("kind", "generic"),
            anchor=item["anchor"], offset_days=item["offset_days"], sort_order=order,
        ))
    await session.flush()
    logger.info("Housekeeping template created (id %s)", template.id)
    return template


async def ensure_list(session: AsyncSession, booking: Booking) -> bool:
    """Attach the housekeeping list when the stay has no list at all yet.
    A stay that already carries one (attached by hand) keeps exactly that —
    the link shows what the office chose. Returns whether it attached; the
    caller commits."""
    has_items = (await session.exec(
        select(ChecklistItem.id).where(ChecklistItem.booking_id == booking.id).limit(1)
    )).first()
    if has_items is not None:
        return False
    template = await ensure_template(session)
    await booking_checklists.instantiate_template_for_booking(session, booking, template)
    return True
