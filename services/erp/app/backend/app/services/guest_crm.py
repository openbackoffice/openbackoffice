"""
Guest → CRM person, the 4g employee pattern applied to bookings (MVP-spec
module 6, decided 2026-07-19): a guest with contact details becomes a perfectly
normal CRM person — property's company as the tenant badge, the "Guest" tag,
contact data only. Create-only copy, no update sync (same snapshot reasoning
as staff_onboarding), with one exception since 2026-10-11: a booking address
fills an EMPTY email slot of its linked person (`_fill_email_gap`).

Refinement over 4g: employees always have a name on file, guests often don't —
iCal imports carry NO guest details at all. A NAME is therefore the one
requirement: it is the minimum a contact card needs, and iCal never writes one
(it writes `ical_summary`), so imports cannot flood the CRM. That also covers
the follow-up path: an imported booking gets its guest details typed in later,
and the CRM person appears then.

An email used to be required as well, because it was the only dedup anchor we
trusted. Airbnb ended that (the operator, 2026-07-26): anonymised @guest.airbnb.com
addresses are gone and everything runs through the platform, so an
email-gated CRM would simply never see an Airbnb guest again.

The anchor is therefore email, phone or name, in that order, first hit wins
(the operator’s decision, same day, over the safer proposal of never merging without
an email). The order matters: it runs strongest evidence first, so a name
collision can only decide a case that email and phone could not. The one
guard kept against the known cost — two different people with the same name
merging into one file — is that a candidate is rejected when both sides carry
an email and the two differ, because two different addresses are positive
proof of two different accounts.
"""
import logging
import re
from datetime import datetime
from typing import Optional

from sqlalchemy import func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.tags import DEFAULT_TAG_COLOR
from app.models.booking import Booking
from app.models.crm_note import CrmNote
from app.models.person import Person
from app.models.property import Property
from app.models.tag import ContactTag, Tag

logger = logging.getLogger(__name__)

GUEST_TAG_NAME = "Guest"
# The same colour `DEFAULT_TAGS` seeds, so a Guest tag created lazily here and
# one created by the seed are not two different-looking badges.
GUEST_TAG_COLOR = DEFAULT_TAG_COLOR

_CHANNEL_LABELS = {
    "airbnb": "Airbnb", "booking_com": "Booking.com", "direct": "Direct", "referral": "Referral",
}


def _booking_note_content(booking: Booking, prop: Optional[Property] = None) -> str:
    """Test round #9: 'booking.com booking DD.MM.JJJJ → DD.MM.JJJJ' plus the
    link to the booking — CRM notes render markdown, so the link is clickable.
    (The date range uses an arrow, not a dash — project rule: no typographic
    dashes in user-visible text.) GS-BTC adds the unit: a guest with two stays
    on the same dates (Ali, Airbnb cottage cancelled, studio booked direct)
    is otherwise two identical lines."""
    label = _CHANNEL_LABELS.get(booking.channel or "", booking.channel or "Rental")
    unit = f", {prop.name}" if prop is not None else ""
    return (
        f"{label} booking {booking.check_in.strftime('%d.%m.%Y')} → "
        f"{booking.check_out.strftime('%d.%m.%Y')}{unit} · "
        f"[Open booking](/rentals/bookings/{booking.id})"
    )


async def _ensure_guest_tag(session: AsyncSession, person_id: int) -> None:
    """Same mechanics as staff_onboarding's employee tag: global tag, created on
    first use ("Guest" is normally seeded already), attached at most once."""
    tag = (await session.exec(select(Tag).where(Tag.name == GUEST_TAG_NAME))).first()
    if not tag:
        tag = Tag(name=GUEST_TAG_NAME, color=GUEST_TAG_COLOR)
        session.add(tag)
        await session.flush()
    existing = (await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag.id,
            ContactTag.target_type == "person",
            ContactTag.target_id == person_id,
        )
    )).first()
    if not existing:
        session.add(ContactTag(tag_id=tag.id, target_type="person", target_id=person_id))


def _split_guest_name(guest_name: str) -> tuple[str, str]:
    """"Anna de Wet" → ("Anna", "de Wet"); a single word becomes the first name
    with an empty last name — better than blocking the sync on name shape."""
    parts = guest_name.strip().split(" ", 1)
    return (parts[0], parts[1] if len(parts) > 1 else "")


# The last nine digits of a number, which is what makes "+27 82 123 4567" and
# "082 123 4567" the same phone: the country code and the trunk zero are
# exactly what differs between the two ways of writing one SA mobile. Shorter
# strings return None rather than a loose key, so a half-typed number never
# matches a stranger.
_PHONE_KEY_LEN = 9


def _phone_key(raw: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", raw or "")
    return digits[-_PHONE_KEY_LEN:] if len(digits) >= _PHONE_KEY_LEN else None


def _phone_key_sql(column):
    """The same normalisation as `_phone_key`, evaluated by the database."""
    return func.right(func.regexp_replace(column, r"\D", "", "g"), _PHONE_KEY_LEN)


def _emails_contradict(booking_email: Optional[str], person_email: Optional[str]) -> bool:
    """Two addresses that are both filled in and different are the one piece of
    positive evidence we have that a name or phone hit is the wrong person."""
    if not booking_email or not person_email:
        return False
    return booking_email.strip().lower() != person_email.strip().lower()


#: Shape only: one @, something before it, a dotted domain after it, no spaces.
#: Deliberately not `EmailStr`: that rejects reserved domains such as
#: `local.test`, and what this guards against is a NAME in the address field
#: ("Dey", booking 44 on the bot, 2026-10-11), which the mail server refused
#: with "recipient address must contain a domain" only when the mail was sent.
_EMAIL_SHAPE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")


def looks_like_email(value: Optional[str]) -> bool:
    return bool(value) and _EMAIL_SHAPE.fullmatch(value.strip()) is not None


def _fill_email_gap(person: Person, booking_email: Optional[str]) -> None:
    """The one exception to create-only (the operator, 2026-10-11): an address typed
    into an already-linked booking reaches its CRM person when the person has
    an EMPTY slot for it. Primary first, then secondary; an address already on
    file anywhere is left alone, and nothing filled in is ever overwritten.

    Without it a corrected booking address lived only on the booking: the
    guest's replies from it matched nobody, and neither did the mails sent to
    it (Paul Heyn's booking confirmation). Only for a booking that is ALREADY
    linked: a fresh name-only match (D70) could be the wrong person, and an
    address written into that one would make the mistake stick.
    """
    email = (booking_email or "").strip()
    if not email:
        return
    known = {(e or "").strip().lower() for e in (person.primary_email, person.secondary_email)}
    if email.lower() in known:
        return
    if not person.primary_email:
        person.primary_email = email
    elif not person.secondary_email:
        person.secondary_email = email
    else:
        return
    person.updated_at = datetime.utcnow()
    logger.info("Guest CRM: added booking address to person %s", person.id)


async def _find_matching_person(
    session: AsyncSession, booking: Booking
) -> tuple[Optional[Person], Optional[str]]:
    """Email, then phone, then name — returns (person, basis) so the caller can
    say WHICH anchor decided it (D70: a name-only hit deserves a warning in the
    UI, because it is the one case that can silently merge two people).
    Deactivated contacts are never matched — they were deactivated on purpose,
    and reviving one silently through a booking would undo that decision."""
    active = Person.is_archived == False  # noqa: E712

    if booking.guest_email:
        person = (await session.exec(
            select(Person)
            .where(active, func.lower(Person.primary_email) == booking.guest_email.strip().lower())
            .order_by(Person.id)
        )).first()
        if person:
            return person, "email"

    # `order_by(id)` on both fallbacks: with more than one candidate the same
    # booking must always land on the same contact, run after run.
    phone_key = _phone_key(booking.guest_phone)
    if phone_key:
        candidates = (await session.exec(
            select(Person)
            .where(
                active,
                or_(
                    _phone_key_sql(Person.phone) == phone_key,
                    _phone_key_sql(Person.phone_secondary) == phone_key,
                ),
            )
            .order_by(Person.id)
        )).all()
        for person in candidates:
            if not _emails_contradict(booking.guest_email, person.primary_email):
                return person, "phone"

    if booking.guest_name:
        first_name, last_name = _split_guest_name(booking.guest_name)
        candidates = (await session.exec(
            select(Person)
            .where(
                active,
                func.lower(Person.first_name) == first_name.lower(),
                func.lower(Person.last_name) == last_name.lower(),
            )
            .order_by(Person.id)
        )).all()
        for person in candidates:
            if not _emails_contradict(booking.guest_email, person.primary_email):
                return person, "name"

    return None, None


async def ensure_guest_person(
    session: AsyncSession,
    booking: Booking,
    prop: Property,
    created_by_user_id: Optional[int],
    *,
    system_author: Optional[str] = None,
) -> tuple[Optional[Person], Optional[str]]:
    """Link or create the CRM person for a booking's guest. No-op until the
    booking carries a guest_name (see module docstring). Sets
    booking.crm_person_id; the caller commits.

    `system_author` is for callers with no user behind them (the NightsBridge
    mail import): the booking note is then written under that name instead of
    being skipped, which is what happened until GS-BTC.

    Returns (person, basis): basis is "email" | "phone" | "name" for a match,
    "created" for a fresh person, and None when nothing was decided on this
    save (already linked, or no guest name). D70 uses the "name" case to warn.
    """
    if booking.crm_person_id is not None:
        person = await session.get(Person, booking.crm_person_id)
        if person:
            await _ensure_guest_tag(session, person.id)
            _fill_email_gap(person, booking.guest_email)
            return person, None
        # Dangling id (person hard-deleted since) → fall through to match/create.

    if not booking.guest_name:
        return None, None

    person, basis = await _find_matching_person(session, booking)

    if person is None:
        basis = "created"
        first_name, last_name = _split_guest_name(booking.guest_name)
        person = Person(
            # The property's company is the badge (CRM tenant_id is a badge,
            # not a filter) — rentals operate under tenant B, so guests will
            # normally carry that badge.
            tenant_id=prop.tenant_id,
            first_name=first_name,
            last_name=last_name,
            primary_email=booking.guest_email,
            phone=booking.guest_phone,
            created_by_user_id=created_by_user_id,
        )
        session.add(person)
        await session.flush()  # need person.id for the link + tag
        logger.info("Guest CRM: created person %s for booking %s", person.id, booking.id)

    booking.crm_person_id = person.id
    session.add(booking)
    await _ensure_guest_tag(session, person.id)
    # One auto note per booking, written when the link is first made — the
    # person's history answers "which stays?" without opening the module.
    if created_by_user_id is not None or system_author:
        session.add(CrmNote(
            tenant_id=person.tenant_id,
            target_type="person",
            target_id=person.id,
            content=_booking_note_content(booking, prop),
            author_id=created_by_user_id,
            system_author=None if created_by_user_id is not None else system_author,
        ))
    return person, basis
