from datetime import datetime
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import delete as sa_delete, func
from sqlalchemy.exc import IntegrityError
from sqlmodel import select, or_
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.company import Company
from app.models.person import Person
from app.models.tag import Tag, ContactTag
from app.models.relationship import Relationship
from app.api.v1 import meetings as meetings_api
from app.models.crm_note import CrmNote
from app.models.kb_link import KbLink
from app.models.tenant import Tenant
from app.models.user import User
from app.services import kb_export, tenant_crm
from app.api.v1.history import detach_follow_up_tasks as _detach_follow_up_tasks
from app.api.v1.suggestions import delete_suggestions_for as _delete_suggestions_for
from app.api.v1.deps import current_user
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    tenant_scope,
    user_permissions,
)
from app.api.v1.persons import _get_tags_for, _tags_for_many, TagOut, resolve_tenant_id
from app.services.contact_activity import Activity, last_activity

# CRM is a documented CROSS-TENANT module (decision 2026-07-10, Optimierungsrunde CRM):
# contacts are shared across tenant A and tenant B; tenant_id is a visible badge,
# not a view filter. Finance endpoints stay tenant-filtered.

router = APIRouter(prefix="/companies", tags=["companies"])


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=1)
    tenant_id: Optional[int] = None  # default: creator's active tenant
    vat_number: Optional[str] = None
    registration: Optional[str] = None
    industry: Optional[str] = None
    primary_address: Optional[str] = None
    primary_email: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    onedrive_folder_url: Optional[str] = None
    notes: Optional[str] = None


class CompanyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = PydField(default=None, min_length=1)
    tenant_id: Optional[int] = None
    vat_number: Optional[str] = None
    registration: Optional[str] = None
    industry: Optional[str] = None
    primary_address: Optional[str] = None
    primary_email: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    onedrive_folder_url: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[Literal["active", "archived"]] = None


class CompanyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    name: str
    vat_number: Optional[str]
    registration: Optional[str]
    industry: Optional[str]
    primary_address: Optional[str]
    primary_email: Optional[str]
    website: Optional[str]
    phone: Optional[str]
    bank_name: Optional[str]
    bank_account_holder: Optional[str]
    bank_account_number: Optional[str]
    bank_branch_code: Optional[str]
    bank_swift_bic: Optional[str]
    onedrive_folder_url: Optional[str]
    notes: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime
    tags: list[TagOut] = []
    # Replaced the old embedded PersonSummary list ("persons") 2026-07-10 —
    # obsolete since the Relationships-API and an N+1 on every list call.
    person_count: int = 0
    # …and brought back 2026-07-25 in a shape that does not repeat that mistake:
    # a bulk-loaded, name-only list so the contact card can show who works here
    # (the operator: "Schau Dir FMC an: zeigt email, telefon, zugehörige personen").
    # Capped, because a card is a summary — `person_count` carries the total.
    people: list["PersonRef"] = []
    # Set when this card IS one of our own companies (D168). The screen renders
    # the Settings-owned fields read-only and says where they are maintained;
    # without it the read-only state would look like a bug.
    tenant_link_id: Optional[int] = None
    # Derived per request, list only — see the twin note on `PersonOut` and
    # `services/contact_activity` for why `updated_at` cannot answer this.
    last_activity_at: Optional[datetime] = None
    last_activity_kind: Optional[str] = None
    last_activity_label: Optional[str] = None


class PersonRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    first_name: str
    last_name: str
    role: Optional[str] = None


CompanyOut.model_rebuild()

#: How many people a card lists before deferring to person_count.
CARD_PEOPLE_LIMIT = 4

_COMPANY_OUT_FIELDS = set(CompanyOut.model_fields.keys()) - {
    "tags", "person_count", "people", "tenant_link_id",
    "last_activity_at", "last_activity_kind", "last_activity_label",
}


async def _tenant_links(company_ids: list[int], session: AsyncSession) -> dict[int, int]:
    """company_id -> tenant_id for our own company cards, one query per page."""
    if not company_ids:
        return {}
    rows = (await session.exec(
        select(Tenant.crm_company_id, Tenant.id).where(
            Tenant.crm_company_id.in_(company_ids)  # type: ignore[attr-defined]
        )
    )).all()
    return {company_id: tenant_id for company_id, tenant_id in rows}


async def _person_count(company_id: int, session: AsyncSession) -> int:
    result = await session.exec(
        select(func.count()).select_from(Relationship).where(Relationship.company_id == company_id)
    )
    return result.one()


async def _people_for(company_ids: list[int], session: AsyncSession) -> dict[int, list[PersonRef]]:
    """People per company for a whole page in ONE query — see the note above."""
    if not company_ids:
        return {}
    rows = (await session.exec(
        select(Relationship.company_id, Person.id, Person.first_name, Person.last_name, Relationship.role)
        .join(Person, Relationship.person_id == Person.id)  # type: ignore[arg-type]
        .where(
            Relationship.company_id.in_(company_ids),  # type: ignore[attr-defined]
            Person.is_archived == False,  # noqa: E712 — a card should not advertise deactivated contacts
        )
        .order_by(Person.last_name, Person.first_name)
    )).all()
    out: dict[int, list[PersonRef]] = {}
    for company_id, person_id, first, last, role in rows:
        out.setdefault(company_id, []).append(
            PersonRef(id=person_id, first_name=first, last_name=last, role=role)
        )
    return out


async def _company_out(
    c: Company,
    session: AsyncSession,
    person_count: Optional[int] = None,
    people: Optional[list[PersonRef]] = None,
    # A LOOKUP, not a value: `None` here means "not loaded yet", while a loaded
    # map legitimately has no entry for most companies. Passing the id itself
    # could not tell those apart and would re-query for every ordinary contact.
    tenant_links: Optional[dict[int, int]] = None,
    tags: Optional[list[TagOut]] = None,
    activity: Optional[Activity] = None,
) -> CompanyOut:
    if tags is None:
        tags = await _get_tags_for("company", c.id, session)
    if people is None:
        people = (await _people_for([c.id], session)).get(c.id, [])
    if person_count is None:
        person_count = await _person_count(c.id, session)
    if tenant_links is None:
        tenant_links = await _tenant_links([c.id], session)
    tenant_link_id = tenant_links.get(c.id)
    return CompanyOut(
        **c.model_dump(include=_COMPANY_OUT_FIELDS),
        tags=tags,
        person_count=person_count,
        people=people[:CARD_PEOPLE_LIMIT],
        tenant_link_id=tenant_link_id,
        last_activity_at=activity.at if activity else None,
        last_activity_kind=activity.kind if activity else None,
        last_activity_label=activity.label if activity else None,
    )


@router.get("", response_model=list[CompanyOut])
async def list_companies(
    search: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Cross-tenant by design (see module docstring): no ACTIVE-tenant filter.
    # The companies the caller may see at all still apply (Session 12).
    query = select(Company).where(tenant_scope(Company, perms))
    if not include_archived:
        query = query.where(Company.status == "active")
    if search:
        q = f"%{search}%"
        query = query.where(
            or_(
                Company.name.ilike(q),
                Company.primary_email.ilike(q),
                Company.phone.ilike(q),
            )
        )
    result = await session.exec(query.order_by(Company.name))
    companies = result.all()
    # One grouped query for all person counts instead of one per company
    counts_result = await session.exec(
        select(Relationship.company_id, func.count())
        .where(Relationship.company_id.in_([c.id for c in companies] or [0]))
        .group_by(Relationship.company_id)
    )
    counts = dict(counts_result.all())
    ids = [c.id for c in companies]
    people = await _people_for(ids, session)
    links = await _tenant_links(ids, session)
    # FB8: tags were the last per-row query on this path, the same N+1 the
    # embedded people list was removed for in July.
    tags = await _tags_for_many("company", ids, session)
    activity = await last_activity(session, user, perms)
    return [
        await _company_out(
            c, session,
            person_count=counts.get(c.id, 0),
            people=people.get(c.id, []),
            tenant_links=links,
            tags=tags.get(c.id, []),
            activity=activity.get(("company", c.id)),
        )
        for c in companies
    ]


@router.post("", response_model=CompanyOut, status_code=201)
async def create_company(
    body: CompanyCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant_id = await resolve_tenant_id(body.tenant_id, user, session, perms)
    company = Company(
        created_by_user_id=user.id,
        **{**body.model_dump(), "tenant_id": tenant_id},
    )
    session.add(company)
    await session.commit()
    await session.refresh(company)
    # D101: the knowledge base is written on save, best-effort (kb_export.py).
    await kb_export.export_contact_safe(session, "company", company.id)
    return await _company_out(company, session)


@router.get("/{company_id}", response_model=CompanyOut)
async def get_company(
    company_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    assert_tenant_allowed(c.tenant_id, perms)
    return await _company_out(c, session)


@router.put("/{company_id}", response_model=CompanyOut)
async def update_company(
    company_id: int,
    body: CompanyUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    assert_tenant_allowed(c.tenant_id, perms)
    updates = body.model_dump(exclude_unset=True)
    # One of our own company cards: Company Settings owns the shared fields
    # (D168). Rejected by name rather than dropped silently — a save that
    # reports success and changes nothing is the worst of the three options,
    # and the ones this endpoint keeps accepting (notes, tags, website, phone,
    # industry) are exactly the ones the CRM is meant to own.
    link = (await _tenant_links([c.id], session)).get(c.id)
    if link is not None:
        blocked = sorted(
            set(updates) & (set(tenant_crm.SYNCED_FIELDS) | {"name", "tenant_id", "status"})
        )
        if blocked:
            raise HTTPException(
                400,
                f"{', '.join(blocked)} of your own company is maintained in "
                "Settings → Company, so it stays the same on every invoice and "
                "contract. Everything else here is editable as usual.",
            )
    if "tenant_id" in updates:
        updates["tenant_id"] = await resolve_tenant_id(
            updates["tenant_id"], user, session, perms
        )
    for field, value in updates.items():
        setattr(c, field, value)
    c.updated_at = datetime.utcnow()
    session.add(c)
    await session.commit()
    await session.refresh(c)
    await kb_export.export_contact_safe(session, "company", company_id)
    return await _company_out(c, session)


@router.delete("/{company_id}", status_code=204)
async def delete_company(
    company_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Hard delete is admin-only; regular users deactivate (status=archived) instead.
    if user.role != "admin":
        raise HTTPException(403, "Only admins can delete contacts — deactivate instead")
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    assert_tenant_allowed(c.tenant_id, perms)
    if (await _tenant_links([c.id], session)).get(c.id) is not None:
        raise HTTPException(
            409,
            "This is one of your own companies. It cannot be deleted from the "
            "contact list — remove the company in Settings → Company instead.",
        )
    # Polymorphic children carry no FK and would orphan silently — clean them up
    # in the same transaction. Real FKs (relationships, invoices) still block.
    await session.exec(sa_delete(ContactTag).where(
        ContactTag.target_type == "company", ContactTag.target_id == company_id
    ))
    await _detach_follow_up_tasks("company", company_id, session)
    await _delete_suggestions_for("company", company_id, session)
    await session.exec(sa_delete(CrmNote).where(
        CrmNote.target_type == "company", CrmNote.target_id == company_id
    ))
    await session.exec(sa_delete(KbLink).where(
        KbLink.target_type == "company", KbLink.target_id == company_id
    ))
    meeting_audio = await meetings_api.delete_for_contact(session, "company", company_id)
    await session.delete(c)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            409,
            "Cannot delete: company has linked relationships or invoices. "
            "Remove those first, or deactivate the company instead.",
        )
    await meetings_api.remove_audio_of(meeting_audio)
    await kb_export.remove_contact_safe("company", company_id)


@router.post("/{company_id}/tags/{tag_id}", status_code=201)
async def add_tag(
    company_id: int,
    tag_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    if not await session.get(Tag, tag_id):
        raise HTTPException(404, "Tag not found")
    existing = await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag_id,
            ContactTag.target_type == "company",
            ContactTag.target_id == company_id,
        )
    )
    if not existing.first():
        session.add(ContactTag(tag_id=tag_id, target_type="company", target_id=company_id))
        await session.commit()
        await kb_export.export_contact_safe(session, "company", company_id)
    return {"ok": True}


@router.delete("/{company_id}/tags/{tag_id}", status_code=204)
async def remove_tag(
    company_id: int,
    tag_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    c = await session.get(Company, company_id)
    if not c:
        raise HTTPException(404, "Company not found")
    result = await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag_id,
            ContactTag.target_type == "company",
            ContactTag.target_id == company_id,
        )
    )
    ct = result.first()
    if ct:
        await session.delete(ct)
        await session.commit()
        await kb_export.export_contact_safe(session, "company", company_id)
