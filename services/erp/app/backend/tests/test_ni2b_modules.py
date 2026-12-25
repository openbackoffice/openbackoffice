"""NI-2 b: the installation's module list, `/tenants/basic` and the first run.

What the prompt makes a condition, as tests rather than as a browser tour:

    module off  ⇒ 403 (admin too) + not in the menu + widget/bell/calendar
                  without it + job skipped + public Staff routes 404
    module on   ⇒ everything back, rows untouched
    /setup      ⇒ open only while no account exists, and two browsers at once
                  create exactly one

⚠️ The module list is a PROCESS-WIDE cache (`app.core.instance`). Every test
that switches something off goes through `module_list`, which puts the row and
the cache back to "all on" afterwards — a leaked "finance off" would turn
hundreds of unrelated tests red with a 403 that points at them, not here.

⚠️ `fixture_session` is shared across the whole run (NI-2 a, two traps): no
`expire_all()`, no `rollback()`, and `commit()` after a pure read.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select

from app.core import instance
from app.core.permissions import MODULES
from app.models.app_setting import AppSetting
from app.models.user_permission import UserModulePermission
from app.services import instance_arming
from tests.conftest import auth_headers, create_user_with_modules

ALL = sorted(MODULES)


@pytest_asyncio.fixture
async def module_list(client: AsyncClient, admin_user):
    """Switch modules through the real admin route; always switch back."""
    headers = auth_headers(admin_user)

    async def switch(enabled: list[str]) -> dict:
        r = await client.put("/api/v1/instance/modules", headers=headers, json={"enabled": enabled})
        assert r.status_code == 200, r.text
        return r.json()

    yield switch
    await switch(ALL)
    instance.set_enabled_modules(None)
    instance_arming.reset_announcements()


def _without(*off: str) -> list[str]:
    return [m for m in ALL if m not in off]


# ── the switch itself ────────────────────────────────────────────────────────


async def test_modules_route_is_admin_only(client: AsyncClient, fern42_user):
    headers = auth_headers(fern42_user)
    assert (await client.get("/api/v1/instance/modules", headers=headers)).status_code == 403
    r = await client.put("/api/v1/instance/modules", headers=headers, json={"enabled": ["dashboard"]})
    assert r.status_code == 403
    assert instance.module_enabled("finance"), "a refused write must not have switched anything"


async def test_all_on_is_stored_as_null_so_a_new_module_starts_on(module_list, fixture_session):
    await module_list(_without("rentals"))
    await module_list(ALL)
    value = (await fixture_session.exec(
        select(AppSetting.value).where(AppSetting.key == instance.MODULES_SETTING_KEY)
    )).first()
    await fixture_session.commit()
    assert value is None


async def test_dashboard_cannot_be_switched_off(module_list):
    body = await module_list([])
    state = {m["key"]: m for m in body["modules"]}
    assert state["dashboard"]["enabled"] and state["dashboard"]["always_on"]
    assert not state["finance"]["enabled"]
    assert instance.enabled_modules() == frozenset({"dashboard"})


async def test_unknown_module_is_refused(client: AsyncClient, admin_user):
    r = await client.put(
        "/api/v1/instance/modules", headers=auth_headers(admin_user),
        json={"enabled": ["finance", "fiannce"]},
    )
    assert r.status_code == 422
    assert instance.module_enabled("finance")


def test_a_damaged_row_reads_as_all_on_not_as_none():
    """Opposite of arming, on purpose: this is not a safety gate, and a
    damaged row must not lock the admin out of the screen that repairs it."""
    assert instance.parse_modules("{not json") is None
    assert instance.parse_modules('{"a": 1}') is None
    assert instance.parse_modules('["finance", "gone"]') == frozenset({"finance", "dashboard"})


# ── N3: off means off for everyone, on means everything is back ─────────────


async def test_switched_off_module_is_refused_everywhere_and_comes_back(
    client: AsyncClient, admin_user, module_list, fixture_session,
):
    headers = auth_headers(admin_user)
    before = await client.get("/api/v1/invoices", headers=headers)
    assert before.status_code == 200, before.text

    await module_list(_without("finance", "staff", "rentals"))

    # 403 for the admin too, and saying why.
    r = await client.get("/api/v1/invoices", headers=headers)
    assert r.status_code == 403
    assert "switched off" in r.json()["detail"]
    assert (await client.get("/api/v1/leave/types", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/properties", headers=headers)).status_code == 403

    # Menu: /auth/me no longer lists them.
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert "finance" not in me["modules"] and "staff" not in me["modules"]
    assert "contacts" in me["modules"], "the positive half: the rest is untouched"

    # Widgets.
    offered = {w["key"] for w in (await client.get("/api/v1/dashboard/config", headers=headers)).json()["widgets"]}
    assert not offered & {"cashflow", "outstanding", "staff_inbox", "bookings"}
    assert "stat_tiles" in offered

    # Bell, and its settings in Settings -> Profile: a switched-off module is not
    # offered at all, rather than "you do not have this module" (BOT-1a
    # run-through, 2026-11-23: "Bookings" on an instance without Rentals).
    sources = {s["key"]: s for s in (await client.get("/api/v1/notifications", headers=headers)).json()["sources"]}
    for key in ("finance", "staff_inbox", "bookings"):
        assert key not in sources, key
    assert sources["tasks"]["available"] is True
    offered_settings = {s["key"] for s in (await client.get("/api/v1/notifications/settings", headers=headers)).json()["sources"]}
    assert not offered_settings & {"finance", "staff_inbox", "bookings"}
    assert "tasks" in offered_settings

    # Calendar.
    cal = await client.get("/api/v1/calendar?days=60", headers=headers)
    assert cal.status_code == 200
    types = {e["type"] for e in cal.json()["entries"]}
    assert "absence" not in types and "booking" not in types

    # The rights rows are untouched — the admin screen still shows them.
    rows = (await fixture_session.exec(
        select(UserModulePermission.module).where(UserModulePermission.user_id == admin_user.id)
    )).all()
    await fixture_session.commit()
    assert {"finance", "staff", "rentals"} <= set(rows)

    # Switched back on: the same answer as before.
    await module_list(ALL)
    after = await client.get("/api/v1/invoices", headers=headers)
    assert after.status_code == 200
    assert after.json() == before.json()


async def test_a_restricted_user_loses_the_module_too_and_gets_it_back(
    client: AsyncClient, admin_user, tenants, module_list,
):
    umber, _ = tenants
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id,
        f"ni2b-{uuid.uuid4().hex[:8]}@example.com", {"contacts": "manage", "finance": "view"},
    )
    assert (await client.get("/api/v1/invoices", headers=headers)).status_code == 200
    await module_list(_without("finance"))
    assert (await client.get("/api/v1/invoices", headers=headers)).status_code == 403
    await module_list(ALL)
    assert (await client.get("/api/v1/invoices", headers=headers)).status_code == 200


# ── public Staff routes (the operator, scope sync: Staff closes, unsubscribe + receipt stay) ──


async def test_staff_off_closes_the_kiosk_and_my_page_but_not_receipt_or_unsubscribe(
    client: AsyncClient, admin_user, tenants, module_list,
):
    _, fern42 = tenants
    kiosk = f"/api/v1/public/staff-inbox/{fern42.name}"
    receipt = "/api/v1/receipts/not-a-real-token"
    unsubscribe = "/api/v1/marketing/unsubscribe/not-a-real-token"

    on_kiosk = await client.post(kiosk, json={})
    assert on_kiosk.status_code == 422, "with Staff on, the route exists and validates"
    on_receipt = await client.get(receipt)
    on_unsub = await client.get(unsubscribe)
    on_me = await client.get("/api/v1/me/staff", headers=auth_headers(admin_user))
    assert on_me.status_code == 200

    await module_list(_without("staff"))

    assert (await client.post(kiosk, json={})).status_code == 404
    assert (await client.get("/api/v1/self/some-token")).status_code == 404
    assert (await client.get("/api/v1/self/some-token/onboarding/competency")).status_code == 404
    assert (await client.get("/api/v1/me/staff", headers=auth_headers(admin_user))).status_code == 404
    me = (await client.get("/api/v1/auth/me", headers=auth_headers(admin_user))).json()
    assert me.get("employee_ids", []) == []

    # Not gated: the same answer with Staff off as with it on.
    off_receipt = await client.get(receipt)
    off_unsub = await client.get(unsubscribe)
    assert (off_receipt.status_code, off_receipt.json()) == (on_receipt.status_code, on_receipt.json())
    assert (off_unsub.status_code, off_unsub.text) == (on_unsub.status_code, on_unsub.text)


# ── jobs (J: runtime lock, not "not registered") ─────────────────────────────


def test_every_job_names_its_module():
    """Same completeness rule as JOB_CHANNELS (T5): a new job must be here."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from app.main import register_jobs

    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    ids = {job.id for job in scheduler.get_jobs()}
    assert ids == set(instance_arming.JOB_MODULES) == set(instance_arming.JOB_CHANNELS)
    assert all(m is None or m in MODULES for m in instance_arming.JOB_MODULES.values())


async def test_a_job_of_a_switched_off_module_skips_and_runs_again_when_on():
    calls: list[int] = []

    async def job():
        calls.append(1)
        return {"ran": True}

    wrapped = instance_arming.gated_job("guest_automation", job)
    try:
        instance.set_enabled_modules(frozenset(_without("rentals")))
        assert await wrapped() == {"skipped": "module disabled"}
        assert calls == []
        # The digest belongs to no module and is never skipped for this reason.
        digest = instance_arming.gated_job("weekly_digest", job)
        assert await digest() == {"ran": True}

        instance.set_enabled_modules(None)
        assert await wrapped() == {"ran": True}
        assert len(calls) == 2
    finally:
        instance.set_enabled_modules(None)
        instance_arming.reset_announcements()


async def test_marketing_off_takes_its_two_channels_out_of_use(module_list):
    assert instance_arming.in_use("website")
    await module_list(_without("marketing"))
    for channel in ("social", "website"):
        assert not instance_arming.in_use(channel)
        assert instance_arming.channel_status(channel, True) == "not_in_use"
    # Shared channels are NOT derived — feeds carries the dashboard calendar too.
    assert instance_arming.in_use("feeds") and instance_arming.in_use("mail")
    await module_list(ALL)
    assert instance_arming.in_use("website")


# ── /tenants/basic (F) ───────────────────────────────────────────────────────


async def test_basic_lists_only_the_companies_a_user_holds(client: AsyncClient, admin_user, tenants):
    """Tenant isolation for the one listing every signed-in account reads."""
    umber, fern42 = tenants
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id,
        f"ni2b-basic-{uuid.uuid4().hex[:8]}@example.com", {"contacts": "view"},
    )
    ids = {t["id"] for t in (await client.get("/api/v1/tenants/basic", headers=headers)).json()}
    assert fern42.id in ids and umber.id not in ids


async def test_basic_admin_sees_every_tenant_by_decision(client: AsyncClient, admin_user, tenants):
    """the operator, 2026-09-26: admins are the one exception to the filter, against
    the recommendation. A company the admin does NOT hold must still appear —
    that is what makes this a test of the exception and not of the grant."""
    r = await client.post(
        "/api/v1/tenants", headers=auth_headers(admin_user),
        json={"display_name": f"Not Held {uuid.uuid4().hex[:6]}"},
    )
    assert r.status_code == 201, r.text
    created = r.json()["id"]
    try:
        # Take the creator's own grant away again.
        perms = await client.get(f"/api/v1/users/{admin_user.id}/permissions", headers=auth_headers(admin_user))
        body = perms.json()
        held = [t for t in body["tenant_ids"] if t != created]
        put = await client.put(
            f"/api/v1/users/{admin_user.id}/permissions", headers=auth_headers(admin_user),
            json={"role_preset": body["role_preset"], "modules": body["modules"], "tenant_ids": held},
        )
        assert put.status_code == 200, put.text
        ids = {t["id"] for t in (await client.get("/api/v1/tenants/basic", headers=auth_headers(admin_user))).json()}
        assert created in ids
    finally:
        assert (await client.delete(f"/api/v1/tenants/{created}", headers=auth_headers(admin_user))).status_code == 204


# ── /setup on an installation that already has accounts ─────────────────────


async def test_setup_is_closed_once_an_account_exists(client: AsyncClient, admin_user, tenants):
    status = await client.get("/api/v1/setup")
    assert status.status_code == 200 and status.json() == {"needed": False, "modules": [], "regional_options": None}
    r = await client.post("/api/v1/setup", json=_setup_body("late@example.com"))
    assert r.status_code == 409
    # Nobody was created on the way to the 409.
    r = await client.post("/api/v1/auth/login", data={"username": "late@example.com", "password": SETUP_PASSWORD})
    assert r.status_code == 401


# ── /setup on an EMPTY database ─────────────────────────────────────────────

SETUP_PASSWORD = "SetupPw123!"
SETUP_DB = "brightfuture_ni2b_setup"


def _setup_body(email: str, *, modules: list[str] | None = None, tenants: list[dict] | None = None) -> dict:
    return {
        "admin": {"name": "First Admin", "email": email, "password": SETUP_PASSWORD},
        "profile": "company",
        "tenants": tenants or [{"kind": "company", "display_name": "Example Holding AG"}],
        "modules": modules if modules is not None else _without("marketing"),
        # NI-2 b2: required since then. A Swiss installation, deliberately not
        # the bot's values, so a stored row cannot be mistaken for the conftest.
        "regional": {
            "time_zone": "Europe/Zurich", "currency": "CHF", "locale": "en-CH",
            "holiday_country": "CH", "holiday_region": "ZH",
        },
    }


@pytest_asyncio.fixture
async def empty_installation(client: AsyncClient):
    """A database of its own, schema from the models, zero rows — and the app
    pointed at it for the duration of the test. Never the dev database, never
    the shared test database (which has users by construction)."""
    import asyncpg
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool
    from sqlmodel import SQLModel
    from sqlmodel.ext.asyncio.session import AsyncSession

    from app.core.database import get_session
    from app.main import app

    url = make_url(os.getenv(
        "TEST_DATABASE_URL", "postgresql+asyncpg://bf2:changeme_local@postgres:5432/brightfuture_test",
    ))
    try:
        admin = await asyncpg.connect(
            host=url.host, port=url.port or 5432, user=url.username,
            password=url.password, database=url.database,
        )
    except Exception as exc:  # pragma: no cover - environment
        pytest.skip(f"cannot connect for CREATE DATABASE: {exc}")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{SETUP_DB}"')
        await admin.execute(f'CREATE DATABASE "{SETUP_DB}"')
    except Exception as exc:  # pragma: no cover - environment
        await admin.close()
        pytest.skip(f"no CREATE DATABASE right: {exc}")

    engine = create_async_engine(url.set(database=SETUP_DB), poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def fresh_session():
        async with factory() as s:
            yield s

    previous = app.dependency_overrides[get_session]
    app.dependency_overrides[get_session] = fresh_session
    try:
        yield factory
    finally:
        app.dependency_overrides[get_session] = previous
        instance.set_enabled_modules(None)
        instance_arming.reset_announcements()
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{SETUP_DB}"')
        await admin.close()


async def test_setup_creates_the_first_admin_and_then_closes(client: AsyncClient, empty_installation):
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.models.user_permission import UserTenantPermission

    assert (await client.get("/api/v1/setup")).json()["needed"] is True

    body = _setup_body(
        "first@example.com", modules=_without("marketing", "rentals", "pos"),
        tenants=[
            {"kind": "company", "display_name": "Example Holding AG"},
            {"kind": "person", "display_name": "Alex Example"},
        ],
    )
    r = await client.post("/api/v1/setup", json=body)
    assert r.status_code == 201, r.text
    out = r.json()
    assert len(out["tenant_ids"]) == 2
    assert "rentals" not in out["modules"] and "dashboard" in out["modules"]

    assert (await client.get("/api/v1/setup")).json() == {"needed": False, "modules": [], "regional_options": None}
    assert (await client.post("/api/v1/setup", json=_setup_body("second@example.com"))).status_code == 409

    # The wizard signs in through the ordinary login.
    login = await client.post("/api/v1/auth/login", data={"username": "first@example.com", "password": SETUP_PASSWORD})
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["role"] == "admin"
    assert "finance" in me["modules"] and "rentals" not in me["modules"], "switched off, even for the admin"
    assert "marketing" not in me["modules"]

    async with empty_installation() as s:
        users = (await s.exec(select(User))).all()
        tenants = (await s.exec(select(Tenant).order_by(Tenant.id))).all()
        grants = (await s.exec(select(UserTenantPermission.tenant_id))).all()
    assert len(users) == 1 and users[0].default_tenant_id == tenants[0].id
    assert [t.kind for t in tenants] == ["company", "person"]
    assert len({t.invoice_prefix for t in tenants}) == 2, "derived prefixes are unique"
    assert set(grants) == {t.id for t in tenants}, "the admin holds every company it created, no other"

    # Settings → Companies works for the new admin at once (D45).
    assert (await client.get(f"/api/v1/tenants/{tenants[1].id}", headers=headers)).status_code == 200


async def test_marketing_chosen_at_setup_is_held_by_the_first_admin(client: AsyncClient, empty_installation):
    r = await client.post("/api/v1/setup", json=_setup_body("mk@example.com", modules=ALL))
    assert r.status_code == 201, r.text
    login = await client.post("/api/v1/auth/login", data={"username": "mk@example.com", "password": SETUP_PASSWORD})
    me = (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"})).json()
    assert me["modules"].get("marketing") == "manage"


async def test_setup_validates_before_it_creates_anything(client: AsyncClient, empty_installation):
    weak = _setup_body("weak@example.com")
    weak["admin"]["password"] = "short"
    assert (await client.post("/api/v1/setup", json=weak)).status_code == 400
    no_tenant = _setup_body("none@example.com")
    no_tenant["tenants"] = []
    assert (await client.post("/api/v1/setup", json=no_tenant)).status_code == 422
    bad_module = _setup_body("bad@example.com", modules=["fiannce"])
    assert (await client.post("/api/v1/setup", json=bad_module)).status_code == 422
    assert (await client.get("/api/v1/setup")).json()["needed"] is True


async def test_two_browsers_at_once_create_exactly_one_admin(client: AsyncClient, empty_installation):
    """The race the advisory lock exists for. Different addresses on purpose:
    the unique index on `users.email` would stop two identical ones anyway, and
    then this test would pass without the lock."""
    from sqlalchemy import func

    from app.models.tenant import Tenant
    from app.models.user import User

    results = await asyncio.gather(*[
        client.post("/api/v1/setup", json=_setup_body(f"race{i}@example.com")) for i in range(4)
    ])
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 409, 409, 409], [r.text for r in results]
    async with empty_installation() as s:
        assert (await s.exec(select(func.count()).select_from(User))).one() == 1
        assert (await s.exec(select(func.count()).select_from(Tenant))).one() == 1
