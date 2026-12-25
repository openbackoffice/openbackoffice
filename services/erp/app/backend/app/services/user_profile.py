"""A user's own contact details, kept as a normal CRM person (D52).

the operator, 2026-07-25: "Jeder nutzer soll seine daten erfassen können (was wir von
externen personen erfassen, das fliesst auch von internen personen ins crm) So
können alle alles relevante der anderen mitarbeiter sehen."

The design consequence worth stating plainly: there is no second set of contact
columns on `users`. The profile page edits a row in `persons`, linked through
`users.person_id`. One record means the team directory cannot drift out of sync
with the contact list, and it means the person's card, birthday layer, tasks and
knowledge links all work for colleagues exactly as they do for a supplier.

This differs from the Session-4g employee sync in one deliberate way: that one
is a CREATE-ONLY copy, because a personnel file and a contact card are two
records with two owners and a two-way sync would need a conflict story. Here
there is only one owner — the user themself — so the sync runs on every save.

What is NOT copied, and must not be: anything from the personnel file. Salary,
bank details, ID numbers and leave live in the staff module (class 4,
tenant-bound). A team directory answers "what is a colleague’s mobile number", not
"what does a colleague earn".
"""
import logging
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.person import Person
from app.models.tag import ContactTag, Tag
from app.models.user import User

logger = logging.getLogger(__name__)

TEAM_TAG_NAME = "Team"
TEAM_TAG_COLOR = "#7c3aed"  # violet-600 — distinct from the "Employee" cyan

#: Fields the profile page owns on the linked person. Everything else on the
#: person (tags, notes, relationships, KB links) stays editable in the CRM as
#: usual — this is a contact card the user maintains, not a locked record.
PROFILE_FIELDS = (
    "phone",
    "phone_secondary",
    "secondary_email",
    "birthday",
    "show_birthday_in_calendar",
    "address",
)


def split_name(full_name: str) -> tuple[str, str]:
    """"the operator" -> ("the operator", "the operator"). Single-word names repeat.

    `users.name` is one field and `persons` wants two. Re-derived on every sync
    so an admin renaming a user carries through, and a single-word name still
    satisfies the person's NOT NULL last_name rather than failing the save.
    """
    parts = full_name.strip().split()
    if not parts:
        return ("?", "?")
    if len(parts) == 1:
        return (parts[0], parts[0])
    return (parts[0], " ".join(parts[1:]))


async def _ensure_team_tag(session: AsyncSession, person_id: int) -> None:
    tag = (await session.exec(select(Tag).where(Tag.name == TEAM_TAG_NAME))).first()
    if not tag:
        tag = Tag(name=TEAM_TAG_NAME, color=TEAM_TAG_COLOR)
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


async def sync_user_to_crm(
    user: User, session: AsyncSession, updates: Optional[dict] = None
) -> Person:
    """Create or update the CRM person behind a user, and apply `updates` to it.

    Caller commits. Returns the person so the endpoint can report its id.
    """
    person: Optional[Person] = None
    if user.person_id is not None:
        person = await session.get(Person, user.person_id)
        if person is None:
            # The person was hard-deleted from the CRM. Drop the dangling link
            # and fall through to the match/create path rather than blowing up
            # on a profile save.
            logger.warning("user %s pointed at missing person %s", user.id, user.person_id)
            user.person_id = None

    if person is None:
        # Same rule as the employee sync (4g): exact primary-email match, never
        # a name match. Two different John Smiths would happily merge on a name;
        # an email is the one identifier both sides spell the same way. This is
        # what links the operator’s login to the CRM card he already has instead of
        # producing a second the operator.
        person = (await session.exec(
            select(Person).where(Person.primary_email == user.email)
        )).first()

    first, last = split_name(user.name)
    if person is None:
        person = Person(
            first_name=first,
            last_name=last,
            primary_email=user.email,
            tenant_id=user.default_tenant_id,
        )
        session.add(person)
        await session.flush()
    else:
        person.first_name = first
        person.last_name = last
        # The login address is authoritative — it is how the person was matched
        # and how colleagues will reach them.
        person.primary_email = user.email
        # A team member who was archived in the CRM but still logs in is a
        # contradiction; saving their profile brings the card back.
        person.is_archived = False

    for field, value in (updates or {}).items():
        if field not in PROFILE_FIELDS:
            continue
        setattr(person, field, value)

    session.add(person)
    await _ensure_team_tag(session, person.id)
    user.person_id = person.id
    session.add(user)
    return person
