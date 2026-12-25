"""FB10 Nachtrag — der Papierkorb.

Der Anlass, wörtlich: zwei Board-Karten hießen „Acacia renovations", ihre
BESCHREIBUNGEN waren verschieden, das Board zeigt keine Beschreibungen, also
löschte the operator eine als Dublette. Der erste Test hier ist genau dieser Vorgang,
Ende zu Ende.
"""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers
from tests.test_permissions import _make_restricted_user
from app.models.deleted_row import DeletedRow
from app.models.task import Task
from app.models.user import User
from app.services import trash


@pytest_asyncio.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _task(client: AsyncClient, headers: dict, **over) -> dict:
    payload = {"title": "Acacia renovations", "visibility": "company", **over}
    r = await client.post("/api/v1/tasks", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_the_acacia_case(client: AsyncClient, admin_user: User):
    """Delete the wrong twin, notice, put it back — with its description."""
    headers = auth_headers(admin_user)
    keep = await _task(client, headers, description="Lay tiles")
    gone = await _task(client, headers, description="Install toilets and toilet boxes")

    assert (await client.delete(f"/api/v1/tasks/{gone['id']}", headers=headers)).status_code == 204

    trash_list = (await client.get("/api/v1/trash", headers=headers)).json()
    entry = next(t for t in trash_list if t["original_id"] == gone["id"])
    assert entry["label"] == "Acacia renovations"
    # The field whose absence caused the mistake has to survive the delete —
    # otherwise the trash cannot tell the twins apart either.
    assert entry["preview"] == "Install toilets and toilet boxes"
    assert entry["restorable"] is True

    r = await client.post(f"/api/v1/trash/{entry['id']}/restore", headers=headers)
    assert r.status_code == 200, r.text
    restored_id = r.json()["restored_id"]
    assert r.json()["notes"] == []

    back = (await client.get(f"/api/v1/tasks/{restored_id}", headers=headers)).json()
    assert back["title"] == "Acacia renovations"
    assert back["description"] == "Install toilets and toilet boxes"
    # And the twin was never touched.
    assert (await client.get(f"/api/v1/tasks/{keep['id']}", headers=headers)).status_code == 200
    # Restoring empties the entry rather than leaving a copy behind.
    assert all(t["id"] != entry["id"] for t in (await client.get("/api/v1/trash", headers=headers)).json())


@pytest.mark.asyncio
async def test_deleting_still_removes_the_task_from_every_normal_view(
    client: AsyncClient, admin_user: User
):
    """The archive must not turn a delete into a soft delete by accident: the
    row leaves `tasks`, which is what keeps all 17 existing queries correct."""
    headers = auth_headers(admin_user)
    t = await _task(client, headers, title="Gone from the lists")
    await client.delete(f"/api/v1/tasks/{t['id']}", headers=headers)

    assert (await client.get(f"/api/v1/tasks/{t['id']}", headers=headers)).status_code == 404
    listed = (await client.get("/api/v1/tasks", headers=headers)).json()
    assert all(x["id"] != t["id"] for x in listed)
    board = (await client.get("/api/v1/tasks/board", headers=headers)).json()
    flat = [c for lane in board.values() for c in (lane if isinstance(lane, list) else [])]
    assert all(c.get("id") != t["id"] for c in flat)


@pytest.mark.asyncio
async def test_restore_survives_a_deleted_project(client: AsyncClient, admin_user: User, db):
    """Time passes while a row sits in the trash. Getting the task back with a
    missing grouping beats not getting it back."""
    headers = auth_headers(admin_user)
    project = (await client.post(
        "/api/v1/projects", headers=headers, json={"name": "Doomed project"}
    )).json()
    t = await _task(client, headers, title="Belongs to a project", project_id=project["id"])
    await client.delete(f"/api/v1/tasks/{t['id']}", headers=headers)
    await client.delete(f"/api/v1/projects/{project['id']}", headers=headers)

    entry = (await client.get("/api/v1/trash", headers=headers)).json()[0]
    r = await client.post(f"/api/v1/trash/{entry['id']}/restore", headers=headers)
    assert r.status_code == 200, r.text
    assert any("project" in n for n in r.json()["notes"])
    back = (await client.get(f"/api/v1/tasks/{r.json()['restored_id']}", headers=headers)).json()
    assert back["project_id"] is None


@pytest.mark.asyncio
async def test_you_only_see_what_you_deleted(client: AsyncClient, admin_user: User, tenants):
    """Not an extra rule — the delete rule read backwards. Only the owner or an
    admin can delete, so nobody else could have put anything here."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    _, other = await _make_restricted_user(
        client, headers, umber.id, "fb10-trash-peer@example.com",
        modules={"dashboard": "manage", "board": "manage"},
    )

    mine = await _task(client, headers, title="Deleted by the admin")
    await client.delete(f"/api/v1/tasks/{mine['id']}", headers=headers)

    theirs = (await client.get("/api/v1/trash", headers=other)).json()
    assert all(t["original_id"] != mine["id"] for t in theirs)
    # …and they cannot restore it by guessing the id either.
    entry = (await client.get("/api/v1/trash", headers=headers)).json()[0]
    assert (await client.post(f"/api/v1/trash/{entry['id']}/restore", headers=other)).status_code == 404


@pytest.mark.asyncio
async def test_remove_now_is_final(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    t = await _task(client, headers, title="Really gone")
    await client.delete(f"/api/v1/tasks/{t['id']}", headers=headers)
    entry = (await client.get("/api/v1/trash", headers=headers)).json()[0]

    assert (await client.delete(f"/api/v1/trash/{entry['id']}", headers=headers)).status_code == 204
    # Scoped to THIS entry: the suite shares a database, so other tests leave
    # their own rows in the trash and an `== []` would pass or fail by ordering.
    remaining = (await client.get("/api/v1/trash", headers=headers)).json()
    assert all(t["id"] != entry["id"] for t in remaining)
    assert (await client.post(f"/api/v1/trash/{entry['id']}/restore", headers=headers)).status_code == 404


@pytest.mark.asyncio
async def test_purge_drops_only_what_is_past_the_window(client: AsyncClient, admin_user: User, db):
    headers = auth_headers(admin_user)
    fresh = await _task(client, headers, title="Deleted today")
    stale = await _task(client, headers, title="Deleted long ago")
    await client.delete(f"/api/v1/tasks/{fresh['id']}", headers=headers)
    await client.delete(f"/api/v1/tasks/{stale['id']}", headers=headers)

    row = (await db.exec(
        select(DeletedRow).where(DeletedRow.original_id == stale["id"])
    )).one()
    row.deleted_at = datetime.utcnow() - timedelta(days=trash.RETENTION_DAYS + 1)
    db.add(row)
    await db.commit()

    async with db.__class__(bind=db.bind) as s:  # a fresh session for the service call
        removed = await trash.purge_expired(s)
        await s.commit()
    assert removed >= 1

    left = (await client.get("/api/v1/trash", headers=headers)).json()
    assert any(t["original_id"] == fresh["id"] for t in left)
    assert all(t["original_id"] != stale["id"] for t in left)
