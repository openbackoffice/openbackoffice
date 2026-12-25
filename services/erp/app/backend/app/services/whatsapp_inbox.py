"""WA-FWD-1: what a forwarded WhatsApp notification means, and whose it is.

Pure functions plus one matcher. The router (`api/v1/whatsapp.py`) does the
HTTP; everything here is testable without it.

The matching order is the operator’s pick from the scope sync (2026-10-25): number
first, then the exact name, and only when exactly ONE contact qualifies. Two
"Anna Müller"s link to neither — a wrong link on a guest's card is worse than
none, because nobody goes looking for a mistake that looks like an answer.
"""
import re
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.models.booking import Booking
from app.models.person import Person
from app.models.property import Property

#: The Android package of WhatsApp Business. The only app accepted: the
#: forwarding app lets you tick any app on the phone, and this endpoint must
#: not become a way to pour the phone's banking notifications into the CRM.
WHATSAPP_BUSINESS_PACKAGE = "com.whatsapp.w4b"

#: Country calling codes for the locales `core/regional` offers. Only used to
#: read a local number ("082 123 4567") as international; a sender WhatsApp
#: shows by number always carries its "+" anyway.
_CALLING_CODES = {
    "ZA": "27", "CH": "41", "DE": "49", "AT": "43", "NL": "31", "GB": "44",
    "IE": "353", "US": "1", "CA": "1", "AU": "61", "NZ": "64",
}

#: "Anna Müller (2 messages)" / "Anna Müller (3 Nachrichten)". WhatsApp adds a
#: count to the title when several messages are pending; it is not the name.
_COUNT_SUFFIX = re.compile(r"\s*\(\d+\s+[^()]{1,20}\)\s*$")
#: A title that is a phone number and nothing else: WhatsApp shows unsaved
#: senders as "+27 82 123 4567". Seven digits minimum, so "Room 12" is a name.
_PHONE_TITLE = re.compile(r"^\+?[\d\s\-().]{7,}$")


def default_calling_code() -> Optional[str]:
    locale = regional.current().locale  # "en-ZA"
    return _CALLING_CODES.get(locale.rsplit("-", 1)[-1].upper())


def normalize_phone(raw: Optional[str], calling_code: Optional[str] = None) -> Optional[str]:
    """Digits with country code, or None when there are too few to be a number.

    "+27 82 123 4567", "0027821234567" and (in a ZA installation)
    "082 123 4567" all become "27821234567". Anything else is taken as it is
    written, digits only.
    """
    if not raw:
        return None
    text = raw.strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7:
        return None
    if text.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if digits.startswith("0") and calling_code:
        return calling_code + digits[1:]
    return digits


def clean_sender_label(title: str) -> str:
    return _COUNT_SUFFIX.sub("", title.strip()).strip()


def sender_phone_from_label(label: str) -> Optional[str]:
    """The number, when the title IS one; None for a name."""
    if not _PHONE_TITLE.match(label):
        return None
    return normalize_phone(label, default_calling_code())


def is_summary(title: str, source_name: Optional[str]) -> bool:
    """WhatsApp's own group summary ("WhatsApp Business · 3 new messages").

    Its title is the app's name, not a person. It carries nothing that the
    per-chat notification beside it does not, so it is dropped rather than
    filed as a message from somebody called "WhatsApp Business".
    """
    stripped = title.strip().casefold()
    if not stripped:
        return True
    names = {"whatsapp", "whatsapp business"}
    if source_name:
        names.add(source_name.strip().casefold())
    return stripped in names


def _name_key(text: str) -> str:
    return " ".join(text.split()).casefold()


async def match_person(
    session: AsyncSession, tenant_id: int, label: str, phone: Optional[str]
) -> tuple[Optional[int], Optional[str]]:
    """(person_id, match_type) or (None, None). Contacts of THIS company only.

    The CRM is cross-tenant, but the phone is tenant B's, and so are its guests:
    auto-linking a tenant B message to an tenant A card would be a guess across a
    line the user did not draw. Linking by hand on the card can cross it.
    Archived contacts are skipped for the same reason as two namesakes.
    """
    persons = (await session.exec(
        select(Person).where(Person.tenant_id == tenant_id, Person.is_archived == False)  # noqa: E712
    )).all()

    if phone:
        code = default_calling_code()
        hits = {
            p.id for p in persons
            if phone in (normalize_phone(p.phone, code), normalize_phone(p.phone_secondary, code))
        }
        if len(hits) == 1:
            return hits.pop(), "phone"
        if not hits:
            guests = (await session.exec(
                select(Booking.guest_phone, Booking.crm_person_id)
                .join(Property, Property.id == Booking.property_id)
                .where(
                    Property.tenant_id == tenant_id,
                    Booking.crm_person_id != None,  # noqa: E711
                    Booking.guest_phone != None,  # noqa: E711
                )
            )).all()
            active = {p.id for p in persons}
            booking_hits = {
                person_id for guest_phone, person_id in guests
                if person_id in active and normalize_phone(guest_phone, code) == phone
            }
            if len(booking_hits) == 1:
                return booking_hits.pop(), "booking_phone"
        # A number that matches several contacts or none: the name is not
        # consulted, because the title WAS the number — there is no name.
        return None, None

    key = _name_key(label)
    hits = {p.id for p in persons if _name_key(f"{p.first_name} {p.last_name}") == key}
    if len(hits) == 1:
        return hits.pop(), "name"
    return None, None
