"""Tests for the admin-only tenants (Company Settings) endpoints."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


@pytest.fixture(scope="module")
def umber_headers(admin_user: User) -> dict:
    return auth_headers(admin_user)


@pytest.mark.asyncio
async def test_list_tenants_requires_admin(client: AsyncClient, fern42_user: User):
    r = await client.get("/api/v1/tenants", headers=auth_headers(fern42_user))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_list_tenants_as_admin(client: AsyncClient, umber_headers, tenants):
    umber, fern42 = tenants
    r = await client.get("/api/v1/tenants", headers=umber_headers)
    assert r.status_code == 200
    names = {t["name"] for t in r.json()}
    assert {"umber_works", "fern42"} <= names


@pytest.mark.asyncio
async def test_list_tenants_basic_available_to_any_authenticated_user(
    client: AsyncClient, fern42_user: User, tenants
):
    """The tenant switcher must work for non-admins too (scoping-decisions.md: all 3
    users see both tenants) — unlike the full admin listing, this is not admin-gated."""
    r = await client.get("/api/v1/tenants/basic", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    names = {t["name"] for t in r.json()}
    assert {"umber_works", "fern42"} <= names
    # No VAT/bank fields leaked through the lightweight shape
    assert "bank_account_number" not in r.json()[0]


@pytest.mark.asyncio
async def test_get_tenant(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    r = await client.get(f"/api/v1/tenants/{umber.id}", headers=umber_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "umber_works"
    # Test fixture tenants have no logo_path set — confirms the computed logo_url
    # field is present and degrades to None rather than erroring.
    assert body["logo_url"] is None


@pytest.mark.asyncio
async def test_get_tenant_not_found(client: AsyncClient, umber_headers):
    r = await client.get("/api/v1/tenants/999999", headers=umber_headers)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_update_tenant_requires_admin(client: AsyncClient, fern42_user: User, tenants):
    umber, _ = tenants
    r = await client.put(
        f"/api/v1/tenants/{umber.id}", headers=auth_headers(fern42_user),
        json={"late_payment_note": "hacked"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_update_tenant_fields(client: AsyncClient, umber_headers, tenants):
    _, fern42 = tenants
    r = await client.put(f"/api/v1/tenants/{fern42.id}", headers=umber_headers, json={
        "bank_account_number": "99 999 999 9",
        "late_payment_note": "Updated note for testing",
        "invoice_due_days": 14,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["bank_account_number"] == "99 999 999 9"
    assert body["late_payment_note"] == "Updated note for testing"
    assert body["invoice_due_days"] == 14

    # Persisted, not just echoed back
    refetch = await client.get(f"/api/v1/tenants/{fern42.id}", headers=umber_headers)
    assert refetch.json()["invoice_due_days"] == 14


@pytest.mark.asyncio
async def test_update_tenant_rejects_an_invalid_slug(client: AsyncClient, umber_headers, tenants):
    """`name` (the slug) is part of TenantUpdate since NI-2, editable only while
    nothing uses it (tests/test_ni2_tenant_setup.py). An unusable value must be
    rejected, never silently stored or ignored. Deliberately an INVALID slug:
    a valid one would really rename the shared fixture tenant whenever this
    file runs alone, before any other test has given it data."""
    umber, _ = tenants
    r = await client.put(f"/api/v1/tenants/{umber.id}", headers=umber_headers, json={
        "name": "Renamed Tenant!",
    })
    assert r.status_code == 400
