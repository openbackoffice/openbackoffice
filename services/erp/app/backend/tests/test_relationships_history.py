"""Tests for Relationships and History/Notes endpoints."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


@pytest.fixture(scope="module")
def umber_headers(admin_user: User) -> dict:
    return auth_headers(admin_user)


# ── Relationships ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_relationship(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    # Create person + company in umber tenant
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Anna", "last_name": "Bergmann",
    })
    assert p.status_code == 201
    person_id = p.json()["id"]

    c = await client.post("/api/v1/companies", headers=headers, json={"name": "Bergmann GmbH"})
    assert c.status_code == 201
    company_id = c.json()["id"]

    r = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id,
        "role": "Director",
        "notes": "Founded 2020",
    })
    assert r.status_code == 201
    data = r.json()
    assert data["role"] == "Director"
    assert data["company_name"] == "Bergmann GmbH"
    return person_id, company_id, data["id"]


@pytest.mark.asyncio
async def test_list_person_relationships(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "List", "last_name": "RelTest",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "RelCo"})
    company_id = c.json()["id"]
    await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Employee",
    })
    r = await client.get(f"/api/v1/persons/{person_id}/relationships", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) >= 1
    assert r.json()[0]["role"] == "Employee"


@pytest.mark.asyncio
async def test_list_company_relationships(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "CompanyRel", "last_name": "Test",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "CompanyRelCo"})
    company_id = c.json()["id"]
    await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Supplier",
    })
    r = await client.get(f"/api/v1/companies/{company_id}/relationships", headers=headers)
    assert r.status_code == 200
    assert any(rel["person_first_name"] == "CompanyRel" for rel in r.json())


@pytest.mark.asyncio
async def test_delete_relationship(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Del", "last_name": "RelPerson",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "DelRelCo"})
    company_id = c.json()["id"]
    r = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Partner",
    })
    rel_id = r.json()["id"]
    d = await client.delete(f"/api/v1/relationships/{rel_id}", headers=headers)
    assert d.status_code == 204
    # Verify gone
    rels = await client.get(f"/api/v1/persons/{person_id}/relationships", headers=headers)
    assert not any(rel["id"] == rel_id for rel in rels.json())


@pytest.mark.asyncio
async def test_relationship_requires_auth(client: AsyncClient):
    r = await client.get("/api/v1/persons/1/relationships")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_relationship_duplicate_blocked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Dup", "last_name": "RelPerson",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "DupRelCo"})
    company_id = c.json()["id"]
    first = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Director",
    })
    assert first.status_code == 201
    dup = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Director",
    })
    assert dup.status_code == 409
    # A different role for the same person+company pair is still allowed
    other_role = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Shareholder",
    })
    assert other_role.status_code == 201


@pytest.mark.asyncio
async def test_relationship_duplicate_blocked_case_insensitive(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Case", "last_name": "RelPerson",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "CaseRelCo"})
    company_id = c.json()["id"]
    first = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Owner",
    })
    assert first.status_code == 201
    dup = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "owner",
    })
    assert dup.status_code == 409


@pytest.mark.asyncio
async def test_relationship_duplicate_blocked_null_role(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Null", "last_name": "RelPerson",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "NullRelCo"})
    company_id = c.json()["id"]
    first = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id,
    })
    assert first.status_code == 201
    dup = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id,
    })
    assert dup.status_code == 409


@pytest.mark.asyncio
async def test_relationship_update_into_duplicate_blocked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Update", "last_name": "RelPerson",
    })
    person_id = p.json()["id"]
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "UpdateRelCo"})
    company_id = c.json()["id"]
    await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Director",
    })
    second = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Employee",
    })
    second_id = second.json()["id"]
    # Renaming the second relationship's role to collide with the first must fail
    upd = await client.put(f"/api/v1/relationships/{second_id}", headers=headers, json={"role": "Director"})
    assert upd.status_code == 409


# ── History / Notes ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_add_and_list_person_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Note", "last_name": "Person",
    })
    person_id = p.json()["id"]

    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "First meeting went well.",
        "follow_up_date": "2026-07-15",
    })
    assert n.status_code == 201
    note = n.json()
    assert note["content"] == "First meeting went well."
    assert note["follow_up_date"] == "2026-07-15"
    assert note["entry_type"] == "note"
    assert note["author_name"] == "Test Admin"

    h = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    assert h.status_code == 200
    entries = h.json()["entries"]
    assert len(entries) >= 1
    assert entries[0]["content"] == "First meeting went well."


@pytest.mark.asyncio
async def test_add_company_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "NoteCompany"})
    company_id = c.json()["id"]

    n = await client.post(f"/api/v1/companies/{company_id}/notes", headers=headers, json={
        "content": "Quarterly review scheduled.",
    })
    assert n.status_code == 201
    h = await client.get(f"/api/v1/companies/{company_id}/history", headers=headers)
    assert h.json()["entries"][0]["content"] == "Quarterly review scheduled."


@pytest.mark.asyncio
async def test_delete_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Delete", "last_name": "NoteTest",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "To be deleted.",
    })
    note_id = n.json()["id"]
    d = await client.delete(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers)
    assert d.status_code == 204
    h = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    assert not any(e["id"] == note_id for e in h.json()["entries"])


@pytest.mark.asyncio
async def test_history_requires_auth(client: AsyncClient):
    r = await client.get("/api/v1/persons/1/history")
    assert r.status_code == 401


# ── Editing notes (FB1) ──────────────────────────────────────────
# The follow-up date is not a column — it is an open task pointing back at the
# note (Session 10, D37). So each of these asserts on the TASK as well as on the
# note, because that is where the state actually lives.

async def _open_follow_up_tasks(client: AsyncClient, headers: dict, note_id: int) -> list[dict]:
    r = await client.get("/api/v1/tasks", headers=headers)
    assert r.status_code == 200, r.text
    return [t for t in r.json() if t["crm_note_id"] == note_id and not t["completed_at"]]


@pytest.mark.asyncio
async def test_edit_note_content_and_follow_up(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Edit", "last_name": "NoteTest",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Original text.", "follow_up_date": "2026-08-10",
    })
    note_id = n.json()["id"]

    r = await client.put(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers, json={
        "content": "Corrected text.", "follow_up_date": "2026-09-01",
    })
    assert r.status_code == 200, r.text
    assert r.json()["content"] == "Corrected text."
    assert r.json()["follow_up_date"] == "2026-09-01"
    # Provenance survives an edit — that is the point of leaving them out of the schema.
    assert r.json()["author_name"] == "Test Admin"

    open_tasks = await _open_follow_up_tasks(client, headers, note_id)
    assert len(open_tasks) == 1
    assert open_tasks[0]["due_date"].startswith("2026-09-01")
    # The reminder must not go on quoting a sentence that no longer exists.
    assert open_tasks[0]["description"] == "Corrected text."


@pytest.mark.asyncio
async def test_edit_note_adds_follow_up_where_there_was_none(client: AsyncClient, admin_user: User):
    """The case from the operator’s go-live feedback: the date was only settable at
    creation time, so a note written without one could never get a reminder."""
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Late", "last_name": "FollowUp",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Call him back at some point.",
    })
    note_id = n.json()["id"]
    assert n.json()["follow_up_date"] is None

    r = await client.put(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers, json={
        "follow_up_date": "2026-08-20",
    })
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_date"] == "2026-08-20"
    assert r.json()["content"] == "Call him back at some point."  # untouched
    assert len(await _open_follow_up_tasks(client, headers, note_id)) == 1


@pytest.mark.asyncio
async def test_edit_note_clearing_follow_up_removes_the_task(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Clear", "last_name": "FollowUp",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Dealt with already.", "follow_up_date": "2026-08-10",
    })
    note_id = n.json()["id"]
    assert len(await _open_follow_up_tasks(client, headers, note_id)) == 1

    r = await client.put(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers, json={
        "follow_up_date": None,
    })
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_date"] is None
    assert await _open_follow_up_tasks(client, headers, note_id) == []


@pytest.mark.asyncio
async def test_edit_note_omitting_follow_up_leaves_it_alone(client: AsyncClient, admin_user: User):
    """`None` clears, ABSENT leaves alone. Deciding on the value instead of on
    model_fields_set would silently drop the reminder of anyone who edits only
    the text (D138's rule, one module over)."""
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Keep", "last_name": "FollowUp",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Typo here.", "follow_up_date": "2026-08-10",
    })
    note_id = n.json()["id"]

    r = await client.put(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers, json={
        "content": "Typo fixed.",
    })
    assert r.status_code == 200, r.text
    assert r.json()["follow_up_date"] == "2026-08-10"
    assert len(await _open_follow_up_tasks(client, headers, note_id)) == 1


@pytest.mark.asyncio
async def test_edit_company_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "EditNoteCo"})
    company_id = c.json()["id"]
    n = await client.post(f"/api/v1/companies/{company_id}/notes", headers=headers, json={
        "content": "Before.",
    })
    note_id = n.json()["id"]
    r = await client.put(f"/api/v1/companies/{company_id}/notes/{note_id}", headers=headers, json={
        "content": "After.", "document_url": "https://onedrive.live.com/x.pdf",
    })
    assert r.status_code == 200, r.text
    assert r.json()["content"] == "After."
    assert r.json()["document_url"] == "https://onedrive.live.com/x.pdf"


@pytest.mark.asyncio
async def test_edit_note_wrong_contact_is_404(client: AsyncClient, admin_user: User):
    """A note id alone must not be enough — it has to belong to the contact in
    the path, or the URL becomes a way to edit any note in the system."""
    headers = auth_headers(admin_user)
    a = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Owner", "last_name": "One",
    })
    b = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Other", "last_name": "Two",
    })
    n = await client.post(f"/api/v1/persons/{a.json()['id']}/notes", headers=headers, json={
        "content": "Belongs to A.",
    })
    r = await client.put(
        f"/api/v1/persons/{b.json()['id']}/notes/{n.json()['id']}",
        headers=headers, json={"content": "Hijacked."},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_edit_note_rejects_unknown_field(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Forbid", "last_name": "Extra",
    })
    person_id = p.json()["id"]
    n = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Text.",
    })
    r = await client.put(
        f"/api/v1/persons/{person_id}/notes/{n.json()['id']}",
        headers=headers, json={"content": "Text.", "author_name": "Someone Else"},
    )
    assert r.status_code == 422


# ── Regression: /persons/relationship-roles must not be shadowed ──
# Before the fix, persons.router was registered first, so the literal path
# was captured by GET /persons/{person_id} and failed int-parsing with 422.

@pytest.mark.asyncio
async def test_relationship_roles_endpoint_not_shadowed(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/persons/relationship-roles", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    roles = r.json()
    assert isinstance(roles, list)
    assert "Employee" in roles
    assert "Director" in roles


@pytest.mark.asyncio
async def test_note_with_document_url_roundtrip(client: AsyncClient, admin_user: User):
    """Notes can carry a source-document link (Optimierungsrunde CRM, 2026-07-10)."""
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Doc", "last_name": "Linker",
    })
    person_id = p.json()["id"]

    r = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Contract discussed, see scan",
        "document_url": "https://onedrive.live.com/some-contract.pdf",
    })
    assert r.status_code == 201, r.text
    assert r.json()["document_url"] == "https://onedrive.live.com/some-contract.pdf"

    history = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    entry = history.json()["entries"][0]
    assert entry["document_url"] == "https://onedrive.live.com/some-contract.pdf"
