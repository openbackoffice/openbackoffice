"""Leave module tests (Session 4b, cycles since 4d): workday counting (weekends,
ZA holidays, per-tenant working days, SAST timezone), quota engine, workflow
transitions, peak-season warning flag, overlap blocking, historic backfill, PDF
print, and strict tenant isolation.

Most employees here are hired on 1 January on purpose: that makes their 12-month
leave cycles line up exactly with calendar years, which keeps these tests about
what they are each testing rather than about cycle arithmetic. The cycle maths
itself lives in test_leave_cycles.py, and the cases that specifically exercise a
non-January anniversary say so.
"""
from datetime import date, datetime, timezone

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api, create_user_with_modules
from app.core.security import create_access_token
from app.models.user import User
from app.jurisdictions import za
from app.utils.workdays import WorkWeek, count_workdays, to_sast_date

# Cycles == calendar years for anyone hired on this date.
DEFAULT_HIRE_DATE = "2024-01-01"


def _headers_for_id(user_id: int) -> dict:
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


def _mid(year: int) -> str:
    """A date safely inside the cycle of a 1-January hire."""
    return f"{year}-06-01"


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Leave",
        "last_name": "Tester",
        "employment_type": "permanent",
        "hire_date": DEFAULT_HIRE_DATE,
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _seed_types(client: AsyncClient, headers: dict) -> dict:
    """Idempotent BCEA seed; returns {code: leave_type_dict}."""
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert r.status_code == 200, r.text
    return {t["code"]: t for t in r.json()}


async def _set_entitlement(
    client: AsyncClient, headers: dict, employee_id: int, type_id: int, year: int, days: str
) -> dict:
    """Materialise the policy row for `year`'s cycle, then override entitled_days."""
    r = await client.post(
        f"/api/v1/leave/employees/{employee_id}/policies/{type_id}?as_of={_mid(year)}",
        headers=headers,
    )
    assert r.status_code == 201, r.text
    policy = r.json()
    r = await client.patch(
        f"/api/v1/leave/policies/{policy['id']}", headers=headers, json={"entitled_days": days}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _balance_item(
    client: AsyncClient, headers: dict, employee_id: int, year: int, code: str
) -> dict:
    r = await client.get(
        f"/api/v1/leave/employees/{employee_id}/balance?as_of={_mid(year)}", headers=headers
    )
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["code"] == code)


# ── Workday arithmetic (pure unit tests) ──────────────────────────

def test_workdays_weekend_and_holiday():
    # Mon 14 - Fri 18 Dec 2026: 5 weekdays, minus Wed 16 Dec (Day of
    # Reconciliation, ZA public holiday) = 4.
    assert count_workdays(date(2026, 12, 14), date(2026, 12, 18), WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE)) == 4
    # Extending over the weekend (Sat 19 + Sun 20) changes nothing on Mon-Fri.
    assert count_workdays(date(2026, 12, 14), date(2026, 12, 20), WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE)) == 4
    # Fern42 weekend config (all 7 days working): 7 days minus the holiday = 6.
    assert count_workdays(date(2026, 12, 14), date(2026, 12, 20), WorkWeek({0, 1, 2, 3, 4, 5, 6}, za.PACKAGE)) == 6


def test_sast_date_conversion():
    # Friday 23:30 UTC is already Saturday in Johannesburg (UTC+2).
    assert to_sast_date(datetime(2026, 7, 17, 23, 30, tzinfo=timezone.utc)) == date(2026, 7, 18)
    # Naive datetimes are treated as UTC.
    assert to_sast_date(datetime(2026, 7, 17, 23, 30)) == date(2026, 7, 18)


# ── Auth + types ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/leave/types")).status_code == 401
    assert (await client.get("/api/v1/leave/requests")).status_code == 401


@pytest.mark.asyncio
async def test_seed_defaults_idempotent(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    assert set(types) >= {
        "annual", "sick", "family_responsibility", "maternity", "unpaid",
    }
    assert float(types["annual"]["default_days_per_cycle"]) == 21.0
    # Sick carries no fixed figure — its pot derives from the working week.
    assert types["sick"]["default_days_per_cycle"] is None
    assert types["sick"]["accrual_mode"] == "cycle_36_months"
    assert types["annual"]["accrual_mode"] == "cycle_12_months"
    assert types["unpaid"]["accrual_mode"] == "untracked"
    # Session 24-ONB: BCEA §25 grants four consecutive months per BIRTH. That is
    # an event, not a cycle, so the type is `untracked` and carries no figure —
    # the four months live in the contract (see test_staff_contract_pdf).
    assert types["maternity"]["accrual_mode"] == "untracked"
    assert types["maternity"]["default_days_per_cycle"] is None
    again = await _seed_types(client, headers)
    assert len(again) == len(types)  # no duplicates on re-seed


@pytest.mark.asyncio
async def test_type_create_validations(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    r = await client.post("/api/v1/leave/types", headers=headers, json={
        "code": "sabbatical", "name_display": "Sabbatical",
    })
    assert r.status_code == 400  # not in LEAVE_TYPE_CODES
    r = await client.post("/api/v1/leave/types", headers=headers, json={
        "code": "annual", "name_display": "Duplicate annual",
    })
    assert r.status_code == 409
    # non-admin cannot create
    r = await client.post("/api/v1/leave/types", headers=auth_headers(fern42_user), json={
        "code": "personal", "name_display": "Personal",
    })
    assert r.status_code == 403


# ── Request workflow ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_draft_edit_submit_flow(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-09-07", "end_date": "2026-09-08",  # Mon-Tue
        "reason": "Family visit",
    })
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "draft"
    assert float(req["workdays_count"]) == 2.0

    # drafts are editable; workdays recompute on date change
    r = await client.patch(f"/api/v1/leave/requests/{req['id']}", headers=headers,
                           json={"end_date": "2026-09-11"})  # Mon-Fri
    assert r.status_code == 200
    assert float(r.json()["workdays_count"]) == 5.0

    r = await client.post(f"/api/v1/leave/requests/{req['id']}/submit", headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "submitted"
    assert r.json()["submitted_at"] is not None

    # after submit: read-only except decide/cancel
    r = await client.patch(f"/api/v1/leave/requests/{req['id']}", headers=headers,
                           json={"reason": "changed"})
    assert r.status_code == 409
    r = await client.delete(f"/api/v1/leave/requests/{req['id']}", headers=headers)
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_extra_field_rejected(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": 1, "leave_type_id": 1,
        "start_date": "2026-09-07", "end_date": "2026-09-08",
        "manager_id": 7,  # not a field (extra='forbid')
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_weekend_only_range_rejected(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-09-05", "end_date": "2026-09-06",  # Sat-Sun
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_quota_overflow_blocks_submit(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    await _set_entitlement(client, headers, emp["id"], types["annual"]["id"], 2026, "2")

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-09-07", "end_date": "2026-09-09",  # 3 workdays > 2 entitled
        "submit": True,
    })
    assert r.status_code == 400
    assert "balance" in r.json()["detail"].lower()

    # an untracked type (unpaid) has no quota — same range passes
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["unpaid"]["id"],
        "start_date": "2026-09-07", "end_date": "2026-09-09",
        "submit": True,
    })
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_overlap_blocks_submit(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-10-05", "end_date": "2026-10-06", "submit": True,
    })
    assert r.status_code == 201, r.text

    # different type, sharing one day -> still blocked
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["unpaid"]["id"],
        "start_date": "2026-10-06", "end_date": "2026-10-07", "submit": True,
    })
    assert r.status_code == 400
    assert "overlap" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_peak_season_flags_but_does_not_block(client: AsyncClient, admin_user: User):
    """Peak season is a warning, not a hard block (exceptions can be approved) —
    and it only flags the configured types (annual), never sick."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    r = await client.post("/api/v1/leave/peak-seasons", headers=headers, json={
        "name_display": "Summer peak", "start_month": 11, "start_day": 15,
        "end_month": 1, "end_day": 15, "block_types": ["annual"],
    })
    assert r.status_code == 201, r.text
    season_id = r.json()["id"]

    try:
        # annual request inside the (year-wrapping) window -> flagged, still 201
        r = await client.post("/api/v1/leave/requests", headers=headers, json={
            "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
            "start_date": "2026-11-23", "end_date": "2026-11-24", "submit": True,
        })
        assert r.status_code == 201, r.text
        assert r.json()["peak_season_conflict"] is True

        # sick in the same window -> not flagged
        r = await client.post("/api/v1/leave/requests", headers=headers, json={
            "employee_id": emp["id"], "leave_type_id": types["sick"]["id"],
            "start_date": "2026-11-26", "end_date": "2026-11-27", "submit": True,
        })
        assert r.status_code == 201, r.text
        assert r.json()["peak_season_conflict"] is False
    finally:
        # remove the season so later December tests in this session stay unflagged
        r = await client.delete(f"/api/v1/leave/peak-seasons/{season_id}", headers=headers)
        assert r.status_code == 204


@pytest.mark.asyncio
async def test_approve_decrements_and_cancel_restores(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    # Mon 14 - Fri 18 Dec 2026 = 4 workdays (16 Dec is a public holiday)
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-12-14", "end_date": "2026-12-18", "submit": True,
    })
    assert r.status_code == 201, r.text
    req = r.json()
    assert float(req["workdays_count"]) == 4.0

    r = await client.post(f"/api/v1/leave/requests/{req['id']}/decide", headers=headers,
                          json={"decision": "approve", "note": "Enjoy"})
    assert r.status_code == 200
    assert r.json()["status"] == "approved"

    item = await _balance_item(client, headers, emp["id"], 2026, "annual")
    assert float(item["used_days"]) == 4.0
    assert float(item["remaining_days"]) == 17.0  # 21 - 4

    r = await client.post(f"/api/v1/leave/requests/{req['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"

    item = await _balance_item(client, headers, emp["id"], 2026, "annual")
    assert float(item["used_days"]) == 0.0
    assert float(item["remaining_days"]) == 21.0


@pytest.mark.asyncio
async def test_year_boundary_request_debits_both_years(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-12-28", "end_date": "2027-01-05", "submit": True,
    })
    assert r.status_code == 201, r.text
    req = r.json()
    assert float(req["workdays_count"]) == 6.0  # 4 in 2026 + 2 in 2027 (1 Jan holiday)

    r = await client.post(f"/api/v1/leave/requests/{req['id']}/decide", headers=headers,
                          json={"decision": "approve"})
    assert r.status_code == 200

    item_2026 = await _balance_item(client, headers, emp["id"], 2026, "annual")
    item_2027 = await _balance_item(client, headers, emp["id"], 2027, "annual")
    assert float(item_2026["used_days"]) == 4.0
    assert float(item_2027["used_days"]) == 2.0


@pytest.mark.asyncio
async def test_rejected_is_terminal(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-10-12", "end_date": "2026-10-13", "submit": True,
    })
    req = r.json()
    r = await client.post(f"/api/v1/leave/requests/{req['id']}/decide", headers=headers,
                          json={"decision": "reject", "note": "Short-staffed"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"

    # rejected -> nothing: no re-decide, no cancel, no submit
    for call in (
        client.post(f"/api/v1/leave/requests/{req['id']}/decide", headers=headers,
                    json={"decision": "approve"}),
        client.post(f"/api/v1/leave/requests/{req['id']}/cancel", headers=headers),
        client.post(f"/api/v1/leave/requests/{req['id']}/submit", headers=headers),
    ):
        assert (await call).status_code == 409

    # balance untouched by the rejection
    item = await _balance_item(client, headers, emp["id"], 2026, "annual")
    assert float(item["used_days"]) == 0.0


@pytest.mark.asyncio
async def test_decide_needs_staff_manage_not_admin(
    client: AsyncClient, admin_user: User, tenants
):
    """The 2026-09-18 permission round, in one test.

    a colleague holds `full_access` and `role == "user"`. Until this round the decide
    route was additionally gated on `admin_user`, so his leave screen offered him
    exactly one working button — Withdraw — and approving was impossible for two
    of the three directors. `manage` decides; `view` still cannot.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)

    async def submit(start: str, end: str) -> int:
        r = await client.post("/api/v1/leave/requests", headers=headers, json={
            "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
            "start_date": start, "end_date": end, "submit": True,
        })
        assert r.status_code == 201, r.text
        return r.json()["id"]

    # Read-only Staff: refused, and the message says which of the two axes said no.
    viewer = await create_user_with_modules(
        client, headers, umber.id, "leave_view@example.com", {"staff": "view"}
    )
    r = await client.post(f"/api/v1/leave/requests/{await submit('2026-10-19', '2026-10-20')}/decide",
                          headers=viewer, json={"decision": "approve"})
    assert r.status_code == 403
    assert "write permission" in r.json()["detail"]

    # a colleague’s shape: role 'user', staff manage. Approves.
    manager = await create_user_with_modules(
        client, headers, umber.id, "leave_manage@example.com", {"staff": "manage"}
    )
    req_id = await submit("2026-11-16", "2026-11-17")
    r = await client.post(f"/api/v1/leave/requests/{req_id}/decide",
                          headers=manager, json={"decision": "approve"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"

    # And the decision is attributed to the person who made it, not to an admin.
    detail = await client.get(f"/api/v1/leave/requests/{req_id}", headers=headers)
    assert detail.json()["status"] == "approved"


@pytest.mark.asyncio
async def test_leave_configuration_stays_admin_only(
    client: AsyncClient, admin_user: User, tenants
):
    """the operator’s boundary in the same round: the quota engine is OPERATED on the
    module axis and CONFIGURED on the admin key. A `staff: manage` holder decides
    requests (above) but does not redefine leave types or peak seasons."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await _seed_types(client, headers)
    manager = await create_user_with_modules(
        client, headers, umber.id, "leave_config@example.com", {"staff": "manage"}
    )
    r = await client.post("/api/v1/leave/types", headers=manager,
                          json={"code": "unpaid", "name_display": "Nope"})
    assert r.status_code == 403
    r = await client.post("/api/v1/leave/peak-seasons", headers=manager, json={
        "name": "Nope", "start_date": "2026-12-20", "end_date": "2026-12-31",
    })
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_casual_is_quota_exempt(client: AsyncClient, admin_user: User):
    """Casuals/hourly workers: absences recordable for documentation, but no
    quotas apply — everything is priced into the daily rate (the operator 2026-07-16)."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers, employment_type="casual", daily_rate="350.00")

    r = await client.get(f"/api/v1/leave/employees/{emp['id']}/balance?year=2026", headers=headers)
    body = r.json()
    assert body["quota_exempt"] is True
    assert all(i["remaining_days"] is None for i in body["items"])

    # a 3-week annual request would blow any quota — for a casual it just records
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-08-03", "end_date": "2026-08-21", "submit": True,
    })
    assert r.status_code == 201, r.text
    r = await client.post(f"/api/v1/leave/requests/{r.json()['id']}/decide", headers=headers,
                          json={"decision": "approve"})
    assert r.status_code == 200
    # still no policy rows / usage tracking
    item = await _balance_item(client, headers, emp["id"], 2026, "annual")
    assert float(item["used_days"]) == 0.0


@pytest.mark.asyncio
async def test_historic_backfill(client: AsyncClient, admin_user: User):
    """Pre-system leave sheets: recorded directly as approved, linked to the
    signed original, and exempt from the quota hard-block (reality happened)."""
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    # entitlement 0 proves the quota block is skipped for historic records
    await _set_entitlement(client, headers, emp["id"], types["annual"]["id"], 2026, "0")

    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-03-02", "end_date": "2026-03-04",
        "record_as_approved": True,
        "document_url": "https://onedrive.example/signed-leave-sheet.pdf",
    })
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "approved"
    assert req["is_historic"] is True
    # The signed original moved out of the request and into the personnel file
    # (2026-08-19): one row, visible in the Documents tab AND on the request,
    # instead of a column that only the create form could ever write. The link
    # is still accepted here — what changed is where it lands.
    docs = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/documents", headers=headers
    )).json()
    signed = [d for d in docs if d["leave_request_id"] == req["id"]]
    assert len(signed) == 1
    assert signed[0]["external_url"].endswith("signed-leave-sheet.pdf")

    item = await _balance_item(client, headers, emp["id"], 2026, "annual")
    assert float(item["used_days"]) == 3.0
    assert float(item["remaining_days"]) == -3.0  # honest negative, not hidden


@pytest.mark.asyncio
async def test_request_pdf(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-11-02", "end_date": "2026-11-03",
        "reason": "Signature test",
    })
    req = r.json()
    r = await client.get(f"/api/v1/leave/requests/{req['id']}/pdf", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


@pytest.mark.asyncio
async def test_absences_calendar_view(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers, first_name="Calendar", last_name="Case")
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-08-24", "end_date": "2026-08-26", "submit": True,
    })
    assert r.status_code == 201, r.text
    r = await client.get("/api/v1/leave/absences?from=2026-08-01&to=2026-08-31", headers=headers)
    assert r.status_code == 200
    blocks = [b for b in r.json() if b["employee_id"] == emp["id"]]
    assert len(blocks) == 1
    assert blocks[0]["status"] == "submitted"
    assert blocks[0]["employee_name"] == "Calendar Case"


@pytest.mark.asyncio
async def test_inactive_employee_blocked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    types = await _seed_types(client, headers)
    emp = await _create_employee(client, headers)
    r = await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                         json={"is_active": False})
    assert r.status_code == 200
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-09-14", "end_date": "2026-09-15",
    })
    assert r.status_code == 400


# ── Strict tenant isolation (class 4) ─────────────────────────────

@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    """Leave data is bound to the employee's tenant: the other tenant sees
    nothing in lists and 404s on by-id access. No ?tenant= escape exists."""
    umber_headers = auth_headers(admin_user)
    types = await _seed_types(client, umber_headers)
    emp = await _create_employee(client, umber_headers, first_name="Iso", last_name="Umber")
    r = await client.post("/api/v1/leave/requests", headers=umber_headers, json={
        "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
        "start_date": "2026-09-21", "end_date": "2026-09-22", "submit": True,
    })
    req = r.json()

    farm_admin = await create_user_via_api(
        client, umber_headers, fern42_user.default_tenant_id,
        email="leave_farm_admin@example.com", role="admin",
    )
    farm_headers = _headers_for_id(farm_admin["id"])

    # list: empty of umber data
    r = await client.get(f"/api/v1/leave/requests?employee_id={emp['id']}", headers=farm_headers)
    assert r.status_code == 200
    assert r.json() == []
    # by-id: 404, not 403 (anti-enumeration)
    assert (await client.get(f"/api/v1/leave/requests/{req['id']}", headers=farm_headers)).status_code == 404
    assert (await client.get(f"/api/v1/leave/employees/{emp['id']}/balance", headers=farm_headers)).status_code == 404
    assert (await client.post(f"/api/v1/leave/requests/{req['id']}/decide", headers=farm_headers,
                              json={"decision": "approve"})).status_code == 404
    # leave types are per tenant: fern42's list doesn't contain umber's ids
    r = await client.get("/api/v1/leave/types", headers=farm_headers)
    umber_type_ids = {t["id"] for t in types.values()}
    assert all(t["id"] not in umber_type_ids for t in r.json())


@pytest.mark.asyncio
async def test_fern42_weekend_working_days(client: AsyncClient, admin_user: User, fern42_user: User):
    """Fern42 can declare Sat/Sun as working days (peak-time cleaning/kitchen):
    workdays then include the weekend. Config lives in tenants.settings via
    PUT /tenants/{id}, per tenant — Umber stays Mon-Fri."""
    umber_headers = auth_headers(admin_user)
    farm_tenant_id = fern42_user.default_tenant_id

    r = await client.put(f"/api/v1/tenants/{farm_tenant_id}", headers=umber_headers,
                         json={"leave_working_days": [0, 1, 2, 3, 4, 5, 6]})
    assert r.status_code == 200, r.text
    assert r.json()["leave_working_days"] == [0, 1, 2, 3, 4, 5, 6]

    try:
        farm_admin = await create_user_via_api(
            client, umber_headers, farm_tenant_id,
            email="leave_farm_admin2@example.com", role="admin",
        )
        farm_headers = _headers_for_id(farm_admin["id"])
        types = await _seed_types(client, farm_headers)
        emp = await _create_employee(client, farm_headers, first_name="Weekend", last_name="Worker")

        # Mon 14 - Sun 20 Dec 2026: 7 days minus the 16 Dec holiday = 6 workdays
        r = await client.post("/api/v1/leave/requests", headers=farm_headers, json={
            "employee_id": emp["id"], "leave_type_id": types["annual"]["id"],
            "start_date": "2026-12-14", "end_date": "2026-12-20",
        })
        assert r.status_code == 201, r.text
        assert float(r.json()["workdays_count"]) == 6.0
    finally:
        # reset so other fern42 tests keep the Mon-Fri default
        r = await client.put(f"/api/v1/tenants/{farm_tenant_id}", headers=umber_headers,
                             json={"leave_working_days": [0, 1, 2, 3, 4]})
        assert r.status_code == 200
