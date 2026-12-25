"""Session 22-A — projects and the task board.

The board is a VIEW of the task list, not a second store. Most of these tests
exist to hold that line: same tenant scope, same visibility rule, and a Done
column that is derived from `completed_at` rather than stored beside it (D80's
rule, one module later).
"""
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api


async def _project(client: AsyncClient, headers: dict, name: str, tenant_id: int) -> dict:
    r = await client.post(
        "/api/v1/projects", headers=headers, json={"name": name, "tenant_id": tenant_id}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _task(client: AsyncClient, headers: dict, **body) -> dict:
    r = await client.post("/api/v1/tasks", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _lane(board: dict, key: str) -> list[dict]:
    return next(c["tasks"] for c in board["columns"] if c["key"] == key)


@pytest.mark.asyncio
async def test_project_crud_and_task_counts(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)

    project = await _project(client, headers, "S22B counts", umber.id)
    assert project["open_task_count"] == 0

    open_task = await _task(
        client, headers, title="S22B open", tenant_id=umber.id, project_id=project["id"]
    )
    done_task = await _task(
        client, headers, title="S22B done", tenant_id=umber.id, project_id=project["id"]
    )
    await client.put(
        f"/api/v1/tasks/{done_task['id']}", headers=headers, json={"stage": "done"}
    )

    detail = await client.get(f"/api/v1/projects/{project['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["open_task_count"] == 1
    assert detail.json()["done_task_count"] == 1

    listing = await client.get("/api/v1/projects", headers=headers)
    assert project["id"] in {p["id"] for p in listing.json()}

    renamed = await client.put(
        f"/api/v1/projects/{project['id']}", headers=headers, json={"name": "S22B renamed"}
    )
    assert renamed.json()["name"] == "S22B renamed"

    archived = await client.put(
        f"/api/v1/projects/{project['id']}", headers=headers, json={"archived": True}
    )
    assert archived.json()["archived_at"] is not None
    hidden = await client.get("/api/v1/projects", headers=headers)
    assert project["id"] not in {p["id"] for p in hidden.json()}
    shown = await client.get("/api/v1/projects?include_archived=true", headers=headers)
    assert project["id"] in {p["id"] for p in shown.json()}
    assert open_task["id"]


@pytest.mark.asyncio
async def test_deleting_a_project_keeps_its_tasks(client: AsyncClient, admin_user, tenants):
    """Losing a folder must never lose what was in it."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await _project(client, headers, "S22B disposable", umber.id)
    task = await _task(
        client, headers, title="S22B survivor", tenant_id=umber.id, project_id=project["id"]
    )

    gone = await client.delete(f"/api/v1/projects/{project['id']}", headers=headers)
    assert gone.status_code == 204

    still_there = await client.get(f"/api/v1/tasks/{task['id']}", headers=headers)
    assert still_there.status_code == 200
    assert still_there.json()["project_id"] is None


@pytest.mark.asyncio
async def test_a_project_of_a_company_you_do_not_hold_is_refused(
    client: AsyncClient, admin_user, tenants
):
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    farm_project = await _project(client, admin_headers, "S22B farm only", fern42.id)

    await create_user_via_api(
        client, admin_headers, umber.id, "s22b_umber_only@example.com",
        tenant_ids=[umber.id],
    )
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "s22b_umber_only@example.com", "password": "TestPass123"},
    )
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (
        await client.get(f"/api/v1/projects/{farm_project['id']}", headers=limited)
    ).status_code == 404
    assert farm_project["id"] not in {
        p["id"] for p in (await client.get("/api/v1/projects", headers=limited)).json()
    }
    filed = await client.post(
        "/api/v1/tasks", headers=limited,
        json={"title": "S22B smuggled", "tenant_id": umber.id, "project_id": farm_project["id"]},
    )
    assert filed.status_code == 404


@pytest.mark.asyncio
async def test_board_groups_tasks_into_lanes(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await _project(client, headers, "S22B lanes", umber.id)

    todo = await _task(
        client, headers, title="S22B todo", tenant_id=umber.id, project_id=project["id"]
    )
    doing = await _task(
        client, headers, title="S22B doing", tenant_id=umber.id,
        project_id=project["id"], stage="doing",
    )
    blocked = await _task(
        client, headers, title="S22B blocked", tenant_id=umber.id,
        project_id=project["id"], stage="blocked",
    )
    assert todo["stage"] == "todo"

    board = await client.get(
        f"/api/v1/tasks/board?project_id={project['id']}", headers=headers
    )
    assert board.status_code == 200
    body = board.json()
    assert [c["key"] for c in body["columns"]] == ["todo", "doing", "blocked", "done"]
    assert [c["label"] for c in body["columns"]][:2] == ["To do", "In progress"]
    assert {t["id"] for t in _lane(body, "todo")} == {todo["id"]}
    assert {t["id"] for t in _lane(body, "doing")} == {doing["id"]}
    assert {t["id"] for t in _lane(body, "blocked")} == {blocked["id"]}
    assert _lane(body, "done") == []


@pytest.mark.asyncio
async def test_stage_done_at_create_is_refused(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    r = await client.post(
        "/api/v1/tasks", headers=auth_headers(admin_user),
        json={"title": "S22B born done", "tenant_id": umber.id, "stage": "done"},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_dropping_a_card_in_done_completes_the_task(
    client: AsyncClient, admin_user, tenants
):
    """"Done" is not a stored stage: the move sets `completed_at`, so the board
    and the task list cannot disagree about whether something is finished."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await _project(client, headers, "S22B completion", umber.id)
    task = await _task(
        client, headers, title="S22B finish me", tenant_id=umber.id,
        project_id=project["id"], stage="doing",
    )

    moved = await client.put(
        f"/api/v1/tasks/{task['id']}", headers=headers, json={"stage": "done"}
    )
    assert moved.status_code == 200
    assert moved.json()["completed_at"] is not None
    assert moved.json()["stage"] == "done"

    board = await client.get(
        f"/api/v1/tasks/board?project_id={project['id']}", headers=headers
    )
    assert {t["id"] for t in _lane(board.json(), "done")} == {task["id"]}

    back = await client.put(
        f"/api/v1/tasks/{task['id']}", headers=headers, json={"stage": "todo"}
    )
    assert back.json()["completed_at"] is None
    assert back.json()["stage"] == "todo"


@pytest.mark.asyncio
async def test_dropping_a_recurring_card_in_done_spawns_the_next_one(
    client: AsyncClient, admin_user, tenants
):
    """The board must not be a side door around the completion logic: a monthly
    reminder dragged to Done spawns its follow-up exactly like ticking the box."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    task = await _task(
        client, headers, title="S22B monthly payroll", tenant_id=umber.id,
        due_date="2026-08-24T00:00:00", recurrence="monthly",
    )
    await client.put(f"/api/v1/tasks/{task['id']}", headers=headers, json={"stage": "done"})

    listing = await client.get("/api/v1/tasks?include_completed=true", headers=headers)
    same_title = [t for t in listing.json() if t["title"] == "S22B monthly payroll"]
    assert len(same_title) == 2
    successor = [t for t in same_title if t["completed_at"] is None][0]
    assert successor["due_date"].startswith("2026-09-24")


@pytest.mark.asyncio
async def test_the_done_column_forgets_old_completions(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await _project(client, headers, "S22B window", umber.id)
    old = await _task(
        client, headers, title="S22B ancient", tenant_id=umber.id, project_id=project["id"]
    )
    long_ago = (datetime.utcnow() - timedelta(days=60)).isoformat()
    await client.put(
        f"/api/v1/tasks/{old['id']}", headers=headers, json={"completed_at": long_ago}
    )

    board = await client.get(
        f"/api/v1/tasks/board?project_id={project['id']}", headers=headers
    )
    assert _lane(board.json(), "done") == []

    wider = await client.get(
        f"/api/v1/tasks/board?project_id={project['id']}&done_window_days=90",
        headers=headers,
    )
    assert {t["id"] for t in _lane(wider.json(), "done")} == {old["id"]}
    assert wider.json()["done_window_days"] == 90


@pytest.mark.asyncio
async def test_the_board_never_shows_someone_elses_private_task(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    umber, _ = tenants
    owner = auth_headers(fern42_user)
    admin_headers = auth_headers(admin_user)
    project = await _project(client, admin_headers, "S22B privacy", umber.id)

    secret = await _task(
        client, owner, title="S22B not for you", tenant_id=umber.id,
        project_id=project["id"], visibility="private",
    )
    shared = await _task(
        client, owner, title="S22B for everyone", tenant_id=umber.id,
        project_id=project["id"],
    )

    board = await client.get(
        f"/api/v1/tasks/board?project_id={project['id']}", headers=admin_headers
    )
    visible = {t["id"] for c in board.json()["columns"] for t in c["tasks"]}
    assert shared["id"] in visible
    assert secret["id"] not in visible

    # And the project's counter must not leak it either.
    counts = await client.get(f"/api/v1/projects/{project['id']}", headers=admin_headers)
    assert counts.json()["open_task_count"] == 1


@pytest.mark.asyncio
async def test_the_board_spans_both_companies_and_can_be_narrowed(
    client: AsyncClient, admin_user, tenants
):
    """Tasks have been cross-tenant since 2026-07-14; the board inherits that
    rather than inventing a company filter of its own."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    umber_task = await _task(client, headers, title="S22B umber card", tenant_id=umber.id)
    farm_task = await _task(client, headers, title="S22B farm card", tenant_id=fern42.id)

    both = await client.get("/api/v1/tasks/board", headers=headers)
    seen = {t["id"] for c in both.json()["columns"] for t in c["tasks"]}
    assert {umber_task["id"], farm_task["id"]} <= seen

    narrowed = await client.get(f"/api/v1/tasks/board?tenant={umber.id}", headers=headers)
    seen_narrow = {t["id"] for c in narrowed.json()["columns"] for t in c["tasks"]}
    assert umber_task["id"] in seen_narrow
    assert farm_task["id"] not in seen_narrow


@pytest.mark.asyncio
async def test_a_task_can_leave_its_project(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    project = await _project(client, headers, "S22B detach", umber.id)
    task = await _task(
        client, headers, title="S22B movable", tenant_id=umber.id, project_id=project["id"]
    )
    assert task["project_name"] == "S22B detach"

    detached = await client.put(
        f"/api/v1/tasks/{task['id']}", headers=headers, json={"project_id": None}
    )
    assert detached.json()["project_id"] is None
    assert detached.json()["project_name"] is None
