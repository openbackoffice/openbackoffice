"""Employee review ("Jahresgespräch") tests (Session 4b, cycles since 4d):
two-sided preparation with release flags, and the completion outcome — a
carry-over drawn from the OUTGOING cycle and landing in the incoming one, plus
days paid out. That is the only path surviving the cycle-end forfeit.

The 13th cheque used to be a review outcome; since 4d it has its own December
round and its own tests (test_thirteenth_cheque.py).

Employees here are hired on 1 January so their cycles line up with calendar
years — see the note in test_leave.py. test_review_cycle_follows_hire_date is
the one that deliberately does not.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_with_modules
from app.models.user import User

DEFAULT_HIRE_DATE = "2024-01-01"


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Review",
        "last_name": "Candidate",
        "employment_type": "permanent",
        "hire_date": DEFAULT_HIRE_DATE,
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _seed_types(client: AsyncClient, headers: dict) -> dict:
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert r.status_code == 200, r.text
    return {t["code"]: t for t in r.json()}


async def _annual_balance(client: AsyncClient, headers: dict, employee_id: int, year: int) -> dict:
    r = await client.get(
        f"/api/v1/leave/employees/{employee_id}/balance?as_of={year}-06-01", headers=headers
    )
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["code"] == "annual")


@pytest.mark.asyncio
async def test_review_create_and_duplicate(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                          json={"year": 2026})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "open"
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                          json={"year": 2026})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_review_cycle_follows_hire_date(client: AsyncClient, admin_user: User):
    """The review opens the cycle starting on that year's anniversary (D1) —
    not on 1 January."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, hire_date="2024-06-15")
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews",
                                headers=headers, json={"year": 2026})).json()
    assert review["cycle_start"] == "2026-06-15"
    assert review["cycle_end"] == "2027-06-14"


@pytest.mark.asyncio
async def test_review_before_hire_year_rejected(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, hire_date="2024-06-15")
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                          json={"year": 2023})
    assert r.status_code == 400
    assert "precedes the hire date" in r.json()["detail"]


@pytest.mark.asyncio
async def test_review_two_sided_prep_and_release(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                                json={"year": 2027})).json()

    # On-behalf entry saves through the reveal param (4g) — without it the
    # response would withhold the employee fields that were just typed.
    r = await client.patch(
        f"/api/v1/staff/reviews/{review['id']}?reveal_employee=true",
        headers=headers, json={
            "employee_highlights": "Guest feedback consistently great",
            "employee_lowlights": "Tooling for housekeeping supplies",
            "manager_highlights": "Reliability all season",
            "manager_input_released": True,
        })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["manager_input_released"] is True
    assert body["employee_input_released"] is False
    assert body["employee_highlights"].startswith("Guest feedback")

    # The default view withholds the un-released employee side (4g: the release
    # gate is real now) — the data is saved, just not handed out.
    plain = (await client.get(f"/api/v1/staff/reviews/{review['id']}", headers=headers)).json()
    assert plain["employee_input_withheld"] is True
    assert plain["employee_highlights"] is None
    assert plain["employee_lowlights"] is None
    # The manager side is the viewer's own side — never withheld here.
    assert plain["manager_highlights"] == "Reliability all season"

    # Releasing the employee side opens it in the default view.
    r = await client.patch(f"/api/v1/staff/reviews/{review['id']}", headers=headers,
                           json={"employee_input_released": True})
    assert r.status_code == 200
    released = (await client.get(f"/api/v1/staff/reviews/{review['id']}", headers=headers)).json()
    assert released["employee_input_withheld"] is False
    assert released["employee_highlights"].startswith("Guest feedback")


@pytest.mark.asyncio
async def test_carry_over_cannot_exceed_remaining(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                                json={"year": 2026})).json()
    # The outgoing cycle (2025) holds 21 entitled, nothing used -> 25 is too much
    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers,
                          json={"carry_over_days": "25"})
    assert r.status_code == 400
    # so is a valid carry-over plus a payout that together overdraw
    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers,
                          json={"carry_over_days": "15", "days_paid_out": "10"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_carry_over_from_first_cycle_has_no_source(client: AsyncClient, admin_user: User):
    """A review opening the employee's very first cycle has no previous cycle to
    draw from — there is nothing to carry."""
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers, hire_date="2026-03-01")
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                                json={"year": 2026})).json()
    assert review["cycle_start"] == "2026-03-01"
    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers,
                          json={"carry_over_days": "5"})
    assert r.status_code == 400
    assert "first" in r.json()["detail"]


@pytest.mark.asyncio
async def test_complete_writes_carry_over_and_payout(client: AsyncClient, admin_user: User):
    """The one path that survives the cycle-end forfeit. The 2026 review sits on
    the anniversary between the 2025 and 2026 cycles: days are drawn from the
    outgoing one (2025) and land in the incoming one (2026). Paid-out days are
    debited from the outgoing cycle — exchanged for money, no longer takeable."""
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers, salary_amount="10000.00")
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                                json={"year": 2026})).json()
    assert review["cycle_start"] == "2026-01-01"

    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers, json={
        "carry_over_days": "5",
        "days_paid_out": "3",
        "outcome_note": "Great season — full package agreed",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed"
    assert body["completed_by_user_id"] == admin_user.id

    # outgoing cycle: payout debited (3), carry-over NOT debited (it moves, not spends)
    bal_2025 = await _annual_balance(client, headers, emp["id"], 2025)
    assert float(bal_2025["used_days"]) == 3.0
    # incoming cycle: fresh 21 + 5 carried = 26 remaining
    bal_2026 = await _annual_balance(client, headers, emp["id"], 2026)
    assert float(bal_2026["carry_over"]) == 5.0
    assert float(bal_2026["remaining_days"]) == 26.0

    # completed reviews are read-only
    r = await client.patch(f"/api/v1/staff/reviews/{review['id']}", headers=headers,
                           json={"manager_general": "post-hoc edit"})
    assert r.status_code == 409
    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers, json={})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_complete_needs_staff_manage_not_admin(
    client: AsyncClient, admin_user: User, tenants
):
    """2026-09-18 permission round — whoever sat in the review closes it."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)

    async def new_review(year: int) -> dict:
        r = await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews",
                              headers=headers, json={"year": year})
        assert r.status_code == 201, r.text
        return r.json()

    viewer = await create_user_with_modules(
        client, headers, umber.id, "review_view@example.com", {"staff": "view"}
    )
    r = await client.post(f"/api/v1/staff/reviews/{(await new_review(2028))['id']}/complete",
                          headers=viewer, json={})
    assert r.status_code == 403

    manager = await create_user_with_modules(
        client, headers, umber.id, "review_manage@example.com", {"staff": "manage"}
    )
    r = await client.post(f"/api/v1/staff/reviews/{(await new_review(2031))['id']}/complete",
                          headers=manager, json={})
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_review_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews", headers=headers,
                                json={"year": 2029})).json()
    # fern42 (non-admin is fine for GET) must 404 on the umber review
    r = await client.get(f"/api/v1/staff/reviews/{review['id']}", headers=auth_headers(fern42_user))
    assert r.status_code == 404
