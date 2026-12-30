"""END-EMP-1: the end of an employment, and everything that follows its date."""
import io
from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from pypdf import PdfReader
from sqlmodel import select

from app.core.timezone import business_today
from app.models.employee import Employee
from app.models.user import User
from app.services import employment_end
from tests.conftest import auth_headers, create_user_with_modules

API = "/api/v1/staff/employees"


async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    r = await client.post(API, headers=headers, json={
        "first_name": "Edda", "last_name": "Ending", "employment_type": "permanent",
        "hire_date": "2024-02-01", "salary_amount": "5000", **overrides,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _end(client, headers, emp_id, last: date, end: date, **extra):
    return await client.put(f"{API}/{emp_id}/employment-end", headers=headers, json={
        "last_working_day": last.isoformat(), "employment_end_date": end.isoformat(),
        "reason": "mutual_agreement", **extra,
    })


@pytest.mark.asyncio
async def test_released_today_paid_until_later_stays_active(client, admin_user: User):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    today = business_today()
    r = await _end(client, h, emp["id"], today, today + timedelta(days=30),
                   document_url="https://example.com/agreement.pdf")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_active"] is True
    assert body["last_working_day"] == today.isoformat()
    assert body["termination_reason"] == "mutual_agreement"

    docs = (await client.get(f"{API}/{emp['id']}/documents", headers=h)).json()
    assert [(d["doc_type"], d["external_url"]) for d in docs] == [
        ("termination", "https://example.com/agreement.pdf")]
    log = (await client.get(f"{API}/{emp['id']}/change-log", headers=h)).json()
    assert {"last_working_day", "employment_end_date", "termination_reason"} <= {
        e["field"] for e in log["entries"]}


@pytest.mark.asyncio
async def test_the_job_deactivates_the_day_after_and_not_before(client, admin_user, fixture_session):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    end = business_today() + timedelta(days=30)
    await _end(client, h, emp["id"], business_today(), end)

    async def active() -> bool:
        return (await client.get(f"{API}/{emp['id']}", headers=h)).json()["is_active"]

    await employment_end.deactivate_ended(fixture_session, today=end)
    assert await active() is True                      # the end date is still employed
    # Three days late: the box was off, the run catches up.
    await employment_end.deactivate_ended(fixture_session, today=end + timedelta(days=3))
    assert await active() is False


@pytest.mark.asyncio
async def test_a_past_end_deactivates_at_once_and_a_corrected_one_takes_it_back(client, admin_user):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    today = business_today()
    past = today - timedelta(days=5)
    assert (await _end(client, h, emp["id"], past, past)).json()["is_active"] is False
    # Reactivating by the switch would be undone by the next run, so it is refused.
    r = await client.put(f"{API}/{emp['id']}", headers=h, json={"is_active": True})
    assert r.status_code == 409
    assert (await _end(client, h, emp["id"], past, today)).json()["is_active"] is True


@pytest.mark.asyncio
async def test_a_record_deactivated_by_hand_stays_inactive(client, admin_user):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    await client.put(f"{API}/{emp['id']}", headers=h, json={"is_active": False})
    today = business_today()
    r = await _end(client, h, emp["id"], today, today + timedelta(days=9))
    assert r.json()["is_active"] is False


@pytest.mark.asyncio
async def test_undo_clears_the_end_and_reactivates(client, admin_user):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    url = f"{API}/{emp['id']}/employment-end"
    assert (await client.delete(url, headers=h)).status_code == 409
    past = business_today() - timedelta(days=5)
    await _end(client, h, emp["id"], past, past)
    body = (await client.delete(url, headers=h)).json()
    assert (body["is_active"], body["employment_end_date"], body["termination_reason"]) == (True, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"last_working_day": "2026-02-01"},                # after the end
    {"last_working_day": "2024-01-31"},                # before the hire date
    {"reason": "because"},
    {"document_url": "javascript:alert(1)"},
])
async def test_contradictions_are_refused(client, admin_user, change):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    r = await client.put(f"{API}/{emp['id']}/employment-end", headers=h, json={
        "last_working_day": "2026-01-15", "employment_end_date": "2026-01-31",
        "reason": "resignation", **change,
    })
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_tenant_isolation_and_view_only(client, admin_user, fern42_user):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    day = date(2026, 1, 31)
    other = auth_headers(fern42_user)
    assert (await _end(client, other, emp["id"], day, day)).status_code == 404
    assert (await client.delete(f"{API}/{emp['id']}/employment-end", headers=other)).status_code == 404
    r = await client.get(f"{API}/{emp['id']}/final-leave", headers=other, params={"end_date": "2026-01-31"})
    assert r.status_code == 404
    reader = await create_user_with_modules(
        client, h, admin_user.default_tenant_id, "end-emp-reader@example.com", {"staff": "view"})
    assert (await _end(client, reader, emp["id"], day, day)).status_code == 403


@pytest.mark.asyncio
async def test_the_certificate_takes_the_recorded_end(client, admin_user):
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    end = business_today() + timedelta(days=40)

    async def text(**params) -> str:
        r = await client.get(f"{API}/{emp['id']}/certificate-of-service/pdf", headers=h, params=params)
        assert r.status_code == 200, r.text
        return "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)

    await _end(client, h, emp["id"], business_today(), end)
    printed = await text()
    assert end.strftime("%d %B %Y") in printed
    # The stored reason never prints on its own: only at the employee's request.
    assert "Reason for termination" not in printed
    assert "15 March 2025" in await text(end_date="2025-03-15")
    # The reference does not certify days that have not happened yet.
    prefill = (await client.get(f"{API}/{emp['id']}/powc/prefill", headers=h)).json()
    assert prefill["period_to"] <= business_today().isoformat()


@pytest.mark.asyncio
async def test_final_leave_counts_what_was_earned(client, admin_user):
    h = auth_headers(admin_user)
    types = (await client.post("/api/v1/leave/types/seed-defaults", headers=h)).json()
    annual = next(t for t in types if t["code"] == "annual")
    emp = await _employee(client, h)
    policy = (await client.post(
        f"/api/v1/leave/employees/{emp['id']}/policies/{annual['id']}",
        headers=h, params={"as_of": "2025-03-01"})).json()
    await client.patch(f"/api/v1/leave/policies/{policy['id']}", headers=h,
                       json={"entitled_days": "21", "carry_over_from_previous": "2"})
    r = await client.post("/api/v1/leave/requests", headers=h, json={
        "employee_id": emp["id"], "leave_type_id": annual["id"],
        "start_date": "2025-03-03", "end_date": "2025-03-07", "record_as_approved": True})
    assert r.status_code == 201, r.text

    async def final(day: str) -> dict:
        r = await client.get(f"{API}/{emp['id']}/final-leave", headers=h, params={"end_date": day})
        assert r.status_code == 200, r.text
        return r.json()

    # Hired on 1 February: 31 January is the last day of a FULL leave year.
    full = await final("2026-01-31")
    assert full["cycle_start"] == "2025-02-01"
    assert [Decimal(full[k]) for k in ("earned_days", "carry_over_days", "used_days", "outstanding_days")] \
        == [Decimal(21), Decimal(2), Decimal(5), Decimal(18)]
    # 1 February to 2 July 2025 is 152 of 365 days.
    part = await final("2025-07-02")
    assert Decimal(part["earned_days"]) == Decimal("8.75")
    assert Decimal(part["outstanding_days"]) == Decimal("5.75")
    # Leave approved past the end is named, and more taken than earned goes negative.
    early = await final("2025-03-05")
    assert early["approved_after_end"] == 1
    assert Decimal(early["outstanding_days"]) < 0


@pytest.mark.asyncio
async def test_no_final_leave_without_a_quota(client, admin_user):
    h = auth_headers(admin_user)
    await client.post("/api/v1/leave/types/seed-defaults", headers=h)
    emp = await _employee(client, h, employment_type="casual")
    r = await client.get(f"{API}/{emp['id']}/final-leave", headers=h, params={"end_date": "2026-01-31"})
    assert r.json()["applies"] is False


@pytest.mark.asyncio
async def test_the_scheduled_run_writes_through_its_own_session(monkeypatch, client, admin_user, fixture_session):
    """`run_tick` opens the app's session; here it gets the suite's database."""
    h = auth_headers(admin_user)
    emp = await _employee(client, h)
    yesterday = business_today() - timedelta(days=1)
    row = (await fixture_session.exec(select(Employee).where(Employee.id == emp["id"]))).one()
    row.employment_end_date = yesterday
    fixture_session.add(row)
    await fixture_session.commit()

    class Shared:
        async def __aenter__(self):
            return fixture_session

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(employment_end, "AsyncSessionLocal", Shared)
    await employment_end.run_tick()
    assert (await client.get(f"{API}/{emp['id']}", headers=h)).json()["is_active"] is False
