"""Session 20 — personal API tokens and the the bot briefing.

Two things carry the weight here. First, that a token is a READ credential no
matter whose it is: the write tests deliberately probe both a module-gated route
and an admin-only one, because those are guarded by different mechanisms and
only the second would have caught a cap implemented in `require_module` alone.
Second, that the briefing answers with the CALLER's tasks — the whole reason
this session did not simply hand the bot the existing service account.
"""
from datetime import date, datetime, timedelta

import pytest
from httpx import AsyncClient

from app.core.timezone import business_today
from tests.conftest import auth_headers, create_user_via_api
from tests.test_bookings import make_booking
from tests.test_properties import make_property


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def issue_token(client: AsyncClient, admin_headers: dict, user_id: int,
                      label: str = "Juniper Telegram") -> str:
    r = await client.post(
        "/api/v1/api-tokens", headers=admin_headers,
        json={"user_id": user_id, "label": label},
    )
    assert r.status_code == 201, r.text
    return r.json()["token"]


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ── Issuing ──────────────────────────────────────────────────────────────────

async def test_create_token_returns_plaintext_once(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/api-tokens", headers=headers,
        json={"user_id": admin_user.id, "label": "Once only"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert len(body["token"]) > 30
    assert body["scope"] == "read"

    # The list never carries it again — not masked, not present at all.
    listed = await client.get("/api/v1/api-tokens", headers=headers)
    assert listed.status_code == 200
    row = next(t for t in listed.json() if t["id"] == body["id"])
    assert "token" not in row
    assert row["state"] == "active"


async def test_only_admins_may_issue_tokens(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(
        client, admin_headers, umber.id, "bridge_plain@example.com", role="user"
    )
    headers = await _login_headers(client, "bridge_plain@example.com", "TestPass123")
    r = await client.post(
        "/api/v1/api-tokens", headers=headers,
        json={"user_id": admin_user.id, "label": "Nope"},
    )
    assert r.status_code == 403


async def test_token_for_deactivated_account_is_refused(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "bridge_inactive@example.com"
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}", headers=admin_headers,
        json={"is_active": False},
    )
    assert r.status_code == 200, r.text
    r = await client.post(
        "/api/v1/api-tokens", headers=admin_headers,
        json={"user_id": created["id"], "label": "Dead account"},
    )
    assert r.status_code == 400


# ── Authenticating ───────────────────────────────────────────────────────────

async def test_token_authenticates_and_stamps_last_used(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    token = await issue_token(client, headers, admin_user.id, label="Stamping")

    r = await client.get("/api/v1/bridge/briefing", headers=bearer(token))
    assert r.status_code == 200, r.text
    assert r.json()["user_name"] == admin_user.name

    listed = await client.get("/api/v1/api-tokens", headers=headers)
    row = next(t for t in listed.json() if t["label"] == "Stamping")
    assert row["last_used_at"] is not None


async def test_unknown_and_revoked_tokens_are_401(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/bridge/briefing", headers=bearer("not-a-real-token"))
    assert r.status_code == 401

    created = await client.post(
        "/api/v1/api-tokens", headers=headers,
        json={"user_id": admin_user.id, "label": "To be revoked"},
    )
    token = created.json()["token"]
    assert (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).status_code == 200

    revoked = await client.post(
        f"/api/v1/api-tokens/{created.json()['id']}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["state"] == "revoked"
    assert (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).status_code == 401


async def test_token_dies_with_its_account(client: AsyncClient, admin_user, tenants):
    """Deactivating a person must silence their bot without a second step."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "bridge_offboard@example.com"
    )
    token = await issue_token(client, admin_headers, created["id"], label="Offboarding")
    assert (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).status_code == 200

    await client.put(
        f"/api/v1/users/{created['id']}", headers=admin_headers, json={"is_active": False}
    )
    assert (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).status_code == 401


# ── The read cap ─────────────────────────────────────────────────────────────

async def test_token_cannot_write_through_a_module_route(client: AsyncClient, admin_user):
    """The admin who owns this token may create tasks. The token may not."""
    headers = auth_headers(admin_user)
    token = await issue_token(client, headers, admin_user.id, label="No writes")

    payload = {"title": "Written by a bot"}
    allowed = await client.post("/api/v1/tasks", headers=headers, json=payload)
    assert allowed.status_code == 201, allowed.text

    refused = await client.post("/api/v1/tasks", headers=bearer(token), json=payload)
    assert refused.status_code == 403
    assert "read-only" in refused.json()["detail"].lower()


async def test_token_cannot_write_through_an_admin_only_route(client: AsyncClient, admin_user):
    """The case a cap inside `require_module` would have missed entirely.

    `PUT /settings/{key}` hangs off `admin_user`, not off any module, so nothing
    in the RBAC layer would have stopped a token belonging to an admin from
    rewriting app settings. The cap sits on the HTTP method in `auth_context`
    precisely so this route needs no knowledge of it.
    """
    headers = auth_headers(admin_user)
    token = await issue_token(client, headers, admin_user.id, label="No admin writes")

    refused = await client.put(
        "/api/v1/settings/google_cal_ics_url",
        headers=bearer(token), json={"value": "https://evil.example/x.ics"},
    )
    assert refused.status_code == 403

    # And issuing itself is a write, so a token can never mint another token.
    refused_mint = await client.post(
        "/api/v1/api-tokens", headers=bearer(token),
        json={"user_id": admin_user.id, "label": "Self-replication"},
    )
    assert refused_mint.status_code == 403


# ── The briefing ─────────────────────────────────────────────────────────────

async def test_briefing_shows_only_the_callers_own_tasks(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    umber, _ = tenants
    mine = auth_headers(admin_user)
    theirs = auth_headers(fern42_user)
    soon = (datetime.utcnow() + timedelta(days=2)).isoformat()

    r = await client.post("/api/v1/tasks", headers=mine, json={
        "title": "Briefing: my own task", "due_date": soon, "tenant_id": umber.id,
    })
    assert r.status_code == 201, r.text
    mine_id = r.json()["id"]

    # Someone else's COMPANY task: visible in the shared task list, and still
    # not part of "my tasks" — the distinction the whole endpoint rests on.
    r = await client.post("/api/v1/tasks", headers=theirs, json={
        "title": "Briefing: someone else's task", "due_date": soon, "tenant_id": umber.id,
        "visibility": "company",
    })
    assert r.status_code == 201, r.text
    theirs_id = r.json()["id"]

    token = await issue_token(client, mine, admin_user.id, label="Own tasks")
    body = (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).json()
    ids = {t["id"] for t in body["tasks_due"] + body["tasks_overdue"]}
    assert mine_id in ids
    assert theirs_id not in ids


async def test_briefing_includes_my_private_tasks(client: AsyncClient, admin_user, tenants):
    """The reason a shared service account could not have done this job."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    soon = (datetime.utcnow() + timedelta(days=1)).isoformat()
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Briefing: private", "due_date": soon,
        "tenant_id": umber.id, "visibility": "private",
    })
    assert r.status_code == 201, r.text

    token = await issue_token(client, headers, admin_user.id, label="Private included")
    body = (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).json()
    titles = {t["title"] for t in body["tasks_due"]}
    assert "Briefing: private" in titles


async def test_briefing_lists_a_task_with_no_company(client: AsyncClient, admin_user):
    """The production 500 of 2026-08-11, as a test.

    `_tasks` has filtered with `tenant_scope_or_global` since D138, so it
    deliberately collects tasks that belong to no company — but `BriefingTask`
    still declared `tenant_id: int`. The first company-less task WITH A DUE DATE
    (task 42, a project task, due 07:00) therefore killed the whole endpoint on
    `ValidationError`: not one row missing, the entire briefing gone, including
    every task that was perfectly fine.

    Two things make this the right shape of test. It sends `tenant_id: null`
    EXPLICITLY, because that is the only way to say "no company" (omitting the
    field means "use my active one" — `_resolve_tenant_id`). And it asserts the
    task is PRESENT rather than merely that the call returns 200: filtering the
    row back out would also have made the 500 go away, and the operator’s instruction
    was the opposite — such tasks "müssen natürlich gelistet werden".
    """
    headers = auth_headers(admin_user)
    soon = (datetime.utcnow() + timedelta(days=1)).isoformat()
    created = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Briefing: no company at all",
        "due_date": soon,
        "tenant_id": None,
    })
    assert created.status_code == 201, created.text
    assert created.json()["tenant_id"] is None, "the task must really have no company"

    r = await client.get("/api/v1/bridge/briefing", headers=headers)
    assert r.status_code == 200, r.text

    entry = next(
        t for t in r.json()["tasks_due"] if t["title"] == "Briefing: no company at all"
    )
    assert entry["tenant_id"] is None
    assert entry["tenant_name"] == "", "no company means no name, not a crash"


async def test_briefing_buckets_overdue_and_applies_the_weekend_shift(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)

    overdue_at = (datetime.utcnow() - timedelta(days=3)).isoformat()
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Briefing: overdue", "due_date": overdue_at, "tenant_id": umber.id,
    })
    assert r.status_code == 201, r.text

    # A payroll-style reminder due on the coming Sunday must surface on Friday.
    today = business_today()
    sunday = today + timedelta(days=(6 - today.weekday()) % 7 or 7)
    # ...and that Friday has to still be ahead of us. Run on a Saturday, "the
    # coming Sunday" is tomorrow and its shifted Friday was YESTERDAY, so the
    # task lands in tasks_overdue and the lookup below raises. The shift is what
    # this test is about; which weekend it uses is not.
    if sunday - timedelta(days=2) <= today:
        sunday += timedelta(days=7)
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Briefing: weekend shift",
        "due_date": datetime.combine(sunday, datetime.min.time()).isoformat(),
        "tenant_id": umber.id, "shift_weekend_to_friday": True,
    })
    assert r.status_code == 201, r.text

    body = (await client.get(
        "/api/v1/bridge/briefing?days=14", headers=auth_headers(admin_user)
    )).json()
    assert any(t["title"] == "Briefing: overdue" and t["overdue"] for t in body["tasks_overdue"])
    shifted = next(t for t in body["tasks_due"] if t["title"] == "Briefing: weekend shift")
    assert shifted["due_on"] == (sunday - timedelta(days=2)).isoformat()
    assert shifted["nominal_due_on"] == sunday.isoformat()
    assert body["open_tasks_total"] >= 2


async def test_briefing_lists_bookings_in_the_window_only(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Bridge Briefing Cottage")
    today = business_today()

    in_house = await make_booking(
        client, headers, prop["id"],
        start=today - timedelta(days=1), nights=3, guest_name="Current Guest",
    )
    upcoming = await make_booking(
        client, headers, prop["id"],
        start=today + timedelta(days=3), nights=2, guest_name="Soon Guest",
    )
    far_away = await make_booking(
        client, headers, prop["id"],
        start=today + timedelta(days=40), nights=2, guest_name="Later Guest",
    )

    body = (await client.get("/api/v1/bridge/briefing", headers=headers)).json()
    ids = {b["id"]: b for b in body["bookings"]}
    assert in_house["id"] in ids and ids[in_house["id"]]["in_house"] is True
    assert upcoming["id"] in ids and ids[upcoming["id"]]["in_house"] is False
    assert far_away["id"] not in ids
    assert ids[upcoming["id"]]["property_name"] == "Bridge Briefing Cottage"
    assert ids[upcoming["id"]]["nights"] == 2


async def test_briefing_reports_missing_modules_instead_of_empty_lists(
    client: AsyncClient, admin_user, tenants
):
    """"You may not see this" and "there is nothing" must not look alike."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "bridge_dashboard_only@example.com",
        full_access=False,
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"dashboard": "view"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text

    token = await issue_token(client, admin_headers, created["id"], label="Dashboard only")
    body = (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).json()
    assert body["tasks_available"] is True
    assert body["bookings_available"] is False
    assert body["bookings"] == []


async def test_briefing_refuses_an_account_with_no_modules(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, umber.id, "bridge_no_modules@example.com", full_access=False
    )
    token = await issue_token(client, admin_headers, created["id"], label="No modules")
    r = await client.get("/api/v1/bridge/briefing", headers=bearer(token))
    assert r.status_code == 403


async def test_briefing_hides_bookings_of_a_company_the_caller_may_not_see(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    today = business_today()

    # A Fern42 stay: the fixture user's active company IS Fern42, so a property
    # created with their headers lands there.
    fern42_headers = auth_headers(fern42_user)
    prop = await make_property(client, fern42_headers, name="Fern42 Only Cabin")
    assert prop["tenant_id"] == fern42.id
    booking = await make_booking(
        client, fern42_headers, prop["id"],
        start=today + timedelta(days=2), nights=2, guest_name="Fern42 Guest",
    )

    # A user who may only see Umber must not find it through the briefing.
    created = await create_user_via_api(
        client, admin_headers, umber.id, "bridge_umber_only@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={
            "role_preset": None,
            "modules": {"dashboard": "view", "rentals": "view"},
            "tenant_ids": [umber.id],
        },
    )
    assert r.status_code == 200, r.text
    token = await issue_token(client, admin_headers, created["id"], label="Umber only")
    body = (await client.get("/api/v1/bridge/briefing", headers=bearer(token))).json()
    assert body["bookings_available"] is True
    assert booking["id"] not in {b["id"] for b in body["bookings"]}


async def test_briefing_window_is_bounded(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    assert (await client.get("/api/v1/bridge/briefing?days=0", headers=headers)).status_code == 422
    assert (await client.get("/api/v1/bridge/briefing?days=999", headers=headers)).status_code == 422
    ok = await client.get("/api/v1/bridge/briefing?days=30", headers=headers)
    assert ok.status_code == 200
    assert ok.json()["window_end"] == (business_today() + timedelta(days=30)).isoformat()
