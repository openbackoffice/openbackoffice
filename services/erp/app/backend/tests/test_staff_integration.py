"""Session 4g integration tests: recording an employee creates the CRM contact
card (employer badge, Employee tag) and the onboarding tasks; the payroll
summary derives a monthly wage bill per the information-form formula; public
holidays get their own calendar feed; the CRM person page can reference the
employment fact.

The test DB accumulates rows across files (session-scoped engine), so the
payroll assertions work on DELTAS against a before-snapshot, never on absolute
totals.
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Fourgee",
        "last_name": "Worker",
        "employment_type": "permanent",
        "hire_date": "2024-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _person(client: AsyncClient, headers: dict, person_id: int) -> dict:
    r = await client.get(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _tasks_for_person(client: AsyncClient, headers: dict, person_id: int) -> list[dict]:
    r = await client.get(
        f"/api/v1/tasks?contact_id={person_id}&contact_type=person", headers=headers
    )
    assert r.status_code == 200, r.text
    return r.json()


# ── CRM sync on create ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_employee_creates_crm_person(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        first_name="Sindi", last_name="Mahlangu",
        email="sindi.mahlangu@example.test", phone="+27 82 000 1111",
        address="12 Ridge Road, Riverbend", date_of_birth="1993-04-12",
    )
    assert emp["crm_person_id"] is not None

    person = await _person(client, headers, emp["crm_person_id"])
    # Contact card only: name, email, phone, address, birthday — with the
    # employer company as the badge and the Employee tag.
    assert person["first_name"] == "Sindi"
    assert person["last_name"] == "Mahlangu"
    assert person["primary_email"] == "sindi.mahlangu@example.test"
    assert person["phone"] == "+27 82 000 1111"
    assert person["address"] == "12 Ridge Road, Riverbend"
    assert person["birthday"] == "1993-04-12"
    assert person["tenant_id"] == emp["tenant_id"]
    # FB3 reverses what this line used to assert. C2's opt-in still governs
    # CONTACTS — a supplier does not land on the team calendar because someone
    # typed their date of birth. A COLLEAGUE is the case C2 was never about, and
    # the flip that was supposed to happen by hand never did, so the calendar
    # had no team birthdays at all. Still a per-person flag; only its start
    # position changed.
    assert person["show_birthday_in_calendar"] is True
    assert any(t["name"] == "Employee" for t in person["tags"])


@pytest.mark.asyncio
async def test_create_employee_matches_existing_person_by_email(
    client: AsyncClient, admin_user: User
):
    """Someone already in the CRM (Edwin predates the staff module) must be
    LINKED by exact email match, not duplicated."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Prior", "last_name": "Contact",
        "primary_email": "Prior.Contact@Example.Test",
    })
    assert r.status_code == 201, r.text
    existing = r.json()

    emp = await _create_employee(
        client, headers,
        first_name="Prior", last_name="Contact",
        email="prior.contact@example.test",  # same address, different case
    )
    assert emp["crm_person_id"] == existing["id"]
    person = await _person(client, headers, existing["id"])
    assert any(t["name"] == "Employee" for t in person["tags"])


@pytest.mark.asyncio
async def test_backfill_endpoint_links_unlinked_employee(
    client: AsyncClient, admin_user: User
):
    """Employees recorded before 4g have no CRM person — the backfill button
    creates/links one through the same service."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Legacy", last_name="Record",
        email="legacy.record@example.test",
    )
    auto_person_id = emp["crm_person_id"]
    # Simulate a pre-4g record by clearing the link.
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"crm_person_id": None})
    assert r.status_code == 200 and r.json()["crm_person_id"] is None

    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/crm-person", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    # The email match finds the person the auto-sync made earlier — no duplicate.
    assert body["result"] == "matched"
    assert body["crm_person_id"] == auto_person_id

    # Second click: already linked, idempotent.
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/crm-person", headers=headers)
    assert r.status_code == 200
    assert r.json()["result"] == "linked"


# ── Onboarding tasks ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_onboarding_tasks_full_set(client: AsyncClient, admin_user: User):
    """permanent + hire_date + UIF contributor + permit expiry = all four tasks,
    owned by the creator while hr_notify_user_id is unset."""
    headers = auth_headers(admin_user)
    expires = date.today() + timedelta(days=200)
    emp = await _create_employee(
        client, headers,
        first_name="Taskful", last_name="Hire",
        email="taskful.hire@example.test",
        hire_date="2024-03-01",
        work_permit_required=True, work_permit_expires=expires.isoformat(),
    )
    tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
    titles = {t["title"] for t in tasks}
    assert f"Annual review — Taskful Hire" in titles
    assert f"Contract signed + filed in OneDrive — Taskful Hire" in titles
    assert f"UIF registration — Taskful Hire" in titles
    assert f"Work permit expires {expires.isoformat()} — renew (Taskful Hire)" in titles
    assert len(tasks) == 4

    by_title = {t["title"]: t for t in tasks}
    review = by_title["Annual review — Taskful Hire"]
    # Yearly recurrence, due on the NEXT future anniversary of 2024-03-01.
    assert review["recurrence"] == "yearly"
    next_anniversary = date(date.today().year, 3, 1)
    if next_anniversary <= date.today():
        next_anniversary = date(date.today().year + 1, 3, 1)
    assert review["due_date"].startswith(next_anniversary.isoformat())
    # Permit renewal: 60 days of lead time.
    permit = by_title[f"Work permit expires {expires.isoformat()} — renew (Taskful Hire)"]
    assert permit["due_date"].startswith((expires - timedelta(days=60)).isoformat())
    assert permit["recurrence"] is None
    # All carry the employer tenant and the creator as owner (no HR user set).
    for t in tasks:
        assert t["tenant_id"] == emp["tenant_id"]
        assert t["owner_user_id"] == admin_user.id


@pytest.mark.asyncio
async def test_onboarding_tasks_minimal_for_casual(client: AsyncClient, admin_user: User):
    """casual, no hire date, no UIF, no permit → only the contract task (BCEA
    written particulars apply to casuals too)."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        first_name="Casual", last_name="Helper",
        employment_type="casual", hire_date=None,
        uif_contributor=False,
    )
    tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
    assert [t["title"] for t in tasks] == ["Contract signed + filed in OneDrive — Casual Helper"]


@pytest.mark.asyncio
async def test_onboarding_task_owner_is_hr_notify_user(client: AsyncClient, admin_user: User):
    """With hr_notify_user_id set on the tenant, tasks go to that user instead
    of the creator (scope-sync: tasks follow the HR mail recipient)."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/users", headers=headers, json={
        "email": "hr.owner.4g@example.com", "name": "HR Owner", "role": "user",
        "default_tenant_id": admin_user.default_tenant_id, "password": "TestPass123",
    })
    assert r.status_code == 201, r.text
    hr_user = r.json()
    r = await client.put(f"/api/v1/tenants/{admin_user.default_tenant_id}",
                           headers=headers, json={"hr_notify_user_id": hr_user["id"]})
    assert r.status_code == 200, r.text
    try:
        emp = await _create_employee(
            client, headers, first_name="Owned", last_name="ByHr",
            email="owned.byhr@example.test",
        )
        tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
        assert tasks and all(t["owner_user_id"] == hr_user["id"] for t in tasks)
    finally:
        # Leave the shared tenant as this test found it — other files rely on
        # the unset default.
        r = await client.put(f"/api/v1/tenants/{admin_user.default_tenant_id}",
                               headers=headers, json={"hr_notify_user_id": None})
        assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_changed_permit_expiry_spawns_new_task(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    first_expiry = date.today() + timedelta(days=120)
    emp = await _create_employee(
        client, headers, first_name="Permit", last_name="Renewer",
        email="permit.renewer@example.test",
        work_permit_required=True, work_permit_expires=first_expiry.isoformat(),
    )
    renewed = date.today() + timedelta(days=500)
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"work_permit_expires": renewed.isoformat()})
    assert r.status_code == 200, r.text

    tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
    permit_tasks = [t for t in tasks if t["title"].startswith("Work permit expires")]
    assert {t["title"] for t in permit_tasks} == {
        f"Work permit expires {first_expiry.isoformat()} — renew (Permit Renewer)",
        f"Work permit expires {renewed.isoformat()} — renew (Permit Renewer)",
    }

    # An unrelated update (same expiry included implicitly) spawns nothing new.
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"position": "Chef"})
    assert r.status_code == 200
    tasks_after = await _tasks_for_person(client, headers, emp["crm_person_id"])
    assert len(tasks_after) == len(tasks)


# ── Payroll summary ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_payroll_summary_derives_monthly(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    before = (await client.get("/api/v1/staff/payroll/summary", headers=headers)).json()

    fixed = await _create_employee(
        client, headers, first_name="Fixed", last_name="Salary",
        email="fixed.salary@example.test", salary_amount="9500.00",
    )
    hourly = await _create_employee(
        client, headers, first_name="Hourly", last_name="Rated",
        email="hourly.rated@example.test", hourly_rate="38.00",
        working_hours_per_day="7", working_days_per_week=5,
    )
    daily = await _create_employee(
        client, headers, first_name="Daily", last_name="Rated",
        email="daily.rated@example.test", daily_rate="400.00",
        working_days_per_week=5,
    )
    none = await _create_employee(
        client, headers, first_name="No", last_name="Rate",
        email="no.rate@example.test",
    )

    r = await client.get("/api/v1/staff/payroll/summary", headers=headers)
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["tenant_id"] == admin_user.default_tenant_id

    lines = {l["employee_id"]: l for l in after["lines"]}
    # Stored snapshot wins; derived figures follow the information-form formula.
    assert lines[fixed["id"]]["monthly"] == "9500.00"
    assert lines[fixed["id"]]["basis"] == "monthly_salary"
    # 38 × 7 × 5 × 52 ÷ 12 = 5763.33 — the cross-check figure of the form.
    assert lines[hourly["id"]]["monthly"] == "5763.33"
    assert lines[hourly["id"]]["basis"] == "hourly_rate"
    # 400 × 5 × 52 ÷ 12 = 8666.67 (hours cancel out of the daily path).
    assert lines[daily["id"]]["monthly"] == "8666.67"
    assert lines[daily["id"]]["basis"] == "daily_rate"

    assert any(m["employee_id"] == none["id"] for m in after["missing"])
    delta = float(after["total_monthly"]) - float(before["total_monthly"])
    assert round(delta, 2) == round(9500.00 + 5763.33 + 8666.67, 2)

    # Deactivated employees drop out of the wage bill.
    r = await client.put(f"/api/v1/staff/employees/{fixed['id']}", headers=headers,
                         json={"is_active": False})
    assert r.status_code == 200
    final = (await client.get("/api/v1/staff/payroll/summary", headers=headers)).json()
    assert fixed["id"] not in {l["employee_id"] for l in final["lines"]}


@pytest.mark.asyncio
async def test_payroll_summary_is_tenant_bound(client: AsyncClient, admin_user: User,
                                               fern42_user: User):
    """Class 4: the fern42 viewer never sees umber salary lines — and there is
    deliberately no ?tenant= escape on this endpoint."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Umber", last_name="Only",
        email="umber.only@example.test", salary_amount="12345.00",
    )
    farm_view = (await client.get("/api/v1/staff/payroll/summary",
                                  headers=auth_headers(fern42_user))).json()
    assert farm_view["tenant_id"] == fern42_user.default_tenant_id
    assert emp["id"] not in {l["employee_id"] for l in farm_view["lines"]}


# ── Public holidays feed ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_holidays_window_includes_observed_monday(client: AsyncClient, admin_user: User):
    """2026-08-09 (National Women's Day) is a Sunday — §2(1) of the Public
    Holidays Act moves the day off to Monday the 10th, and the library flags it."""
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/leave/holidays?from=2026-08-01&to=2026-08-31", headers=headers)
    assert r.status_code == 200, r.text
    days = {h["holiday_date"]: h for h in r.json()}
    assert "2026-08-09" in days and days["2026-08-09"]["observed"] is False
    assert "2026-08-10" in days and days["2026-08-10"]["observed"] is True
    assert "(observed)" in days["2026-08-10"]["name"].lower()


@pytest.mark.asyncio
async def test_holidays_rejects_bad_windows(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/leave/holidays?from=2026-09-01&to=2026-08-01", headers=headers)
    assert r.status_code == 400
    r = await client.get("/api/v1/leave/holidays?from=2020-01-01&to=2030-01-01", headers=headers)
    assert r.status_code == 400


# ── CRM staff-record references ───────────────────────────────────

@pytest.mark.asyncio
async def test_person_staff_records(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Referenced", last_name="Person",
        email="referenced.person@example.test", position="Gardener",
    )
    r = await client.get(f"/api/v1/persons/{emp['crm_person_id']}/staff-records", headers=headers)
    assert r.status_code == 200, r.text
    records = r.json()
    assert len(records) == 1
    assert records[0] == {
        "employee_id": emp["id"],
        "tenant_id": emp["tenant_id"],
        "position": "Gardener",
        "employment_type": "permanent",
        "is_active": True,
    }

    # The employment FACT is CRM-visible cross-tenant (the operator 2026-07-19)…
    farm_view = (await client.get(
        f"/api/v1/persons/{emp['crm_person_id']}/staff-records",
        headers=auth_headers(fern42_user),
    )).json()
    assert farm_view == records
    # …but the personnel file behind it stays class-4: the staff record 404s
    # from the other tenant.
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}",
                         headers=auth_headers(fern42_user))
    assert r.status_code == 404

    r = await client.get("/api/v1/persons/99999999/staff-records", headers=headers)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_hiring_an_existing_contact_puts_their_birthday_on_the_calendar(
    client: AsyncClient, admin_user: User
):
    """FB3 — the matched branch has to follow the same rule as the created one.

    A new hire is often already in the CRM: a supplier, a guest, someone the operator
    met once. If only freshly created persons got the flag, whether a colleague
    appeared on the team calendar would depend on whether a card happened to
    exist beforehand — which is not a rule anybody could predict or explain.
    """
    # A distinct address on purpose: the session-scoped DB keeps rows across
    # tests, and `test_create_employee_matches_existing_person_by_email` already
    # owns prior.contact@example.test.
    headers = auth_headers(admin_user)
    p = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Supplier", "last_name": "TurnedStaff",
        "primary_email": "supplier.turnedstaff@example.test",
        "birthday": "1988-09-30",
    })
    assert p.json()["show_birthday_in_calendar"] is False  # an ordinary contact

    emp = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Supplier", "last_name": "TurnedStaff",
        "email": "supplier.turnedstaff@example.test",
        "employment_type": "permanent",
        "hire_date": "2026-08-01",
    })
    assert emp.status_code == 201, emp.text
    assert emp.json()["crm_person_id"] == p.json()["id"]  # matched, not duplicated

    person = await _person(client, headers, emp.json()["crm_person_id"])
    assert person["show_birthday_in_calendar"] is True


@pytest.mark.asyncio
async def test_probation_review_task_three_months_in(client: AsyncClient, admin_user: User):
    """FB4 — one conversation three months after the hire date.

    Shaped like the annual review and deliberately unlike it in one respect: no
    recurrence. Probation happens once per employment, so a yearly repeat would
    put "probation review" in the feed of someone who has been here six years.
    """
    headers = auth_headers(admin_user)
    hire = date.today() - timedelta(days=10)   # ten days in, probation still ahead
    emp = await _create_employee(
        client, headers, first_name="Probation", last_name="Newbie",
        email="probation.newbie@example.test", hire_date=hire.isoformat(),
    )
    tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
    by_title = {t["title"]: t for t in tasks}
    probation = by_title.get("Probation review — Probation Newbie")
    assert probation is not None, f"no probation task among {list(by_title)}"
    assert probation["recurrence"] is None
    # Three whole months from the hire date, not 90 days: month arithmetic is
    # what the contract clause means, and add_months is what the leave engine
    # already uses for every other cycle date.
    from app.services import leave_cycles
    assert probation["due_date"].startswith(leave_cycles.add_months(hire, 3).isoformat())


@pytest.mark.asyncio
async def test_probation_task_is_skipped_when_it_would_land_in_the_past(
    client: AsyncClient, admin_user: User
):
    """A backfilled record must not spawn an overdue task.

    The annual review can always be pushed to the NEXT anniversary; a probation
    review has no next one. Creating it in the past would put a red item on the
    notification bell the moment someone enters an employee hired years ago —
    for a conversation that either happened or is long moot.
    """
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Longserving", last_name="Veteran",
        email="longserving.veteran@example.test", hire_date="2021-03-01",
    )
    tasks = await _tasks_for_person(client, headers, emp["crm_person_id"])
    titles = {t["title"] for t in tasks}
    assert "Probation review — Longserving Veteran" not in titles
    # The annual review still appears — it is the one that always has a future date.
    assert "Annual review — Longserving Veteran" in titles
