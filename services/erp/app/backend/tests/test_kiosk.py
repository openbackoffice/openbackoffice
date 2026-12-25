"""Kiosk inbox tests (Session 4b): the unauthenticated QR-form endpoint writes
into a review inbox (never into the leave workflow directly), with an opaque
receipt, strict validation, name-match suggestion, and tenant-scoped triage."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.core.security import create_access_token
from app.models.user import User


def _headers_for_id(user_id: int) -> dict:
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


@pytest.mark.asyncio
async def test_kiosk_submit_no_auth_opaque_receipt(client: AsyncClient):
    """The kiosk form needs no login, and the receipt reveals nothing — not
    even whether the typed name matched an employee (no staff enumeration)."""
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "Somebody Unknown", "request_kind": "leave", "note": "Two weeks in August?",
    })
    assert r.status_code == 201, r.text
    assert r.json() == {"received": True}


@pytest.mark.asyncio
async def test_kiosk_validations(client: AsyncClient):
    # unknown site slug in the QR URL
    r = await client.post("/api/v1/public/staff-inbox/not-a-site", json={
        "name": "Any Name", "request_kind": "leave",
    })
    assert r.status_code == 404
    # bad kind
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "Any Name", "request_kind": "vacation",
    })
    assert r.status_code == 400
    # extra field (extra='forbid') and oversized note
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "Any Name", "request_kind": "leave", "employee_id": 1,
    })
    assert r.status_code == 422
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "Any Name", "request_kind": "other", "note": "x" * 2001,
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_kiosk_name_match_and_triage(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Unique", "last_name": "Kioskname", "employment_type": "casual",
    })
    assert r.status_code == 201
    emp = r.json()

    # case/whitespace-insensitive single match -> suggested
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "  unique   KIOSKNAME ", "request_kind": "sick", "note": "Flu since Monday",
    })
    assert r.status_code == 201

    r = await client.get("/api/v1/staff/inbox?status=new", headers=headers)
    assert r.status_code == 200
    item = next(i for i in r.json() if i["note"] == "Flu since Monday")
    assert item["matched_employee_id"] == emp["id"]
    assert item["matched_employee_name"] == "Unique Kioskname"

    # triage: mark done -> resolver stamped
    r = await client.patch(f"/api/v1/staff/inbox/{item['id']}", headers=headers,
                           json={"status": "done"})
    assert r.status_code == 200
    body = r.json()
    assert body["resolved_by_user_id"] == admin_user.id
    assert body["resolved_at"] is not None

    # reopening clears the resolver stamp
    r = await client.patch(f"/api/v1/staff/inbox/{item['id']}", headers=headers,
                           json={"status": "in_progress"})
    assert r.json()["resolved_by_user_id"] is None


@pytest.mark.asyncio
async def test_kiosk_inbox_requires_auth_and_tenant_scope(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    assert (await client.get("/api/v1/staff/inbox")).status_code == 401

    umber_headers = auth_headers(admin_user)
    r = await client.post("/api/v1/public/staff-inbox/umber_works", json={
        "name": "Scope Probe", "request_kind": "other", "note": "umber-only item",
    })
    assert r.status_code == 201
    umber_items = (await client.get("/api/v1/staff/inbox", headers=umber_headers)).json()
    probe = next(i for i in umber_items if i["submitted_name"] == "Scope Probe")

    farm_admin = await create_user_via_api(
        client, umber_headers, fern42_user.default_tenant_id,
        email="kiosk_farm_admin@example.com", role="admin",
    )
    farm_headers = _headers_for_id(farm_admin["id"])
    farm_items = (await client.get("/api/v1/staff/inbox", headers=farm_headers)).json()
    assert all(i["id"] != probe["id"] for i in farm_items)
    # by-id access from the wrong tenant: 404
    r = await client.patch(f"/api/v1/staff/inbox/{probe['id']}", headers=farm_headers,
                           json={"status": "done"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_inbox_summary_counts_both_tenants(client: AsyncClient, admin_user: User, fern42_user: User):
    """D17 (2026-07-19) + D61 (2026-07-26): the notification badge reports per
    company for both tenants - the narrow second cross-tenant exception in staff.

    D61 widened what may cross that boundary from counts to counts plus the NAMES
    of the people waiting, because a bare number on the dashboard tile was not
    actionable. The line this test defends moved with it but did not disappear:
    the leave type, the dates and the note must still never leave the staff
    module, since that is the health information D17 was actually about. The
    exact-key assertion below is what stops the next convenient field from
    slipping in unnoticed."""
    headers = auth_headers(admin_user)

    # One pending approval in umber...
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Summary", "last_name": "Probe", "employment_type": "permanent",
        "hire_date": "2024-01-01",
    })
    assert r.status_code == 201, r.text
    emp = r.json()
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    types = {t["code"]: t for t in r.json()}
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-11-02", "end_date": "2026-11-03", "submit": True,
    })
    assert r.status_code == 201, r.text

    # ...and one new kiosk item in fern42 (public QR endpoint).
    r = await client.post("/api/v1/public/staff-inbox/fern42", json={
        "name": "Summary Kiosk Probe", "request_kind": "other",
    })
    assert r.status_code == 201

    # Any authenticated user (badge is for everyone), regardless of active tenant.
    r = await client.get("/api/v1/staff/inbox/summary", headers=auth_headers(fern42_user))
    assert r.status_code == 200, r.text
    by_name = {t["display_name"]: t for t in r.json()["tenants"]}
    assert set(by_name) == {"Umber Works (Pty) Ltd", "Fern42 (Pty) Ltd"}
    assert by_name["Umber Works (Pty) Ltd"]["pending_approvals"] >= 1
    assert by_name["Fern42 (Pty) Ltd"]["new_kiosk_items"] >= 1
    assert set(by_name["Fern42 (Pty) Ltd"].keys()) == {
        "tenant_id", "display_name", "pending_approvals", "new_kiosk_items", "people"
    }

    # The names are there, cross-tenant, and they are the right ones.
    umber_people = by_name["Umber Works (Pty) Ltd"]["people"]
    farm_people = by_name["Fern42 (Pty) Ltd"]["people"]
    assert any(p["name"] == "Summary Probe" and p["kind"] == "approval" for p in umber_people)
    assert any(p["name"] == "Summary Kiosk Probe" and p["kind"] == "kiosk" for p in farm_people)

    # And nothing else rides along: no leave type, no dates, no note.
    for person in umber_people + farm_people:
        assert set(person.keys()) == {"name", "kind", "employee_id", "tenant_id"}

    # Only PENDING rows are named. Approving the request must drop the person
    # from the tile, so it can never become a roster of the workforce.
    approvals = await client.get(
        f"/api/v1/leave/requests?employee_id={emp['id']}", headers=headers
    )
    pending_id = next(req["id"] for req in approvals.json() if req["status"] == "submitted")
    r = await client.post(f"/api/v1/leave/requests/{pending_id}/decide", headers=headers,
                          json={"decision": "approve"})
    assert r.status_code == 200, r.text
    after = await client.get("/api/v1/staff/inbox/summary", headers=auth_headers(fern42_user))
    umber_after = next(t for t in after.json()["tenants"] if t["display_name"].startswith("Umber"))
    assert not any(p["name"] == "Summary Probe" for p in umber_after["people"])
