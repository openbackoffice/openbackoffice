"""
Session 5 — properties: CRUD, cross-tenant visibility (CRM pattern, scope-sync
2026-07-20), badge filter, type suggestions, file upload/download, guarded
hard delete.

NOTE the deliberate inversion of the usual tenant-isolation test: rentals are
CROSS-tenant (like the CRM), so what gets asserted here is that a user of the
OTHER company sees and edits the property — the exact behaviour the class-4
staff tests forbid.
"""
from httpx import AsyncClient

from tests.conftest import auth_headers


async def make_property(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "name": overrides.pop("name", "Test Cottage"),
        "type": "house",
        "bedrooms": 2,
        "max_guests": 4,
        "electricity_price_per_kwh": "3.50",
    }
    payload.update(overrides)
    r = await client.post("/api/v1/properties", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def test_properties_require_auth(client: AsyncClient):
    r = await client.get("/api/v1/properties")
    assert r.status_code == 401


async def test_create_and_get_property(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    created = await make_property(client, headers, name="Main House")
    assert created["tenant_id"] == admin_user.default_tenant_id  # default badge
    assert created["bedrooms"] == 2
    assert created["is_active"] is True

    r = await client.get(f"/api/v1/properties/{created['id']}", headers=headers)
    assert r.status_code == 200
    assert r.json()["name"] == "Main House"
    assert r.json()["electricity_price_per_kwh"] == "3.5000"


async def test_create_with_explicit_tenant_badge(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)  # admin's active company is umber
    created = await make_property(
        client, headers, name="Fern42 Apartment", tenant_id=fern42.id, type="apartment"
    )
    assert created["tenant_id"] == fern42.id


async def test_cross_tenant_visibility_and_editability(
    client: AsyncClient, admin_user, fern42_user
):
    """The CRM pattern: the other company's user sees the property in the list,
    reads it by id (no 404 anti-enumeration) and may edit it."""
    umber_headers = auth_headers(admin_user)
    farm_headers = auth_headers(fern42_user)
    created = await make_property(client, umber_headers, name="Shared Visibility House")

    r = await client.get("/api/v1/properties", headers=farm_headers)
    assert r.status_code == 200
    assert any(p["id"] == created["id"] for p in r.json())

    r = await client.get(f"/api/v1/properties/{created['id']}", headers=farm_headers)
    assert r.status_code == 200

    r = await client.put(
        f"/api/v1/properties/{created['id']}", headers=farm_headers,
        json={"description": "edited across the company line"},
    )
    assert r.status_code == 200
    assert r.json()["description"] == "edited across the company line"


async def test_badge_filter_and_search(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    await make_property(client, headers, name="BadgeFilter Umber", tenant_id=umber.id)
    await make_property(client, headers, name="BadgeFilter Farm", tenant_id=fern42.id)

    r = await client.get(
        f"/api/v1/properties?tenant={fern42.id}&search=BadgeFilter", headers=headers
    )
    names = [p["name"] for p in r.json()]
    assert "BadgeFilter Farm" in names
    assert "BadgeFilter Umber" not in names


async def test_type_suggestions(client: AsyncClient, admin_user):
    r = await client.get("/api/v1/properties/types", headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert "house" in r.json() and "apartment" in r.json()


async def test_deactivate_property(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    created = await make_property(client, headers, name="Deactivate Me")
    r = await client.put(
        f"/api/v1/properties/{created['id']}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 200 and r.json()["is_active"] is False

    r = await client.get("/api/v1/properties?is_active=false", headers=headers)
    assert any(p["id"] == created["id"] for p in r.json())


async def test_delete_requires_admin(client: AsyncClient, admin_user, fern42_user):
    created = await make_property(client, auth_headers(admin_user), name="No Delete For Users")
    r = await client.delete(
        f"/api/v1/properties/{created['id']}", headers=auth_headers(fern42_user)
    )
    assert r.status_code == 403


async def test_delete_refuses_with_history_then_succeeds_clean(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    with_history = await make_property(client, headers, name="Has History")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": with_history["id"],
        "check_in": "2030-01-10", "check_out": "2030-01-12",
    })
    assert r.status_code == 201, r.text
    r = await client.delete(f"/api/v1/properties/{with_history['id']}", headers=headers)
    assert r.status_code == 409

    clean = await make_property(client, headers, name="Clean Delete")
    r = await client.delete(f"/api/v1/properties/{clean['id']}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/properties/{clean['id']}", headers=headers)
    assert r.status_code == 404


async def test_file_upload_download_delete(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="File Host")

    r = await client.post(
        f"/api/v1/properties/{prop['id']}/files", headers=headers,
        data={"kind": "plan"},
        files={"file": ("floorplan.pdf", b"fake-pdf-bytes", "application/pdf")},
    )
    assert r.status_code == 201, r.text
    file_id = r.json()["id"]
    assert r.json()["kind"] == "plan"
    assert r.json()["filename"] == "floorplan.pdf"

    r = await client.get(f"/api/v1/properties/{prop['id']}/files", headers=headers)
    assert any(f["id"] == file_id for f in r.json())

    r = await client.get(f"/api/v1/properties/files/{file_id}/download", headers=headers)
    assert r.status_code == 200
    assert r.content == b"fake-pdf-bytes"

    # Wrong MIME for the kind → 400 (a plan must be a PDF)
    r = await client.post(
        f"/api/v1/properties/{prop['id']}/files", headers=headers,
        data={"kind": "plan"},
        files={"file": ("plan.png", b"x", "image/png")},
    )
    assert r.status_code == 400
    # "image" was removed in the test round 2026-07-23 (#32) — photos live in
    # linked OneDrive folders now.
    r = await client.post(
        f"/api/v1/properties/{prop['id']}/files", headers=headers,
        data={"kind": "image"},
        files={"file": ("pool.png", b"x", "image/png")},
    )
    assert r.status_code == 400

    r = await client.delete(f"/api/v1/properties/files/{file_id}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/properties/files/{file_id}/download", headers=headers)
    assert r.status_code == 404


async def test_google_maps_url_roundtrip(client: AsyncClient, admin_user):
    """Finetuning round 1: one pasted maps link instead of lat/lon fields."""
    headers = auth_headers(admin_user)
    prop = await make_property(
        client, headers, name="Maps Link House",
        google_maps_url="https://maps.app.goo.gl/abc123",
    )
    assert prop["google_maps_url"] == "https://maps.app.goo.gl/abc123"
    r = await client.put(f"/api/v1/properties/{prop['id']}", headers=headers,
                         json={"google_maps_url": "https://maps.app.goo.gl/xyz789"})
    assert r.json()["google_maps_url"] == "https://maps.app.goo.gl/xyz789"


async def test_property_links_crud(client: AsyncClient, admin_user):
    """Named external links (OneDrive folders) — plain CRUD, all users."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Linked House")

    r = await client.post(f"/api/v1/properties/{prop['id']}/links", headers=headers,
                          json={"label": "Photos folder",
                                "url": "https://1drv.ms/f/s!fake-folder"})
    assert r.status_code == 201, r.text
    link = r.json()
    assert link["label"] == "Photos folder"

    r = await client.get(f"/api/v1/properties/{prop['id']}/links", headers=headers)
    assert [l["id"] for l in r.json()] == [link["id"]]

    r = await client.patch(f"/api/v1/properties/links/{link['id']}", headers=headers,
                           json={"label": "Media folder"})
    assert r.json()["label"] == "Media folder"
    assert r.json()["url"] == "https://1drv.ms/f/s!fake-folder"

    r = await client.delete(f"/api/v1/properties/links/{link['id']}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/properties/{prop['id']}/links", headers=headers)
    assert r.json() == []

    # Unknown property → 404 (existence check only, cross-tenant module)
    r = await client.get("/api/v1/properties/999999/links", headers=headers)
    assert r.status_code == 404
