"""Your own companies, as ordinary CRM cards (D168-D170, 2026-08-02).

the operator: "Jeder Tenant soll auch ins crm, tenant B ist ja ein Deptor für tenant A und
umgekehrt. Denn nicht alle haben zugriff auf die company settings, aber
firmendaten und öffentlich angelegte angestellte sollen dort nutzbar sein — for
koordination und informationszwecke."

Two things happen here, and they are deliberately different in kind:

1. **The company card** (`tenants.crm_company_id`) is a one-way projection of
   Company Settings. Company Settings owns name, registration number, VAT
   number, address and email; the CRM shows them and refuses to edit them
   (`SYNCED_FIELDS`, enforced in `api/v1/companies.py`). This is the D52 shape,
   not the 4g shape: a create-only copy would let an address change in Settings
   never reach the card, and two editable copies would let the VAT number on the
   contact card disagree with the one printed on every invoice — exactly the
   kind of drift D80 spent a session removing. One owner, so the sync can run on
   every save and no conflict story is needed.

   Everything ELSE on the card — notes, tags, website, phone, relationships, KB
   links — stays normal CRM data that anyone with contacts:manage may edit.
   Company Settings has no opinion about those.

2. **Team membership** is a plain `relationships` row from a person to that
   company. No new table, because the CRM already answers "who works here" that
   way, which means the company card, the person card and the cross-tenant
   contact search all light up for free.

   Who gets one: every employee recorded in the staff module, at their employer
   (automatic — `staff_onboarding.ensure_crm_person` calls in here), and any
   user an admin ticks in Settings -> Users. Both paths converge on the same row
   and are idempotent, so a user who is ALSO an employee gets one listing, not
   two.

   Why user listing is separate from `user_tenant_permissions`: the operator holds
   rights at both companies and wants to be listed only at tenant A; a colleague is
   listed at both. Rights answer "what may this login open", a listing answers
   "who works here" — reusing one for the other would make the org chart a side
   effect of an access decision.

**No new visibility.** The person cards themselves have been cross-tenant since
4g, and "X is employed at tenant B" is exactly what `GET /persons/{id}/staff-records`
has returned cross-tenant since D19/D20. What lands here is the CONTACT-level
fact and nothing else; salary, bank details, ID numbers and leave stay class 4
in the staff module. A directory answers "who is the manager at tenant B", not
"what do they earn".
"""
import logging
from typing import Iterable, Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.company import Company
from app.models.relationship import Relationship
from app.models.tenant import Tenant
from app.models.user import User

logger = logging.getLogger(__name__)

#: Company-card fields Company Settings owns, mapped to the tenant attribute
#: they come from. The CRM renders these read-only and `PUT /companies/{id}`
#: rejects them with a 400 that names Company Settings — refusing loudly rather
#: than ignoring silently, the rule from Session 16.
SYNCED_FIELDS: dict[str, str] = {
    "registration": "registration_no",
    "vat_number": "vat_number",
    "primary_address": "physical_address",
    "primary_email": "invoice_email",
    # FB2 — the bank is the same rule as the registration number: Company
    # Settings prints it on every invoice, and the CRM card must show the same
    # number rather than a stale copy nobody edits. `bank_branch_name` on the
    # Tenant is not mirrored — Company only carries `bank_branch_code`, which
    # is the one Finance actually needs.
    "bank_name": "bank_name",
    "bank_account_holder": "bank_account_holder",
    "bank_account_number": "bank_account_number",
    "bank_branch_code": "bank_branch_code",
    "bank_swift_bic": "bank_swift_bic",
}

#: The card's name is its own case: the tenant has two candidates and the legal
#: one is what belongs on a debtor record.
def company_name_for(tenant: Tenant) -> str:
    return (tenant.legal_name or tenant.display_name or tenant.name).strip()


#: Fallback role when neither a staff position nor a job title is on file.
#: "Team" rather than "Employee" for logins, because a user account is not
#: evidence of an employment contract — a director with a login is not staff.
DEFAULT_USER_ROLE = "Team"
DEFAULT_EMPLOYEE_ROLE = "Employee"


async def ensure_tenant_company(
    session: AsyncSession, tenant: Tenant, created_by_user_id: Optional[int] = None
) -> Company:
    """Create, adopt or refresh the CRM card for `tenant`. Caller commits.

    Adoption matters more than it looks: tenant A has almost certainly been billing
    tenant B through a hand-made company card already, and creating a second one
    would split its invoices, notes and relationships across two records that
    look identical in the list. So an unlinked card whose name already matches
    is taken over rather than duplicated — the same "match before create"
    instinct as the email match in `staff_onboarding` and `user_profile`.
    """
    name = company_name_for(tenant)
    company: Optional[Company] = None

    if tenant.crm_company_id is not None:
        company = await session.get(Company, tenant.crm_company_id)
        if company is None:
            # Hard-deleted since. Drop the dangling link and fall through, the
            # same recovery `sync_user_to_crm` does for a missing person.
            logger.warning(
                "tenant %s pointed at missing company %s", tenant.id, tenant.crm_company_id
            )
            tenant.crm_company_id = None

    if company is None:
        company = (await session.exec(
            select(Company).where(
                func.lower(Company.name) == name.lower(),
                Company.tenant_id == tenant.id,
            )
        )).first()

    if company is None:
        company = Company(
            name=name,
            # The badge says which of our companies this card belongs to, and
            # for our own card that is itself.
            tenant_id=tenant.id,
            created_by_user_id=created_by_user_id,
        )
        session.add(company)

    company.name = name
    for company_field, tenant_field in SYNCED_FIELDS.items():
        setattr(company, company_field, getattr(tenant, tenant_field, None))
    # A tenant card that someone archived is a contradiction: the company is
    # still one of ours and still issues invoices.
    company.status = "active"
    session.add(company)
    await session.flush()  # need company.id for the link on first creation

    tenant.crm_company_id = company.id
    session.add(tenant)
    return company


async def sync_all_tenant_companies(
    session: AsyncSession, created_by_user_id: Optional[int] = None
) -> list[Company]:
    """Every tenant's card at once. Caller commits."""
    tenants = (await session.exec(select(Tenant).order_by(Tenant.id))).all()
    return [await ensure_tenant_company(session, t, created_by_user_id) for t in tenants]


# ── Team membership ──────────────────────────────────────────────

async def ensure_membership(
    session: AsyncSession, person_id: int, company_id: int, role: Optional[str] = None
) -> Relationship:
    """List `person` at `company`, or leave an existing listing alone.

    Two rules, both of them "never clobber what a human typed":

    * An existing relationship — whatever its role — counts as listed. A person
      already recorded as "Director" does not get a second row saying "Team".
    * A role is only written into an EMPTY one. Filling a blank is a strict
      improvement; overwriting is someone else's curation being lost.

    Caller commits.
    """
    existing = (await session.exec(
        select(Relationship).where(
            Relationship.person_id == person_id,
            Relationship.company_id == company_id,
        ).order_by(Relationship.id)
    )).first()
    if existing is not None:
        if role and not (existing.role or "").strip():
            existing.role = role
            session.add(existing)
        return existing

    rel = Relationship(person_id=person_id, company_id=company_id, role=role or None)
    session.add(rel)
    return rel


async def remove_membership(
    session: AsyncSession, person_id: int, company_id: int
) -> bool:
    """Un-list a person. Returns False when the listing was KEPT because it
    carries detail that unticking a checkbox has no business destroying.

    A bare row is the listing itself and goes. A row with dates or notes is a
    record somebody wrote — the CRM's own relationship editor is where that gets
    removed, deliberately and with the text visible. Callers surface the False
    so the screen never claims something it did not do. Caller commits.
    """
    rows = (await session.exec(
        select(Relationship).where(
            Relationship.person_id == person_id,
            Relationship.company_id == company_id,
        )
    )).all()
    kept_any = False
    for rel in rows:
        if rel.start_date or rel.end_date or (rel.notes or "").strip():
            kept_any = True
            continue
        await session.delete(rel)
    return not kept_any


async def user_staff_tenant_ids(session: AsyncSession, user: User) -> list[int]:
    """Which companies this login is listed at, as tenant ids.

    Derived from the relationship rows rather than stored a second time — one
    fact, one home. A user with no linked person is listed nowhere by
    definition.
    """
    if user.person_id is None:
        return []
    rows = (await session.exec(
        select(Tenant.id)
        .join(Company, Company.id == Tenant.crm_company_id)  # type: ignore[arg-type]
        .join(Relationship, Relationship.company_id == Company.id)  # type: ignore[arg-type]
        .where(Relationship.person_id == user.person_id)
        .order_by(Tenant.id)
    )).all()
    return list(rows)


async def set_user_staff_tenants(
    session: AsyncSession, user: User, tenant_ids: Iterable[int], actor_user_id: Optional[int] = None
) -> list[str]:
    """Apply the "listed as staff at" tickboxes. Returns warnings, caller commits.

    Creates the user's CRM person on demand: ticking a box is a statement that
    this person works here, and it would be a strange one to refuse because the
    user has not opened their profile yet. Import is local to avoid an import
    cycle — `user_profile` has no reason to know about this module.
    """
    from app.services.user_profile import sync_user_to_crm

    wanted = {int(t) for t in tenant_ids}
    warnings: list[str] = []

    if not wanted and user.person_id is None:
        return warnings  # nothing to list, nothing to un-list

    if user.person_id is None:
        await sync_user_to_crm(user, session)
        await session.flush()

    role = (user.job_title or "").strip() or DEFAULT_USER_ROLE
    tenants = {t.id: t for t in (await session.exec(select(Tenant))).all()}

    for tenant_id, tenant in tenants.items():
        company = await ensure_tenant_company(session, tenant, actor_user_id)
        if tenant_id in wanted:
            await ensure_membership(session, user.person_id, company.id, role)
        else:
            if not await remove_membership(session, user.person_id, company.id):
                warnings.append(
                    f"{user.name} stays listed at {company.name}: that entry carries "
                    "dates or notes. Remove it on the contact if you meant to."
                )
    return warnings


async def ensure_employee_membership(
    session: AsyncSession,
    session_person_id: int,
    employer_tenant_id: int,
    role: Optional[str] = None,
) -> Optional[Relationship]:
    """List a recorded employee at their employer's card. Caller commits.

    Best-effort by design: an employer whose card cannot be built (a tenant row
    that vanished) must not stop an employee from being recorded. The personnel
    file is the point; the directory entry is a convenience.
    """
    tenant = await session.get(Tenant, employer_tenant_id)
    if tenant is None:
        logger.warning("employee points at missing tenant %s", employer_tenant_id)
        return None
    company = await ensure_tenant_company(session, tenant)
    return await ensure_membership(
        session, session_person_id, company.id, (role or "").strip() or DEFAULT_EMPLOYEE_ROLE
    )
