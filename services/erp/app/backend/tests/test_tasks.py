"""Tasks API: CRUD, visibility (private/company), tenant isolation, auth.

No dedicated test file existed for /tasks before Session 2.9 even though the
endpoints have existed since Session 0 — filling that gap since the new
Cockpit calendar and Tasks-CRUD frontend both now depend on this behavior.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.core.security import create_access_token


@pytest.mark.asyncio
async def test_create_and_get_task(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Call supplier", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201
    task_id = r.json()["id"]
    assert r.json()["owner_user_id"] == admin_user.id

    got = await client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers(admin_user))
    assert got.status_code == 200
    assert got.json()["title"] == "Call supplier"


@pytest.mark.asyncio
async def test_task_requires_auth(client: AsyncClient):
    r = await client.get("/api/v1/tasks")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_task_cross_tenant_visible(client: AsyncClient, admin_user, fern42_user):
    """Tasks are cross-tenant (decision 2026-07-14): a company task created by a
    Umber user is visible to a Fern42 user by default, tenant_id is just a badge."""
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Cross-tenant task", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]
    assert r.json()["tenant_id"] == admin_user.default_tenant_id

    farm_list = await client.get("/api/v1/tasks", headers=auth_headers(fern42_user))
    farm_ids = {t["id"] for t in farm_list.json()}
    assert task_id in farm_ids


@pytest.mark.asyncio
async def test_task_tenant_filter_narrows(client: AsyncClient, admin_user, fern42_user, tenants):
    umber, fern42 = tenants
    u = await client.post(
        "/api/v1/tasks", json={"title": "Umber task", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    f = await client.post(
        "/api/v1/tasks", json={"title": "Fern42 task", "visibility": "company"},
        headers=auth_headers(fern42_user),
    )
    umber_only = await client.get(
        "/api/v1/tasks", params={"tenant": umber.id}, headers=auth_headers(admin_user),
    )
    ids = {t["id"] for t in umber_only.json()}
    assert u.json()["id"] in ids
    assert f.json()["id"] not in ids


@pytest.mark.asyncio
async def test_create_task_with_explicit_tenant(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Badged to Fern42", "visibility": "company", "tenant_id": fern42.id},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201
    assert r.json()["tenant_id"] == fern42.id


@pytest.mark.asyncio
async def test_private_task_hidden_from_other_users(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    colleague = await create_user_via_api(client, auth_headers(admin_user), umber.id, "task_colleague@example.com")

    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Private note to self", "visibility": "private"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    colleague_headers = {"Authorization": f"Bearer {create_access_token(str(colleague['id']))}"}
    colleague_list = await client.get("/api/v1/tasks", headers=colleague_headers)
    colleague_ids = {t["id"] for t in colleague_list.json()}
    assert task_id not in colleague_ids

    # Direct GET is also blocked (403), not just hidden from the list
    direct = await client.get(f"/api/v1/tasks/{task_id}", headers=colleague_headers)
    assert direct.status_code == 403


@pytest.mark.asyncio
async def test_company_task_visible_to_other_users(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    colleague = await create_user_via_api(client, auth_headers(admin_user), umber.id, "task_colleague2@example.com")

    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Team task", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    colleague_headers = {"Authorization": f"Bearer {create_access_token(str(colleague['id']))}"}
    colleague_list = await client.get("/api/v1/tasks", headers=colleague_headers)
    colleague_ids = {t["id"] for t in colleague_list.json()}
    assert task_id in colleague_ids


@pytest.mark.asyncio
async def test_update_and_complete_task(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks", json={"title": "Draft title", "visibility": "company"}, headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    upd = await client.put(
        f"/api/v1/tasks/{task_id}",
        json={"title": "Final title", "completed_at": "2026-07-03T10:00:00"},
        headers=auth_headers(admin_user),
    )
    assert upd.status_code == 200
    assert upd.json()["title"] == "Final title"
    assert upd.json()["completed_at"] is not None


@pytest.mark.asyncio
async def test_complete_task_accepts_timezone_aware_iso_datetime(client: AsyncClient, admin_user):
    """Regression: the frontend sends `Date.toISOString()` (trailing Z, tz-aware),
    but tasks.due_date/completed_at are TIMESTAMP WITHOUT TIME ZONE columns.
    asyncpg previously rejected the aware value with a DataError -> 500.
    Found via real browser testing in Session 2.9, not caught by the naive-datetime
    string used in test_update_and_complete_task above."""
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Tz task", "due_date": "2026-07-10T09:00:00.000Z", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201, r.text
    task_id = r.json()["id"]

    upd = await client.put(
        f"/api/v1/tasks/{task_id}",
        json={"completed_at": "2026-07-03T08:50:36.273Z"},
        headers=auth_headers(admin_user),
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["completed_at"] is not None


@pytest.mark.asyncio
async def test_delete_task(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks", json={"title": "To be deleted", "visibility": "company"}, headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    deleted = await client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers(admin_user))
    assert deleted.status_code == 204

    got = await client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers(admin_user))
    assert got.status_code == 404


# ── Validation ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_task_rejects_invalid_visibility(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks", json={"title": "Bad", "visibility": "public"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_task_rejects_invalid_contact_type(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Bad", "visibility": "company", "contact_id": 1, "contact_type": "vendor"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_task_rejects_nonexistent_contact(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Bad link", "visibility": "company", "contact_id": 999999, "contact_type": "person"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_task_rejects_recurrence_without_due_date(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "No anchor", "visibility": "company", "recurrence": "monthly"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 422


# ── Links + contact filter ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_task_stores_links(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "With links", "visibility": "company",
              "links": ["https://onedrive.example/doc", "https://x.example/2"]},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201
    assert r.json()["links"] == ["https://onedrive.example/doc", "https://x.example/2"]


@pytest.mark.asyncio
async def test_task_filter_by_contact(client: AsyncClient, admin_user):
    person = await client.post(
        "/api/v1/persons", json={"first_name": "Task", "last_name": "Target"},
        headers=auth_headers(admin_user),
    )
    person_id = person.json()["id"]
    linked = await client.post(
        "/api/v1/tasks",
        json={"title": "Linked task", "visibility": "company",
              "contact_id": person_id, "contact_type": "person"},
        headers=auth_headers(admin_user),
    )
    unlinked = await client.post(
        "/api/v1/tasks", json={"title": "Unlinked", "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    res = await client.get(
        "/api/v1/tasks", params={"contact_id": person_id, "contact_type": "person"},
        headers=auth_headers(admin_user),
    )
    ids = {t["id"] for t in res.json()}
    assert linked.json()["id"] in ids
    assert unlinked.json()["id"] not in ids
    assert res.json()[0]["contact_name"] == "Task Target"


# ── Recurrence (generate-on-complete) ────────────────────────────────────────

@pytest.mark.asyncio
async def test_completing_recurring_task_spawns_next(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Monthly rent", "visibility": "company",
              "due_date": "2026-01-31T09:00:00", "recurrence": "monthly"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    upd = await client.put(
        f"/api/v1/tasks/{task_id}",
        json={"completed_at": "2026-01-31T10:00:00"},
        headers=auth_headers(admin_user),
    )
    assert upd.status_code == 200

    open_tasks = await client.get("/api/v1/tasks", headers=auth_headers(admin_user))
    spawned = [t for t in open_tasks.json()
               if t["title"] == "Monthly rent" and t["completed_at"] is None]
    assert len(spawned) == 1
    # 31 Jan + 1 month clamps to 28 Feb (2026 is not a leap year)
    assert spawned[0]["due_date"].startswith("2026-02-28")
    assert spawned[0]["recurrence_parent_id"] == task_id
    assert spawned[0]["recurrence"] == "monthly"


@pytest.mark.asyncio
async def test_completing_non_recurring_task_spawns_nothing(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "One-off", "visibility": "company", "due_date": "2026-03-01T09:00:00"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]
    before = await client.get("/api/v1/tasks", headers=auth_headers(admin_user))
    count_before = sum(1 for t in before.json() if t["title"] == "One-off")

    await client.put(
        f"/api/v1/tasks/{task_id}", json={"completed_at": "2026-03-01T10:00:00"},
        headers=auth_headers(admin_user),
    )
    after = await client.get("/api/v1/tasks", headers=auth_headers(admin_user))
    count_after = sum(1 for t in after.json() if t["title"] == "One-off")
    assert count_after == count_before  # no new instance


@pytest.mark.asyncio
async def test_custom_recurrence_advances_by_days(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Every 10 days", "visibility": "company",
              "due_date": "2026-05-01T09:00:00", "recurrence": "custom", "recurrence_interval": 10},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]
    await client.put(
        f"/api/v1/tasks/{task_id}", json={"completed_at": "2026-05-01T10:00:00"},
        headers=auth_headers(admin_user),
    )
    tasks = await client.get("/api/v1/tasks", headers=auth_headers(admin_user))
    spawned = [t for t in tasks.json() if t["title"] == "Every 10 days" and t["completed_at"] is None]
    assert len(spawned) == 1
    assert spawned[0]["due_date"].startswith("2026-05-11")  # 1 May + 10 days


@pytest.mark.asyncio
async def test_task_rejects_removed_recurrence_value(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "No weekly", "visibility": "company",
              "due_date": "2026-06-01T09:00:00", "recurrence": "weekly"},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_delete_completed_recurring_parent_ok(client: AsyncClient, admin_user):
    """Deleting a completed recurring parent must not fail on the self-FK from
    its spawned child."""
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Quarterly review", "visibility": "company",
              "due_date": "2026-04-06T09:00:00", "recurrence": "quarterly"},
        headers=auth_headers(admin_user),
    )
    parent_id = r.json()["id"]
    await client.put(
        f"/api/v1/tasks/{parent_id}", json={"completed_at": "2026-04-06T10:00:00"},
        headers=auth_headers(admin_user),
    )
    deleted = await client.delete(f"/api/v1/tasks/{parent_id}", headers=auth_headers(admin_user))
    assert deleted.status_code == 204
