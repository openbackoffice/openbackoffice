"""Time-off credits (Session 4h): earning credits for public-holiday/Sunday work
(BCEA s18/s16, flat 1:1 with quarter-day fractions), per-credit expiry (twelve
months via contract clause 4.1, floor one month), spending through the
credit_based leave type `time_off_in_lieu` (FIFO by expiry on approval, release
on cancellation), half-day requests, edit/delete locks after redemption, the
balance tile derivation, and strict tenant isolation.

Dates are derived from "today" where the API is anchored to it (worked_on must
not be in the future, expiry is judged against today) — fixed dates would rot.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User
from app.services.leave_cycles import add_months
from app.utils.workdays import public_holidays_in

DEFAULT_HIRE_DATE = "2024-01-01"
WEEKDAYS = {0, 1, 2, 3, 4}


# ── Date helpers (anchored to today, never in the future for worked_on) ──

def _past_holiday(min_days_ago: int = 0) -> tuple[str, str]:
    """(iso_date, name) of the most recent ZA public holiday at least
    `min_days_ago` days back. Includes last year so early January still finds
    the December holidays."""
    today = date.today()
    cutoff = today - timedelta(days=min_days_ago)
    za = public_holidays_in("ZA", {today.year, today.year - 1})
    d = max(day for day in za if day <= cutoff)
    return d.isoformat(), za[d]


def _past_sunday(weeks_back: int = 0) -> str:
    today = date.today()
    # `% 7 or 7`: on a Sunday the plain modulo yields 0, i.e. *today* — and
    # "past" here must mean strictly past. Found on 2026-08-09, a Sunday that
    # is also Women's Day: `_past_holiday()` and this helper both answered
    # "today", and the balance test 409'd creating two credits for the same
    # employee and worked_on. One red suite per calendar coincidence.
    days_back = (today.weekday() + 1) % 7 or 7
    sunday = today - timedelta(days=days_back) - timedelta(weeks=weeks_back)
    return sunday.isoformat()


def _past_plain_weekday() -> str:
    """A recent Mon-Fri day that is NOT a ZA public holiday (for negative tests)."""
    d = date.today() - timedelta(days=1)
    za = public_holidays_in("ZA", {d.year, d.year - 1})
    while d.weekday() not in WEEKDAYS or d in za:
        d -= timedelta(days=1)
    return d.isoformat()


def _future_workday(days_ahead: int = 10) -> date:
    """A Mon-Fri non-holiday day in the future (to take the time off on)."""
    d = date.today() + timedelta(days=days_ahead)
    za = public_holidays_in("ZA", {d.year, d.year + 1})
    while d.weekday() not in WEEKDAYS or d in za:
        d += timedelta(days=1)
    return d


def _next_new_year() -> str:
    """Always a ZA public holiday, always in the future."""
    return date(date.today().year + 1, 1, 1).isoformat()


# ── Setup helpers (mirroring test_leave.py) ──────────────────────

async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Credit",
        "last_name": "Earner",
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


async def _create_credit(
    client: AsyncClient, headers: dict, employee_id: int, **overrides
) -> dict:
    worked_on, _ = _past_holiday()
    payload = {
        "employee_id": employee_id,
        "worked_on": worked_on,
        "occasion": "public_holiday",
        **overrides,
    }
    r = await client.post("/api/v1/leave/credits", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _lieu_request(
    client: AsyncClient, headers: dict, employee_id: int, type_id: int,
    day: date, half_day: bool = False, submit: bool = True,
) -> dict:
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": employee_id,
        "leave_type_id": type_id,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
        "half_day": half_day,
        "submit": submit,
    })
    return r


async def _approve(client: AsyncClient, headers: dict, request_id: int):
    r = await client.post(
        f"/api/v1/leave/requests/{request_id}/decide",
        headers=headers, json={"decision": "approve"},
    )
    return r


async def _credit_list(client: AsyncClient, headers: dict, employee_id: int) -> dict:
    r = await client.get(f"/api/v1/leave/credits?employee_id={employee_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ── Seed + type coupling ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/leave/credits?employee_id=1")).status_code == 401
    assert (await client.post("/api/v1/leave/credits", json={})).status_code == 401


@pytest.mark.asyncio
async def test_seed_includes_time_off_in_lieu(client: AsyncClient, admin_user: User):
    types = await _seed_types(client, auth_headers(admin_user))
    lieu = types["time_off_in_lieu"]
    assert lieu["accrual_mode"] == "credit_based"
    assert lieu["default_days_per_cycle"] is None


@pytest.mark.asyncio
async def test_code_and_mode_stay_coupled(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    # A cycle mode on the lieu code would grow a policy quota nobody negotiated.
    r = await client.patch(
        f"/api/v1/leave/types/{types['time_off_in_lieu']['id']}",
        headers=headers, json={"accrual_mode": "cycle_12_months"},
    )
    assert r.status_code == 400
    # And credit_based on a quota code would silently stop checking it.
    r = await client.patch(
        f"/api/v1/leave/types/{types['annual']['id']}",
        headers=headers, json={"accrual_mode": "credit_based"},
    )
    assert r.status_code == 400


# ── Capturing credits ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_credit_resolves_holiday_serverside(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    worked_on, holiday_name = _past_holiday()
    credit = await _create_credit(client, headers, emp["id"], worked_on=worked_on)
    assert credit["holiday_name"] == holiday_name       # from the library, not the client
    assert Decimal(credit["days"]) == Decimal("1")      # flat 1:1 default
    # D23: expiry defaults to twelve months after the worked day (same month-end
    # clamping as the cycle engine).
    worked = date.fromisoformat(worked_on)
    assert credit["expires_on"] == add_months(worked, 12).isoformat()
    assert Decimal(credit["redeemed_days"]) == 0


@pytest.mark.asyncio
async def test_create_credit_validations(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    base = {"employee_id": emp["id"], "occasion": "public_holiday"}

    # The claimed occasion must be true of the date.
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        **base, "worked_on": _past_plain_weekday(),
    })
    assert r.status_code == 400
    assert "not a public holiday in South Africa" in r.json()["detail"]

    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        **base, "occasion": "sunday", "worked_on": _past_plain_weekday(),
    })
    assert r.status_code == 400
    assert "not a Sunday" in r.json()["detail"]

    # No crediting work not yet done.
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        **base, "worked_on": _next_new_year(),
    })
    assert r.status_code == 400
    assert "not yet done" in r.json()["detail"]

    # Amount rails: (0, 1] in quarter steps.
    worked_on, _ = _past_holiday()
    for bad_days in ("0", "1.25", "0.3", "-0.5"):
        r = await client.post("/api/v1/leave/credits", headers=headers, json={
            **base, "worked_on": worked_on, "days": bad_days,
        })
        assert r.status_code == 400, f"days={bad_days} should be rejected"

    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        **base, "worked_on": worked_on, "occasion": "nonsense",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_duplicate_day_conflicts(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    worked_on, _ = _past_holiday()
    await _create_credit(client, headers, emp["id"], worked_on=worked_on)
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        "employee_id": emp["id"], "worked_on": worked_on, "occasion": "public_holiday",
    })
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]


@pytest.mark.asyncio
async def test_sunday_credit_and_fraction(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    credit = await _create_credit(
        client, headers, emp["id"],
        worked_on=_past_sunday(), occasion="sunday", days="0.5",
    )
    assert credit["holiday_name"] is None
    assert Decimal(credit["days"]) == Decimal("0.5")


@pytest.mark.asyncio
async def test_expiry_floor_is_one_bcea_month(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    worked_on, _ = _past_holiday()
    worked = date.fromisoformat(worked_on)
    too_short = (worked + timedelta(days=20)).isoformat()
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        "employee_id": emp["id"], "worked_on": worked_on,
        "occasion": "public_holiday", "expires_on": too_short,
    })
    assert r.status_code == 400
    assert "one month" in r.json()["detail"]


@pytest.mark.asyncio
async def test_casuals_earn_no_credits(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers, employment_type="casual", hire_date=None)
    worked_on, _ = _past_holiday()
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        "employee_id": emp["id"], "worked_on": worked_on, "occasion": "public_holiday",
    })
    assert r.status_code == 400
    assert "priced into" in r.json()["detail"]


# ── Spending: cover check, FIFO redemption, cancellation ─────────

@pytest.mark.asyncio
async def test_submit_without_cover_blocks(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    r = await _lieu_request(
        client, headers, emp["id"], types["time_off_in_lieu"]["id"], _future_workday()
    )
    assert r.status_code == 400
    assert "Insufficient time-off credits" in r.json()["detail"]


@pytest.mark.asyncio
async def test_fifo_redemption_and_cancel_restore(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    # Credit A: a full day, default 12-month expiry. Credit B: half a day that
    # expires much sooner — FIFO must drain B first despite A's earlier capture.
    holiday_on, _ = _past_holiday(min_days_ago=45)
    a = await _create_credit(client, headers, emp["id"], worked_on=holiday_on)
    sunday = date.fromisoformat(_past_sunday())
    b = await _create_credit(
        client, headers, emp["id"],
        worked_on=sunday.isoformat(), occasion="sunday", days="0.5",
        expires_on=(sunday + timedelta(days=40)).isoformat(),
    )

    day = _future_workday()
    r = await _lieu_request(client, headers, emp["id"], types["time_off_in_lieu"]["id"], day)
    assert r.status_code == 201, r.text
    req = r.json()
    assert Decimal(req["workdays_count"]) == Decimal("1")

    r = await _approve(client, headers, req["id"])
    assert r.status_code == 200, r.text

    listing = await _credit_list(client, headers, emp["id"])
    by_id = {c["id"]: c for c in listing["items"]}
    assert Decimal(by_id[b["id"]]["remaining_days"]) == Decimal("0")     # soonest expiry first
    assert Decimal(by_id[a["id"]]["remaining_days"]) == Decimal("0.5")   # then the rest
    assert Decimal(listing["summary"]["open"]) == Decimal("0.5")
    assert Decimal(listing["summary"]["redeemed"]) == Decimal("1")

    # Cancelling the approved request frees the credits again.
    r = await client.post(f"/api/v1/leave/requests/{req['id']}/cancel", headers=headers)
    assert r.status_code == 200, r.text
    listing = await _credit_list(client, headers, emp["id"])
    assert Decimal(listing["summary"]["open"]) == Decimal("1.5")
    assert Decimal(listing["summary"]["redeemed"]) == Decimal("0")


@pytest.mark.asyncio
async def test_approval_rechecks_cover(client: AsyncClient, admin_user: User):
    """Submissions reserve nothing — two requests can both pass the submit check
    on the same credit, but only one can be approved."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    await _create_credit(client, headers, emp["id"])

    lieu_id = types["time_off_in_lieu"]["id"]
    r1 = await _lieu_request(client, headers, emp["id"], lieu_id, _future_workday(10))
    assert r1.status_code == 201, r1.text
    r2 = await _lieu_request(client, headers, emp["id"], lieu_id, _future_workday(20))
    assert r2.status_code == 201, r2.text

    assert (await _approve(client, headers, r1.json()["id"])).status_code == 200
    r = await _approve(client, headers, r2.json()["id"])
    assert r.status_code == 400
    assert "no longer cover" in r.json()["detail"]


@pytest.mark.asyncio
async def test_expired_credit_spends_nothing(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    # A holiday >2 months back whose credit expired after the BCEA-minimum month.
    worked_on, _ = _past_holiday(min_days_ago=70)
    worked = date.fromisoformat(worked_on)
    await _create_credit(
        client, headers, emp["id"], worked_on=worked_on,
        expires_on=(worked + timedelta(days=35)).isoformat(),
    )
    r = await _lieu_request(
        client, headers, emp["id"], types["time_off_in_lieu"]["id"], _future_workday()
    )
    assert r.status_code == 400
    assert "Insufficient time-off credits" in r.json()["detail"]

    listing = await _credit_list(client, headers, emp["id"])
    assert Decimal(listing["summary"]["expired"]) == Decimal("1")
    assert Decimal(listing["summary"]["open"]) == Decimal("0")
    assert listing["items"][0]["expired"] is True


# ── Half days ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_half_day_rules(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    await _create_credit(client, headers, emp["id"], days="0.5")

    # Half days are a lieu-only device for now (cycle segmentation counts ints).
    day = _future_workday()
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": day.isoformat(), "end_date": day.isoformat(),
        "half_day": True, "submit": True,
    })
    assert r.status_code == 400
    assert "only supported for time off in lieu" in r.json()["detail"]

    # And they must be a single day.
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["time_off_in_lieu"]["id"],
        "start_date": day.isoformat(),
        "end_date": _future_workday(15).isoformat(),
        "half_day": True, "submit": True,
    })
    assert r.status_code == 400

    # A valid half day debits exactly 0.5 — the fractional credit fully covers it.
    r = await _lieu_request(
        client, headers, emp["id"], types["time_off_in_lieu"]["id"], day, half_day=True
    )
    assert r.status_code == 201, r.text
    req = r.json()
    assert Decimal(req["workdays_count"]) == Decimal("0.5")
    assert req["half_day"] is True
    assert (await _approve(client, headers, req["id"])).status_code == 200
    listing = await _credit_list(client, headers, emp["id"])
    assert Decimal(listing["summary"]["open"]) == Decimal("0")
    assert Decimal(listing["summary"]["redeemed"]) == Decimal("0.5")


# ── Edit/delete locks ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_redeemed_credit_locks_and_unlocks(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    credit = await _create_credit(client, headers, emp["id"])

    r = await _lieu_request(
        client, headers, emp["id"], types["time_off_in_lieu"]["id"], _future_workday()
    )
    req = r.json()
    await _approve(client, headers, req["id"])

    # Substance is frozen while redeemed against...
    r = await client.patch(f"/api/v1/leave/credits/{credit['id']}", headers=headers,
                           json={"days": "0.75"})
    assert r.status_code == 409
    r = await client.delete(f"/api/v1/leave/credits/{credit['id']}", headers=headers)
    assert r.status_code == 409
    # ...but the note and expiry stay correctable.
    r = await client.patch(f"/api/v1/leave/credits/{credit['id']}", headers=headers,
                           json={"note": "Airbnb turnover shift"})
    assert r.status_code == 200, r.text

    # Cancelling the redeeming request unlocks the credit fully.
    await client.post(f"/api/v1/leave/requests/{req['id']}/cancel", headers=headers)
    r = await client.delete(f"/api/v1/leave/credits/{credit['id']}", headers=headers)
    assert r.status_code == 204


# ── Balance tile ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_balance_tile_shows_credit_derivation(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    await _create_credit(client, headers, emp["id"])
    # Belt and braces on top of the `_past_sunday` fix: should the freshest ZA
    # holiday ever BE that Sunday (the lib carries observed Mondays, so this
    # needs an unobserved Sunday holiday), step one week further back instead
    # of 409-ing on a duplicate worked_on for the same employee.
    sunday = _past_sunday()
    if sunday == _past_holiday()[0]:
        sunday = _past_sunday(weeks_back=1)
    await _create_credit(
        client, headers, emp["id"], worked_on=sunday, occasion="sunday", days="0.5",
    )
    r = await client.get(f"/api/v1/leave/employees/{emp['id']}/balance", headers=headers)
    assert r.status_code == 200, r.text
    tile = next(i for i in r.json()["items"] if i["code"] == "time_off_in_lieu")
    assert tile["accrual_basis"] == "credit_based"
    assert Decimal(tile["entitled_days"]) == Decimal("1.5")   # earned
    assert Decimal(tile["remaining_days"]) == Decimal("1.5")  # open
    assert tile["credit_count"] == 2
    assert tile["next_credit_expiry"] is not None
    assert tile["cycle_start"] is None                        # no cycle to show


# ── Tenant isolation (mandatory) ─────────────────────────────────

@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    umber = auth_headers(admin_user)
    fern42 = auth_headers(fern42_user)
    await _seed_types(client, umber)
    emp = await _create_employee(client, umber)
    credit = await _create_credit(client, umber, emp["id"])

    r = await client.get(f"/api/v1/leave/credits?employee_id={emp['id']}", headers=fern42)
    assert r.status_code == 404
    r = await client.post("/api/v1/leave/credits", headers=fern42, json={
        "employee_id": emp["id"], "worked_on": _past_holiday()[0], "occasion": "public_holiday",
    })
    assert r.status_code == 404
    r = await client.patch(f"/api/v1/leave/credits/{credit['id']}", headers=fern42,
                           json={"note": "peeking"})
    assert r.status_code == 404
    r = await client.delete(f"/api/v1/leave/credits/{credit['id']}", headers=fern42)
    assert r.status_code == 404


# ── Employee hard delete ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_employee_delete_cascades_credits(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    await _create_credit(client, headers, emp["id"])
    r = await _lieu_request(
        client, headers, emp["id"], types["time_off_in_lieu"]["id"], _future_workday()
    )
    await _approve(client, headers, r.json()["id"])  # creates a redemption row

    r = await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)
    assert r.status_code == 204, r.text
