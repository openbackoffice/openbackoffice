"""Global search across modules (SUCHE-1, 2026-10-31).

    GET /search?q=   any signed-in user holding at least one module

One field in the header, hits grouped by module. Scope sync 2026-10-31:

- **Depth:** identifying fields only (names, titles, numbers, addresses) — no
  notes, no mail bodies, no post text, no KB full text. A note about a person
  can talk about an invoice; searching it would widen the leak surface for a
  feature whose job is "jump to the thing".
- **Companies:** every company the caller holds (`tenant_scope`), with the
  company id on each hit for the badge. **Staff stays on the ACTIVE company**:
  it is strictly bound with exactly three documented exceptions
  (architecture.md), and a search across both would have been a fourth.
- **Modules:** contacts, staff, finance, rentals, board/tasks, Streams, mail,
  knowledge.

**This is an aggregation surface** — CLAUDE.md §4, trap 2. It serves data that
belongs to other modules, so `require_module` on the router cannot protect it:
the router is gated on "holds any module" and every SOURCE carries its own
module key, checked in `search()` before the source runs. A source the caller
does not hold is never queried, so its rows cannot leak even through a bug in
its own filter. `test_search.py` holds this per module.

**Each source repeats its module's LIST visibility, not a looser one.** Where
the module has a single clause for it, that clause is imported rather than
copied (`mail._visibility`, `kb.tenant_context`): two copies of "who may see a
mail" is how one of them ends up wrong. Where it is spelled inline in the list
route (private tasks, private channels), the comment names the route it mirrors.

Adding a source: one entry in `SOURCES` with its module key. There is no way to
add one without naming a module — that is the point of the tuple.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from sqlalchemy import false, func
from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import current_user, user_permissions
from app.api.v1.kb import tenant_context
from app.api.v1.mail import _not_in_hidden_mailbox, _visibility as mail_visibility
from app.core.database import get_session
from app.core.permissions import MODULES, Permissions, tenant_scope, tenant_scope_or_global
from app.models.booking import Booking
from app.models.collaboration import Channel, ChannelMembership
from app.models.company import Company
from app.models.employee import Employee
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.mail import Mail
from app.models.person import Person
from app.models.project import Project
from app.models.property import Property
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services.knowledge import knowledge_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])

#: Hits per source. The header list is for jumping, not browsing; "see all"
#: is the module's own list, which the frontend links per group.
PER_SOURCE = 5
MIN_QUERY = 2
MAX_QUERY = 100


class SearchHit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    #: A string because the KB's identity is a path, not an integer.
    id: str
    title: str
    subtitle: Optional[str] = None
    #: The company the row belongs to, for the badge. None = no single company
    #: (a global task, project or channel; a personal mailbox is still its tenant).
    tenant_id: Optional[int] = None
    url: str


class SearchGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    module: str
    label: str
    hits: list[SearchHit]


class SearchOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str
    groups: list[SearchGroup]


@dataclass(frozen=True)
class _Ctx:
    session: AsyncSession
    user: User
    perms: Permissions
    q: str
    #: `q` with LIKE wildcards escaped and wrapped in %…%, for `ilike(…, escape="\\")`.
    like: str


SourceFn = Callable[[_Ctx], Awaitable[list[SearchHit]]]


def _like(q: str) -> str:
    """A user typing `50%` or `INV_U` means the characters, not wildcards."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _ilike(column, ctx: _Ctx):
    return column.ilike(ctx.like, escape="\\")


def _name(first: Optional[str], last: Optional[str]) -> str:
    return f"{first or ''} {last or ''}".strip()


# ── Sources ──────────────────────────────────────────────────────────────────
# Each mirrors the list route named in its docstring. Change one, check the other.


async def _persons(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `persons.list_persons` (archived hidden, as by default there)."""
    rows = (await ctx.session.exec(
        select(Person)
        .where(tenant_scope(Person, ctx.perms), Person.is_archived == False)  # noqa: E712
        .where(or_(
            _ilike(Person.first_name, ctx),
            _ilike(Person.last_name, ctx),
            _ilike(Person.primary_email, ctx),
            _ilike(Person.secondary_email, ctx),
            _ilike(Person.phone, ctx),
        ))
        .order_by(Person.last_name, Person.first_name)
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="person", id=str(p.id), title=_name(p.first_name, p.last_name) or "(no name)",
            subtitle=p.primary_email, tenant_id=p.tenant_id, url=f"/contacts/persons/{p.id}",
        )
        for p in rows
    ]


async def _companies(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `companies.list_companies` (active only, as by default there)."""
    rows = (await ctx.session.exec(
        select(Company)
        .where(tenant_scope(Company, ctx.perms), Company.status == "active")
        .where(or_(
            _ilike(Company.name, ctx),
            _ilike(Company.primary_email, ctx),
            _ilike(Company.phone, ctx),
        ))
        .order_by(Company.name)
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="company", id=str(c.id), title=c.name, subtitle=c.primary_email,
            tenant_id=c.tenant_id, url=f"/contacts/companies/{c.id}",
        )
        for c in rows
    ]


async def _employees(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `staff.list_employees`: the ACTIVE company only (strictly bound).

    `tenant_scope` on top of the active-company clause is belt and braces — the
    active company is always one the user holds (the Aktiv-Firma invariant), but
    this is the one source where a broken invariant would show salaries' owners
    across companies, so it does not get to rely on it.
    """
    rows = (await ctx.session.exec(
        select(Employee)
        .where(
            Employee.tenant_id == ctx.user.default_tenant_id,
            tenant_scope(Employee, ctx.perms),
        )
        .where(or_(
            _ilike(Employee.first_name, ctx),
            _ilike(Employee.last_name, ctx),
            _ilike(Employee.email, ctx),
            _ilike(Employee.position, ctx),
        ))
        .order_by(Employee.is_active.desc(), Employee.last_name, Employee.first_name)  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="employee", id=str(e.id), title=_name(e.first_name, e.last_name),
            subtitle=(e.position or "") + ("" if e.is_active else " (inactive)") or None,
            tenant_id=e.tenant_id, url=f"/staff/{e.id}",
        )
        for e in rows
    ]


async def _invoices(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `invoices.list_invoices?tenant=all` (superseded rows hidden).

    Matches the recipient's NAME through a subquery on persons/companies. That
    does not reach past Finance: the recipient is printed on the invoice the
    caller may already open, and the subquery returns ids, never contact rows.
    """
    person_ids = select(Person.id).where(or_(
        _ilike(Person.first_name, ctx), _ilike(Person.last_name, ctx),
    ))
    company_ids = select(Company.id).where(_ilike(Company.name, ctx))
    rows = (await ctx.session.exec(
        select(Invoice)
        .where(tenant_scope(Invoice, ctx.perms), Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
        .where(or_(
            _ilike(Invoice.invoice_number, ctx),
            _number_without_underscore(ctx),
            _ilike(Invoice.customer_reference, ctx),
            Invoice.recipient_person_id.in_(person_ids),  # type: ignore[union-attr]
            Invoice.recipient_company_id.in_(company_ids),  # type: ignore[union-attr]
        ))
        .order_by(Invoice.issue_date.desc(), Invoice.id.desc())  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    names = await _recipient_names(ctx.session, rows)
    return [
        SearchHit(
            kind="invoice", id=str(i.id), title=i.invoice_number,
            subtitle=" · ".join(x for x in (names.get(i.id), i.issue_date.isoformat()) if x),
            tenant_id=i.tenant_id, url=f"/finance/invoices/{i.id}",
        )
        for i in rows
    ]


def _number_without_underscore(ctx: _Ctx):
    """Invoice numbers compared with every underscore taken out, on both sides.

    Numbers lost their underscore on 2026-11-25 because eBanking refused it
    (services/invoice_numbering.py), and invoices issued before keep theirs. A
    customer quoting INV_U2026070187 as INVU2026070187, which is how their
    bank let them type it, and the operator typing the new spelling for an old
    invoice, both have to land on it. A query that is nothing but underscores
    matches nothing here rather than everything.
    """
    stripped = ctx.q.replace("_", "")
    if not stripped:
        return false()
    return func.replace(Invoice.invoice_number, "_", "").ilike(_like(stripped), escape="\\")


async def _recipient_names(session: AsyncSession, invoices) -> dict[int, str]:
    person_ids = {i.recipient_person_id for i in invoices if i.recipient_person_id}
    company_ids = {i.recipient_company_id for i in invoices if i.recipient_company_id}
    persons = {
        p.id: _name(p.first_name, p.last_name)
        for p in (await session.exec(select(Person).where(Person.id.in_(person_ids or {-1})))).all()  # type: ignore[union-attr]
    }
    companies = {
        c.id: c.name
        for c in (await session.exec(select(Company).where(Company.id.in_(company_ids or {-1})))).all()  # type: ignore[union-attr]
    }
    out: dict[int, str] = {}
    for i in invoices:
        name = companies.get(i.recipient_company_id) or persons.get(i.recipient_person_id)
        if name:
            out[i.id] = name
    return out


async def _incoming_invoices(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `incoming_invoices.list_incoming_invoices` across held companies.

    Supplier name only. `external_ref` is NOT searched: it is the link or the
    `onedrive:…` path of the source document, so "farm" matched every bill
    filed under the tenant B folder (measured on the dev data, 2026-10-31).
    """
    rows = (await ctx.session.exec(
        select(IncomingInvoice)
        .where(tenant_scope(IncomingInvoice, ctx.perms))
        .where(_ilike(IncomingInvoice.counterparty_name, ctx))
        .order_by(IncomingInvoice.issue_date.desc(), IncomingInvoice.id.desc())  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="incoming_invoice", id=str(b.id), title=b.counterparty_name,
            subtitle=f"{b.issue_date.isoformat()} · {b.status}",
            tenant_id=b.tenant_id, url=f"/finance/incoming/{b.id}",
        )
        for b in rows
    ]


async def _bookings(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `bookings.list_bookings`: the company axis comes through Property."""
    rows = (await ctx.session.exec(
        select(Booking, Property.name, Property.tenant_id)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(tenant_scope(Property, ctx.perms))
        .where(or_(
            _ilike(Booking.guest_name, ctx),
            _ilike(Booking.guest_email, ctx),
            _ilike(Booking.platform_ref, ctx),
            _ilike(Booking.channel_ref, ctx),
        ))
        .order_by(Booking.check_in.desc(), Booking.id.desc())  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="booking", id=str(b.id), title=b.guest_name or b.platform_ref or "(no guest name)",
            subtitle=f"{prop_name} · {b.check_in.isoformat()}" + (" · cancelled" if b.status == "cancelled" else ""),
            tenant_id=tenant_id, url=f"/rentals/bookings/{b.id}",
        )
        for b, prop_name, tenant_id in rows
    ]


async def _properties(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `properties.list_properties`."""
    rows = (await ctx.session.exec(
        select(Property)
        .where(tenant_scope(Property, ctx.perms))
        .where(or_(_ilike(Property.name, ctx), _ilike(Property.address, ctx)))
        .order_by(Property.is_active.desc(), Property.name)  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="property", id=str(p.id), title=p.name,
            subtitle=(p.type or "") + ("" if p.is_active else " (inactive)") or None,
            tenant_id=p.tenant_id, url=f"/rentals/{p.id}",
        )
        for p in rows
    ]


async def _projects(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `projects.list_projects`. NULLABLE tenant → the `_or_global` scope."""
    rows = (await ctx.session.exec(
        select(Project)
        .where(tenant_scope_or_global(Project, ctx.perms), Project.archived_at == None)  # noqa: E711
        .where(_ilike(Project.name, ctx))
        .order_by(Project.name)
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="project", id=str(p.id), title=p.name, tenant_id=p.tenant_id,
            url=f"/board?project={p.id}",
        )
        for p in rows
    ]


async def _tasks(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `tasks.list_tasks`: `_or_global` scope AND private = owner only.

    Open tasks only. A completed one sits behind the board's Done window, and
    the link would land on "That task is not on the board right now".
    """
    rows = (await ctx.session.exec(
        select(Task)
        .where(tenant_scope_or_global(Task, ctx.perms))
        .where((Task.visibility == "company") | (Task.owner_user_id == ctx.user.id))
        .where(Task.completed_at == None)  # noqa: E711
        .where(_ilike(Task.title, ctx))
        .order_by(Task.due_date.is_(None), Task.due_date)  # type: ignore[union-attr]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="task", id=str(t.id), title=t.title,
            subtitle=f"due {t.due_date.date().isoformat()}" if t.due_date else None,
            tenant_id=t.tenant_id, url=f"/board?task={t.id}",
        )
        for t in rows
    ]


async def _channels(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `collaboration.list_channels`: global + held companies, archived
    hidden, and a PRIVATE channel only for its members — the list route drops
    them in Python after the query, and so does this."""
    rows = (await ctx.session.exec(
        select(Channel)
        .where(tenant_scope_or_global(Channel, ctx.perms), Channel.archived_at == None)  # noqa: E711
        .where(_ilike(Channel.name, ctx))
        .order_by(Channel.name)
    )).all()
    member_of = set((await ctx.session.exec(
        select(ChannelMembership.channel_id).where(ChannelMembership.user_id == ctx.user.id)
    )).all())
    visible = [c for c in rows if not c.is_private or c.id in member_of][:PER_SOURCE]
    return [
        SearchHit(
            kind="channel", id=str(c.id), title=f"# {c.name}",
            subtitle="private" if c.is_private else None,
            tenant_id=c.tenant_id, url=f"/collaboration?channel={c.id}",
        )
        for c in visible
    ]


async def _mails(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `mail.inbox`: `_visibility` (personal mailbox = owner only), not
    in the bin, not in a mailbox hidden from the mail module. Both folders."""
    rows = (await ctx.session.exec(
        select(Mail)
        .where(
            mail_visibility(ctx.user, ctx.perms),
            Mail.soft_deleted == False,  # noqa: E712
            _not_in_hidden_mailbox(),
        )
        .where(or_(
            _ilike(Mail.subject, ctx),
            _ilike(Mail.from_addr, ctx),
            _ilike(Mail.from_name, ctx),
        ))
        .order_by(Mail.received_at.desc())  # type: ignore[attr-defined]
        .limit(PER_SOURCE)
    )).all()
    return [
        SearchHit(
            kind="mail", id=str(m.id), title=m.subject or "(no subject)",
            subtitle=f"{m.from_name or m.from_addr} · {m.received_at.date().isoformat()}",
            tenant_id=m.tenant_id, url=f"/mail?folder={m.imap_folder}&mail={m.id}",
        )
        for m in rows
    ]


async def _kb_files(ctx: _Ctx) -> list[SearchHit]:
    """Mirrors `kb.list_kb_files?query=` — title and path, never content."""
    allowed, active = await tenant_context(ctx.session, ctx.user, ctx.perms)
    files = await run_in_threadpool(
        knowledge_service.list_files,
        None,
        ctx.q,
        allowed_tenants=allowed,
        active_tenant=active,
    )
    ids_by_name = {
        t.name: t.id for t in (await ctx.session.exec(select(Tenant))).all()
    }
    return [
        SearchHit(
            kind="kb", id=f.path, title=f.title, subtitle=f.topic,
            tenant_id=ids_by_name.get(f.tenant) if f.tenant else None,
            url=f"/knowledge?file={quote(f.path, safe='/')}",
        )
        for f in files[:PER_SOURCE]
    ]


#: (kind, module key, group label, source). Order = order of the groups.
SOURCES: tuple[tuple[str, str, str, SourceFn], ...] = (
    ("person", "contacts", "Contacts", _persons),
    ("company", "contacts", "Companies", _companies),
    ("employee", "staff", "Staff", _employees),
    ("invoice", "finance", "Invoices", _invoices),
    ("incoming_invoice", "finance", "Supplier bills", _incoming_invoices),
    ("booking", "rentals", "Bookings", _bookings),
    ("property", "rentals", "Properties", _properties),
    ("project", "board", "Projects", _projects),
    ("task", "dashboard", "Tasks", _tasks),
    ("channel", "collaboration", "Streams", _channels),
    ("mail", "mail", "Mail", _mails),
    ("kb", "knowledge", "Knowledge", _kb_files),
)

# A typo in a module key here would not fail any request — it would silently
# drop a source for everybody (perms.has() of an unknown key is False). Fail at
# import instead, like `require_module` does.
for _kind, _module, _label, _fn in SOURCES:
    if _module not in MODULES:
        raise ValueError(f"search source {_kind!r} names unknown module {_module!r}")


@router.get("", response_model=SearchOut)
async def search(
    q: str = Query(min_length=MIN_QUERY, max_length=MAX_QUERY),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
) -> SearchOut:
    """Hits per module, only from modules the caller holds.

    The module check is HERE, before the source runs, and not inside each
    source: one place to read, and a source that is never called cannot leak
    whatever its own filter gets wrong. Sources run one after another on the
    request's session — an AsyncSession is not safe for concurrent use.
    """
    q = q.strip()
    ctx = _Ctx(session=session, user=user, perms=perms, q=q, like=_like(q))
    groups: list[SearchGroup] = []
    if len(q) < MIN_QUERY:
        return SearchOut(q=q, groups=groups)
    for kind, module, label, source in SOURCES:
        if not perms.has(module, "view"):
            continue
        hits = await source(ctx)
        if hits:
            groups.append(SearchGroup(kind=kind, module=module, label=label, hits=hits))
    return SearchOut(q=q, groups=groups)
