"""The BCEA rules on top of the cycle engine (Session 4d, decisions D3/D4/D6).

test_leave_cycles.py covers the date arithmetic; this covers what the arithmetic
is FOR — the sick pot and its 1/26 cap, the family qualifying period, the working
week driving the sick figure, the accrual advisory, and a request cut across a
cycle boundary.

Dates here are deliberate: employees are hired on 2026-01-01 so that "the first
six months" is Jan-Jun 2026 and the numbers below can be read off a calendar.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.core.security import create_access_token
from app.models.user import User

HIRE = "2026-01-01"


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "BCEA", "last_name": "Case",
        "employment_type": "permanent", "hire_date": HIRE,
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _seed_types(client: AsyncClient, headers: dict) -> dict:
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert r.status_code == 200, r.text
    return {t["code"]: t for t in r.json()}


async def _balance(client: AsyncClient, headers: dict, employee_id: int, as_of: str, code: str) -> dict:
    r = await client.get(
        f"/api/v1/leave/employees/{employee_id}/balance?as_of={as_of}", headers=headers
    )
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["code"] == code)


async def _request(client: AsyncClient, headers: dict, emp_id: int, type_id: int,
                   start: str, end: str, **extra):
    return await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp_id, "leave_type_id": type_id,
        "start_date": start, "end_date": end, **extra,
    })


# ── Sick: one pot per 36-month cycle, 1/26 cap in the first 6 months ──

@pytest.mark.asyncio
async def test_sick_capped_by_days_worked_in_first_six_months(client: AsyncClient, admin_user: User):
    """BCEA s22(4): 1 day per 26 days worked. By 2 Feb 2026 roughly one month of
    weekdays has been worked — nowhere near the 26 needed for a second day."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    item = await _balance(client, headers, emp["id"], "2026-02-02", "sick")
    assert item["accrual_basis"] == "sick_accrual_cap"
    # The pot itself is full; what is AVAILABLE is what has accrued.
    assert float(item["entitled_days"]) == 30.0
    assert float(item["remaining_days"]) == float(item["accrual_cap"])
    assert item["days_worked"] is not None
    assert float(item["remaining_days"]) < 30.0


@pytest.mark.asyncio
async def test_sick_beyond_accrued_cap_is_blocked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    # Two weeks off sick in week two of employment: far past 1/26.
    r = await _request(client, headers, emp["id"], types["sick"]["id"],
                       "2026-01-12", "2026-01-23", submit=True)
    assert r.status_code == 400
    assert "26 days worked" in r.json()["detail"]


@pytest.mark.asyncio
async def test_sick_is_one_pot_not_two(client: AsyncClient, admin_user: User):
    """Decision D3, the correction to the original roadmap text: days taken in
    the first 6 months come off the SAME 30-day pot. After month 6 the full pot
    opens minus what was already used — it does not start again."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    # One sick day in March, within the accrued cap by then.
    r = await _request(client, headers, emp["id"], types["sick"]["id"],
                       "2026-03-10", "2026-03-10", record_as_approved=True)
    assert r.status_code == 201, r.text

    # After the 6-month mark the cap is gone, but the used day still counts.
    item = await _balance(client, headers, emp["id"], "2026-09-01", "sick")
    assert item["accrual_basis"] == "full_cycle"
    assert float(item["used_days"]) == 1.0
    assert float(item["remaining_days"]) == 29.0


@pytest.mark.asyncio
async def test_sick_cycle_runs_36_months_from_hire(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    item = await _balance(client, headers, emp["id"], "2028-06-01", "sick")
    assert item["cycle_start"] == "2026-01-01"
    assert item["cycle_end"] == "2028-12-31"


@pytest.mark.asyncio
async def test_sick_days_follow_the_working_week(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    """Assumption A3: 6 x working days per week. A 6-day operation gets 36 sick
    days, not the 30 of a Mon-Fri one. Derived from the tenant's config, never
    hardcoded."""
    umber_headers = auth_headers(admin_user)
    farm_tenant_id = fern42_user.default_tenant_id
    r = await client.put(f"/api/v1/tenants/{farm_tenant_id}", headers=umber_headers,
                         json={"leave_working_days": [0, 1, 2, 3, 4, 5]})
    assert r.status_code == 200, r.text
    try:
        farm_admin = await create_user_via_api(
            client, umber_headers, farm_tenant_id,
            email="bcea_farm_admin@example.com", role="admin",
        )
        headers = {"Authorization": f"Bearer {create_access_token(str(farm_admin['id']))}"}
        await _seed_types(client, headers)
        emp = await _create_employee(client, headers, first_name="SixDay")
        item = await _balance(client, headers, emp["id"], "2026-09-01", "sick")
        assert float(item["entitled_days"]) == 36.0
    finally:
        # Other tests assume Fern42's default week — put it back.
        await client.put(f"/api/v1/tenants/{farm_tenant_id}", headers=umber_headers,
                         json={"leave_working_days": [0, 1, 2, 3, 4]})


# ── Family responsibility: nothing before 4 months ────────────────

@pytest.mark.asyncio
async def test_family_leave_blocked_before_four_months(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    item = await _balance(client, headers, emp["id"], "2026-03-01", "family_responsibility")
    assert item["accrual_basis"] == "family_qualifying"
    assert float(item["remaining_days"]) == 0.0
    assert item["available_from"] == "2026-05-01"

    r = await _request(client, headers, emp["id"], types["family_responsibility"]["id"],
                       "2026-03-10", "2026-03-10", submit=True)
    assert r.status_code == 400
    assert "after 4 months" in r.json()["detail"]


@pytest.mark.asyncio
async def test_family_leave_full_three_days_once_qualified(client: AsyncClient, admin_user: User):
    """No pro-rata: the full 3 days exist the moment the 4 months are up."""
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    item = await _balance(client, headers, emp["id"], "2026-05-01", "family_responsibility")
    assert item["accrual_basis"] == "full_cycle"
    assert float(item["remaining_days"]) == 3.0


# ── Annual: full entitlement from day 1, advisory only ────────────

@pytest.mark.asyncio
async def test_annual_full_21_days_from_day_one(client: AsyncClient, admin_user: User):
    """BCEA-literal (D6): no accrual gate on annual. A week-old employee has all
    21 days."""
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    item = await _balance(client, headers, emp["id"], "2026-01-08", "annual")
    assert item["accrual_basis"] == "full_cycle"
    assert float(item["remaining_days"]) == 21.0


@pytest.mark.asyncio
async def test_annual_ahead_of_accrual_is_flagged_not_blocked(client: AsyncClient, admin_user: User):
    """The three-weeks-in-month-one case. It goes through — the approver just
    sees how far ahead of accrual it runs."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    r = await _request(client, headers, emp["id"], types["annual"]["id"],
                       "2026-02-02", "2026-02-20", submit=True)
    assert r.status_code == 201, r.text
    body = r.json()
    # One month accrued = 1.75 days; 15 working days requested.
    assert body["accrual_shortfall_days"] is not None
    assert float(body["accrual_shortfall_days"]) > 10


@pytest.mark.asyncio
async def test_annual_within_accrual_is_not_flagged(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    # By November ~19 days have accrued; 2 days is well within.
    r = await _request(client, headers, emp["id"], types["annual"]["id"],
                       "2026-11-02", "2026-11-03", submit=True)
    assert r.status_code == 201, r.text
    assert r.json()["accrual_shortfall_days"] is None


# ── Requests across a cycle boundary ──────────────────────────────

@pytest.mark.asyncio
async def test_request_across_anniversary_debits_both_cycles(client: AsyncClient, admin_user: User):
    """The cycle-boundary version of 4b's New Year test: an employee hired on
    1 July turns over mid-year, and a request straddling that must debit each
    cycle's own quota."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers, hire_date="2024-07-01")

    r = await _request(client, headers, emp["id"], types["annual"]["id"],
                       "2026-06-29", "2026-07-03", record_as_approved=True)
    assert r.status_code == 201, r.text

    outgoing = await _balance(client, headers, emp["id"], "2026-06-01", "annual")
    incoming = await _balance(client, headers, emp["id"], "2026-08-01", "annual")
    assert outgoing["cycle_start"] == "2025-07-01"
    assert incoming["cycle_start"] == "2026-07-01"
    # Mon 29 + Tue 30 June in the outgoing cycle, Wed 1 - Fri 3 July in the new one.
    assert float(outgoing["used_days"]) == 2.0
    assert float(incoming["used_days"]) == 3.0


# ── Quota-exempt and hire_date rules ──────────────────────────────

@pytest.mark.asyncio
async def test_casual_needs_no_hire_date_and_has_no_quota(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Casual", "last_name": "Worker",
        "employment_type": "casual", "daily_rate": "350.00",
    })
    assert r.status_code == 201, r.text
    emp = r.json()
    item = await _balance(client, headers, emp["id"], "2026-06-01", "annual")
    assert item["accrual_basis"] == "quota_exempt"
    assert item["remaining_days"] is None


@pytest.mark.asyncio
async def test_permanent_without_hire_date_rejected(client: AsyncClient, admin_user: User):
    """Decision D5: no anchor, no cycle, no balance — so it cannot be allowed in."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "No", "last_name": "Anchor", "employment_type": "permanent",
    })
    assert r.status_code == 400
    assert "hire_date is required" in r.json()["detail"]


@pytest.mark.asyncio
async def test_switching_casual_to_permanent_requires_hire_date(client: AsyncClient, admin_user: User):
    """The update path checks the RESULTING state, not just the patch — a casual
    promoted to permanent without a hire date would otherwise slip through."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Promoted", "last_name": "Worker", "employment_type": "casual",
    })
    emp = r.json()
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"employment_type": "permanent"})
    assert r.status_code == 400
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"employment_type": "permanent", "hire_date": "2026-01-01"})
    assert r.status_code == 200, r.text


# ── Low-balance warning ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_family_leave_never_shows_a_low_balance_warning(client: AsyncClient, admin_user: User):
    """Family responsibility is 3 days per cycle by BCEA — always under the
    5-day threshold, so the badge would be lit permanently and carry no
    information (the operator 2026-07-16: remove it there)."""
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    item = await _balance(client, headers, emp["id"], "2026-06-01", "family_responsibility")
    assert float(item["remaining_days"]) == 3.0
    assert item["low_balance_warning"] is False


@pytest.mark.asyncio
async def test_annual_still_warns_when_actually_low(client: AsyncClient, admin_user: User):
    """The threshold stays where it is useful: annual really can run low."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers, hire_date="2024-01-01")
    r = await _request(client, headers, emp["id"], types["annual"]["id"],
                       "2026-02-02", "2026-03-13", record_as_approved=True)
    assert r.status_code == 201, r.text
    item = await _balance(client, headers, emp["id"], "2026-06-01", "annual")
    assert float(item["remaining_days"]) < 5
    assert item["low_balance_warning"] is True
