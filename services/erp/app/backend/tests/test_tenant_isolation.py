"""
Tenant visibility tests.

Decision 2026-07-10 (Optimierungsrunde CRM, the operator’s Test-Protokoll): CRM is a
documented CROSS-TENANT module. Contacts are shared between Umber Works and
Fern42 — tenant_id is a visible badge on each contact, not a view filter.
Finance (invoices, incoming invoices, bank ledger) and Tasks stay strictly
tenant-filtered.

These tests verify the NEW intended behavior:
1. CRM lists show contacts of BOTH tenants to every user.
2. Cross-tenant detail GET works (no 404-anti-enumeration for CRM anymore).
3. tenant_id can be chosen explicitly at create time; unknown tenant -> 404.
4. Finance stays isolated (sample check on incoming invoices).
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers


@pytest.mark.asyncio
async def test_crm_persons_visible_across_tenants(client: AsyncClient, admin_user, fern42_user):
    umber_person = await client.post(
        "/api/v1/persons",
        json={"first_name": "UmberBadge", "last_name": "Person"},
        headers=auth_headers(admin_user),
    )
    assert umber_person.status_code == 201
    umber_person_id = umber_person.json()["id"]
    assert umber_person.json()["tenant_id"] == admin_user.default_tenant_id

    farm_person = await client.post(
        "/api/v1/persons",
        json={"first_name": "FarmBadge", "last_name": "Person"},
        headers=auth_headers(fern42_user),
    )
    assert farm_person.status_code == 201
    farm_person_id = farm_person.json()["id"]

    # BOTH users see BOTH persons — tenant_id is a badge, not a filter
    for user in (admin_user, fern42_user):
        listing = await client.get("/api/v1/persons", headers=auth_headers(user))
        ids = {p["id"] for p in listing.json()}
        assert umber_person_id in ids
        assert farm_person_id in ids

    # Cross-tenant detail GET works
    resp = await client.get(
        f"/api/v1/persons/{farm_person_id}", headers=auth_headers(admin_user)
    )
    assert resp.status_code == 200
    assert resp.json()["tenant_id"] == fern42_user.default_tenant_id


@pytest.mark.asyncio
async def test_crm_companies_visible_across_tenants(client: AsyncClient, admin_user, fern42_user):
    umber_co = await client.post(
        "/api/v1/companies",
        json={"name": "Umber Cross Visibility Co"},
        headers=auth_headers(admin_user),
    )
    assert umber_co.status_code == 201
    umber_co_id = umber_co.json()["id"]

    farm_co = await client.post(
        "/api/v1/companies",
        json={"name": "Farm Cross Visibility Co"},
        headers=auth_headers(fern42_user),
    )
    assert farm_co.status_code == 201
    farm_co_id = farm_co.json()["id"]

    for user in (admin_user, fern42_user):
        listing = await client.get("/api/v1/companies", headers=auth_headers(user))
        ids = {c["id"] for c in listing.json()}
        assert umber_co_id in ids
        assert farm_co_id in ids


@pytest.mark.asyncio
async def test_person_create_with_explicit_tenant(client: AsyncClient, admin_user, fern42_user, tenants):
    umber, fern42 = tenants
    # Admin (default tenant umber) explicitly files the contact under fern42
    r = await client.post(
        "/api/v1/persons",
        json={"first_name": "Explicit", "last_name": "TenantChoice", "tenant_id": fern42.id},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201
    assert r.json()["tenant_id"] == fern42.id

    # Unknown tenant -> 404
    r = await client.post(
        "/api/v1/persons",
        json={"first_name": "Bad", "last_name": "Tenant", "tenant_id": 999999},
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 404

    # Tenant reassignment via PUT
    person = await client.post(
        "/api/v1/persons",
        json={"first_name": "Move", "last_name": "Me"},
        headers=auth_headers(admin_user),
    )
    person_id = person.json()["id"]
    moved = await client.put(
        f"/api/v1/persons/{person_id}",
        json={"tenant_id": fern42.id},
        headers=auth_headers(admin_user),
    )
    assert moved.status_code == 200
    assert moved.json()["tenant_id"] == fern42.id


@pytest.mark.asyncio
async def test_finance_stays_tenant_isolated(client: AsyncClient, admin_user, fern42_user):
    """CRM went cross-tenant; finance documents stay tenant-BOUND but got an
    explicit cross-tenant view in the Finance/Invoicing round (2026-07-13):
    the default list is filtered to the active tenant, ?tenant=all is the
    explicit both-companies view, and detail GETs resolve regardless of the
    active tenant (the CRM Financial-Info links documents of both firms)."""
    r = await client.post(
        "/api/v1/incoming-invoices",
        headers=auth_headers(fern42_user),
        json={
            "counterparty_name": "Isolation Check Vendor",
            "amount": "42.00",
            "issue_date": "2026-07-01",
            "due_date": "2026-07-31",
        },
    )
    assert r.status_code == 201
    inv_id = r.json()["id"]

    # Umber user: not in the DEFAULT list; visible via explicit ?tenant=all
    listing = await client.get("/api/v1/incoming-invoices", headers=auth_headers(admin_user))
    assert inv_id not in {i["id"] for i in listing.json()}
    all_listing = await client.get(
        "/api/v1/incoming-invoices", params={"tenant": "all"}, headers=auth_headers(admin_user)
    )
    assert inv_id in {i["id"] for i in all_listing.json()}
    direct = await client.get(f"/api/v1/incoming-invoices/{inv_id}", headers=auth_headers(admin_user))
    assert direct.status_code == 200
