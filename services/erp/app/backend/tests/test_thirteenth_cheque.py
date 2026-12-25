"""13th cheque December round (Session 4d, decision D2).

Split out of the annual review: reviews sit on each employee's hire-date
anniversary, the bonus is one budget round across everyone at year end.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_with_modules
from app.models.user import User


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Bonus",
        "last_name": "Candidate",
        "employment_type": "permanent",
        "hire_date": "2024-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/thirteenth-cheque")).status_code == 401


@pytest.mark.asyncio
async def test_capped_at_one_monthly_salary(client: AsyncClient, admin_user: User):
    """Discretionary, but never more than one month's pay — that cap is the
    whole reason it stays a decision rather than an entitlement."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, salary_amount="10000.00")
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=headers, json={"amount": "12000.00"})
    assert r.status_code == 400
    assert "cap" in r.json()["detail"].lower()
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=headers, json={"amount": "10000.00"})
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_zero_is_a_recorded_decision(client: AsyncClient, admin_user: User):
    """"Considered, granted nothing" must be distinguishable from "not yet
    decided" — otherwise the December round can't tell what is still open."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, salary_amount="9000.00")

    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2026", headers=headers)
    item = next(i for i in r.json()["items"] if i["employee_id"] == emp["id"])
    assert item["decision"] is None

    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=headers, json={"amount": "0", "note": "Tough year"})
    assert r.status_code == 200, r.text

    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2026", headers=headers)
    item = next(i for i in r.json()["items"] if i["employee_id"] == emp["id"])
    assert item["decision"] is not None
    assert float(item["decision"]["amount"]) == 0.0


@pytest.mark.asyncio
async def test_round_totals_and_upsert(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    a = await _create_employee(client, headers, first_name="Ada", salary_amount="10000.00")
    b = await _create_employee(client, headers, first_name="Ben", salary_amount="8000.00")

    await client.put(f"/api/v1/staff/thirteenth-cheque/{a['id']}?year=2027",
                     headers=headers, json={"amount": "5000.00"})
    await client.put(f"/api/v1/staff/thirteenth-cheque/{b['id']}?year=2027",
                     headers=headers, json={"amount": "2000.00"})
    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2027", headers=headers)
    assert float(r.json()["total_amount"]) == 7000.0

    # revising a decision replaces it rather than adding a second row
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{a['id']}?year=2027",
                         headers=headers, json={"amount": "6000.00"})
    assert r.status_code == 200
    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2027", headers=headers)
    assert float(r.json()["total_amount"]) == 8000.0
    assert len([i for i in r.json()["items"] if i["employee_id"] == a["id"]]) == 1


@pytest.mark.asyncio
async def test_years_are_independent(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, salary_amount="10000.00")
    await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                     headers=headers, json={"amount": "4000.00"})
    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2027", headers=headers)
    item = next(i for i in r.json()["items"] if i["employee_id"] == emp["id"])
    assert item["decision"] is None


@pytest.mark.asyncio
async def test_decide_needs_staff_manage_not_admin(
    client: AsyncClient, admin_user: User, tenants
):
    """2026-09-18 permission round. The cap below — never more than one monthly
    salary — is what bounds this endpoint, not the caller's role."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, salary_amount="10000.00")

    viewer = await create_user_with_modules(
        client, headers, umber.id, "cheque_view@example.com", {"staff": "view"}
    )
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=viewer, json={"amount": "100.00"})
    assert r.status_code == 403

    manager = await create_user_with_modules(
        client, headers, umber.id, "cheque_manage@example.com", {"staff": "manage"}
    )
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=manager, json={"amount": "100.00"})
    assert r.status_code == 200, r.text

    # The cap still holds for them — it is not an admin-only guard either.
    r = await client.put(f"/api/v1/staff/thirteenth-cheque/{emp['id']}?year=2026",
                         headers=manager, json={"amount": "99999.00"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    """The round only ever lists the caller's own tenant (staff is class 4)."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, first_name="Umber", salary_amount="10000.00")
    r = await client.get("/api/v1/staff/thirteenth-cheque?year=2026",
                         headers=auth_headers(fern42_user))
    assert r.status_code == 200
    assert all(i["employee_id"] != emp["id"] for i in r.json()["items"])
