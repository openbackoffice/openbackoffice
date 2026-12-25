import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers


@pytest.mark.asyncio
async def test_list_tags_returns_english_tags(client: AsyncClient, admin_user):
    # Seed default tags first
    await client.post("/api/v1/tags/seed-defaults", headers=auth_headers(admin_user))
    resp = await client.get("/api/v1/tags", headers=auth_headers(admin_user))
    assert resp.status_code == 200
    names = {t["name"] for t in resp.json()}
    assert "Customer" in names
    assert "Supplier" in names
    assert "Private" in names
    # German names must NOT appear
    assert "Kunde" not in names
    assert "Lieferant" not in names
    assert "Privat" not in names


@pytest.mark.asyncio
async def test_create_person(client: AsyncClient, admin_user):
    resp = await client.post(
        "/api/v1/persons",
        json={"first_name": "Anna", "last_name": "Müller", "primary_email": "anna@example.com"},
        headers=auth_headers(admin_user),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["first_name"] == "Anna"
    assert body["last_name"] == "Müller"
    assert body["tenant_id"] == admin_user.default_tenant_id


@pytest.mark.asyncio
async def test_get_person(client: AsyncClient, admin_user):
    create = await client.post(
        "/api/v1/persons",
        json={"first_name": "Ben", "last_name": "Smith"},
        headers=auth_headers(admin_user),
    )
    person_id = create.json()["id"]

    resp = await client.get(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert resp.status_code == 200
    assert resp.json()["last_name"] == "Smith"


@pytest.mark.asyncio
async def test_update_person(client: AsyncClient, admin_user):
    create = await client.post(
        "/api/v1/persons",
        json={"first_name": "Carl", "last_name": "Old"},
        headers=auth_headers(admin_user),
    )
    person_id = create.json()["id"]

    resp = await client.put(
        f"/api/v1/persons/{person_id}",
        json={"last_name": "New"},
        headers=auth_headers(admin_user),
    )
    assert resp.status_code == 200
    assert resp.json()["last_name"] == "New"


@pytest.mark.asyncio
async def test_person_carries_profession_website_bank_and_folder(
    client: AsyncClient, admin_user
):
    """FB2 — the new columns on `persons` roundtrip through create/read/update.

    One test covers the whole set on purpose: profession, website, the five
    bank fields and the OneDrive folder are ALL of them optional strings that
    the model gained together, so a per-field test would just be seven copies
    of the same shape without catching anything the shape itself would not.
    A missing column would fail at create time (Pydantic `extra="forbid"`
    reaches through to the response) and a botched update would fail on the
    second assertion.
    """
    headers = auth_headers(admin_user)
    create = await client.post(
        "/api/v1/persons",
        json={
            "first_name": "Dennis",
            "last_name": "Bramble",
            "profession": "Landscape gardener",
            "website": "dennisbramble.example",
            "bank_name": "Example Bank",
            "bank_account_holder": "D Bramble",
            "bank_account_number": "1234567890",
            "bank_branch_code": "000101",
            "bank_swift_bic": "EXAMZAJJ",
            "onedrive_folder_url": "https://onedrive.live.com/…/Suppliers/Dennis",
        },
        headers=headers,
    )
    assert create.status_code == 201, create.text
    body = create.json()
    assert body["profession"] == "Landscape gardener"
    assert body["bank_account_number"] == "1234567890"
    assert body["onedrive_folder_url"].endswith("/Suppliers/Dennis")

    # `None` clears the bank; the profession stays unchanged because it is
    # ABSENT from the request rather than sent as null (D138's rule reaches
    # here too — the endpoint runs against `model_fields_set`).
    person_id = body["id"]
    r = await client.put(
        f"/api/v1/persons/{person_id}",
        headers=headers,
        json={"bank_account_number": None, "bank_swift_bic": None},
    )
    assert r.status_code == 200, r.text
    assert r.json()["bank_account_number"] is None
    assert r.json()["bank_swift_bic"] is None
    assert r.json()["profession"] == "Landscape gardener"
    assert r.json()["bank_name"] == "Example Bank"


@pytest.mark.asyncio
async def test_delete_person(client: AsyncClient, admin_user):
    create = await client.post(
        "/api/v1/persons",
        json={"first_name": "Delete", "last_name": "Me"},
        headers=auth_headers(admin_user),
    )
    person_id = create.json()["id"]

    del_resp = await client.delete(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert del_resp.status_code == 204

    get_resp = await client.get(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert get_resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_person_blocked_by_relationship(client: AsyncClient, admin_user):
    person = await client.post(
        "/api/v1/persons",
        json={"first_name": "Linked", "last_name": "Person"},
        headers=auth_headers(admin_user),
    )
    person_id = person.json()["id"]
    company = await client.post(
        "/api/v1/companies",
        json={"name": "Linked Co"},
        headers=auth_headers(admin_user),
    )
    company_id = company.json()["id"]
    await client.post(
        f"/api/v1/persons/{person_id}/relationships",
        json={"company_id": company_id, "role": "Employee"},
        headers=auth_headers(admin_user),
    )

    del_resp = await client.delete(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert del_resp.status_code == 409

    get_resp = await client.get(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert get_resp.status_code == 200


@pytest.mark.asyncio
async def test_create_company(client: AsyncClient, admin_user):
    resp = await client.post(
        "/api/v1/companies",
        json={"name": "Acme Corp", "industry": "Tech"},
        headers=auth_headers(admin_user),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Acme Corp"
    assert body["tenant_id"] == admin_user.default_tenant_id


@pytest.mark.asyncio
async def test_get_company(client: AsyncClient, admin_user):
    create = await client.post(
        "/api/v1/companies",
        json={"name": "Beta Ltd"},
        headers=auth_headers(admin_user),
    )
    company_id = create.json()["id"]

    resp = await client.get(f"/api/v1/companies/{company_id}", headers=auth_headers(admin_user))
    assert resp.status_code == 200
    assert resp.json()["name"] == "Beta Ltd"


@pytest.mark.asyncio
async def test_assign_tag_to_person(client: AsyncClient, admin_user):
    await client.post("/api/v1/tags/seed-defaults", headers=auth_headers(admin_user))

    person = await client.post(
        "/api/v1/persons",
        json={"first_name": "Tagged", "last_name": "Person"},
        headers=auth_headers(admin_user),
    )
    person_id = person.json()["id"]

    # Get Customer tag id
    tags = await client.get("/api/v1/tags", headers=auth_headers(admin_user))
    customer_tag = next(t for t in tags.json() if t["name"] == "Customer")
    tag_id = customer_tag["id"]

    resp = await client.post(
        f"/api/v1/persons/{person_id}/tags/{tag_id}",
        headers=auth_headers(admin_user),
    )
    assert resp.status_code == 201

    # Verify tag appears on person
    person_resp = await client.get(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    tag_names = [t["name"] for t in person_resp.json()["tags"]]
    assert "Customer" in tag_names


@pytest.mark.asyncio
async def test_search_persons(client: AsyncClient, admin_user):
    await client.post(
        "/api/v1/persons",
        json={"first_name": "Searchable", "last_name": "UniqueXYZ99"},
        headers=auth_headers(admin_user),
    )
    resp = await client.get(
        "/api/v1/persons?search=UniqueXYZ99",
        headers=auth_headers(admin_user),
    )
    assert resp.status_code == 200
    assert len(resp.json()) >= 1
    assert resp.json()[0]["last_name"] == "UniqueXYZ99"


@pytest.mark.asyncio
async def test_search_persons_by_first_and_last_name(client: AsyncClient, admin_user):
    """F77: "first last" found nobody, because no single column holds both.
    Every word must match some column; a word that matches nothing excludes."""
    h = auth_headers(admin_user)
    import uuid
    first = "Fen" + uuid.uuid4().hex[:8]  # the test database lives for the whole run
    await client.post("/api/v1/persons", json={"first_name": first, "last_name": "Quorvath"}, headers=h)
    await client.post("/api/v1/persons", json={"first_name": first, "last_name": "Otherby"}, headers=h)

    def names(r):
        return sorted(f"{p['first_name']} {p['last_name']}" for p in r.json())

    full = await client.get("/api/v1/persons", params={"search": f"{first} Quorvath"}, headers=h)
    assert names(full) == [f"{first} Quorvath"]
    reversed_ = await client.get("/api/v1/persons", params={"search": f"quorvath  {first.lower()}"}, headers=h)
    assert names(reversed_) == [f"{first} Quorvath"]
    only_first = await client.get("/api/v1/persons", params={"search": first}, headers=h)
    assert names(only_first) == [f"{first} Otherby", f"{first} Quorvath"]
    wrong = await client.get("/api/v1/persons", params={"search": f"{first} Nobodyhere"}, headers=h)
    assert names(wrong) == []


# ── Regression: tag error handling (Optimierungsrunde CRM) ────────

@pytest.mark.asyncio
async def test_create_duplicate_tag_conflict(client: AsyncClient, admin_user):
    """Duplicate tag name must 409, not 500 (unique constraint was uncaught)."""
    headers = auth_headers(admin_user)
    r1 = await client.post("/api/v1/tags", headers=headers, json={"name": "DupCheckTag"})
    assert r1.status_code == 201
    r2 = await client.post("/api/v1/tags", headers=headers, json={"name": "DupCheckTag"})
    assert r2.status_code == 409


@pytest.mark.asyncio
async def test_assign_nonexistent_tag_returns_404(client: AsyncClient, admin_user):
    """Assigning a tag_id that does not exist must 404, not 500 (FK violation)."""
    headers = auth_headers(admin_user)
    p = await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Tag", "last_name": "Ghost"},
    )
    person_id = p.json()["id"]
    r = await client.post(f"/api/v1/persons/{person_id}/tags/999999", headers=headers)
    assert r.status_code == 404

    c = await client.post("/api/v1/companies", headers=headers, json={"name": "Ghost Tag Ltd"})
    company_id = c.json()["id"]
    r = await client.post(f"/api/v1/companies/{company_id}/tags/999999", headers=headers)
    assert r.status_code == 404


# ── Optimierungsrunde CRM (2026-07-10): delete/deactivate + validation ──

@pytest.mark.asyncio
async def test_delete_person_requires_admin(client: AsyncClient, admin_user, fern42_user):
    """Hard delete is admin-only; regular users deactivate instead."""
    headers = auth_headers(admin_user)
    p = await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Admin", "last_name": "OnlyDelete"},
    )
    person_id = p.json()["id"]

    r = await client.delete(f"/api/v1/persons/{person_id}", headers=auth_headers(fern42_user))
    assert r.status_code == 403

    r = await client.delete(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 204


@pytest.mark.asyncio
async def test_delete_person_cleans_up_polymorphic_children(client: AsyncClient, admin_user):
    """Notes/tag assignments/KB links carry no FK — delete must not orphan them."""
    headers = auth_headers(admin_user)
    p = await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Cleanup", "last_name": "Candidate"},
    )
    person_id = p.json()["id"]
    note = await client.post(
        f"/api/v1/persons/{person_id}/notes", headers=headers, json={"content": "orphan check"}
    )
    assert note.status_code == 201
    link = await client.post("/api/v1/kb/links/manual", headers=headers, json={
        "target_type": "person", "target_id": person_id, "kb_path": "wiki/company/fern42.md",
    })
    assert link.status_code == 201

    r = await client.delete(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 204
    # Target gone -> its links/history must be gone too (404 via entity check)
    r = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    assert r.status_code == 404
    r = await client.get(
        f"/api/v1/kb/links?target_type=person&target_id={person_id}", headers=headers
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_delete_contact_with_a_follow_up(client: AsyncClient, admin_user):
    """A note with a follow-up must not block the hard delete (found Session 19).

    Session 10 (D37) turned follow-ups into real tasks pointing back at the note
    with a foreign key, but the delete endpoints still bulk-deleted the notes.
    The result was a 500, not even the 409 the endpoint intends: the bulk DELETE
    fires before the IntegrityError guard around commit(). Both sides get the
    same treatment as a single-note delete — open follow-ups die with the note,
    completed ones keep their history.
    """
    headers = auth_headers(admin_user)
    for kind, payload in [
        ("persons", {"first_name": "FollowUp", "last_name": "Person"}),
        ("companies", {"name": "FollowUp Company"}),
    ]:
        created = await client.post(f"/api/v1/{kind}", headers=headers, json=payload)
        assert created.status_code == 201, created.text
        target_id = created.json()["id"]
        note = await client.post(
            f"/api/v1/{kind}/{target_id}/notes",
            headers=headers,
            json={"content": "call back", "follow_up_date": "2026-09-30"},
        )
        assert note.status_code == 201
        assert note.json()["follow_up_date"] == "2026-09-30"  # the task exists

        r = await client.delete(f"/api/v1/{kind}/{target_id}", headers=headers)
        assert r.status_code == 204, r.text

    # The follow-up tasks went with their notes rather than surviving as orphans.
    tasks = await client.get("/api/v1/tasks", headers=headers)
    assert tasks.status_code == 200
    titles = [t["title"] for t in tasks.json()]
    assert "Follow up: FollowUp Person" not in titles
    assert "Follow up: FollowUp Company" not in titles


@pytest.mark.asyncio
async def test_deactivated_person_hidden_unless_included(client: AsyncClient, admin_user):
    """Deactivation (is_archived) hides a contact from the default list; the
    include_archived flag (used by 'Show deactivated' + search) brings it back."""
    headers = auth_headers(admin_user)
    p = await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Deactivated", "last_name": "Ghostwriter"},
    )
    person_id = p.json()["id"]
    r = await client.put(
        f"/api/v1/persons/{person_id}", headers=headers, json={"is_archived": True}
    )
    assert r.status_code == 200

    default_list = await client.get("/api/v1/persons", headers=headers)
    assert person_id not in {x["id"] for x in default_list.json()}

    with_archived = await client.get(
        "/api/v1/persons", headers=headers, params={"include_archived": "true"}
    )
    assert person_id in {x["id"] for x in with_archived.json()}

    search = await client.get(
        "/api/v1/persons",
        headers=headers,
        params={"search": "Ghostwriter", "include_archived": "true"},
    )
    assert person_id in {x["id"] for x in search.json()}


@pytest.mark.asyncio
async def test_empty_required_fields_rejected(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/persons", headers=headers, json={"first_name": "", "last_name": "X"}
    )
    assert r.status_code == 422
    r = await client.post("/api/v1/companies", headers=headers, json={"name": ""})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_company_person_count(client: AsyncClient, admin_user):
    """companies.persons was replaced by a lightweight person_count (2026-07-10)."""
    headers = auth_headers(admin_user)
    c = await client.post("/api/v1/companies", headers=headers, json={"name": "Count Me GmbH"})
    company_id = c.json()["id"]
    assert c.json()["person_count"] == 0

    p = await client.post(
        "/api/v1/persons", headers=headers, json={"first_name": "Solo", "last_name": "Counter"}
    )
    person_id = p.json()["id"]
    r = await client.post(
        f"/api/v1/persons/{person_id}/relationships",
        headers=headers,
        json={"company_id": company_id, "role": "Employee"},
    )
    assert r.status_code == 201

    detail = await client.get(f"/api/v1/companies/{company_id}", headers=headers)
    assert detail.json()["person_count"] == 1
    listing = await client.get("/api/v1/companies", headers=headers)
    row = next(x for x in listing.json() if x["id"] == company_id)
    assert row["person_count"] == 1
    assert "persons" not in row


# ── Address book for the mail composer (extra round, 2026-07-29) ─────

@pytest.mark.asyncio
async def test_address_book_matches_name_and_address(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Karla", "last_name": "Sampson",
        "primary_email": "karla@example.com", "secondary_email": "k.sampson@work.example",
    })
    await client.post("/api/v1/companies", headers=headers, json={
        "name": "Karla Holdings", "primary_email": "office@karla-holdings.example",
    })
    # A contact with no address at all must not be offered.
    await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Karla", "last_name": "Nomail",
    })

    r = await client.get("/api/v1/contacts/addresses?search=karla", headers=headers)
    assert r.status_code == 200
    found = {(s["kind"], s["email"]) for s in r.json()}
    # Both of the person's addresses — the composer picks an ADDRESS, not a contact.
    assert ("person", "karla@example.com") in found
    assert ("person", "k.sampson@work.example") in found
    assert ("company", "office@karla-holdings.example") in found
    assert all(s["email"] for s in r.json())
    assert all("Nomail" not in s["name"] for s in r.json())

    # Matching on the address itself, not just the name.
    by_addr = await client.get("/api/v1/contacts/addresses?search=k.sampson", headers=headers)
    assert [s["email"] for s in by_addr.json()] == ["karla@example.com", "k.sampson@work.example"]


@pytest.mark.asyncio
async def test_address_book_skips_deactivated_contacts(client: AsyncClient, admin_user):
    """Same rule as invoicing: not current enough to bill, not current enough to suggest."""
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Gone", "last_name": "Away", "primary_email": "gone@example.com",
    })
    await client.put(f"/api/v1/persons/{p.json()['id']}", headers=headers, json={"is_archived": True})
    r = await client.get("/api/v1/contacts/addresses?search=gone", headers=headers)
    assert r.json() == []
