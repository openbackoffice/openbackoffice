"""Settings API (admin-gated) + aggregated Cockpit calendar (birthdays, tasks,
CRM follow-ups, ZA holidays, Google events) — Session 2.9.
"""
from datetime import date, datetime, time, timedelta

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.core.security import create_access_token


# ── Settings API ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_settings_put_requires_admin(client: AsyncClient, fern42_user):
    r = await client.put(
        "/api/v1/settings/google_cal_ics_url",
        json={"value": "https://example.com/should-not-save.ics"},
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_settings_put_and_get_roundtrip_as_admin(client: AsyncClient, admin_user):
    put = await client.put(
        "/api/v1/settings/some_test_key",
        json={"value": "some-value"},
        headers=auth_headers(admin_user),
    )
    assert put.status_code == 200
    assert put.json() == {"key": "some_test_key", "value": "some-value"}

    listed = await client.get("/api/v1/settings", headers=auth_headers(admin_user))
    assert {"key": "some_test_key", "value": "some-value"} in listed.json()


# ── Calendar aggregation ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_calendar_includes_opted_in_birthday(client: AsyncClient, admin_user):
    soon = date.today() + timedelta(days=5)
    r = await client.post(
        "/api/v1/persons",
        json={
            "first_name": "Birthday", "last_name": "Person",
            "birthday": soon.replace(year=1990).isoformat(),
            "show_birthday_in_calendar": True,
        },
        headers=auth_headers(admin_user),
    )
    assert r.status_code == 201
    person_id = r.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    assert cal.status_code == 200
    ids = {e["id"] for e in cal.json()["entries"]}
    assert f"birthday-{person_id}" in ids


@pytest.mark.asyncio
async def test_calendar_excludes_birthday_when_not_opted_in(client: AsyncClient, admin_user):
    soon = date.today() + timedelta(days=6)
    r = await client.post(
        "/api/v1/persons",
        json={
            "first_name": "NoOptIn", "last_name": "Person",
            "birthday": soon.replace(year=1990).isoformat(),
            "show_birthday_in_calendar": False,
        },
        headers=auth_headers(admin_user),
    )
    person_id = r.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    ids = {e["id"] for e in cal.json()["entries"]}
    assert f"birthday-{person_id}" not in ids


@pytest.mark.asyncio
async def test_calendar_birthday_cross_tenant_visible(client: AsyncClient, admin_user, fern42_user):
    """CRM contacts are cross-tenant (decision 2026-07-10, Optimierungsrunde CRM):
    birthdays follow the opt-in flag and appear for EVERY user regardless of the
    contact's tenant badge."""
    soon = date.today() + timedelta(days=7)
    r = await client.post(
        "/api/v1/persons",
        json={
            "first_name": "Fern42Badged", "last_name": "Birthday",
            "birthday": soon.replace(year=1990).isoformat(),
            "show_birthday_in_calendar": True,
        },
        headers=auth_headers(fern42_user),
    )
    person_id = r.json()["id"]

    # Both users see the birthday — contact tenant is a badge, not a filter
    for user in (admin_user, fern42_user):
        cal = await client.get("/api/v1/calendar", headers=auth_headers(user))
        ids = {e["id"] for e in cal.json()["entries"]}
        assert f"birthday-{person_id}" in ids


def test_za_holidays_include_new_years_day():
    # Unit-tests the holiday helper directly with a fixed date range instead
    # of a "next N days from today" window through the HTTP layer — the max
    # gap between consecutive ZA public holidays is well within the /calendar
    # `days` cap, but asserting on a fixed, known holiday is fully
    # deterministic regardless of which day the suite happens to run.
    from app.services.calendar_aggregator import _get_holidays

    entries = _get_holidays(date(2026, 1, 1), date(2026, 1, 1))
    assert any(e.type == "holiday" and e.entry_date == date(2026, 1, 1) for e in entries)


@pytest.mark.asyncio
async def test_calendar_includes_due_task(client: AsyncClient, admin_user):
    due = (datetime.utcnow() + timedelta(days=3)).isoformat()
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Aggregated calendar task", "due_date": due, "visibility": "company"},
        headers=auth_headers(admin_user),
    )
    task_id = r.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    ids = {e["id"] for e in cal.json()["entries"]}
    assert f"task-{task_id}" in ids


@pytest.mark.asyncio
async def test_calendar_excludes_other_users_private_task(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    colleague = await create_user_via_api(client, auth_headers(admin_user), umber.id, "cal_colleague@example.com")
    from app.core.security import create_access_token
    colleague_headers = {"Authorization": f"Bearer {create_access_token(str(colleague['id']))}"}

    due = (datetime.utcnow() + timedelta(days=4)).isoformat()
    r = await client.post(
        "/api/v1/tasks",
        json={"title": "Colleague private task", "due_date": due, "visibility": "private"},
        headers=colleague_headers,
    )
    task_id = r.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    ids = {e["id"] for e in cal.json()["entries"]}
    assert f"task-{task_id}" not in ids


@pytest.mark.asyncio
async def test_calendar_includes_follow_up_task_from_note(client: AsyncClient, admin_user):
    """Since Session 10 a note's follow-up date spawns a real task — the
    calendar surfaces it through the task layer (contact as subtitle),
    not through a follow-up layer of its own anymore."""
    person = await client.post(
        "/api/v1/persons",
        json={"first_name": "FollowUp", "last_name": "Target"},
        headers=auth_headers(admin_user),
    )
    person_id = person.json()["id"]

    follow_up = (date.today() + timedelta(days=2)).isoformat()
    note = await client.post(
        f"/api/v1/persons/{person_id}/notes",
        json={"content": "Check back in", "follow_up_date": follow_up},
        headers=auth_headers(admin_user),
    )
    note_id = note.json()["id"]

    tasks = await client.get(
        "/api/v1/tasks",
        params={"contact_id": person_id, "contact_type": "person"},
        headers=auth_headers(admin_user),
    )
    follow_task = next(t for t in tasks.json() if t["crm_note_id"] == note_id)

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    entries = {e["id"]: e for e in cal.json()["entries"]}
    assert f"task-{follow_task['id']}" in entries
    assert "FollowUp Target" in (entries[f"task-{follow_task['id']}"]["subtitle"] or "")
    # A task with a contact and no document of its own still links to the contact.
    assert entries[f"task-{follow_task['id']}"]["link"] == f"/contacts/persons/{person_id}"


@pytest.mark.asyncio
async def test_calendar_task_links_to_its_own_document(client: AsyncClient, admin_user):
    """FB3 — the calendar ignored `Task.links` entirely.

    FB1 gave every generated invoice a "Send invoice X" reminder carrying
    `/finance/invoices/{id}`. The aggregator never read that field, so the one
    task whose entire purpose is "open this document and send it" pointed at
    the dashboard — clickable, and useless. the operator found it on the first
    Thursday it fired.
    """
    due = (datetime.combine(date.today() + timedelta(days=1), time(9, 0))).isoformat()
    task = await client.post(
        "/api/v1/tasks",
        json={
            "title": "Send invoice INV_F20260901xx",
            "due_date": due,
            "visibility": "company",
            "links": ["/finance/invoices/4242"],
        },
        headers=auth_headers(admin_user),
    )
    assert task.status_code == 201, task.text
    task_id = task.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    entry = {e["id"]: e for e in cal.json()["entries"]}[f"task-{task_id}"]
    assert entry["link"] == "/finance/invoices/4242"


@pytest.mark.asyncio
async def test_calendar_task_ignores_external_links_as_routes(client: AsyncClient, admin_user):
    """`links` also holds OneDrive URLs. Handing one to the router would produce
    a route, not a navigation — so only in-app paths are eligible."""
    due = (datetime.combine(date.today() + timedelta(days=1), time(9, 0))).isoformat()
    task = await client.post(
        "/api/v1/tasks",
        json={
            "title": "Read the signed contract",
            "due_date": due,
            "visibility": "company",
            "links": ["https://onedrive.live.com/some-file.pdf"],
        },
        headers=auth_headers(admin_user),
    )
    task_id = task.json()["id"]

    cal = await client.get("/api/v1/calendar", headers=auth_headers(admin_user))
    entry = {e["id"]: e for e in cal.json()["entries"]}[f"task-{task_id}"]
    # SNAG-1 (2026-08-27): the fallback is the task's own card, not the dashboard.
    # What this test guards is unchanged — an external URL must never become an
    # in-app route — but "not a route" used to mean "the front page", which sent
    # every calendar task entry to a screen that says nothing about the task.
    assert entry["link"] == f"/board?task={task_id}"


@pytest.mark.asyncio
async def test_calendar_requires_auth(client: AsyncClient):
    r = await client.get("/api/v1/calendar")
    assert r.status_code == 401


# ── Staff absences on the aggregated calendar (Session 4d) ───────────────────

async def _employee_with_absence(
    client: AsyncClient, headers: dict, first_name: str, start: str, end: str,
    leave_type_code: str = "sick",
) -> dict:
    types = {
        t["code"]: t
        for t in (await client.post("/api/v1/leave/types/seed-defaults", headers=headers)).json()
    }
    emp = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": first_name, "last_name": "Absentee",
        "employment_type": "permanent", "hire_date": "2024-01-01",
    })).json()
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types[leave_type_code]["id"],
        "start_date": start, "end_date": end, "record_as_approved": True,
    })
    assert r.status_code == 201, r.text
    return emp


@pytest.mark.asyncio
async def test_absences_appear_on_calendar_across_both_tenants(
    client: AsyncClient, admin_user, fern42_user
):
    """the operator 2026-07-16: absences are cross-tenant on the calendar, because the
    two companies share people — "jeder springt dort ein, wo es hilfe braucht".
    A NARROW exception to staff's tenant binding; everything else stays bound."""
    umber_headers = auth_headers(admin_user)
    farm_admin = await create_user_via_api(
        client, umber_headers, fern42_user.default_tenant_id,
        email="cal_farm_admin@example.com", role="admin",
    )
    farm_headers = {"Authorization": f"Bearer {create_access_token(str(farm_admin['id']))}"}

    await _employee_with_absence(client, umber_headers, "UmberAway", "2026-08-10", "2026-08-11")
    await _employee_with_absence(client, farm_headers, "FarmAway", "2026-08-10", "2026-08-11")

    # The Fern42 user sees BOTH — that is the whole point of the exception.
    r = await client.get("/api/v1/calendar?start=2026-08-10&end=2026-08-11", headers=farm_headers)
    assert r.status_code == 200, r.text
    titles = [e["title"] for e in r.json()["entries"] if e["type"] == "absence"]
    assert any("UmberAway" in t for t in titles)
    assert any("FarmAway" in t for t in titles)


@pytest.mark.asyncio
async def test_absence_entries_never_reveal_the_leave_type(client: AsyncClient, admin_user):
    """Sick leave is health information and this widget sits on the home page all
    day. The planning fact (who is away) crosses the company line; the medical
    one does not."""
    headers = auth_headers(admin_user)
    await _employee_with_absence(client, headers, "Private", "2026-09-07", "2026-09-08",
                                 leave_type_code="sick")
    r = await client.get("/api/v1/calendar?start=2026-09-07&end=2026-09-08", headers=headers)
    absences = [e for e in r.json()["entries"] if e["type"] == "absence"]
    assert absences, "expected the absence to show up at all"
    for entry in absences:
        blob = f"{entry['title']} {entry['subtitle'] or ''}".lower()
        assert "sick" not in blob
        assert entry["link"] == "/staff/absences"


@pytest.mark.asyncio
async def test_absence_spans_every_day_of_the_range(client: AsyncClient, admin_user):
    """"Who is here today" has to be answerable on each day, not just day one.
    Since CAL-BARS-1 that is ONE entry covering the whole leave (a bar), full
    days at both ends, and it keeps its real start even when the window opens
    in the middle of it, so the widget can show "continues from earlier"."""
    headers = auth_headers(admin_user)
    await _employee_with_absence(client, headers, "Spanning", "2026-10-05", "2026-10-07")
    r = await client.get("/api/v1/calendar?start=2026-10-06&end=2026-10-12", headers=headers)
    mine = [e for e in r.json()["entries"] if e["type"] == "absence" and "Spanning" in e["title"]]
    assert len(mine) == 1
    assert (mine[0]["entry_date"], mine[0]["end_date"]) == ("2026-10-05", "2026-10-07")
    assert mine[0]["start_half"] is False and mine[0]["end_half"] is False
    assert mine[0]["group_key"].startswith("employee-")


@pytest.mark.asyncio
async def test_one_day_absence_stays_a_chip(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    await _employee_with_absence(client, headers, "OneDay", "2026-10-14", "2026-10-14")
    r = await client.get("/api/v1/calendar?start=2026-10-12&end=2026-10-18", headers=headers)
    mine = [e for e in r.json()["entries"] if e["type"] == "absence" and "OneDay" in e["title"]]
    assert [(e["entry_date"], e["end_date"]) for e in mine] == [("2026-10-14", None)]


def test_google_last_day_treats_dtend_as_exclusive():
    """A three-day all-day trip used to appear on its first day only, because
    the end was never read. DTEND is exclusive in iCal, for dates and for a
    timed event that ends at midnight."""
    from app.services.external_calendars import last_day

    assert last_day(date(2026, 10, 14), date(2026, 10, 17)) == date(2026, 10, 16)
    assert last_day(date(2026, 10, 14), date(2026, 10, 15)) == date(2026, 10, 14)
    assert last_day(date(2026, 10, 14), None) == date(2026, 10, 14)
    assert last_day(datetime(2026, 10, 14, 9), datetime(2026, 10, 14, 10)) == date(2026, 10, 14)
    assert last_day(datetime(2026, 10, 14, 22), datetime(2026, 10, 15, 2)) == date(2026, 10, 15)
    assert last_day(datetime(2026, 10, 14, 22), datetime(2026, 10, 15, 0)) == date(2026, 10, 14)


@pytest.mark.asyncio
async def test_calendar_shows_work_anniversaries(client: AsyncClient, admin_user):
    """FB4 — the hire-date anniversary, next to the birthday layer.

    the operator asked for both in the same breath, and they are the same kind of
    fact: a date worth knowing about a colleague. The count is what makes it
    useful, so the title has to carry it.
    """
    headers = auth_headers(admin_user)
    # Three years ago, a few days out — inside the calendar's default window.
    hire = date.today().replace(year=date.today().year - 3) + timedelta(days=3)
    emp = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Anni", "last_name": "Versary",
        "employment_type": "permanent",
        "hire_date": hire.isoformat(),
    })
    assert emp.status_code == 201, emp.text

    cal = await client.get("/api/v1/calendar", headers=headers)
    assert cal.status_code == 200
    anniversaries = [e for e in cal.json()["entries"] if e["type"] == "work_anniversary"]
    mine = [e for e in anniversaries if "Anni Versary" in e["title"]]
    assert len(mine) == 1, f"expected one anniversary entry, got {mine}"
    assert mine[0]["title"] == "Anni Versary — 3 years"
    assert mine[0]["link"] == f"/staff/{emp.json()['id']}"


@pytest.mark.asyncio
async def test_calendar_has_no_zeroth_anniversary(client: AsyncClient, admin_user):
    """Someone hired this week has no anniversary — that is their start date.

    Without the `years >= 1` guard every new hire would get a "— 0 years" entry
    on the day they arrive, competing with the onboarding tasks that already
    cover it.
    """
    headers = auth_headers(admin_user)
    emp = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Brandnew", "last_name": "Starter",
        "employment_type": "permanent",
        "hire_date": (date.today() + timedelta(days=2)).isoformat(),
    })
    assert emp.status_code == 201, emp.text

    cal = await client.get("/api/v1/calendar", headers=headers)
    titles = [e["title"] for e in cal.json()["entries"] if e["type"] == "work_anniversary"]
    assert not any("Brandnew Starter" in t for t in titles)
