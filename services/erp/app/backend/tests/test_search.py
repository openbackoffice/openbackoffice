"""Global search (SUCHE-1): the module gate per source, the company axis, and
the row-level rules each source inherits from its module's list.

Every row here carries one token, so the assertions read "which KINDS came back
for this account" — not counts, which other tests' rows could shift.

The per-module test is the one that matters most. It is parametrized over
`search.SOURCES` itself, so a new source is covered the moment it is added —
and the seeding test below fails if nobody seeded a row for it, which is what
keeps the per-module test from passing on an empty result.
"""
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlmodel import delete

from app.api.v1.search import SOURCES
from app.core.permissions import MODULES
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
from tests.conftest import auth_headers, create_user_with_modules

TOKEN = f"zqs{uuid.uuid4().hex[:6]}"
ALL_KINDS = {kind for kind, *_ in SOURCES}
SEARCH_MODULES = sorted({module for _, module, *_ in SOURCES})


@pytest.fixture
def kb_corpus(monkeypatch, tmp_path):
    for folder, name in (("Umber Works", "umber"), ("Fern42", "farm")):
        d = tmp_path / "wiki" / "company" / folder / "Notes"
        d.mkdir(parents=True)
        (d / f"{TOKEN}-{name}.md").write_text(f"# {TOKEN} {name}\n\nbody")
    from app.core import config
    monkeypatch.setattr(config.settings, "knowledge_base_path", str(tmp_path))
    return tmp_path


@pytest_asyncio.fixture(scope="module")
async def seeded(session_factory, tenants, admin_user, fern42_user):
    """One row per kind in EACH company, plus the row-level traps:
    a private task and a personal mailbox of ANOTHER user (fern42_user), a
    private channel nobody here is a member of, and company-less rows."""
    umber, fern42 = tenants
    other = fern42_user
    made: list = []
    async with session_factory() as s:
        def add(row):
            s.add(row)
            made.append(row)
            return row

        for t in (umber, fern42):
            tag = t.name
            add(Person(tenant_id=t.id, first_name=TOKEN, last_name=tag))
            add(Company(tenant_id=t.id, name=f"{TOKEN} {tag} Ltd"))
            add(Employee(tenant_id=t.id, first_name=TOKEN, last_name=tag, employment_type="permanent"))
            add(Invoice(
                tenant_id=t.id, invoice_number=f"INV_{TOKEN}_{tag}",
                issue_date=date.today(), due_date=date.today() + timedelta(days=30),
                subtotal_amount=Decimal("10.00"), total_amount=Decimal("10.00"),
            ))
            add(IncomingInvoice(
                tenant_id=t.id, counterparty_name=f"{TOKEN} supplier {tag}", amount=Decimal("5.00"),
                issue_date=date.today(), due_date=date.today() + timedelta(days=30),
            ))
            prop = add(Property(tenant_id=t.id, name=f"{TOKEN} cottage {tag}"))
            await s.flush()
            add(Booking(
                property_id=prop.id, guest_name=f"{TOKEN} guest {tag}",
                check_in=date.today(), check_out=date.today() + timedelta(days=2),
            ))
            add(Project(tenant_id=t.id, name=f"{TOKEN} project {tag}"))
            add(Task(tenant_id=t.id, owner_user_id=admin_user.id, title=f"{TOKEN} task {tag}"))
            add(Channel(tenant_id=t.id, name=f"{TOKEN}-{tag}"))
            add(Mail(
                tenant_id=t.id, account_key=f"{TOKEN}-{tag}", thread_id=f"{TOKEN}-{tag}",
                from_addr=f"guest@{tag}.test", subject=f"{TOKEN} enquiry {tag}",
                received_at=datetime.utcnow(),
            ))

        # Company-less rows (NULLABLE tenant_id): visible to anyone holding the module.
        add(Task(tenant_id=None, owner_user_id=admin_user.id, title=f"{TOKEN} task global"))
        add(Project(tenant_id=None, name=f"{TOKEN} project global"))
        add(Channel(tenant_id=None, name=f"{TOKEN}-global"))

        # Row-level traps.
        add(Task(
            tenant_id=umber.id, owner_user_id=other.id, visibility="private",
            title=f"{TOKEN} task private-of-other",
        ))
        add(Channel(tenant_id=umber.id, name=f"{TOKEN}-private", is_private=True))
        add(Mail(
            tenant_id=umber.id, account_key=f"{TOKEN}-personal", thread_id=f"{TOKEN}-personal",
            from_addr="someone@personal.test", subject=f"{TOKEN} personal of other",
            received_at=datetime.utcnow(), owner_user_id=other.id,
        ))
        add(Mail(
            tenant_id=umber.id, account_key=f"{TOKEN}-bin", thread_id=f"{TOKEN}-bin",
            from_addr="bin@umber.test", subject=f"{TOKEN} in the bin",
            received_at=datetime.utcnow(), soft_deleted=True,
        ))
        await s.commit()
        refs = [(type(r), r.id) for r in made]

    yield {"umber": umber, "fern42": fern42}

    async with session_factory() as s:
        # Children before parents: memberships hang off channels (opening one
        # in the browser creates them lazily), bookings off properties.
        await s.exec(delete(ChannelMembership).where(ChannelMembership.channel_id.in_(  # type: ignore[attr-defined]
            [rid for model, rid in refs if model is Channel]
        )))
        for model, rid in sorted(refs, key=lambda x: x[0] is Property):
            await s.exec(delete(model).where(model.id == rid))  # type: ignore[arg-type]
        await s.commit()


async def _search(client, headers, q: str = TOKEN):
    r = await client.get("/api/v1/search", params={"q": q}, headers=headers)
    assert r.status_code == 200, r.text
    return [hit for g in r.json()["groups"] for hit in g["hits"]]


async def _viewer(client, admin_user, tenants, *, modules, tenant_ids=None):
    umber, fern42 = tenants
    return await create_user_with_modules(
        client, auth_headers(admin_user), umber.id,
        f"search-{uuid.uuid4().hex[:8]}@example.com",
        modules={m: "view" for m in modules},
        tenant_ids=tenant_ids if tenant_ids is not None else [umber.id, fern42.id],
    )


@pytest.mark.asyncio
async def test_every_source_is_seeded_and_found(client, admin_user, tenants, seeded, kb_corpus):
    """Guard for the per-module test: it proves nothing about a kind that never
    comes back in the first place."""
    headers = await _viewer(client, admin_user, tenants, modules=MODULES)
    kinds = {h["kind"] for h in await _search(client, headers)}
    assert kinds == ALL_KINDS


@pytest.mark.asyncio
@pytest.mark.parametrize("module", SEARCH_MODULES)
async def test_module_not_held_means_no_hits_from_it(module, client, admin_user, tenants, seeded, kb_corpus):
    """CLAUDE.md §4 trap 2: an aggregation surface must not serve a module the
    caller does not hold — not as a hit, not as a title."""
    headers = await _viewer(
        client, admin_user, tenants, modules=[m for m in MODULES if m != module]
    )
    hits = await _search(client, headers)
    withheld = {kind for kind, mod, *_ in SOURCES if mod == module}
    assert not [h for h in hits if h["kind"] in withheld], f"{module} leaked"
    # And the account is not simply blind: everything else still comes back.
    assert {h["kind"] for h in hits} == ALL_KINDS - withheld


@pytest.mark.asyncio
async def test_only_held_companies(client, admin_user, tenants, seeded, kb_corpus):
    umber, fern42 = tenants
    headers = await _viewer(client, admin_user, tenants, modules=MODULES, tenant_ids=[umber.id])
    hits = await _search(client, headers)
    assert not [h for h in hits if h["tenant_id"] == fern42.id]
    assert not [h for h in hits if "farm" in (h["title"] + (h["subtitle"] or "")).lower()]
    # Company-less rows stay visible (`tenant_scope_or_global`), the trap the
    # plain `tenant_scope` would fall into on these three tables.
    globals_ = {h["kind"] for h in hits if h["tenant_id"] is None}
    assert {"task", "project", "channel"} <= globals_


@pytest.mark.asyncio
async def test_staff_stays_on_the_active_company(client, admin_user, tenants, seeded, kb_corpus):
    """Staff is strictly bound: holding both companies is not enough, the
    active one decides. A search across both would be a fourth exception."""
    umber, fern42 = tenants
    headers = await _viewer(client, admin_user, tenants, modules=MODULES)  # active: umber
    employees = [h for h in await _search(client, headers) if h["kind"] == "employee"]
    assert employees and all(h["tenant_id"] == umber.id for h in employees)


@pytest.mark.asyncio
async def test_row_level_rules_follow_the_modules(client, admin_user, tenants, seeded, kb_corpus):
    """Private task of another user, a private channel without membership,
    another user's personal mailbox, and a mail in the bin: none of them."""
    headers = await _viewer(client, admin_user, tenants, modules=MODULES)
    titles = {h["title"] for h in await _search(client, headers)}
    assert f"{TOKEN} task private-of-other" not in titles
    assert f"# {TOKEN}-private" not in titles
    assert f"{TOKEN} personal of other" not in titles
    assert f"{TOKEN} in the bin" not in titles
    # The same account sees the non-trap twins, so the absence above is the rule.
    assert f"# {TOKEN}-umber_works" in titles
    assert f"{TOKEN} enquiry umber_works" in titles


@pytest.mark.asyncio
async def test_zero_modules_is_refused(client, admin_user, tenants):
    headers = await _viewer(client, admin_user, tenants, modules=[])
    r = await client.get("/api/v1/search", params={"q": TOKEN}, headers=headers)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_wildcards_are_literal(client, admin_user, seeded, kb_corpus):
    """`%` and `_` are characters the user typed, not "match everything"."""
    r = await client.get("/api/v1/search", params={"q": "%_"}, headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert r.json()["groups"] == []


@pytest.mark.asyncio
async def test_too_short_query_is_rejected(client, admin_user):
    r = await client.get("/api/v1/search", params={"q": "a"}, headers=auth_headers(admin_user))
    assert r.status_code == 422
