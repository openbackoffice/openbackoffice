"""Personnel documents as OneDrive links (Session 4e) — the upload's successor.

The upload path keeps its own tests in test_staff.py; these cover the link variant
and the seams between the two (download, delete, employee cascade).
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


async def _employee(client: AsyncClient, headers: dict) -> dict:
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Doc", "last_name": "Linker",
        "employment_type": "permanent", "hire_date": "2024-01-01",
    })
    assert r.status_code == 201, r.text
    return r.json()


def _link_payload(**overrides) -> dict:
    payload = {
        "doc_type": "id_copy",
        "external_url": "https://1drv.ms/b/s!fake-share-id/id-copy.pdf",
        "filename": "id-copy.pdf",
    }
    payload.update(overrides)
    return payload


@pytest.mark.asyncio
async def test_link_document_roundtrip(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                          headers=headers, json=_link_payload(description="Certified copy"))
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["external_url"].startswith("https://")
    assert doc["filename"] == "id-copy.pdf"
    assert doc["mime_type"] is None and doc["size_bytes"] is None

    listed = (await client.get(f"/api/v1/staff/employees/{emp['id']}/documents", headers=headers)).json()
    assert [d["id"] for d in listed] == [doc["id"]]


@pytest.mark.asyncio
async def test_link_document_rejects_non_http_url(client: AsyncClient, admin_user: User):
    """javascript:/file: stored here would come back as a clickable surprise for all
    three users — same rule a pasted link has to obey."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    for bad in ("javascript:alert(1)", "file:///C:/secret.pdf", "onedrive.live.com/x"):
        r = await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                              headers=headers, json=_link_payload(external_url=bad))
        assert r.status_code == 400, bad


@pytest.mark.asyncio
async def test_link_document_rejects_unknown_doc_type(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                          headers=headers, json=_link_payload(doc_type="tax_return"))
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_download_route_refuses_link_documents(client: AsyncClient, admin_user: User):
    """There is nothing on this server to download — the client opens external_url."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    doc = (await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                             headers=headers, json=_link_payload())).json()
    r = await client.get(f"/api/v1/staff/documents/{doc['id']}/download", headers=headers)
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_link_document_delete_and_employee_cascade(client: AsyncClient, admin_user: User):
    """Deleting must not trip over the missing file — neither the single delete nor
    the delete-employee cascade."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    doc = (await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                             headers=headers, json=_link_payload())).json()
    assert (await client.delete(f"/api/v1/staff/documents/{doc['id']}", headers=headers)).status_code == 204

    # Cascade: employee with a remaining link doc is hard-deletable.
    await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                      headers=headers, json=_link_payload(filename="second.pdf"))
    assert (await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)).status_code == 204


@pytest.mark.asyncio
async def test_link_document_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/documents/link",
                          headers=auth_headers(fern42_user), json=_link_payload())
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_link_document_requires_auth(client: AsyncClient):
    r = await client.post("/api/v1/staff/employees/1/documents/link", json=_link_payload())
    assert r.status_code == 401
