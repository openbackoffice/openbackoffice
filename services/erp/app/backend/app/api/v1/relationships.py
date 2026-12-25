from datetime import date, datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.person import Person
from app.models.company import Company
from app.models.relationship import Relationship
from app.models.user import User
from app.services import kb_export
from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    user_permissions,
)

router = APIRouter(tags=["relationships"])

SUGGESTED_ROLES = [
    "Employee", "Director", "Owner", "Partner", "Contractor",
    "Client", "Supplier", "Guest", "Neighbor", "Friend", "Other",
]


class RelationshipCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: int
    role: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    notes: Optional[str] = None


class RelationshipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    notes: Optional[str] = None


class RelationshipOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    person_id: int
    company_id: int
    company_name: str
    role: Optional[str]
    start_date: Optional[date]
    end_date: Optional[date]
    notes: Optional[str]


class PersonRelOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    person_id: int
    person_first_name: str
    person_last_name: str
    company_id: int
    role: Optional[str]
    start_date: Optional[date]
    end_date: Optional[date]
    notes: Optional[str]


class CompanyRelationshipCreate(BaseModel):
    """Attach a person to a company — either an existing contact or a new one.

    the operator 2026-07-25: "Man soll auf company ebene auch direkt people erfassen
    können." Until now the company page could only tell you to go create the
    person elsewhere and link back from their profile, which is three screens
    for what is one thought ("this person works here").

    Exactly one of the two shapes must be supplied. Modelled as one endpoint
    rather than two because the caller's intent is the same either way, and the
    "is this name already in the CRM?" question is answered by the search box in
    the UI, not by a different URL.
    """

    model_config = ConfigDict(extra="forbid")
    # Shape A — link someone who already exists.
    person_id: Optional[int] = None
    # Shape B — create the contact here and now. Only the two name fields are
    # required; the rest is whatever the user happens to know at the time, in
    # keeping with the CRM card UX (edit shows every field, view renders only
    # the filled ones).
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    primary_email: Optional[str] = None
    phone: Optional[str] = None
    # The affiliation itself, identical to the person-side create.
    role: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    notes: Optional[str] = None

    @model_validator(mode="after")
    def _exactly_one_shape(self) -> "CompanyRelationshipCreate":
        creating = bool((self.first_name or "").strip() or (self.last_name or "").strip())
        if self.person_id is not None and creating:
            raise ValueError("Pass either person_id or a new person's name, not both")
        if self.person_id is None:
            if not (self.first_name or "").strip() or not (self.last_name or "").strip():
                raise ValueError("A new person needs both first_name and last_name")
        elif self.primary_email or self.phone:
            raise ValueError("Contact details belong on the person, not on the link")
        return self


persons_router = APIRouter(prefix="/persons", tags=["relationships"])
companies_router = APIRouter(prefix="/companies", tags=["relationships"])
rel_router = APIRouter(prefix="/relationships", tags=["relationships"])


async def _export_both(session: AsyncSession, person_id: int, company_id: int) -> None:
    """A relationship is stated on BOTH knowledge files, so both are rewritten
    (D101). It is also what makes them cross-reference each other with a
    [[wikilink]] — the corpus convention the bot's compile already follows."""
    await kb_export.export_contact_safe(session, "person", person_id)
    await kb_export.export_contact_safe(session, "company", company_id)


@persons_router.get("/{person_id}/relationships", response_model=list[RelationshipOut])
async def list_person_relationships(
    person_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    result = await session.exec(select(Relationship).where(Relationship.person_id == person_id))
    rels = result.all()
    out = []
    for r in rels:
        company = await session.get(Company, r.company_id)
        out.append(RelationshipOut(
            id=r.id,
            person_id=r.person_id,
            company_id=r.company_id,
            company_name=company.name if company else "(deleted)",
            role=r.role,
            start_date=r.start_date,
            end_date=r.end_date,
            notes=r.notes,
        ))
    return out


@persons_router.post("/{person_id}/relationships", response_model=RelationshipOut, status_code=201)
async def create_relationship(
    person_id: int,
    body: RelationshipCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    company = await session.get(Company, body.company_id)
    if not company:
        raise HTTPException(404, "Company not found")
    rel = Relationship(person_id=person_id, **body.model_dump())
    session.add(rel)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "This person already has this role at this company.")
    await session.refresh(rel)
    await _export_both(session, rel.person_id, rel.company_id)
    return RelationshipOut(
        id=rel.id,
        person_id=rel.person_id,
        company_id=rel.company_id,
        company_name=company.name,
        role=rel.role,
        start_date=rel.start_date,
        end_date=rel.end_date,
        notes=rel.notes,
    )


@companies_router.get("/{company_id}/relationships", response_model=list[PersonRelOut])
async def list_company_relationships(
    company_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    company = await session.get(Company, company_id)
    if not company:
        raise HTTPException(404, "Company not found")
    result = await session.exec(select(Relationship).where(Relationship.company_id == company_id))
    rels = result.all()
    out = []
    for r in rels:
        person = await session.get(Person, r.person_id)
        if person:
            out.append(PersonRelOut(
                id=r.id,
                person_id=r.person_id,
                person_first_name=person.first_name,
                person_last_name=person.last_name,
                company_id=r.company_id,
                role=r.role,
                start_date=r.start_date,
                end_date=r.end_date,
                notes=r.notes,
            ))
    return out


@companies_router.post(
    "/{company_id}/relationships", response_model=PersonRelOut, status_code=201
)
async def create_company_relationship(
    company_id: int,
    body: CompanyRelationshipCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Link a person to this company, creating the person if needed (2026-07-25).

    The mirror of `POST /persons/{id}/relationships`, from the other end.
    """
    company = await session.get(Company, company_id)
    if not company:
        raise HTTPException(404, "Company not found")
    assert_tenant_allowed(company.tenant_id, perms)

    if body.person_id is not None:
        person = await session.get(Person, body.person_id)
        if not person:
            raise HTTPException(404, "Person not found")
        assert_tenant_allowed(person.tenant_id, perms)
    else:
        # A person recorded from a company page belongs to that company's badge.
        # CRM is cross-tenant, so this is a label rather than a fence — but
        # inheriting it beats defaulting to the creator's active company, which
        # would badge a tenant B director as tenant A for no reason.
        person = Person(
            first_name=body.first_name.strip(),
            last_name=body.last_name.strip(),
            tenant_id=company.tenant_id,
            primary_email=(body.primary_email or "").strip() or None,
            phone=(body.phone or "").strip() or None,
        )
        session.add(person)
        await session.flush()

    rel = Relationship(
        person_id=person.id,
        company_id=company_id,
        role=body.role,
        start_date=body.start_date,
        end_date=body.end_date,
        notes=body.notes,
    )
    session.add(rel)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "This person already has this role at this company.")
    await session.refresh(rel)
    await _export_both(session, rel.person_id, rel.company_id)
    return PersonRelOut(
        id=rel.id,
        person_id=rel.person_id,
        person_first_name=person.first_name,
        person_last_name=person.last_name,
        company_id=rel.company_id,
        role=rel.role,
        start_date=rel.start_date,
        end_date=rel.end_date,
        notes=rel.notes,
    )


@rel_router.put("/{rel_id}", response_model=RelationshipOut)
async def update_relationship(
    rel_id: int,
    body: RelationshipUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    rel = await session.get(Relationship, rel_id)
    if not rel:
        raise HTTPException(404, "Relationship not found")
    p = await session.get(Person, rel.person_id)
    if not p:
        raise HTTPException(404, "Relationship not found")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(rel, field, value)
    session.add(rel)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "This person already has this role at this company.")
    await session.refresh(rel)
    await _export_both(session, rel.person_id, rel.company_id)
    company = await session.get(Company, rel.company_id)
    return RelationshipOut(
        id=rel.id,
        person_id=rel.person_id,
        company_id=rel.company_id,
        company_name=company.name if company else "(deleted)",
        role=rel.role,
        start_date=rel.start_date,
        end_date=rel.end_date,
        notes=rel.notes,
    )


@rel_router.delete("/{rel_id}", status_code=204)
async def delete_relationship(
    rel_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    rel = await session.get(Relationship, rel_id)
    if not rel:
        raise HTTPException(404, "Relationship not found")
    p = await session.get(Person, rel.person_id)
    if not p:
        raise HTTPException(404, "Relationship not found")
    person_id, company_id = rel.person_id, rel.company_id
    await session.delete(rel)
    await session.commit()
    await _export_both(session, person_id, company_id)


@persons_router.get("/relationship-roles", response_model=list[str])
async def get_suggested_roles(_: User = Depends(current_user)):
    return SUGGESTED_ROLES
