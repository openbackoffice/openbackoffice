"""CRM-FU-1 — tick a contact's follow-up off from its history.

The follow-up is a real task pointing back at its note (Session 10, D37). The
tick completes that task and leaves the note alone; a done follow-up stays
visible on the note (the operator, 2026-12-05). A second click reopens it.

The same commit closed a gap the history routes had since Session 12: they
checked that the contact existed but not that the caller holds its company.
"""
import uuid

from httpx import AsyncClient

from app.models.task import Task
from app.models.user import User
from tests.conftest import auth_headers, create_user_with_modules


async def _person_with_follow_up(client: AsyncClient, headers: dict, due: str = "2026-12-10"):
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Tick", "last_name": f"FollowUp-{uuid.uuid4().hex[:6]}",
    })
    assert p.status_code == 201, p.text
    person = p.json()
    n = await client.post(f"/api/v1/persons/{person['id']}/notes", headers=headers, json={
        "content": "Send the spring quote.", "follow_up_date": due,
    })
    assert n.status_code == 201, n.text
    return person, n.json()


async def _tasks_of_note(client: AsyncClient, headers: dict, note_id: int) -> list[dict]:
    # The plain task feed returns completed rows too (tasks.py, list_tasks).
    r = await client.get("/api/v1/tasks", headers=headers)
    assert r.status_code == 200, r.text
    return [t for t in r.json() if t["crm_note_id"] == note_id]


async def _entry(client: AsyncClient, headers: dict, kind: str, target_id: int, note_id: int) -> dict:
    h = await client.get(f"/api/v1/{kind}/{target_id}/history", headers=headers)
    assert h.status_code == 200, h.text
    return next(e for e in h.json()["entries"] if e["id"] == note_id)


async def test_tick_completes_the_task_and_keeps_the_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    pid, nid = person["id"], note["id"]

    r = await client.put(f"/api/v1/persons/{pid}/notes/{nid}/follow-up", headers=headers, json={"done": True})
    assert r.status_code == 200, r.text
    out = r.json()
    # The note is untouched, only its follow-up changed state.
    assert out["id"] == nid
    assert out["content"] == "Send the spring quote."
    assert out["follow_up_date"] is None
    assert out["follow_up_done_due"] == "2026-12-10"
    assert out["follow_up_done_at"] is not None

    tasks = await _tasks_of_note(client, headers, nid)
    assert len(tasks) == 1
    assert tasks[0]["completed_at"] is not None

    # Still in the history, shown as done: a done tick never deletes the note.
    entry = await _entry(client, headers, "persons", pid, nid)
    assert entry["content"] == "Send the spring quote."
    assert entry["follow_up_done_due"] == "2026-12-10"
    assert entry["follow_up_date"] is None


async def test_second_tick_reopens(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers, due="2027-01-15")
    base = f"/api/v1/persons/{person['id']}/notes/{note['id']}/follow-up"
    assert (await client.put(base, headers=headers, json={"done": True})).status_code == 200

    r = await client.put(base, headers=headers, json={"done": False})
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_date"] == "2027-01-15"
    assert r.json()["follow_up_done_at"] is None
    tasks = await _tasks_of_note(client, headers, note["id"])
    assert len(tasks) == 1 and tasks[0]["completed_at"] is None


async def test_tick_is_idempotent(client: AsyncClient, admin_user: User):
    """A double click must not spawn, reopen or delete anything."""
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    base = f"/api/v1/persons/{person['id']}/notes/{note['id']}/follow-up"
    first = await client.put(base, headers=headers, json={"done": True})
    second = await client.put(base, headers=headers, json={"done": True})
    assert second.status_code == 200
    assert second.json()["follow_up_done_at"] == first.json()["follow_up_done_at"]
    assert len(await _tasks_of_note(client, headers, note["id"])) == 1

    # Reopening an already open follow-up is equally a no-op.
    await client.put(base, headers=headers, json={"done": False})
    again = await client.put(base, headers=headers, json={"done": False})
    assert again.status_code == 200 and again.json()["follow_up_date"] is not None
    assert len(await _tasks_of_note(client, headers, note["id"])) == 1


async def test_note_without_follow_up_is_404(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={"first_name": "No", "last_name": "FollowUp"})
    pid = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{pid}/notes", headers=headers, json={"content": "Just a note."})
    r = await client.put(f"/api/v1/persons/{pid}/notes/{n.json()['id']}/follow-up", headers=headers,
                         json={"done": True})
    assert r.status_code == 404
    # ... and the note is still there.
    assert (await _entry(client, headers, "persons", pid, n.json()["id"]))["content"] == "Just a note."


async def test_rejects_unknown_field(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    r = await client.put(f"/api/v1/persons/{person['id']}/notes/{note['id']}/follow-up", headers=headers,
                         json={"done": True, "delete": True})
    assert r.status_code == 422


async def test_wrong_contact_is_404(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    other = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Other", "last_name": "One"})
    r = await client.put(f"/api/v1/persons/{other.json()['id']}/notes/{note['id']}/follow-up",
                         headers=headers, json={"done": True})
    assert r.status_code == 404
    assert (await _tasks_of_note(client, headers, note["id"]))[0]["completed_at"] is None


async def test_company_tick(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    c = await client.post("/api/v1/companies", headers=headers, json={"name": f"Tick Co {uuid.uuid4().hex[:6]}"})
    cid = c.json()["id"]
    n = await client.post(f"/api/v1/companies/{cid}/notes", headers=headers, json={
        "content": "Renew the lease.", "follow_up_date": "2026-12-20",
    })
    nid = n.json()["id"]
    r = await client.put(f"/api/v1/companies/{cid}/notes/{nid}/follow-up", headers=headers, json={"done": True})
    assert r.status_code == 200, r.text
    entry = await _entry(client, headers, "companies", cid, nid)
    assert entry["content"] == "Renew the lease."
    assert entry["follow_up_done_due"] == "2026-12-20"


async def test_done_in_tasks_area_shows_as_done_here(client: AsyncClient, admin_user: User):
    """Retroactive: follow-ups ticked off in the tasks area before CRM-FU-1
    kept their back-reference, so they show as done too."""
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    task = (await _tasks_of_note(client, headers, note["id"]))[0]
    r = await client.put(f"/api/v1/tasks/{task['id']}", headers=headers, json={"stage": "done"})
    assert r.status_code == 200, r.text
    entry = await _entry(client, headers, "persons", person["id"], note["id"])
    assert entry["follow_up_date"] is None
    assert entry["follow_up_done_due"] == "2026-12-10"


async def test_bot_style_follow_up_ticks_the_same(client: AsyncClient, admin_user: User, session_factory):
    """BOT-1c/1f link their tasks with the same `crm_note_id`, and the operator
    decided they get the same tick: no special path, so a task built the way
    bot_drafts.py builds it behaves like any other."""
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Bot", "last_name": "Draft"})
    person = p.json()
    n = await client.post(f"/api/v1/persons/{person['id']}/notes", headers=headers,
                          json={"content": "Draft sent via messenger."})
    nid = n.json()["id"]
    from datetime import datetime
    async with session_factory() as s:
        s.add(Task(tenant_id=person["tenant_id"], owner_user_id=admin_user.id, title="Follow up: Bot Draft",
                   due_date=datetime(2026, 12, 12, 9, 0), visibility="company",
                   contact_id=person["id"], contact_type="person", crm_note_id=nid))
        await s.commit()
    r = await client.put(f"/api/v1/persons/{person['id']}/notes/{nid}/follow-up", headers=headers,
                         json={"done": True})
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_done_due"] == "2026-12-12"


async def test_editing_a_done_note_leaves_the_done_follow_up_alone(client: AsyncClient, admin_user: User):
    """The edit form sends `follow_up_date: null` for a note whose follow-up is
    done (the field is empty). That must not reopen, delete or duplicate it."""
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    base = f"/api/v1/persons/{person['id']}/notes/{note['id']}"
    await client.put(f"{base}/follow-up", headers=headers, json={"done": True})
    r = await client.put(base, headers=headers, json={"content": "Quote sent.", "follow_up_date": None,
                                                     "document_url": None})
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_done_due"] == "2026-12-10"
    tasks = await _tasks_of_note(client, headers, note["id"])
    assert len(tasks) == 1 and tasks[0]["completed_at"] is not None


# ── Rights: tenant isolation and module level ────────────────────

async def test_foreign_company_cannot_touch_history(client: AsyncClient, admin_user: User, tenants):
    """A user who holds only the OTHER company sees the contact's history as
    absent, and none of the writes land: not the tick, not edit, not delete."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    other_tenant = fern42 if person["tenant_id"] == umber.id else umber
    foreign = await create_user_with_modules(
        client, headers, other_tenant.id, f"crmfu-foreign-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "manage"}, tenant_ids=[other_tenant.id],
    )
    pid, nid = person["id"], note["id"]
    assert (await client.get(f"/api/v1/persons/{pid}/history", headers=foreign)).status_code == 404
    assert (await client.post(f"/api/v1/persons/{pid}/notes", headers=foreign,
                              json={"content": "x"})).status_code == 404
    assert (await client.put(f"/api/v1/persons/{pid}/notes/{nid}", headers=foreign,
                             json={"content": "x"})).status_code == 404
    assert (await client.put(f"/api/v1/persons/{pid}/notes/{nid}/follow-up", headers=foreign,
                             json={"done": True})).status_code == 404
    assert (await client.delete(f"/api/v1/persons/{pid}/notes/{nid}", headers=foreign)).status_code == 404

    # Nothing changed underneath.
    entry = await _entry(client, headers, "persons", pid, nid)
    assert entry["content"] == "Send the spring quote."
    assert entry["follow_up_date"] == "2026-12-10"


async def test_foreign_company_cannot_touch_company_history(client: AsyncClient, admin_user: User, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    c = await client.post("/api/v1/companies", headers=headers, json={"name": f"Iso Co {uuid.uuid4().hex[:6]}"})
    company = c.json()
    n = await client.post(f"/api/v1/companies/{company['id']}/notes", headers=headers,
                          json={"content": "Private matter.", "follow_up_date": "2026-12-11"})
    other_tenant = fern42 if company["tenant_id"] == umber.id else umber
    foreign = await create_user_with_modules(
        client, headers, other_tenant.id, f"crmfu-co-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "manage"}, tenant_ids=[other_tenant.id],
    )
    cid, nid = company["id"], n.json()["id"]
    assert (await client.get(f"/api/v1/companies/{cid}/history", headers=foreign)).status_code == 404
    assert (await client.put(f"/api/v1/companies/{cid}/notes/{nid}/follow-up", headers=foreign,
                             json={"done": True})).status_code == 404
    assert (await client.delete(f"/api/v1/companies/{cid}/notes/{nid}", headers=foreign)).status_code == 404
    assert (await _entry(client, headers, "companies", cid, nid))["follow_up_date"] == "2026-12-11"


async def test_same_company_user_may_tick(client: AsyncClient, admin_user: User):
    """the operator’s pick: anyone with contacts write on the contact's company, not
    only the task's owner (the tasks area is stricter, on purpose)."""
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    colleague = await create_user_with_modules(
        client, headers, person["tenant_id"], f"crmfu-mate-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "manage"}, tenant_ids=[person["tenant_id"]],
    )
    r = await client.put(f"/api/v1/persons/{person['id']}/notes/{note['id']}/follow-up",
                         headers=colleague, json={"done": True})
    assert r.status_code == 200, r.text


async def test_read_only_contacts_cannot_tick(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person, note = await _person_with_follow_up(client, headers)
    viewer = await create_user_with_modules(
        client, headers, person["tenant_id"], f"crmfu-view-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "view"}, tenant_ids=[person["tenant_id"]],
    )
    assert (await client.get(f"/api/v1/persons/{person['id']}/history", headers=viewer)).status_code == 200
    r = await client.put(f"/api/v1/persons/{person['id']}/notes/{note['id']}/follow-up",
                         headers=viewer, json={"done": True})
    assert r.status_code == 403
    assert (await _tasks_of_note(client, headers, note["id"]))[0]["completed_at"] is None
