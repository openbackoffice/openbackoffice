"""Creating, renaming and deleting tenants (NI-2, 2026-09-25).

Before NI-2 there were exactly two tenants, inserted by a seed script (removed in
NI-2 b, `/setup` replaced it), and no route could add a third. NI-0 measured
what a tenant's two identifiers are used for, and that decides every rule here:

`tenants.name` — the slug — is a PATH and KEY component:
    invoice archive      /app/data/invoices/<slug>/            services/pdf.py
    POS exports          pos-day-end-<slug>-….csv              api/v1/pos.py
    mailbox keys         <slug>, u<id>-<slug>                  services/mail_accounts.py
    public receipt       /public/receipts/<slug>/…             api/v1/public.py
    instance values      brevo_tenant_key = <slug> etc.        services/instance_values.py

`tenants.invoice_prefix` is part of every invoice and receipt NUMBER.

So both are derived for the admin (nobody should have to know what a slug is),
may be corrected while nothing uses them yet, and are FROZEN from the first
row that points at the tenant on (`usage`). Renaming a slug afterwards would
orphan the archive folder, change the key of a mailbox whose mails are keyed by
it and break the kiosk QR codes on the wall; a new prefix would give the same
company two numbering series.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

from sqlalchemy import func, select as sa_select
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.app_setting import AppSetting
from app.models.tenant import Tenant
from app.services import instance_values

KINDS = ("company", "person")
SLUG_MAX = 40
PREFIX_RE = re.compile(r"^[A-Z0-9]{1,6}$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_]{0,38}[a-z0-9])?$")
ACCENT_RE = re.compile(r"^#[0-9a-f]{6}$")

#: Legal forms that say nothing about WHICH company it is. Dropped from the
#: slug and the prefix, so "another company AG" becomes `another company` / `M`.
_LEGAL_FORMS = {
    "ag", "gmbh", "sa", "sarl", "ltd", "pty", "inc", "llc", "plc", "kg", "ug",
    "bv", "nv", "srl", "sl", "co", "cc", "npc",
}


class TenantRuleError(ValueError):
    """A request that breaks one of the rules above. Message is user-facing."""


def _words(display_name: str) -> list[str]:
    ascii_ = unicodedata.normalize("NFKD", display_name).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", ascii_.lower())
    meaningful = [w for w in words if w not in _LEGAL_FORMS]
    return meaningful or words


def slugify(display_name: str) -> str:
    """Filesystem- and key-safe slug: `[a-z0-9_]`, no leading/trailing `_`."""
    slug = "_".join(_words(display_name))[:SLUG_MAX].strip("_")
    return slug or "tenant"


async def unique_slug(session: AsyncSession, display_name: str) -> str:
    base = slugify(display_name)
    taken = set((await session.exec(select(Tenant.name))).all())
    if base not in taken:
        return base
    n = 2
    while f"{base[:SLUG_MAX - 3]}_{n}" in taken:
        n += 1
    return f"{base[:SLUG_MAX - 3]}_{n}"


def _prefix_taken(prefix: str, taken: set[str]) -> bool:
    return prefix.upper() in taken


async def taken_prefixes(session: AsyncSession, exclude_id: Optional[int] = None) -> set[str]:
    """Every prefix in use, including the implicit `name[:1]` fallback of a
    tenant without one — `invoices._tenant_prefix` numbers with that."""
    out: set[str] = set()
    for t in (await session.exec(select(Tenant))).all():
        if t.id == exclude_id:
            continue
        out.add((t.invoice_prefix or t.name[:1]).upper())
    return out


async def derive_prefix(session: AsyncSession, display_name: str) -> str:
    """First free candidate: initial, initials, first two letters, initial + n.

    Before NI-2 the fallback was `name[:1]` alone, so a second company starting
    with the same letter numbered into the first one's series.
    """
    taken = await taken_prefixes(session)
    words = _words(display_name) or ["t"]
    first = words[0]
    candidates = [
        first[:1],
        "".join(w[:1] for w in words)[:3],
        first[:2],
        first[:3],
    ]
    for c in candidates:
        c = c.upper()
        if c and PREFIX_RE.match(c) and not _prefix_taken(c, taken):
            return c
    n = 2
    while _prefix_taken(f"{first[:1].upper()}{n}", taken):
        n += 1
    return f"{first[:1].upper()}{n}"


def validate_prefix(prefix: str) -> str:
    cleaned = prefix.strip().upper()
    if not PREFIX_RE.match(cleaned):
        raise TenantRuleError("The invoice prefix is 1 to 6 letters or digits.")
    return cleaned


def validate_slug(slug: str) -> str:
    cleaned = slug.strip().lower()
    if not SLUG_RE.match(cleaned):
        raise TenantRuleError(
            "The short name is 1 to 40 lower-case letters, digits or underscores, "
            "and does not start or end with an underscore."
        )
    return cleaned


def validate_accent(color: Optional[str]) -> Optional[str]:
    if color is None or color.strip() == "":
        return None
    cleaned = color.strip().lower()
    if not ACCENT_RE.match(cleaned):
        raise TenantRuleError("The colour is a hex value like #1a7f5a.")
    return cleaned


#: Tables whose rows do not freeze the slug: a user's DEFAULT company is a
#: preference, not something keyed by the slug. They still block a delete.
_NOT_USAGE = {"users"}


async def usage(session: AsyncSession, tenant: Tenant) -> list[str]:
    """What has used this tenant's slug/prefix — empty = both may still change.

    Broader than the four places NI-0 listed (invoices, receipts, mailboxes,
    instance values), and on purpose: the slug is also in the kiosk QR codes
    that hang on a wall and in every staff-inbox link, and neither leaves a
    trace a narrower list would see. "Anything points at this company" is the
    rule a new module cannot slip past — the same foreign-key walk as the
    delete check. In practice the window is the one it should be: between
    creating a company and doing the first thing with it.

    Each entry is a table name (or "instance settings"), so the settings screen
    can say WHY a field is locked instead of just greying it out.
    """
    reasons = sorted(set(await blocking_rows(session, tenant)) - _NOT_USAGE)
    rows = (
        await session.exec(
            select(AppSetting).where(AppSetting.key.in_(tuple(instance_values.INSTANCE_KEYS)))
        )
    ).all()
    if any((r.value or "").strip() == tenant.name for r in rows):
        reasons.append("instance settings")
    return reasons


#: Rows that belong to a tenant but do not make it "in use": its own rights
#: rows (removed with it) and its own CRM card (D168, created automatically).
_OWN_ROWS = {"user_tenant_permissions"}


async def blocking_rows(session: AsyncSession, tenant: Tenant) -> dict[str, int]:
    """Every table that still points at this tenant, with a count.

    Walks the foreign keys instead of a hand-kept list of modules: a module added
    next year gets its `tenant_id` foreign key and is covered here without anyone
    remembering this function exists. The same reasoning as `user_purge.py`.
    """
    tenants_table = Tenant.__table__
    found: dict[str, int] = {}
    for table in SQLModel.metadata.sorted_tables:
        if table.name in _OWN_ROWS or table is tenants_table:
            continue
        for fk in table.foreign_keys:
            if fk.column.table is not tenants_table:
                continue
            where = [fk.parent == tenant.id]
            if table.name == "companies" and tenant.crm_company_id is not None:
                where.append(table.c.id != tenant.crm_company_id)
            stmt = sa_select(func.count()).select_from(table).where(*where)
            n = (await session.exec(stmt)).one()[0]
            if n:
                found[table.name] = found.get(table.name, 0) + n
    return found


async def create(
    session: AsyncSession,
    *,
    display_name: str,
    kind: str = "company",
    name: Optional[str] = None,
    invoice_prefix: Optional[str] = None,
    accent_color: Optional[str] = None,
    creator_id: int,
) -> Tenant:
    """Create one tenant and give its creator the right to open it. Flushes,
    never commits — `POST /tenants` and `POST /setup` own their transactions,
    and setup creates several tenants plus the first account in ONE.

    The creator gets the company in `user_tenant_permissions` at once: without
    it an admin would create a company they cannot open (D45, admin is not a
    master key). CRM card as for every company (D168), a person included.
    """
    from app.models.user_permission import UserTenantPermission
    from app.services import tenant_crm

    display_name = display_name.strip()
    if not display_name:
        raise TenantRuleError("A name is required.")
    if kind not in KINDS:
        raise TenantRuleError("Kind is company or person.")
    slug = validate_slug(name) if name else await unique_slug(session, display_name)
    if (await session.exec(select(Tenant).where(Tenant.name == slug))).first():
        raise TenantRuleError("Another company already uses this short name.")
    prefix = validate_prefix(invoice_prefix) if invoice_prefix else await derive_prefix(session, display_name)
    if prefix in await taken_prefixes(session):
        raise TenantRuleError("Another company already uses this invoice prefix.")
    accent = validate_accent(accent_color)

    t = Tenant(name=slug, display_name=display_name, kind=kind, invoice_prefix=prefix, accent_color=accent)
    session.add(t)
    await session.flush()
    session.add(UserTenantPermission(user_id=creator_id, tenant_id=t.id))
    await tenant_crm.ensure_tenant_company(session, t, creator_id)
    return t
