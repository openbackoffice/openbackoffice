from datetime import date, datetime
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlmodel import and_, select, or_
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.company import Company
from app.models.employee import Employee
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.tag import Tag, ContactTag
from app.models.tenant import Tenant
from app.api.v1 import meetings as meetings_api
from app.models.crm_note import CrmNote
from app.models.kb_link import KbLink
from app.models.marketing import NewsletterSubscriber
from app.models.whatsapp_message import WhatsAppMessage
from app.models.user import User
from app.services.contact_activity import Activity, last_activity
from app.services import identity_sync, kb_export
from app.api.v1.history import detach_follow_up_tasks as _detach_follow_up_tasks
from app.api.v1.suggestions import delete_suggestions_for as _delete_suggestions_for
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)

# CRM is a documented CROSS-TENANT module (decision 2026-07-10, Optimierungsrunde CRM):
# contacts are shared across tenant A and tenant B; tenant_id is a visible badge,
# not a view filter. Finance endpoints stay tenant-filtered.
#
# Session 12 adds the rights axis on top: "cross-tenant" means "not filtered by
# the ACTIVE company", never "visible to someone who may not see that company".
# A user restricted to tenant B sees tenant B contacts only. For the three directors
# (all companies) the added filter changes nothing.

router = APIRouter(prefix="/persons", tags=["persons"])

#: Address book for the mail composer (the operator’s extra round, 2026-07-29: "bei
#: 'neue Mail' beim tippen soll es auch aus dem crm die adressen matchen").
#: Its own prefix because it answers across BOTH contact tables, and its own
#: shape because the composer needs a name and an address, not a contact record.
#: Wired to the contacts module in router.py, not to mail: it serves CRM data,
#: and the rule there is that a sub-router follows the data, not the URL.
address_router = APIRouter(prefix="/contacts", tags=["contacts"])


#: Bank and folder fields (FB2) — a tuple so PersonCreate, PersonUpdate and
#: PersonOut cannot drift from each other; adding a column here reaches all
#: three places. Same shape on Company (in companies.py).
_PERSON_FB2_FIELDS = (
    "website",
    "profession",
    "bank_name",
    "bank_account_holder",
    "bank_account_number",
    "bank_branch_code",
    "bank_swift_bic",
    "onedrive_folder_url",
)


class PersonCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = PydField(min_length=1)
    last_name: str = PydField(min_length=1)
    tenant_id: Optional[int] = None  # default: creator's active tenant
    birthday: Optional[date] = None
    show_birthday_in_calendar: bool = False
    primary_email: Optional[str] = None
    secondary_email: Optional[str] = None
    phone: Optional[str] = None
    phone_secondary: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None
    profession: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    onedrive_folder_url: Optional[str] = None
    notes: Optional[str] = None
    #: GS-1: language for guest communication; links and mail texts follow it.
    language: Literal["en", "de"] = "en"


class PersonUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: Optional[str] = PydField(default=None, min_length=1)
    last_name: Optional[str] = PydField(default=None, min_length=1)
    tenant_id: Optional[int] = None
    birthday: Optional[date] = None
    show_birthday_in_calendar: Optional[bool] = None
    primary_email: Optional[str] = None
    secondary_email: Optional[str] = None
    phone: Optional[str] = None
    phone_secondary: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None
    profession: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    onedrive_folder_url: Optional[str] = None
    notes: Optional[str] = None
    is_archived: Optional[bool] = None
    language: Optional[Literal["en", "de"]] = None


async def resolve_tenant_id(
    body_tenant_id: Optional[int],
    user: User,
    session: AsyncSession,
    perms: Optional[Permissions] = None,
) -> int:
    """Tenant for a new/updated contact: explicit choice or the user's active tenant.

    With `perms` given, the resulting company must be one the caller may work in
    (Session 12) — otherwise a tenant B-only user could badge a contact as tenant A
    and immediately lose sight of it. 403 rather than 404: the company plainly
    exists, the caller just may not use it.
    """
    tenant_id = body_tenant_id if body_tenant_id is not None else user.default_tenant_id
    if not await session.get(Tenant, tenant_id):
        raise HTTPException(404, "Tenant not found")
    if perms is not None and not perms.may_use_tenant(tenant_id):
        raise HTTPException(403, "You do not have access to this company")
    return tenant_id


class TagOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    color: Optional[str]


class CompanyRef(BaseModel):
    """Where a person belongs, for the contact card.

    the operator 2026-07-25: "auf einer erfassten person soll auch firmenzugehörigkeit
    eingeblendet sein" — the other half of showing a company's people on its own
    card. Just enough to render "Director at tenant B" and link there; the full
    affiliation (dates, notes) stays on the detail page.
    """

    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    role: Optional[str] = None


class PersonOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    first_name: str
    last_name: str
    birthday: Optional[date]
    show_birthday_in_calendar: bool
    primary_email: Optional[str]
    secondary_email: Optional[str]
    phone: Optional[str]
    phone_secondary: Optional[str]
    address: Optional[str]
    website: Optional[str]
    profession: Optional[str]
    bank_name: Optional[str]
    bank_account_holder: Optional[str]
    bank_account_number: Optional[str]
    bank_branch_code: Optional[str]
    bank_swift_bic: Optional[str]
    onedrive_folder_url: Optional[str]
    notes: Optional[str]
    is_archived: bool
    language: str = "en"
    created_at: datetime
    updated_at: datetime
    tags: list[TagOut] = []
    companies: list[CompanyRef] = []
    # ── Last activity (FB8) ──────────────────────────────────────────────────
    # Derived per request, never stored — `updated_at` means "somebody saved the
    # edit mask" and misses notes, mail, invoices and bookings entirely
    # (`services/contact_activity` explains the measurement).
    #
    # LIST ONLY. A single GET leaves these None on purpose: the detail page
    # renders the full history one section down, so computing an aggregate to
    # summarise what is already on screen would be work for nothing.
    #
    # ⚠️ They default to None, which means a wiring mistake does NOT raise — it
    # ships a permanently empty column that no schema test can see. That is why
    # the test for this uses a REAL note rather than an empty fixture.
    last_activity_at: Optional[datetime] = None
    last_activity_kind: Optional[str] = None
    last_activity_label: Optional[str] = None


async def _get_tags_for(target_type: str, target_id: int, session: AsyncSession) -> list[TagOut]:
    result = await session.exec(
        select(Tag).join(ContactTag, Tag.id == ContactTag.tag_id)
        .where(ContactTag.target_type == target_type, ContactTag.target_id == target_id)
    )
    return [TagOut(id=t.id, name=t.name, color=t.color) for t in result.all()]


# Everything that comes off the ORM row. The derived names have to be subtracted
# or `PersonOut(**p.model_dump(include=…))` raises "Field required" — Pydantic
# ignores unknown names inside `include=` without a word, so the mistake shows up
# at construction, not at the dump.
_PERSON_OUT_FIELDS = set(PersonOut.model_fields.keys()) - {
    "tags",
    "companies",
    "last_activity_at",
    "last_activity_kind",
    "last_activity_label",
}


async def _tags_for_many(
    target_type: str, target_ids: list[int], session: AsyncSession
) -> dict[int, list[TagOut]]:
    """Tags for a whole page in ONE query.

    FB8: `_get_tags_for` was called once per row, so a 34-contact list ran 35
    queries. Same trap `_companies_for` was written against ("Same trap, so the
    same shape") — it just never got the same treatment. Kept alongside rather
    than replacing it: the single-record endpoints legitimately want one row.
    """
    if not target_ids:
        return {}
    rows = (await session.exec(
        select(ContactTag.target_id, Tag.id, Tag.name, Tag.color)
        .join(Tag, ContactTag.tag_id == Tag.id)  # type: ignore[arg-type]
        .where(ContactTag.target_type == target_type, ContactTag.target_id.in_(target_ids))  # type: ignore[attr-defined]
        .order_by(Tag.name)
    )).all()
    out: dict[int, list[TagOut]] = {}
    for target_id, tag_id, name, color in rows:
        out.setdefault(target_id, []).append(TagOut(id=tag_id, name=name, color=color))
    return out


async def _companies_for(person_ids: list[int], session: AsyncSession) -> dict[int, list[CompanyRef]]:
    """Affiliations for a whole page of people in ONE query.

    Written as a bulk lookup from the start: the previous embedded-people list
    on CompanyOut was removed in July precisely because it ran a query per row
    (see the note on `CompanyOut.person_count`). Same trap, so the same shape.
    """
    if not person_ids:
        return {}
    rows = (await session.exec(
        select(Relationship.person_id, Company.id, Company.name, Relationship.role)
        .join(Company, Relationship.company_id == Company.id)  # type: ignore[arg-type]
        .where(Relationship.person_id.in_(person_ids))  # type: ignore[attr-defined]
        .order_by(Company.name)
    )).all()
    out: dict[int, list[CompanyRef]] = {}
    for person_id, company_id, name, role in rows:
        out.setdefault(person_id, []).append(CompanyRef(id=company_id, name=name, role=role))
    return out


async def _person_out(
    p: Person,
    session: AsyncSession,
    companies: Optional[list[CompanyRef]] = None,
    tags: Optional[list[TagOut]] = None,
    activity: Optional[Activity] = None,
) -> PersonOut:
    """`tags`/`companies`/`activity` are passed in by the LIST path, which has
    already fetched them in bulk. Left out (single-record callers), tags and
    companies are fetched for this one row and the activity stays empty — see
    the note on the schema."""
    if tags is None:
        tags = await _get_tags_for("person", p.id, session)
    if companies is None:
        companies = (await _companies_for([p.id], session)).get(p.id, [])
    return PersonOut(
        **p.model_dump(include=_PERSON_OUT_FIELDS),
        tags=tags,
        companies=companies,
        last_activity_at=activity.at if activity else None,
        last_activity_kind=activity.kind if activity else None,
        last_activity_label=activity.label if activity else None,
    )


def words_match(search: str, columns: tuple):
    """Every word of `search` matches at least one of `columns`.

    F77 (BOT-1b re-test, 2026-11-26): "Anna Muster" found nobody, because the
    whole string was compared with each column alone and no column holds both
    names. Split into words, each word may sit in any column: "Anna Muster"
    finds the person, "Anna" alone still does, and an e-mail or phone number
    (one word) behaves as before.
    """
    words = search.split()[:6] or [search]
    return and_(*(or_(*(c.ilike(f"%{w}%") for c in columns)) for w in words))


@router.get("", response_model=list[PersonOut])
async def list_persons(
    search: Optional[str] = Query(default=None),
    tag: Optional[str] = Query(default=None),
    exclude_tag: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Cross-tenant by design (see module docstring): no ACTIVE-tenant filter.
    # The companies the caller may see at all still apply (Session 12).
    query = select(Person).where(tenant_scope(Person, perms))
    if not include_archived:
        query = query.where(Person.is_archived == False)  # noqa: E712
    if exclude_tag:
        # Test round #9: dozens of rental guests per season would drown the
        # contact list — the UI hides tag "Guest" by default (checkbox shows them).
        tag_obj = (await session.exec(select(Tag).where(Tag.name == exclude_tag))).first()
        if tag_obj:
            ids = (await session.exec(
                select(ContactTag.target_id).where(
                    ContactTag.tag_id == tag_obj.id,
                    ContactTag.target_type == "person",
                )
            )).all()
            if ids:
                query = query.where(Person.id.not_in(ids))  # type: ignore[attr-defined]
    if search:
        query = query.where(words_match(search, (
            Person.first_name, Person.last_name, Person.primary_email,
            Person.secondary_email, Person.phone, Person.phone_secondary,
        )))
    if tag:
        tag_result = await session.exec(select(Tag).where(Tag.name == tag))
        tag_obj = tag_result.first()
        if tag_obj:
            ct_result = await session.exec(
                select(ContactTag.target_id).where(
                    ContactTag.tag_id == tag_obj.id,
                    ContactTag.target_type == "person",
                )
            )
            ids = ct_result.all()
            query = query.where(Person.id.in_(ids))

    # Ordering stays alphabetical here. "Recently active" is a FRONTEND sort
    # (FB8): the contacts screen merges people and companies into one list and
    # sorts the union, so a server-side ORDER BY on one half could not produce
    # it. The server's job is to supply the value.
    result = await session.exec(query.order_by(Person.last_name, Person.first_name))
    persons = result.all()
    ids = [p.id for p in persons]
    companies = await _companies_for(ids, session)
    tags = await _tags_for_many("person", ids, session)
    activity = await last_activity(session, user, perms)
    return [
        await _person_out(
            p, session, companies.get(p.id, []), tags.get(p.id, []),
            activity.get(("person", p.id)),
        )
        for p in persons
    ]


@router.post("", response_model=PersonOut, status_code=201)
async def create_person(
    body: PersonCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant_id = await resolve_tenant_id(body.tenant_id, user, session, perms)
    person = Person(
        created_by_user_id=user.id,
        **{**body.model_dump(), "tenant_id": tenant_id},
    )
    session.add(person)
    await session.commit()
    await session.refresh(person)
    # D101: the knowledge base is written on save, best-effort (kb_export.py).
    await kb_export.export_contact_safe(session, "person", person.id)
    return await _person_out(person, session)


@router.get("/{person_id}", response_model=PersonOut)
async def get_person(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    return await _person_out(p, session)


async def _refuse_employee_bank_edit(
    person: Person, updates: dict, session: AsyncSession
) -> None:
    """A colleague's salary account is not edited here (2026-08-07).

    The CRM's bank fields exist for one-person suppliers (FB2: a person,
    a person) — someone we PAY who has no company record worth opening. For a
    person who also has a personnel file, the same fields would be a second
    salary account: two numbers, one of them wrong, and no way to tell which. The
    personnel file wins, because that is where payroll reads and where the change
    log records who moved an account number (24-PRE-2).

    Refusing LOUDLY rather than ignoring silently is the rule from Session 16 and
    the same shape `PUT /companies/{id}` uses for the fields Company Settings
    owns. Only an actual CHANGE is refused: the CRM edit form posts every field
    on every save, so rejecting an unchanged empty value would make the card
    uneditable for anyone on staff.
    """
    incoming = {f: v for f, v in updates.items() if f in identity_sync.PERSON_BANK_FIELDS}
    if not incoming:
        return
    if not any(
        identity_sync.values_differ(getattr(person, f), v) for f, v in incoming.items()
    ):
        return
    if person.id is None or not await identity_sync.linked_employees(session, person.id):
        return
    raise HTTPException(
        400,
        "Bank details for a colleague are kept in their personnel record, so "
        "payroll and this card cannot disagree. Edit them under Staff.",
    )


@router.put("/{person_id}", response_model=PersonOut)
async def update_person(
    person_id: int,
    body: PersonUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    updates = body.model_dump(exclude_unset=True)
    if updates.get("language", "") is None:
        updates.pop("language")  # NOT NULL; null means "leave as is"
    if "tenant_id" in updates:
        updates["tenant_id"] = await resolve_tenant_id(
            updates["tenant_id"], user, session, perms
        )
    await _refuse_employee_bank_edit(p, updates, session)
    # NOT followed through to newsletter subscribers (MK-1, A.4 case 3): a
    # change to `primary_email` or to `is_archived` leaves any linked
    # `newsletter_subscribers` row exactly as it is.
    #
    # For the address that is the load-bearing half. Consent belongs to the
    # ADDRESS it was given for; moving it to a new one would keep the field
    # looking the same while it quietly claims something nobody agreed to.
    # Archiving is the milder case: the link stays, and the subscriber list
    # keeps showing the name with an "archived" marker instead of losing it.
    for field, value in updates.items():
        setattr(p, field, value)
    p.updated_at = datetime.utcnow()
    session.add(p)
    # Shared contact fields reach every personnel file behind this card
    # (2026-08-07). Scoped to what this PATCH carried, so a screen that does not
    # show `address` cannot blank it in the file.
    await identity_sync.push_from_person(session, p, updates.keys())
    await session.commit()
    await session.refresh(p)
    await kb_export.export_contact_safe(session, "person", person_id)
    return await _person_out(p, session)


@router.delete("/{person_id}", status_code=204)
async def delete_person(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Hard delete is admin-only; regular users deactivate (is_archived) instead.
    if user.role != "admin":
        raise HTTPException(403, "Only admins can delete contacts — deactivate instead")
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    # Polymorphic children carry no FK and would orphan silently — clean them up
    # in the same transaction. Real FKs (relationships, invoices) still block.
    await session.exec(sa_delete(ContactTag).where(
        ContactTag.target_type == "person", ContactTag.target_id == person_id
    ))
    await _detach_follow_up_tasks("person", person_id, session)
    await _delete_suggestions_for("person", person_id, session)
    await session.exec(sa_delete(CrmNote).where(
        CrmNote.target_type == "person", CrmNote.target_id == person_id
    ))
    await session.exec(sa_delete(KbLink).where(
        KbLink.target_type == "person", KbLink.target_id == person_id
    ))
    # MEET-1: recordings are a polymorphic child too. Rows go in this
    # transaction; the audio files only after it commits (see meetings.py).
    meeting_audio = await meetings_api.delete_for_contact(session, "person", person_id)
    # Newsletter subscribers (MK-1) hold a REAL foreign key, so this is not the
    # orphan cleanup above — without it the delete would hit the IntegrityError
    # below and turn into a 409.
    #
    # The subscriber SURVIVES the contact, deliberately: their consent belongs
    # to them and to the address they gave it for, not to a CRM card somebody
    # tidied away. Only the link is cleared.
    #
    # The other two cases of this edge do nothing on purpose, and both are
    # written where they happen rather than only here:
    #   * ARCHIVING a person leaves the link alone (the regular path for
    #     non-admins) — the list keeps showing the name and marks it archived.
    #   * CHANGING a person's e-mail does not follow through to the subscriber
    #     (`update_person` writes `primary_email` freely). The consent belongs to
    #     the address it was given for; carrying it over would silently make the
    #     record mean something else.
    #
    # CHECKED IN MK-2 TEIL B, and the answer is "nothing to add": the campaign
    # ledger (`newsletter_campaign_sends`) hangs on the SUBSCRIBER, not on the
    # person, and the subscriber survives this path. Recorded rather than left
    # implicit, because "we looked and there was nothing" is exactly the column
    # nobody checks afterwards. The erasure path for the ledger is
    # `DELETE /marketing/subscribers/{id}`.
    await session.exec(
        sa_update(NewsletterSubscriber)
        .where(NewsletterSubscriber.person_id == person_id)
        .values(person_id=None)
    )
    # WA-FWD-1: forwarded WhatsApp messages hold a real FK too. They survive
    # the card and become unassigned, like a guest mail stays in the mailbox.
    await session.exec(
        sa_update(WhatsAppMessage)
        .where(WhatsAppMessage.person_id == person_id)
        .values(person_id=None, match_type=None, linked_by_user_id=None)
    )
    await session.delete(p)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            409,
            "Cannot delete: person has linked relationships or invoices. "
            "Remove those first, or deactivate the contact instead.",
        )
    await meetings_api.remove_audio_of(meeting_audio)
    await kb_export.remove_contact_safe("person", person_id)


class StaffRecordRefOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    tenant_id: int
    position: Optional[str]
    employment_type: str
    is_active: bool


@router.get("/{person_id}/staff-records", response_model=list[StaffRecordRefOut])
async def person_staff_records(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Employment references for this person — the CRM side of the 4g link
    (scope-sync 2026-07-19: employees land in the CRM as normal persons, with
    the employer badge and the Employee tag).

    Deliberately cross-tenant like the rest of the CRM, and deliberately THIN:
    it states the employment FACT (which company, position, active or not) and
    nothing from the personnel file. The staff record behind it stays class-4
    tenant-bound — opening /staff/{id} from another tenant 404s as always, so
    the UI only renders the link when the viewer's active tenant matches.
    """
    person = await session.get(Person, person_id)
    if not person:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(person.tenant_id, perms)
    result = await session.exec(
        select(Employee)
        .where(Employee.crm_person_id == person_id)
        # Session 12: an employment fact about a company the caller may not see
        # is not theirs to read either — the reference stays cross-tenant, but
        # only across the companies they actually hold.
        .where(tenant_scope(Employee, perms))
        .order_by(Employee.is_active.desc(), Employee.tenant_id)  # type: ignore[attr-defined]
    )
    return [
        StaffRecordRefOut(
            employee_id=e.id,
            tenant_id=e.tenant_id,
            position=e.position,
            employment_type=e.employment_type,
            is_active=e.is_active,
        )
        for e in result.all()
    ]


@router.post("/{person_id}/tags/{tag_id}", status_code=201)
async def add_tag(
    person_id: int,
    tag_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    if not await session.get(Tag, tag_id):
        raise HTTPException(404, "Tag not found")
    existing = await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag_id,
            ContactTag.target_type == "person",
            ContactTag.target_id == person_id,
        )
    )
    if not existing.first():
        session.add(ContactTag(tag_id=tag_id, target_type="person", target_id=person_id))
        await session.commit()
        await kb_export.export_contact_safe(session, "person", person_id)
    return {"ok": True}


@router.delete("/{person_id}/tags/{tag_id}", status_code=204)
async def remove_tag(
    person_id: int,
    tag_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    result = await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag_id,
            ContactTag.target_type == "person",
            ContactTag.target_id == person_id,
        )
    )
    ct = result.first()
    if ct:
        await session.delete(ct)
        await session.commit()
        await kb_export.export_contact_safe(session, "person", person_id)


# ── Address book (mail composer) ─────────────────────────────────

class AddressSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str  # person | company
    id: int
    name: str
    email: str
    #: The contact's badge, so the composer can show whose contact it is —
    #: CRM is cross-tenant, so both companies' contacts appear here.
    tenant_id: int


@address_router.get("/addresses", response_model=list[AddressSuggestion])
async def address_book(
    search: str = Query(min_length=1, max_length=120),
    limit: int = Query(default=8, ge=1, le=25),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Type-ahead for the To/Cc fields.

    Only contacts that actually have an address come back, and a person with two
    of them yields two entries — the composer is choosing an ADDRESS, not a
    contact, and offering a name whose address then turns out to be empty is the
    kind of dead end that sends people back to Outlook.

    Deactivated contacts are excluded, matching the invoice rule: if a contact is
    not current enough to bill, it is not current enough to suggest.
    """
    q = f"%{search.strip()}%"
    suggestions: list[AddressSuggestion] = []

    persons = (await session.exec(
        select(Person)
        .where(tenant_scope(Person, perms))
        .where(Person.is_archived == False)  # noqa: E712
        .where(words_match(search, (
            Person.first_name, Person.last_name, Person.primary_email, Person.secondary_email,
        )))
        .order_by(Person.first_name, Person.last_name)
        .limit(limit)
    )).all()
    for p in persons:
        name = f"{p.first_name} {p.last_name}".strip()
        for email in (p.primary_email, p.secondary_email):
            if email:
                suggestions.append(AddressSuggestion(
                    kind="person", id=p.id, name=name, email=email, tenant_id=p.tenant_id,
                ))

    companies = (await session.exec(
        select(Company)
        .where(tenant_scope(Company, perms))
        .where(Company.status == "active")
        .where(or_(Company.name.ilike(q), Company.primary_email.ilike(q)))
        .order_by(Company.name)
        .limit(limit)
    )).all()
    for c in companies:
        if c.primary_email:
            suggestions.append(AddressSuggestion(
                kind="company", id=c.id, name=c.name, email=c.primary_email, tenant_id=c.tenant_id,
            ))

    return suggestions[: limit * 2]
