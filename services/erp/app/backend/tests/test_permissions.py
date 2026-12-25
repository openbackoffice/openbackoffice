"""Session 12 — RBAC: module rights, company rights, and the /me self-area.

The load-bearing test in this file is `test_every_module_refuses_a_user_without_it`:
one real route per module, called by a user who lacks that module. The session
prompt required it for a reason — a rights model is only as good as its worst
route, and a missing sidebar entry proves nothing about what the API will hand
out to anyone who types the URL.
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.permissions import (
    MODULES,
    PRESET_NAV_HIDDEN,
    PRESETS,
    Permissions,
    nav_hidden_default_for,
)
from app.models.employee import Employee
from app.models.user import User
# The same clock the route validates against, so a test date cannot land on the
# wrong side of a rail at a day boundary.
from app.utils.workdays import count_workdays, sast_today, tenant_working_days
from tests.conftest import auth_headers, create_user_via_api


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _make_restricted_user(
    client: AsyncClient,
    admin_headers: dict,
    tenant_id: int,
    email: str,
    modules: dict[str, str],
    tenant_ids: list[int] | None = None,
    role: str = "user",
) -> tuple[dict, dict]:
    """Create a user with exactly these rights. Returns (user_json, headers)."""
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, role=role, full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=admin_headers,
        json={
            "role_preset": None,
            "modules": modules,
            "tenant_ids": tenant_ids if tenant_ids is not None else [tenant_id],
        },
    )
    assert r.status_code == 200, r.text
    headers = await _login_headers(client, email, "TestPass123")
    return created, headers


# ── The negative test the session prompt demands ────────────────────────────

# One REAL route per module. GETs on purpose: if even reading is refused, the
# writes behind the same router dependency are refused too (the required level
# is derived from the HTTP method, so a write demands strictly more).
MODULE_PROBES = {
    "dashboard": "/api/v1/cockpit",
    # D137 (22-B feedback round). `/tasks/board` and not `/projects`, because
    # this one is the route that shares a PREFIX with the dashboard-gated tasks
    # router: if the two routers were ever registered in the wrong order, this
    # probe would start answering with the dashboard's gate instead of the
    # board's, and the negative test below would notice.
    "board": "/api/v1/tasks/board",
    "mail": "/api/v1/mail/inbox",
    "collaboration": "/api/v1/channels",
    "contacts": "/api/v1/persons",
    "knowledge": "/api/v1/kb/status",
    "finance": "/api/v1/invoices",
    "rentals": "/api/v1/properties",
    "housekeeping": "/api/v1/housekeeping-plan",
    "staff": "/api/v1/staff/employees",
    "pos": "/api/v1/pos/products",
    "marketing": "/api/v1/marketing/subscribers",
}


@pytest.mark.asyncio
async def test_module_probes_cover_every_registered_module():
    """Guards the guard: a module added later without a probe here would
    silently have no negative test at all.

    There are no exemptions left. 'pos' was one from Session 12 until Session 16
    gave it routes — which is exactly the moment this assertion was there to
    catch, and the reason the exemption was written as a visible union rather
    than left out of the comparison."""
    assert set(MODULE_PROBES) == set(MODULES)


@pytest.mark.asyncio
async def test_every_module_refuses_a_user_without_it(client: AsyncClient, admin_user, tenants):
    """A user holding ONLY 'contacts' gets 403 on every other module's route,
    and 200 on its own. Not a missing menu entry: the real HTTP route."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_contacts_only@example.com",
        modules={"contacts": "manage"}, tenant_ids=[umber.id, fern42.id],
    )

    for module, path in MODULE_PROBES.items():
        r = await client.get(path, headers=headers)
        if module == "contacts":
            assert r.status_code == 200, f"{path}: {r.text}"
        else:
            assert r.status_code == 403, f"{path} should be forbidden, got {r.status_code}"


@pytest.mark.asyncio
async def test_contacts_only_user_cannot_reach_the_knowledge_base(
    client: AsyncClient, admin_user, tenants
):
    """D63 regression, from the operator’s own test account on 2026-07-26.

    The KB router hung on `require_any_module()`, so ANY granted module opened
    the entire document store. A user with read-only Contacts opened a contact
    page and the auto-match listed proof-of-payment documents, supplier invoices
    and access numbers. Every one of these routes has to refuse her now, and
    auto-match is named explicitly because that is the one that leaked in the
    screenshot, not just the generic probe.
    """
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_kb_leak@example.com",
        modules={"contacts": "view"}, tenant_ids=[umber.id, fern42.id],
    )

    for path, params in (
        ("/api/v1/kb/status", None),
        ("/api/v1/kb/search", {"q": "invoice"}),
        ("/api/v1/kb/files", None),
        ("/api/v1/kb/file", {"path": "anything.md"}),
        ("/api/v1/kb/auto-match", {"entity_type": "person", "entity_id": 1}),
        ("/api/v1/kb/links", {"target_type": "person", "target_id": 1}),
    ):
        r = await client.get(path, headers=headers, params=params)
        assert r.status_code == 403, f"{path} leaked to a contacts-only user: {r.status_code}"

    # Writing is refused for the same reason, one level higher.
    r = await client.post(
        "/api/v1/kb/links/manual", headers=headers,
        json={"target_type": "person", "target_id": 1, "kb_path": "anything.md"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_knowledge_view_reads_but_does_not_link(client: AsyncClient, admin_user, tenants):
    """Granting the module explicitly is what opens it, and view stays read-only."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_kb_reader@example.com",
        modules={"contacts": "view", "knowledge": "view"}, tenant_ids=[umber.id, fern42.id],
    )

    assert (await client.get("/api/v1/kb/status", headers=headers)).status_code == 200
    r = await client.post(
        "/api/v1/kb/links/manual", headers=headers,
        json={"target_type": "person", "target_id": 1, "kb_path": "anything.md"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_view_level_allows_reads_and_refuses_writes(client: AsyncClient, admin_user, tenants):
    """The view/manage split (D43) is derived from the HTTP method, so one
    router dependency covers a whole module. Read passes, write does not."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_readonly@example.com",
        modules={"contacts": "view"},
    )

    assert (await client.get("/api/v1/persons", headers=headers)).status_code == 200
    r = await client.post(
        "/api/v1/persons", headers=headers,
        json={"first_name": "Nope", "last_name": "Denied"},
    )
    assert r.status_code == 403
    assert "write" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_user_without_any_module_sees_nothing_but_their_profile(
    client: AsyncClient, admin_user, tenants
):
    """Deny by default (D45). The account still works — it can read /auth/me and
    change its own password — but every module and the shared support surfaces
    are closed."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_nothing@example.com", modules={},
    )

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["modules"] == {}

    for path in MODULE_PROBES.values():
        assert (await client.get(path, headers=headers)).status_code == 403
    # Shared support surfaces need at least one module — otherwise GET /settings
    # would hand the secret Google Calendar ICS URL to an employee-only login.
    assert (await client.get("/api/v1/settings", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/kb/status", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_admin_role_does_not_imply_module_access(client: AsyncClient, admin_user, tenants):
    """the operator’s wording was "vielleicht einen admin-user der nur das crm braucht".
    Admin is a verb level (may approve, may manage users), not a master key."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_admin_crm_only@example.com",
        modules={"contacts": "manage"}, role="admin",
    )

    assert (await client.get("/api/v1/persons", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/invoices", headers=headers)).status_code == 403
    # Still an admin where admin actually means something: user management.
    assert (await client.get("/api/v1/users", headers=headers)).status_code == 200


# ── Tenant axis ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_company_restriction_filters_cross_tenant_modules(
    client: AsyncClient, admin_user, tenants
):
    """"Cross-tenant" means "not filtered by the ACTIVE company", never
    "visible to someone who may not see that company" (D44). A Fern42-only user
    sees Fern42 contacts and not Umber ones — in the very module whose defining
    property is that it ignores the tenant filter."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)

    umber_person = await client.post(
        "/api/v1/persons", headers=admin_headers,
        json={"first_name": "Umber", "last_name": "OnlyContact", "tenant_id": umber.id},
    )
    assert umber_person.status_code == 201, umber_person.text
    farm_person = await client.post(
        "/api/v1/persons", headers=admin_headers,
        json={"first_name": "Farm", "last_name": "OnlyContact", "tenant_id": fern42.id},
    )
    assert farm_person.status_code == 201, farm_person.text

    _, headers = await _make_restricted_user(
        client, admin_headers, fern42.id, "perm_farm_only@example.com",
        modules={"contacts": "manage"}, tenant_ids=[fern42.id],
    )

    listed = await client.get("/api/v1/persons", headers=headers)
    assert listed.status_code == 200
    ids = {p["id"] for p in listed.json()}
    assert farm_person.json()["id"] in ids
    assert umber_person.json()["id"] not in ids

    # By-id is 404, not 403: whether that contact exists is not theirs to learn.
    direct = await client.get(
        f"/api/v1/persons/{umber_person.json()['id']}", headers=headers
    )
    assert direct.status_code == 404


@pytest.mark.asyncio
async def test_cannot_switch_to_a_company_without_access(
    client: AsyncClient, admin_user, tenants
):
    """The invariant the whole tenant axis rests on: the ACTIVE company is
    always one the user may work in. Finance lists, Staff and Bank filter on
    default_tenant_id and would otherwise serve a forbidden company."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, fern42.id, "perm_no_switch@example.com",
        modules={"finance": "manage"}, tenant_ids=[fern42.id],
    )
    r = await client.patch(
        "/api/v1/users/me/tenant", headers=headers, json={"tenant_id": umber.id}
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_cannot_badge_a_new_record_with_a_forbidden_company(
    client: AsyncClient, admin_user, tenants
):
    """Creating is the other direction of the same leak: without this check a
    Fern42-only user could file a contact under Umber and lose sight of it."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, fern42.id, "perm_no_badge@example.com",
        modules={"contacts": "manage"}, tenant_ids=[fern42.id],
    )
    r = await client.post(
        "/api/v1/persons", headers=headers,
        json={"first_name": "Wrong", "last_name": "Company", "tenant_id": umber.id},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_setting_permissions_pulls_the_active_company_back_in_range(
    client: AsyncClient, admin_user, tenants
):
    """Revoking the company someone is currently switched into must not leave
    them pointed at it — the permission write corrects default_tenant_id."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "perm_default_fix@example.com",
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"rentals": "view"}, "tenant_ids": [fern42.id]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["default_tenant_id"] == fern42.id


# ── Dashboard must not become a superset of every module ────────────────────

@pytest.mark.asyncio
async def test_dashboard_does_not_leak_other_modules(client: AsyncClient, admin_user, tenants):
    """The dashboard router serves other modules' data. Holding "dashboard"
    grants the surface, not the contents."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_dash_only@example.com",
        modules={"dashboard": "manage"},
    )

    assert (await client.get("/api/v1/cockpit", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/dashboard/cashflow", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/dashboard/outstanding", headers=headers)).status_code == 403

    config = await client.get("/api/v1/dashboard/config", headers=headers)
    assert config.status_code == 200
    offered = {w["key"] for w in config.json()["widgets"]}
    assert "cashflow" not in offered and "outstanding" not in offered
    assert "email" not in offered and "staff_inbox" not in offered
    assert "stat_tiles" in offered  # the dashboard's own data stays

    # And it cannot be smuggled back in by hand.
    forced = await client.put(
        "/api/v1/dashboard/config", headers=headers,
        json={"widgets": [{"key": "cashflow", "enabled": True}]},
    )
    assert forced.status_code == 403


@pytest.mark.asyncio
async def test_calendar_layers_follow_module_rights(client: AsyncClient, admin_user, tenants):
    """The calendar aggregates six modules — each layer is gated on its own
    module, so a dashboard-only user gets holidays and their own tasks, never
    absences or bookings."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_cal_only@example.com",
        modules={"dashboard": "manage"},
    )
    r = await client.get("/api/v1/calendar?days=60", headers=headers)
    assert r.status_code == 200
    types = {e["type"] for e in r.json()["entries"]}
    assert "absence" not in types
    assert "booking" not in types
    assert "birthday" not in types


# ── Permission administration ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_permission_registry_matches_the_backend_registry(
    client: AsyncClient, admin_user
):
    """UI and gate read the same source — that is the whole point of a central
    registry, and this test is what keeps it true."""
    r = await client.get(
        "/api/v1/users/permission-registry", headers=auth_headers(admin_user)
    )
    assert r.status_code == 200
    body = r.json()
    assert {m["key"] for m in body["modules"]} == set(MODULES)
    assert body["levels"] == ["view", "manage"]
    assert {p["key"] for p in body["presets"]} >= {"full_access", "accountant", "employee"}


@pytest.mark.asyncio
async def test_permissions_are_replaced_not_merged(client: AsyncClient, admin_user, tenants):
    """Full replacement (not a patch): "unchecked" has to mean "revoked", or
    removing a right would be the one thing the matrix cannot express."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "perm_replace@example.com",
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={
            "role_preset": "accountant",
            "modules": {"finance": "manage", "contacts": "view"},
            "tenant_ids": [umber.id],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["modules"] == {"finance": "manage", "contacts": "view"}
    assert r.json()["role_preset"] == "accountant"

    r2 = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"contacts": "view"}, "tenant_ids": [umber.id]},
    )
    assert r2.status_code == 200
    assert r2.json()["modules"] == {"contacts": "view"}


@pytest.mark.asyncio
async def test_permission_writes_are_validated_and_admin_only(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "perm_validate@example.com",
    )
    target = f"/api/v1/users/{created['id']}/permissions"

    bad_module = await client.put(
        target, headers=admin_headers,
        json={"role_preset": None, "modules": {"nope": "view"}, "tenant_ids": [umber.id]},
    )
    assert bad_module.status_code == 422

    bad_level = await client.put(
        target, headers=admin_headers,
        json={"role_preset": None, "modules": {"finance": "root"}, "tenant_ids": [umber.id]},
    )
    assert bad_level.status_code == 422

    bad_tenant = await client.put(
        target, headers=admin_headers,
        json={"role_preset": None, "modules": {}, "tenant_ids": [9999]},
    )
    assert bad_tenant.status_code == 404

    # fern42_user is a non-admin: permissions are not self-serve.
    assert (await client.get(target, headers=auth_headers(fern42_user))).status_code == 403
    assert (
        await client.put(
            target, headers=auth_headers(fern42_user),
            json={"role_preset": None, "modules": {}, "tenant_ids": []},
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_new_user_starts_with_no_modules_but_one_company(
    client: AsyncClient, admin_user, tenants
):
    """Deny by default, with the active-company invariant intact from the very
    first login (D45)."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "perm_fresh@example.com", full_access=False,
    )
    r = await client.get(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["modules"] == {}
    assert r.json()["tenant_ids"] == [umber.id]


@pytest.mark.asyncio
async def test_create_user_with_rights_in_one_step(client: AsyncClient, admin_user, tenants):
    """Feedback the operator 2026-07-25: creating an account and giving it rights must
    be ONE action. Having to create the user, find it in the list and come back
    for the permissions is the step people forget, and forgetting it here means
    an account that cannot do its job (not one that can do too much, but still)."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/users", headers=admin_headers,
        json={
            "email": "perm_create_with_rights@example.com",
            "name": "Created With Rights",
            "role": "user",
            "default_tenant_id": fern42.id,
            "password": "TestPass123",
            "role_preset": "accountant",
            "modules": {"finance": "manage", "contacts": "view"},
            "tenant_ids": [umber.id, fern42.id],
        },
    )
    assert r.status_code == 201, r.text

    perms = await client.get(
        f"/api/v1/users/{r.json()['id']}/permissions", headers=admin_headers
    )
    assert perms.status_code == 200
    assert perms.json()["modules"] == {"finance": "manage", "contacts": "view"}
    assert perms.json()["tenant_ids"] == sorted([umber.id, fern42.id])
    assert perms.json()["role_preset"] == "accountant"

    # The rights are real, not just stored: the new account can use them at once.
    headers = await _login_headers(client, "perm_create_with_rights@example.com", "TestPass123")
    assert (await client.get("/api/v1/invoices", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/staff/employees", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_create_user_without_rights_still_denies_by_default(
    client: AsyncClient, admin_user, tenants
):
    """Omitting the fields keeps D45 intact — the permission fields are optional,
    not a way to sneak past deny-by-default."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/users", headers=admin_headers,
        json={
            "email": "perm_create_bare@example.com",
            "name": "Created Bare",
            "role": "user",
            "default_tenant_id": umber.id,
            "password": "TestPass123",
        },
    )
    assert r.status_code == 201, r.text
    perms = await client.get(
        f"/api/v1/users/{r.json()['id']}/permissions", headers=admin_headers
    )
    assert perms.json()["modules"] == {}
    assert perms.json()["tenant_ids"] == [umber.id]


@pytest.mark.asyncio
async def test_create_user_rejects_bad_rights_without_creating_the_account(
    client: AsyncClient, admin_user, tenants
):
    """Validation runs BEFORE the insert: a typo'd module must not leave a
    half-configured user behind."""
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    base = {
        "email": "perm_create_invalid@example.com",
        "name": "Never Created",
        "role": "user",
        "default_tenant_id": umber.id,
        "password": "TestPass123",
    }
    bad = await client.post(
        "/api/v1/users", headers=admin_headers,
        json={**base, "modules": {"nope": "view"}, "tenant_ids": [umber.id]},
    )
    assert bad.status_code == 422

    # The default company has to be among the granted ones, or the new account
    # would start pointed at a company it may not use.
    mismatch = await client.post(
        "/api/v1/users", headers=admin_headers,
        json={**base, "modules": {}, "tenant_ids": [fern42.id]},
    )
    assert mismatch.status_code == 400

    listed = await client.get("/api/v1/users", headers=admin_headers)
    assert base["email"] not in {u["email"] for u in listed.json()}


@pytest.mark.asyncio
async def test_switching_company_keeps_permissions_in_the_response(
    client: AsyncClient, admin_user, tenants
):
    """Regression guard: the frontend replaces its whole user object with what
    this endpoint returns, so dropping the permission fields here would strip a
    user of every module the moment they switch company."""
    umber, fern42 = tenants
    r = await client.patch(
        "/api/v1/users/me/tenant", headers=auth_headers(admin_user),
        json={"tenant_id": fern42.id},
    )
    assert r.status_code == 200, r.text
    assert r.json()["modules"], "permissions must survive a tenant switch"
    assert sorted(r.json()["allowed_tenant_ids"]) == sorted([umber.id, fern42.id])
    # Put the shared fixture user back where the other test modules expect it.
    back = await client.patch(
        "/api/v1/users/me/tenant", headers=auth_headers(admin_user),
        json={"tenant_id": umber.id},
    )
    assert back.status_code == 200


# ── /me self-area (employee logins, D46/D47) ────────────────────────────────

@pytest.mark.asyncio
async def test_employee_login_reaches_only_their_own_record(
    client: AsyncClient, admin_user, tenants, fixture_session: AsyncSession
):
    """An employee login sees its own file and nothing else — not through a
    filtered /staff, but through a router where no other record is addressable."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)

    mine = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Self", "last_name": "Service",
            "employment_type": "permanent", "hire_date": "2024-01-15",
            "tenant_id": umber.id,
        },
    )
    assert mine.status_code == 201, mine.text
    colleague = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Some", "last_name": "Colleague",
            "employment_type": "permanent", "hire_date": "2024-02-20",
            "tenant_id": umber.id,
        },
    )
    assert colleague.status_code == 201, colleague.text

    created, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_employee_login@example.com", modules={},
    )
    # Link the login to the personnel record (employees.user_account_id).
    link = await client.put(
        f"/api/v1/staff/employees/{mine.json()['id']}", headers=admin_headers,
        json={"user_account_id": created["id"]},
    )
    assert link.status_code == 200, link.text
    headers = await _login_headers(client, "perm_employee_login@example.com", "TestPass123")

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["employee_ids"] == [mine.json()["id"]]

    own = await client.get("/api/v1/me/staff", headers=headers)
    assert own.status_code == 200
    assert [e["employee_id"] for e in own.json()] == [mine.json()["id"]]
    # The self view carries no salary/bank/ID fields at all.
    assert set(own.json()[0]) == {
        "employee_id", "tenant_id", "company_name", "first_name", "last_name",
        "position", "employment_type", "hire_date", "is_active",
    }

    # Their own leave context works...
    assert (
        await client.get(f"/api/v1/me/staff/{mine.json()['id']}/leave", headers=headers)
    ).status_code == 200
    # ...the colleague's does not exist as far as this login is concerned.
    assert (
        await client.get(
            f"/api/v1/me/staff/{colleague.json()['id']}/leave", headers=headers
        )
    ).status_code == 404
    # And the staff module itself stays shut — no module was granted.
    assert (await client.get("/api/v1/staff/employees", headers=headers)).status_code == 403
    assert (
        await client.get(f"/api/v1/staff/employees/{mine.json()['id']}", headers=headers)
    ).status_code == 403


def _a_range_with_work_in_it(tenant, days_out: int = 14) -> tuple[date, date]:
    """Two consecutive days, a fortnight or so out, that contain a working day.

    Asked of `count_workdays` with the company's own work week and holiday
    country, which is what the leave engine itself uses: whatever the calendar
    does, the pair this returns is one the engine will accept.
    """
    week = tenant_working_days(tenant)
    start = sast_today() + timedelta(days=days_out)
    while count_workdays(start, start + timedelta(days=1), week) == 0:
        start += timedelta(days=1)
    return start, start + timedelta(days=1)


@pytest.mark.asyncio
async def test_employee_can_file_and_withdraw_their_own_leave(
    client: AsyncClient, admin_user, tenants
):
    """A login is not single-use like the 4f magic link, so filing is repeatable —
    but it runs the same workflow checks and lands in the same approval queue."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    seed = await client.post("/api/v1/leave/types/seed-defaults", headers=admin_headers)
    assert seed.status_code in (200, 201), seed.text

    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Leave", "last_name": "Filer",
            "employment_type": "permanent", "hire_date": "2023-03-01",
            "tenant_id": umber.id,
        },
    )
    assert emp.status_code == 201, emp.text
    created, _ = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_leave_filer@example.com", modules={},
    )
    link = await client.put(
        f"/api/v1/staff/employees/{emp.json()['id']}", headers=admin_headers,
        json={"user_account_id": created["id"]},
    )
    assert link.status_code == 200, link.text
    headers = await _login_headers(client, "perm_leave_filer@example.com", "TestPass123")

    context = await client.get(
        f"/api/v1/me/staff/{emp.json()['id']}/leave", headers=headers
    )
    assert context.status_code == 200, context.text
    annual = next(t for t in context.json()["types"] if t["code"] == "annual")

    # Relative on purpose. These were the fixed dates 2026-09-07/08, and on
    # 2026-11-06 they silently aged past `_check_date_bounds`' rule that a start
    # date may be at most 60 days in the past — from then on this test failed on
    # every run, on main, for everybody. A fortnight out is what a leave request
    # really looks like and sits far inside both rails (today-60 … today+550).
    #
    # Which day that fortnight lands on is NOT free, though, and `today + 14/15`
    # is the same weekday pair as today: on a Friday or Saturday it is a weekend,
    # and on 2026-12-11 it was Christmas Day and the Day of Goodwill. The request
    # then comes back 400 "This range contains no working days", which is the
    # engine doing its job and the test being wrong (measured that day, again on
    # main, for everybody). So the range is asked of the same work week the
    # engine will use, instead of being guessed from a calendar.
    start, end = _a_range_with_work_in_it(umber)
    filed = await client.post(
        f"/api/v1/me/staff/{emp.json()['id']}/leave-requests", headers=headers,
        json={
            "leave_type_id": annual["id"],
            "start_date": str(start),
            "end_date": str(end),
            "reason": "Family visit",
        },
    )
    assert filed.status_code == 201, filed.text
    assert filed.json()["status"] == "submitted"

    # It really is in the shared approval queue, not a private side channel.
    queue = await client.get("/api/v1/leave/requests?status=submitted", headers=admin_headers)
    assert filed.json()["id"] in {r["id"] for r in queue.json()}

    withdrawn = await client.post(
        f"/api/v1/me/staff/{emp.json()['id']}/leave-requests/{filed.json()['id']}/cancel",
        headers=headers,
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json()["status"] == "cancelled"


@pytest.mark.asyncio
async def test_me_area_is_empty_for_a_login_with_no_employee_record(
    client: AsyncClient, admin_user, tenants
):
    """Ordinary users are not employees in the HR sense — /me/staff is simply
    empty for them rather than an error."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "perm_no_employee@example.com",
        modules={"contacts": "view"},
    )
    r = await client.get("/api/v1/me/staff", headers=headers)
    assert r.status_code == 200
    assert r.json() == []


# ── FB6: the self-service area the operator could not find ────────────────────────


async def _linked_employee_login(
    client: AsyncClient, admin_headers: dict, tenant_id: int, email: str
) -> tuple[int, dict]:
    """An `employee`-preset login WITH its personnel record linked.

    Returns (employee_id, auth headers). The link is the part that has no UI
    before FB6 and therefore the part every one of these tests is really about.
    """
    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Selfservice",
            "employment_type": "permanent", "hire_date": "2024-03-01",
            "tenant_id": tenant_id,
            "email": f"fb6.{email.split('@')[0]}@example.com",
            "phone": "+27 82 000 0000",
            "id_number": "8801020000884",
            "bank_name": "Example Bank",
            "bank_account_number": "1234567890",
            "salary_amount": "18000.00",
        },
    )
    assert emp.status_code == 201, emp.text
    created, _ = await _make_restricted_user(
        client, admin_headers, tenant_id, email, modules={},
    )
    link = await client.put(
        f"/api/v1/staff/employees/{emp.json()['id']}", headers=admin_headers,
        json={"user_account_id": created["id"]},
    )
    assert link.status_code == 200, link.text
    headers = await _login_headers(client, email, "TestPass123")
    return emp.json()["id"], headers


@pytest.mark.asyncio
async def test_employee_login_sees_own_master_data_but_never_its_salary(
    client: AsyncClient, admin_user, tenants
):
    """the operator’s first wish ("eigenes profil / stammdaten") and the line inside it.

    Own bank and ID numbers are IN — his call in the FB6 scope sync, and they
    are that person's own numbers. Salary, rates and contract history are OUT:
    those answer what the person costs, which is the personnel file's question.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    employee_id, headers = await _linked_employee_login(
        client, admin_headers, umber.id, "fb6_profile@example.com",
    )

    r = await client.get(f"/api/v1/me/staff/{employee_id}/profile", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id_number"] == "8801020000884"
    assert body["bank_account_number"] == "1234567890"
    assert body["phone"] == "+27 82 000 0000"
    # The half that must NOT be there. `extra="forbid"` on the schema means a
    # later session cannot add these by accident either.
    assert not {"salary_amount", "hourly_rate", "daily_rate"} & set(body)


@pytest.mark.asyncio
async def test_employee_login_sees_only_its_own_documents(
    client: AsyncClient, admin_user, tenants
):
    """the operator’s second wish ("eigene dokumente") — the one that did not exist at
    all. Measured, not assumed: a colleague's document is a 404 both as a list
    and as a download, and the id is checked against THIS record rather than
    against the tenant."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    employee_id, headers = await _linked_employee_login(
        client, admin_headers, umber.id, "fb6_docs@example.com",
    )
    colleague = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Colleague",
            "employment_type": "permanent", "hire_date": "2024-04-01",
            "tenant_id": umber.id,
        },
    )
    assert colleague.status_code == 201, colleague.text

    mine = await client.post(
        f"/api/v1/staff/employees/{employee_id}/documents/link", headers=admin_headers,
        json={
            "doc_type": "contract", "filename": "My contract.pdf",
            "external_url": "https://onedrive.example.com/my-contract",
        },
    )
    assert mine.status_code == 201, mine.text
    theirs = await client.post(
        f"/api/v1/staff/employees/{colleague.json()['id']}/documents/link",
        headers=admin_headers,
        json={
            "doc_type": "contract", "filename": "Their contract.pdf",
            "external_url": "https://onedrive.example.com/their-contract",
        },
    )
    assert theirs.status_code == 201, theirs.text

    listed = await client.get(
        f"/api/v1/me/staff/{employee_id}/documents", headers=headers
    )
    assert listed.status_code == 200, listed.text
    assert [d["filename"] for d in listed.json()] == ["My contract.pdf"]

    # The colleague's document by id, through the OWN record's route: 404, the
    # same answer a foreign employee id gets (D47).
    stolen = await client.get(
        f"/api/v1/me/staff/{employee_id}/documents/{theirs.json()['id']}/download",
        headers=headers,
    )
    assert stolen.status_code == 404, stolen.text
    # ...and the whole staff module stays shut, which is what makes this the
    # self-service area rather than a filtered Staff.
    assert (
        await client.get(
            f"/api/v1/staff/employees/{employee_id}/documents", headers=headers
        )
    ).status_code == 403

    # A link document has nothing to stream — 409, the same answer the staff
    # route gives, so the client can treat both the same way.
    linked = await client.get(
        f"/api/v1/me/staff/{employee_id}/documents/{mine.json()['id']}/download",
        headers=headers,
    )
    assert linked.status_code == 409, linked.text


@pytest.mark.asyncio
async def test_deactivating_the_record_takes_the_self_service_area_with_it(
    client: AsyncClient, admin_user, tenants
):
    """B2 — the second, independent break, and the one that produced a menu
    entry pointing at an empty page.

    `permission_loading` did not filter on `is_active` while `me.py` did at two
    places, so a login linked to a deactivated record got `employee_ids`
    non-empty (sidebar entry, redirect to /me) and an empty page. All three read
    the same condition now; this test names which.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    employee_id, headers = await _linked_employee_login(
        client, admin_headers, umber.id, "fb6_inactive@example.com",
    )

    before = await client.get("/api/v1/auth/me", headers=headers)
    assert before.json()["employee_ids"] == [employee_id]

    deactivated = await client.put(
        f"/api/v1/staff/employees/{employee_id}", headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200, deactivated.text

    after = await client.get("/api/v1/auth/me", headers=headers)
    # Empty, so `hasSelfService` is false and the "My page" entry is not
    # rendered — instead of an entry that leads to "Nothing here yet".
    assert after.json()["employee_ids"] == []
    assert (await client.get("/api/v1/me/staff", headers=headers)).json() == []
    for path in ("profile", "documents", "leave"):
        r = await client.get(f"/api/v1/me/staff/{employee_id}/{path}", headers=headers)
        assert r.status_code == 404, f"{path}: {r.text}"


@pytest.mark.asyncio
async def test_only_an_admin_can_link_a_login_to_a_personnel_record(
    client: AsyncClient, admin_user, tenants
):
    """FB6 gave `user_account_id` its first UI, and with it a gate.

    The rest of `PUT /staff/employees/{id}` needs `staff:manage`; this one field
    needs admin, because linking hands ANOTHER login the /me area of this file.
    A staff:manage holder can already read all of it — what they must not do is
    grant it to someone else (D45, same reason the permissions endpoint is
    admin-only).
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Linktarget",
            "employment_type": "permanent", "hire_date": "2024-05-01",
            "tenant_id": umber.id,
        },
    )
    assert emp.status_code == 201, emp.text
    victim, _ = await _make_restricted_user(
        client, admin_headers, umber.id, "fb6_link_victim@example.com", modules={},
    )
    _, hr_headers = await _make_restricted_user(
        client, admin_headers, umber.id, "fb6_hr@example.com",
        modules={"staff": "manage"},
    )

    refused = await client.put(
        f"/api/v1/staff/employees/{emp.json()['id']}", headers=hr_headers,
        json={"user_account_id": victim["id"]},
    )
    assert refused.status_code == 403, refused.text

    # The same person may still edit the record itself — the gate is on the one
    # field, not on the endpoint.
    allowed = await client.put(
        f"/api/v1/staff/employees/{emp.json()['id']}", headers=hr_headers,
        json={"position": "Groundskeeper"},
    )
    assert allowed.status_code == 200, allowed.text

    linked = await client.put(
        f"/api/v1/staff/employees/{emp.json()['id']}", headers=admin_headers,
        json={"user_account_id": victim["id"]},
    )
    assert linked.status_code == 200, linked.text


@pytest.mark.asyncio
async def test_the_rights_dialog_reports_a_deactivated_link_instead_of_hiding_it(
    client: AsyncClient, admin_user, tenants
):
    """The fourth place that reads this link, and deliberately the odd one out.

    The three resolving paths filter on `is_active`. This one reports it: the
    dialog answers "what is linked here", and hiding a link to a deactivated
    record would delete the only explanation for "My page is empty although I
    linked it".
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    employee_id, _ = await _linked_employee_login(
        client, admin_headers, umber.id, "fb6_dialog@example.com",
    )
    users = await client.get("/api/v1/users", headers=admin_headers)
    user_id = next(
        u["id"] for u in users.json() if u["email"] == "fb6_dialog@example.com"
    )

    before = await client.get(
        f"/api/v1/users/{user_id}/permissions", headers=admin_headers
    )
    assert [(l["employee_id"], l["is_active"]) for l in before.json()["employee_links"]] == [
        (employee_id, True)
    ]

    await client.put(
        f"/api/v1/staff/employees/{employee_id}", headers=admin_headers,
        json={"is_active": False},
    )
    after = await client.get(
        f"/api/v1/users/{user_id}/permissions", headers=admin_headers
    )
    assert [(l["employee_id"], l["is_active"]) for l in after.json()["employee_links"]] == [
        (employee_id, False)
    ]


# ── FB6: menu visibility is UX, never a permission ──────────────────────────


@pytest.mark.asyncio
async def test_hiding_a_menu_entry_changes_nothing_about_access(
    client: AsyncClient, admin_user, tenants
):
    """The test this whole block exists for.

    the operator asked for a shorter menu. The danger in granting that wish is
    building a second, weaker permission system by accident — which is exactly
    the shape of SEC-B-18 ("a surface that does not offer something is not a
    permission"). So: hide an entry, then call the route it points at and prove
    the answer did not move.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    _, headers = await _make_restricted_user(
        client, admin_headers, umber.id, "fb6_hide_ux@example.com",
        modules={"contacts": "view", "finance": "view"},
    )

    before = await client.get("/api/v1/invoices", headers=headers)
    assert before.status_code == 200, before.text

    saved = await client.patch(
        "/api/v1/users/me/appearance", headers=headers,
        json={"nav_hidden": ["/finance", "/contacts"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["nav_hidden"] == ["/finance", "/contacts"]

    after = await client.get("/api/v1/invoices", headers=headers)
    assert after.status_code == 200, after.text
    # ...and hiding did not grant anything either: a module still absent is
    # still 403, which is the other direction of the same claim.
    assert (await client.get("/api/v1/staff/employees", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_null_nav_hidden_means_follow_the_role_default(
    client: AsyncClient, admin_user, tenants
):
    """NULL and [] are different states, and the difference is the design.

    NULL = "I never decided", so the preset default applies and a later change
    to that default still reaches this account. [] = "I decided: show
    everything". Collapsing them would silently re-apply the default to
    somebody who had just unhidden their last entry.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "fb6_nav_default@example.com", full_access=False
    )
    applied = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": "full_access", "modules": PRESETS["full_access"],
              "tenant_ids": [umber.id]},
    )
    assert applied.status_code == 200, applied.text
    headers = await _login_headers(client, "fb6_nav_default@example.com", "TestPass123")

    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["nav_hidden"] is None, "untouched means untouched"
    assert me["nav_hidden_default"] == PRESET_NAV_HIDDEN["full_access"]

    # Deciding on "everything visible" is an empty list, NOT null.
    decided = await client.patch(
        "/api/v1/users/me/appearance", headers=headers, json={"nav_hidden": []},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["nav_hidden"] == []
    # The default is still reported, because the editor offers a way back to it.
    assert decided.json()["nav_hidden_default"] == PRESET_NAV_HIDDEN["full_access"]

    back = await client.patch(
        "/api/v1/users/me/appearance", headers=headers, json={"nav_hidden_reset": True},
    )
    assert back.status_code == 200, back.text
    assert back.json()["nav_hidden"] is None


@pytest.mark.asyncio
async def test_a_narrow_preset_hides_nothing_by_default(
    client: AsyncClient, admin_user, tenants
):
    """Only `full_access` carries menu defaults.

    A POS operator holds one entry; a default that hid it would leave a menu of
    nothing. The rule is stated in `PRESET_NAV_HIDDEN` and measured here,
    because "only full_access" is the kind of intention a later edit erodes.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    for preset in ("accountant", "crm_only", "pos_operator", "employee"):
        created = await create_user_via_api(
            client, admin_headers, umber.id, f"fb6_preset_{preset}@example.com",
            full_access=False,
        )
        applied = await client.put(
            f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
            json={"role_preset": preset, "modules": PRESETS[preset],
                  "tenant_ids": [umber.id]},
        )
        assert applied.status_code == 200, applied.text
        headers = await _login_headers(
            client, f"fb6_preset_{preset}@example.com", "TestPass123"
        )
        me = (await client.get("/api/v1/auth/me", headers=headers)).json()
        assert me["nav_hidden_default"] == [], f"{preset} must start fully visible"


def test_menu_defaults_never_reach_the_rights_axis():
    """`role_preset` is documented as a label that no request check consults.

    FB6 reads it in exactly one place — resolving a menu default — and that is
    display. The structural half of that claim is asserted here: `Permissions`,
    the object every gate is handed, carries no menu field at all, so there is
    nowhere for a hidden path to be mistaken for a withheld right. The
    behavioural half is `test_hiding_a_menu_entry_changes_nothing_about_access`.

    (An earlier version of this test asserted that a nav path must not equal a
    module key. That was wrong on its face — `/knowledge` and `/pos` are named
    after their modules, as every sidebar path is — and it is left recorded
    here because it is the same mistake this session keeps finding: a check
    that is green or red for a reason other than the one it claims.)
    """
    assert set(PRESET_NAV_HIDDEN) == {"full_access"}
    for paths in PRESET_NAV_HIDDEN.values():
        assert all(path.startswith("/") for path in paths), "paths, not module keys"

    permission_fields = set(Permissions.__dataclass_fields__)
    assert not any("nav" in field or "menu" in field for field in permission_fields), (
        "the menu axis must not become an input to the rights axis"
    )

    assert nav_hidden_default_for(None) == []
    assert nav_hidden_default_for("a_preset_a_later_session_invents") == []


@pytest.mark.asyncio
async def test_an_employee_without_an_account_can_be_given_one(
    client: AsyncClient, admin_user, tenants
):
    """FB6, second round — the half of the flow the first one left out.

    the operator, on a record with no login: "Dort kann ich login-account verlinken,
    aber es sind nur die anderen user zur auswahl. Wie ist hier der angedachte
    weg?" There was none: the picker can only link an account that EXISTS, and
    four of his seven records had none.

    The new endpoint creates and links in one step, and the assertion that
    matters is WHAT it creates: an account with no modules at all (deny by
    default, D45/D47) whose whole world is /me.

    ⚠️ What this test deliberately does NOT prove: that the login takes the
    company of the RECORD rather than of the admin. Staff is class 4, so
    `_require_employee` 404s on a record outside the caller's active company —
    the two can never differ at the moment this endpoint runs, and a test
    claiming otherwise would be measuring its own setup. (Caught by exactly that
    404 while writing this.) The code reads `emp.tenant_id`; that is the whole
    guarantee available here.
    """
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Nologin",
            "employment_type": "permanent", "hire_date": "2024-06-01",
            "tenant_id": umber.id, "email": "fb6.nologin@example.com",
        },
    )
    assert emp.status_code == 201, emp.text
    employee_id = emp.json()["id"]

    created = await client.post(
        f"/api/v1/staff/employees/{employee_id}/login", headers=admin_headers,
        json={"password": "StartPass!2026x", "send_invitation": False},
    )
    assert created.status_code == 200, created.text
    assert created.json()["result"] == "created"
    assert created.json()["email"] == "fb6.nologin@example.com"

    # Linked to THIS record...
    record = await client.get(
        f"/api/v1/staff/employees/{employee_id}", headers=admin_headers
    )
    assert record.json()["user_account_id"] == created.json()["user_id"]

    # ...and the account it made is the deny-by-default one: it can sign in, it
    # holds no module, and its self-service area resolves.
    headers = await _login_headers(client, "fb6.nologin@example.com", "StartPass!2026x")
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["modules"] == {}
    assert me["employee_ids"] == [employee_id]
    assert me["default_tenant_id"] == umber.id
    assert (await client.get("/api/v1/me/staff", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/staff/employees", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_giving_a_login_to_someone_who_has_one_adopts_it(
    client: AsyncClient, admin_user, tenants
):
    """a colleague and a colleague have accounts AND personnel records, and the records
    were never linked. Running this on them must attach the existing account —
    not fail on the unique constraint, and not mint a second login for the same
    person. Same choice D168 made for company cards."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    existing, _ = await _make_restricted_user(
        client, admin_headers, umber.id, "fb6_adopt@example.com",
        modules={"contacts": "view"},
    )
    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Adopt",
            "employment_type": "permanent", "hire_date": "2024-06-01",
            "tenant_id": umber.id, "email": "fb6_adopt@example.com",
        },
    )
    assert emp.status_code == 201, emp.text

    r = await client.post(
        f"/api/v1/staff/employees/{emp.json()['id']}/login", headers=admin_headers,
        json={"send_invitation": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "matched"
    assert r.json()["user_id"] == existing["id"]

    # The adopted account keeps the rights it already had — this is a link, not
    # a re-provisioning.
    headers = await _login_headers(client, "fb6_adopt@example.com", "TestPass123")
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["modules"] == {"contacts": "view"}
    assert me["employee_ids"] == [emp.json()["id"]]


@pytest.mark.asyncio
async def test_only_an_admin_creates_a_login_and_an_address_is_required(
    client: AsyncClient, admin_user, tenants
):
    """Two refusals worth naming. Admin-only for the same reason the link
    itself is (D184): this hands somebody the /me area of this file. And a
    record with no email cannot silently produce an account with no way in —
    `employees.email` is optional, two of the operator’s records have none."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    emp = await client.post(
        "/api/v1/staff/employees", headers=admin_headers,
        json={
            "first_name": "Fb6", "last_name": "Noaddress",
            "employment_type": "permanent", "hire_date": "2024-06-01",
            "tenant_id": umber.id,
        },
    )
    assert emp.status_code == 201, emp.text
    _, hr_headers = await _make_restricted_user(
        client, admin_headers, umber.id, "fb6_hr_nologin@example.com",
        modules={"staff": "manage"},
    )

    refused = await client.post(
        f"/api/v1/staff/employees/{emp.json()['id']}/login", headers=hr_headers,
        json={"password": "StartPass!2026x", "send_invitation": False},
    )
    assert refused.status_code == 403, refused.text

    no_address = await client.post(
        f"/api/v1/staff/employees/{emp.json()['id']}/login", headers=admin_headers,
        json={"password": "StartPass!2026x", "send_invitation": False},
    )
    assert no_address.status_code == 400, no_address.text
    assert "email" in no_address.text.lower()

    # ...and it works once one is supplied with the request.
    ok = await client.post(
        f"/api/v1/staff/employees/{emp.json()['id']}/login", headers=admin_headers,
        json={
            "email": "fb6.typed@example.com",
            "password": "StartPass!2026x",
            "send_invitation": False,
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["email"] == "fb6.typed@example.com"
