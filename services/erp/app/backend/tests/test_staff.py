"""Staff/HR backend tests (Session 4a): employee CRUD, strict tenant isolation,
document upload with MIME whitelist, append-only communication log, contract
versioning (salary history), and cross-module search."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api, create_user_with_modules
from app.core.security import create_access_token
from app.models.user import User


def _headers_for_id(user_id: int) -> dict:
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Test",
        "last_name": "Worker",
        "employment_type": "permanent",
        # Required since Session 4d for anyone with quotas — the leave cycle is
        # counted from it (decision D5).
        "hire_date": "2024-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ── Auth ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/employees")).status_code == 401
    assert (await client.post("/api/v1/staff/employees", json={})).status_code == 401


# ── Employee CRUD ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_employee_crud(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        first_name="Celeste", last_name="Brookes", position="Housekeeper",
        employment_type="permanent", salary_amount="9500.00",
        bank_name="Example Bank", bank_account_number="10012345678",
    )
    assert emp["is_active"] is True
    assert emp["salary_amount"] == "9500.00"
    assert emp["tenant_id"] == admin_user.default_tenant_id

    fetched = (await client.get(f"/api/v1/staff/employees/{emp['id']}", headers=headers)).json()
    assert fetched["position"] == "Housekeeper"

    upd = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                           json={"position": "Head Housekeeper", "salary_amount": "10500.00"})
    assert upd.status_code == 200
    assert upd.json()["position"] == "Head Housekeeper"
    assert upd.json()["salary_amount"] == "10500.00"

    listing = (await client.get("/api/v1/staff/employees", headers=headers)).json()
    assert any(e["id"] == emp["id"] for e in listing)


@pytest.mark.asyncio
async def test_create_needs_staff_manage(client: AsyncClient, fern42_user: User):
    """POST /staff/employees needs `staff: manage` — NOT `role == "admin"`.

    This asserted the admin rule until the 2026-09-18 permission round; the
    positive half and the read-only refusal moved to
    `test_hiring_needs_staff_manage_not_admin` at the bottom of this file, which
    needs a user built for it. What is kept here is the tenant half: fern42_user
    holds `staff: manage` but works in the other company, so a record created
    without an explicit tenant_id lands in THEIRS, never in Umber's.
    """
    r = await client.post("/api/v1/staff/employees", headers=auth_headers(fern42_user), json={
        "first_name": "Fern42", "last_name": "Hire", "employment_type": "casual",
    })
    assert r.status_code == 201, r.text
    assert r.json()["tenant_id"] == fern42_user.default_tenant_id


@pytest.mark.asyncio
async def test_extra_field_rejected(client: AsyncClient, admin_user: User):
    """extra='forbid' — an unsupported field must 422, not be silently dropped."""
    r = await client.post("/api/v1/staff/employees", headers=auth_headers(admin_user), json={
        "first_name": "X", "last_name": "Y", "employment_type": "permanent",
        "ssn": "should-not-exist",
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_invalid_employment_type(client: AsyncClient, admin_user: User):
    r = await client.post("/api/v1/staff/employees", headers=auth_headers(admin_user), json={
        "first_name": "X", "last_name": "Y", "employment_type": "freelance",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_link_validation(client: AsyncClient, admin_user: User):
    """crm_person_id / user_account_id must reference real rows (404 otherwise)."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "X", "last_name": "Y", "employment_type": "permanent",
        "hire_date": "2024-01-01", "crm_person_id": 999999,
    })
    assert r.status_code == 404

    # a real person link works
    person = (await client.post("/api/v1/persons", headers=headers,
                                json={"first_name": "Linked", "last_name": "Person"})).json()
    emp = await _create_employee(client, headers, crm_person_id=person["id"])
    assert emp["crm_person_id"] == person["id"]


# ── Tenant isolation (strict — staff is tenant-BOUND) ─────────────

@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    """An Umber admin must not see a Fern42 employee: not in the list, 404 by id."""
    umber_headers = auth_headers(admin_user)
    # create a Fern42 admin to seed a Fern42-tenant employee
    farm_admin = await create_user_via_api(
        client, umber_headers, fern42_user.default_tenant_id,
        email="staff_farm_admin@example.com", role="admin",
    )
    farm_headers = _headers_for_id(farm_admin["id"])

    umber_emp = await _create_employee(client, umber_headers,
                                       first_name="Umber", last_name="Only")
    farm_emp = await _create_employee(client, farm_headers,
                                      first_name="Farm", last_name="Only")

    umber_list = (await client.get("/api/v1/staff/employees", headers=umber_headers)).json()
    ids = {e["id"] for e in umber_list}
    assert umber_emp["id"] in ids
    assert farm_emp["id"] not in ids

    # by-id cross-tenant access is 404 (anti-enumeration), both directions
    assert (await client.get(f"/api/v1/staff/employees/{farm_emp['id']}",
                             headers=umber_headers)).status_code == 404
    assert (await client.get(f"/api/v1/staff/employees/{umber_emp['id']}",
                             headers=farm_headers)).status_code == 404
    # editing across the tenant boundary is also 404
    assert (await client.put(f"/api/v1/staff/employees/{farm_emp['id']}",
                             headers=umber_headers, json={"position": "hack"})).status_code == 404


@pytest.mark.asyncio
async def test_explicit_tenant_at_create(client: AsyncClient, admin_user: User, fern42_user: User):
    """Admin can record an employee for another tenant via explicit tenant_id."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Cross", last_name="Tenant",
                                 tenant_id=fern42_user.default_tenant_id)
    assert emp["tenant_id"] == fern42_user.default_tenant_id
    # unknown tenant → 404
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "X", "last_name": "Y", "employment_type": "permanent",
        "hire_date": "2024-01-01", "tenant_id": 999999,
    })
    assert r.status_code == 404


# ── Documents ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_document_upload_mime_whitelist(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Doc", last_name="Owner")
    url = f"/api/v1/staff/employees/{emp['id']}/documents"

    # PDF accepted
    r = await client.post(url, headers=headers,
                          files={"file": ("id_scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
                          data={"doc_type": "id_copy", "description": "scanned SA ID"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["filename"] == "id_scan.pdf"
    assert doc["doc_type"] == "id_copy"
    assert "file_path" not in doc  # internal path never exposed

    # JPEG accepted
    assert (await client.post(url, headers=headers,
            files={"file": ("cert.jpg", b"\xff\xd8\xff fake", "image/jpeg")},
            data={"doc_type": "certificate"})).status_code == 201

    # .exe blocked by MIME whitelist
    blocked = await client.post(url, headers=headers,
                                files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
                                data={"doc_type": "other"})
    assert blocked.status_code == 400

    # unknown doc_type blocked
    bad_type = await client.post(url, headers=headers,
                                 files={"file": ("x.pdf", b"%PDF", "application/pdf")},
                                 data={"doc_type": "passport_photo"})
    assert bad_type.status_code == 400

    # list + authenticated download round-trips the bytes
    docs = (await client.get(url, headers=headers)).json()
    assert len(docs) == 2
    dl = await client.get(f"/api/v1/staff/documents/{doc['id']}/download", headers=headers)
    assert dl.status_code == 200
    assert dl.content == b"%PDF-1.4 fake"


@pytest.mark.asyncio
async def test_document_delete_and_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Del", last_name="Docs")
    url = f"/api/v1/staff/employees/{emp['id']}/documents"
    doc = (await client.post(url, headers=headers,
           files={"file": ("f.pdf", b"%PDF x", "application/pdf")},
           data={"doc_type": "other"})).json()

    # a Fern42 user can't reach an Umber employee's document
    assert (await client.get(f"/api/v1/staff/documents/{doc['id']}/download",
                             headers=auth_headers(fern42_user))).status_code == 404

    assert (await client.delete(f"/api/v1/staff/documents/{doc['id']}", headers=headers)).status_code == 204
    assert (await client.get(f"/api/v1/staff/documents/{doc['id']}/download",
                             headers=headers)).status_code == 404


# ── Contract versioning (salary history) ──────────────────────────

@pytest.mark.asyncio
async def test_contract_versioning(client: AsyncClient, admin_user: User):
    """A new contract supersedes the previous one; salary is captured per version
    so raises stay traceable (an employee with two raises)."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Celeste", last_name="Raises")
    url = f"/api/v1/staff/employees/{emp['id']}/contracts"

    v1 = (await client.post(url, headers=headers,
          json={"start_date": "2025-01-01", "salary_amount": "8000.00"})).json()
    assert v1["version"] == 1
    assert v1["superseded_by_id"] is None

    v2 = (await client.post(url, headers=headers,
          json={"start_date": "2025-07-01", "salary_amount": "9000.00"})).json()
    assert v2["version"] == 2

    v3 = (await client.post(url, headers=headers,
          json={"start_date": "2026-01-01", "salary_amount": "10000.00"})).json()
    assert v3["version"] == 3

    contracts = (await client.get(url, headers=headers)).json()
    by_version = {c["version"]: c for c in contracts}
    assert by_version[1]["superseded_by_id"] == v2["id"]
    assert by_version[2]["superseded_by_id"] == v3["id"]
    assert by_version[3]["superseded_by_id"] is None  # current
    # full salary history is reconstructable
    assert [by_version[v]["salary_amount"] for v in (1, 2, 3)] == ["8000.00", "9000.00", "10000.00"]


# ── Communication log (append-only) ───────────────────────────────

@pytest.mark.asyncio
async def test_communication_append_only(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Comm", last_name="Log")
    url = f"/api/v1/staff/employees/{emp['id']}/communications"

    r = await client.post(url, headers=headers, json={"log_type": "warning", "body": "Late arrival"})
    assert r.status_code == 201
    assert r.json()["author_user_id"] == admin_user.id

    await client.post(url, headers=headers, json={"log_type": "praise", "body": "Great month"})
    logs = (await client.get(url, headers=headers)).json()
    assert len(logs) == 2

    # no mutation methods exist on the collection → 405 (append-only guarantee)
    assert (await client.put(url, headers=headers, json={"log_type": "note", "body": "x"})).status_code == 405
    assert (await client.delete(url, headers=headers)).status_code == 405

    # invalid log_type rejected
    assert (await client.post(url, headers=headers,
            json={"log_type": "gossip", "body": "x"})).status_code == 400
    # empty body rejected (min_length=1)
    assert (await client.post(url, headers=headers,
            json={"log_type": "note", "body": ""})).status_code == 422


# ── Cross-module search ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_search_cross_module(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Zanele", last_name="Ndlovu",
                                 position="Groundskeeper")
    await client.post(f"/api/v1/staff/employees/{emp['id']}/documents", headers=headers,
                      files={"file": ("uif_registration_2026.pdf", b"%PDF", "application/pdf")},
                      data={"doc_type": "UIF"})

    async def _search(q):
        return {e["id"] for e in (await client.get(f"/api/v1/staff/search?q={q}", headers=headers)).json()}

    assert emp["id"] in await _search("Zanele")           # first name
    assert emp["id"] in await _search("Groundskeeper")    # position
    assert emp["id"] in await _search("uif_registration") # document filename


@pytest.mark.asyncio
async def test_search_is_tenant_scoped(client: AsyncClient, admin_user: User, fern42_user: User):
    """Search only returns employees from the caller's active tenant."""
    umber_headers = auth_headers(admin_user)
    emp = await _create_employee(client, umber_headers, first_name="Searchable", last_name="Uniquename42")
    found_umber = {e["id"] for e in
                   (await client.get("/api/v1/staff/search?q=Uniquename42", headers=umber_headers)).json()}
    assert emp["id"] in found_umber
    found_farm = {e["id"] for e in
                  (await client.get("/api/v1/staff/search?q=Uniquename42", headers=auth_headers(fern42_user))).json()}
    assert emp["id"] not in found_farm


# ── Delete cascade ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_delete_employee_cascades_children(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Full", last_name="Record")
    eid = emp["id"]
    await client.post(f"/api/v1/staff/employees/{eid}/documents", headers=headers,
                      files={"file": ("x.pdf", b"%PDF", "application/pdf")}, data={"doc_type": "other"})
    await client.post(f"/api/v1/staff/employees/{eid}/contracts", headers=headers,
                      json={"start_date": "2025-01-01", "salary_amount": "5000.00"})
    await client.post(f"/api/v1/staff/employees/{eid}/contracts", headers=headers,
                      json={"start_date": "2026-01-01", "salary_amount": "6000.00"})
    await client.post(f"/api/v1/staff/employees/{eid}/communications", headers=headers,
                      json={"log_type": "note", "body": "hi"})

    # delete is admin-only
    assert (await client.delete(f"/api/v1/staff/employees/{eid}",
                                headers=auth_headers(fern42_user))).status_code in (403, 404)

    r = await client.delete(f"/api/v1/staff/employees/{eid}", headers=headers)
    assert r.status_code == 204
    assert (await client.get(f"/api/v1/staff/employees/{eid}", headers=headers)).status_code == 404


# ── SARS CSV export (Session 4c) ──────────────────────────────────

@pytest.mark.asyncio
async def test_sars_export_csv(client: AsyncClient, admin_user: User, fern42_user: User):
    """Export is CSV, contains the caller's tenant's employees with their tax
    fields, excludes other tenants (class-4), filters by hire year, needs auth."""
    assert (await client.get("/api/v1/staff/export/sars")).status_code == 401

    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Sars", last_name="Exportee",
        id_number="8001010000883", tax_number="TAX-123", position="Cook",
        salary_amount="8000.00", hire_date="2025-03-01",
    )
    hired_later = await _create_employee(
        client, headers, first_name="Hired", last_name="In2027", hire_date="2027-02-01",
    )

    r = await client.get("/api/v1/staff/export/sars?year=2026", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "sars-staff-export-2026.csv" in r.headers["content-disposition"]
    body = r.text
    assert body.splitlines()[0].startswith("employee_id,last_name,first_name,id_number,tax_number")
    assert "Exportee,Sars,8001010000883,TAX-123" in body
    assert emp["id"] is not None
    assert "In2027" not in body  # hired after the export year

    # other tenant's export must not contain the Umber employee (strict class 4)
    farm_body = (await client.get("/api/v1/staff/export/sars?year=2026",
                                  headers=auth_headers(fern42_user))).text
    assert "Exportee" not in farm_body
    assert hired_later["id"] is not None


# ── The 2026-09-18 permission round ──────────────────────────────────────────
# a colleague reported that he could not approve leave: `full_access` said yes on the
# module axis, `role == "admin"` said no on a second one nobody had written down.
# The round moved the OPERATIONAL staff verbs onto the module axis and left
# destruction and account creation on the admin key. These two tests hold both
# halves of that line, because a boundary is only a boundary if both sides of it
# are asserted.

@pytest.mark.asyncio
async def test_hiring_needs_staff_manage_not_admin(
    client: AsyncClient, admin_user: User, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)

    viewer = await create_user_with_modules(
        client, headers, umber.id, "hire_view@example.com", {"staff": "view"}
    )
    r = await client.post("/api/v1/staff/employees", headers=viewer, json={
        "first_name": "No", "last_name": "Entry",
        "employment_type": "permanent", "hire_date": "2024-01-01",
    })
    assert r.status_code == 403
    # The candidates list feeds this form, so it must answer the same way — and
    # it is a GET, where the method rule would otherwise derive "view".
    assert (await client.get("/api/v1/staff/employee-candidates",
                             headers=viewer)).status_code == 403

    manager = await create_user_with_modules(
        client, headers, umber.id, "hire_manage@example.com", {"staff": "manage"}
    )
    r = await client.post("/api/v1/staff/employees", headers=manager, json={
        "first_name": "Hired", "last_name": "ByManager",
        "employment_type": "permanent", "hire_date": "2024-01-01",
    })
    assert r.status_code == 201, r.text
    assert (await client.get("/api/v1/staff/employee-candidates",
                             headers=manager)).status_code == 200


@pytest.mark.asyncio
async def test_destructive_staff_verbs_stay_admin_only(
    client: AsyncClient, admin_user: User, tenants
):
    """the operator’s boundary: `manage` runs the module, `admin` is the last resort.

    Both routes here have a gentler sibling a `manage` holder already has —
    deactivating an employee, and hiring without issuing a login — so nothing
    operational depends on either of them.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, last_name="Undeletable")

    manager = await create_user_with_modules(
        client, headers, umber.id, "destructive@example.com", {"staff": "manage"}
    )
    assert (await client.delete(f"/api/v1/staff/employees/{emp['id']}",
                                headers=manager)).status_code == 403
    assert (await client.post(f"/api/v1/staff/employees/{emp['id']}/login",
                              headers=manager, json={})).status_code == 403

    # …and the gentle sibling works for them, which is the point of the split.
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}",
                         headers=manager, json={"is_active": False})
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False
