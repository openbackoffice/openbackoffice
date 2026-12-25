"""Self-service magic links (Session 4f): token minting/listing/revoking (authed),
the unauthenticated /self flows (leave request + review prep), single-use
semantics from the 2026-07-19 scope-sync (final submission consumes, draft saves
don't), HR notifications to the tenant's configured user, and the security
properties that matter on an auth-less write path: opaque 404s, no PII in any
public response, employee/tenant derivation from the token alone, rate limiting.

Employees are hired 2024-01-01 like in test_leave.py so leave cycles line up
with calendar years.
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from starlette.requests import Request as StarletteRequest

from tests.conftest import auth_headers, create_user_via_api
from app.api.v1 import self_service
from app.core.security import create_access_token
from app.models.user import User
from app.services import notifications

DEFAULT_HIRE_DATE = "2024-01-01"


# The per-IP limiter would trip across a whole test session (ASGITransport has no
# client IP, so every test shares one bucket) — overridden here, unit-tested below.
@pytest.fixture(autouse=True, scope="module")
def _disable_rate_limit():
    from app.main import app
    app.dependency_overrides[self_service.rate_limit] = lambda: None
    yield
    app.dependency_overrides.pop(self_service.rate_limit, None)


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Self",
        "last_name": "Servicer",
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


async def _mint(
    client: AsyncClient, headers: dict, employee_id: int, purpose: str = "leave_request", **extra
) -> dict:
    r = await client.post(
        f"/api/v1/staff/employees/{employee_id}/access-tokens",
        headers=headers, json={"purpose": purpose, **extra},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _raw_token(created: dict) -> str:
    return created["url"].rsplit("/self/", 1)[1]


def _future(days_from_now: int) -> str:
    return (date.today() + timedelta(days=days_from_now)).isoformat()


def _future_of(iso_day: str, days: int) -> str:
    return (date.fromisoformat(iso_day) + timedelta(days=days)).isoformat()


def _clean_week(weeks_ahead: int = 2) -> tuple[str, str]:
    """Mon..Fri of the first week at least `weeks_ahead` weeks out with no ZA
    public holiday — so the request counts exactly 5 workdays.

    Relative on purpose. Until 2026-09-26 three tests here carried fixed weeks
    (2026-07-27, 2026-09-07, 2026-10-05), and `_check_date_bounds` refuses a
    start more than 60 days back: the July week started failing on ~2026-09-25
    against perfectly correct code. `test_leave_overlap_blocked` below had
    already been rescued from the same trap in FB5.
    """
    from app.utils.workdays import public_holidays_in

    today = date.today()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7) + timedelta(weeks=weeks_ahead - 1)
    holidays = public_holidays_in("ZA", {monday.year, monday.year + 1})
    while any(monday + timedelta(days=i) in holidays for i in range(5)):
        monday += timedelta(weeks=1)
    return monday.isoformat(), (monday + timedelta(days=4)).isoformat()


# ── Minting, listing, revoking (authed side) ─────────────────────

@pytest.mark.asyncio
async def test_mint_requires_auth(client: AsyncClient):
    r = await client.post("/api/v1/staff/employees/1/access-tokens", json={"purpose": "leave_request"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_mint_and_list(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    created = await _mint(client, headers, emp["id"], expires_hours=24)
    assert "/self/" in created["url"]
    assert len(_raw_token(created)) > 40  # token_urlsafe(32) plaintext, shown exactly once

    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/access-tokens", headers=headers)
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["state"] == "active"
    assert rows[0]["purpose"] == "leave_request"
    # The hash never leaves the DB, the plaintext is not recoverable.
    assert "token_hash" not in rows[0]
    assert "url" not in rows[0]


@pytest.mark.asyncio
async def test_mint_validations(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "nonsense"},
    )
    assert r.status_code == 400
    # review_prep needs the review pinned at creation
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "review_prep"},
    )
    assert r.status_code == 400
    # review_id makes no sense on a leave link
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "leave_request", "review_id": 1},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_mint_cross_tenant_404(client: AsyncClient, admin_user: User, fern42_user: User):
    """Class-4 rule holds for link management: another tenant's employee 404s."""
    emp = await _create_employee(client, auth_headers(admin_user))
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=auth_headers(fern42_user), json={"purpose": "leave_request"},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_revoke_kills_link(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])

    r = await client.post(f"/api/v1/staff/access-tokens/{created['id']}/revoke", headers=headers)
    assert r.status_code == 200
    assert r.json()["state"] == "revoked"

    r = await client.get(f"/api/v1/self/{_raw_token(created)}")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "revoked"
    # A dead link reveals nothing.
    assert body["employee_first_name"] is None
    assert body["leave"] is None


# ── Public context ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_unknown_token_opaque_404(client: AsyncClient):
    r = await client.get("/api/v1/self/definitely-not-a-token")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_leave_context_active(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])

    r = await client.get(f"/api/v1/self/{_raw_token(created)}")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "active"
    assert body["purpose"] == "leave_request"
    assert body["employee_first_name"] == "Self"
    assert body["company_name"] == "Umber Works (Pty) Ltd"
    codes = {t["code"] for t in body["leave"]["types"]}
    assert {"annual", "sick"} <= codes
    # Own balance with derivation (scope-sync: yes) ...
    items = {i["code"]: i for i in body["leave"]["balance"]["items"]}
    assert float(items["annual"]["entitled_days"]) == 21.0
    # ... but never bank/ID/salary PII. Guard on the serialized payload so a
    # future field addition can't slip through unnoticed.
    serialized = r.text.lower()
    for needle in ("bank", "salary", "id_number", "tax", "passport", "last_name"):
        assert needle not in serialized, f"public context leaks '{needle}'"


@pytest.mark.asyncio
async def test_expired_token_shows_state_only(client: AsyncClient, admin_user: User, monkeypatch):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    # Born expired, entirely through the API surface (fixture_session mid-test
    # trips the "attached to a different loop" asyncpg error — see test_auth.py).
    monkeypatch.setattr("app.api.v1.staff_access_tokens.DEFAULT_EXPIRES_HOURS", -1)
    created = await _mint(client, headers, emp["id"])

    r = await client.get(f"/api/v1/self/{_raw_token(created)}")
    assert r.status_code == 200
    assert r.json()["state"] == "expired"
    assert r.json()["employee_first_name"] is None
    # Writes refuse outright.
    r = await client.post(
        f"/api/v1/self/{_raw_token(created)}/leave-request",
        json={"leave_type_id": 1, "start_date": _future(10), "end_date": _future(11)},
    )
    assert r.status_code == 410


@pytest.mark.asyncio
async def test_inactive_employee_deactivates_link(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    created = await _mint(client, headers, emp["id"])
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 200, r.text
    r = await client.get(f"/api/v1/self/{_raw_token(created)}")
    assert r.status_code == 200
    assert r.json()["state"] == "revoked"


# ── Leave flow ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_leave_preview_and_submit(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])
    raw = _raw_token(created)

    # Mon-Fri of a week without a ZA holiday, relative to today (see _clean_week).
    start, end = _clean_week()
    r = await client.post(f"/api/v1/self/{raw}/leave-preview", json={
        "leave_type_id": types["annual"]["id"], "start_date": start, "end_date": end,
    })
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["blocking_error"] is None
    assert float(preview["workdays_count"]) == 5.0

    r = await client.post(f"/api/v1/self/{raw}/leave-request", json={
        "leave_type_id": types["annual"]["id"], "start_date": start, "end_date": end,
        "reason": "Family visit",
    })
    assert r.status_code == 201, r.text
    receipt = r.json()
    assert receipt["status"] == "submitted"
    assert float(receipt["workdays_count"]) == 5.0

    # It landed in the real approval queue, attributed to the link, not a user.
    r = await client.get(
        f"/api/v1/leave/requests?employee_id={emp['id']}&status=submitted", headers=headers
    )
    assert r.status_code == 200
    reqs = r.json()
    assert len(reqs) == 1
    assert reqs[0]["created_by_user_id"] is None
    assert reqs[0]["reason"] == "Family visit"

    # Single-use: the submission consumed the token.
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.status_code == 200
    assert r.json()["state"] == "used"


@pytest.mark.asyncio
async def test_leave_flow_spends_time_off_credits_with_half_day(
    client: AsyncClient, admin_user: User
):
    """4h via 4f: the magic-link flow can spend earned credits, including as a
    half day, and the context balance carries the credit tile."""
    from app.utils.workdays import public_holidays_in

    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)

    holidays = public_holidays_in("ZA", {date.today().year, date.today().year - 1})
    worked_on = max(d for d in holidays if d <= date.today())
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        "employee_id": emp["id"], "worked_on": worked_on.isoformat(),
        "occasion": "public_holiday", "days": "0.5",
    })
    assert r.status_code == 201, r.text

    created = await _mint(client, headers, emp["id"])
    raw = _raw_token(created)

    # The context tile derives from the ledger — visible to the employee (D15).
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.status_code == 200
    tile = next(
        i for i in r.json()["leave"]["balance"]["items"] if i["code"] == "time_off_in_lieu"
    )
    assert tile["accrual_basis"] == "credit_based"
    assert float(tile["remaining_days"]) == 0.5

    day = date.today() + timedelta(days=10)
    while day.weekday() > 4 or day in holidays:
        day += timedelta(days=1)
    lieu_id = types["time_off_in_lieu"]["id"]

    # A full day is not covered by the half credit; the preview says so.
    r = await client.post(f"/api/v1/self/{raw}/leave-preview", json={
        "leave_type_id": lieu_id, "start_date": day.isoformat(), "end_date": day.isoformat(),
    })
    assert r.status_code == 200
    assert "Insufficient time-off credits" in (r.json()["blocking_error"] or "")

    # Half a day fits, and half days stay a lieu-only device on this route too.
    r = await client.post(f"/api/v1/self/{raw}/leave-preview", json={
        "leave_type_id": types["annual"]["id"],
        "start_date": day.isoformat(), "end_date": day.isoformat(), "half_day": True,
    })
    assert r.status_code == 200
    assert "only available for time off in lieu" in (r.json()["blocking_error"] or "")

    r = await client.post(f"/api/v1/self/{raw}/leave-request", json={
        "leave_type_id": lieu_id, "start_date": day.isoformat(),
        "end_date": day.isoformat(), "half_day": True,
    })
    assert r.status_code == 201, r.text
    receipt = r.json()
    assert receipt["half_day"] is True
    assert float(receipt["workdays_count"]) == 0.5


@pytest.mark.asyncio
async def test_used_token_after_submit(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])
    raw = _raw_token(created)
    start, end = _clean_week()
    r = await client.post(f"/api/v1/self/{raw}/leave-request", json={
        "leave_type_id": types["annual"]["id"],
        "start_date": start, "end_date": end,
    })
    assert r.status_code == 201, r.text
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.json()["state"] == "used"
    assert r.json()["purpose"] == "leave_request"  # so the page can say "already submitted"
    r = await client.post(f"/api/v1/self/{raw}/leave-request", json={
        "leave_type_id": types["annual"]["id"], "start_date": _future(40), "end_date": _future(41),
    })
    assert r.status_code == 410


@pytest.mark.asyncio
async def test_leave_overlap_blocked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    # Relative to today, not the two fixed dates this test carried until FB5.
    # `upcoming_requests` filters on `end_date >= today`, so the moment the
    # wall clock passed the hardcoded window (2026-08-03..05, which happened on
    # 2026-08-06) the last assertion below started failing against perfectly
    # correct code. A date-dependent test with a literal date is a bomb with a
    # date on it.
    start = (date.today() + timedelta(days=10)).isoformat()
    end = (date.today() + timedelta(days=12)).isoformat()

    first = await _mint(client, headers, emp["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(first)}/leave-request", json={
        "leave_type_id": types["annual"]["id"], "start_date": start, "end_date": end,
    })
    assert r.status_code == 201, r.text

    second = await _mint(client, headers, emp["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(second)}/leave-preview", json={
        "leave_type_id": types["annual"]["id"], "start_date": start, "end_date": end,
    })
    assert r.status_code == 200
    assert "overlaps" in r.json()["blocking_error"].lower()
    r = await client.post(f"/api/v1/self/{_raw_token(second)}/leave-request", json={
        "leave_type_id": types["annual"]["id"], "start_date": start, "end_date": end,
    })
    assert r.status_code == 400
    # The failed attempt did NOT consume the second token.
    r = await client.get(f"/api/v1/self/{_raw_token(second)}")
    assert r.json()["state"] == "active"
    # The context lists the existing request so the employee sees why.
    upcoming = r.json()["leave"]["upcoming_requests"]
    assert any(u["start_date"] == start for u in upcoming)


@pytest.mark.asyncio
async def test_leave_guardrails(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])
    raw = _raw_token(created)
    annual = types["annual"]["id"]

    async def submit(start: str, end: str, type_id: int = annual):
        return await client.post(f"/api/v1/self/{raw}/leave-request", json={
            "leave_type_id": type_id, "start_date": start, "end_date": end,
        })

    # Weekend only -> no working days
    sat = date.today() + timedelta(days=(5 - date.today().weekday()) % 7 or 7)
    r = await submit(sat.isoformat(), (sat + timedelta(days=1)).isoformat())
    assert r.status_code == 400
    assert "no working days" in r.json()["detail"]
    # Longer than 90 days
    r = await submit(_future(10), _future(105))
    assert r.status_code == 400
    # Too far in the past
    r = await submit((date.today() - timedelta(days=90)).isoformat(),
                     (date.today() - timedelta(days=85)).isoformat())
    assert r.status_code == 400
    # end before start
    r = await submit(_future(12), _future(10))
    assert r.status_code == 400
    # Leave type of the OTHER tenant is invisible (404, not 400 — no enumeration)
    r = await submit(_future(10), _future(11), type_id=999999)
    assert r.status_code == 404
    # All of the above left the token alive
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.json()["state"] == "active"


# ── Review prep flow ─────────────────────────────────────────────

async def _open_review(client: AsyncClient, headers: dict, employee_id: int, year: int = 2026) -> dict:
    r = await client.post(
        f"/api/v1/staff/employees/{employee_id}/reviews", headers=headers, json={"year": year}
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_review_prep_draft_then_complete(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = await _open_review(client, headers, emp["id"])
    created = await _mint(client, headers, emp["id"], purpose="review_prep", review_id=review["id"])
    raw = _raw_token(created)

    r = await client.get(f"/api/v1/self/{raw}")
    assert r.status_code == 200
    assert r.json()["purpose"] == "review_prep"
    assert r.json()["review"]["year"] == 2026
    # Manager-side prep is never exposed on the public route.
    assert "manager" not in r.text.lower()

    # Draft save does NOT consume the link (multi-sitting prep).
    r = await client.patch(f"/api/v1/self/{raw}/review-prep", json={
        "employee_highlights": "Learned tiling",
    })
    assert r.status_code == 200
    assert r.json()["completed"] is False
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.json()["state"] == "active"
    assert r.json()["review"]["employee_highlights"] == "Learned tiling"

    # Final submission: saves, releases the employee side, consumes the link.
    r = await client.post(f"/api/v1/self/{raw}/review-prep/complete", json={
        "employee_general": "Looking forward to the conversation",
    })
    assert r.status_code == 200
    assert r.json()["completed"] is True

    r = await client.get(f"/api/v1/staff/reviews/{review['id']}", headers=headers)
    body = r.json()
    assert body["employee_highlights"] == "Learned tiling"      # draft survived
    assert body["employee_general"] == "Looking forward to the conversation"
    assert body["employee_input_released"] is True
    assert body["manager_input_released"] is False

    r = await client.get(f"/api/v1/self/{raw}")
    assert r.json()["state"] == "used"


@pytest.mark.asyncio
async def test_review_prep_completed_review_locks(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = await _open_review(client, headers, emp["id"])
    created = await _mint(client, headers, emp["id"], purpose="review_prep", review_id=review["id"])
    raw = _raw_token(created)

    r = await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers, json={})
    assert r.status_code == 200, r.text

    r = await client.patch(f"/api/v1/self/{raw}/review-prep", json={"employee_general": "late"})
    assert r.status_code == 409
    # Context degrades to a dead link, no review data.
    r = await client.get(f"/api/v1/self/{raw}")
    assert r.json()["state"] == "revoked"
    assert r.json()["review"] is None

    # Minting a NEW link for a completed review refuses too.
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "review_prep", "review_id": review["id"]},
    )
    assert r.status_code == 409


# ── Notifications ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_leave_submit_notifies_configured_user(
    client: AsyncClient, admin_user: User, monkeypatch,
):
    headers = auth_headers(admin_user)
    sent: list[tuple] = []
    monkeypatch.setattr(
        notifications, "send_leave_request_submitted",
        lambda *args, **kwargs: sent.append(args),
    )

    # Configure the recipient on the employee's tenant (settings-JSON field).
    r = await client.put(
        f"/api/v1/tenants/{admin_user.default_tenant_id}", headers=headers,
        json={"hr_notify_user_id": admin_user.id},
    )
    assert r.status_code == 200, r.text
    assert r.json()["hr_notify_user_id"] == admin_user.id

    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    created = await _mint(client, headers, emp["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(created)}/leave-request", json={
        "leave_type_id": types["annual"]["id"],
        "start_date": _clean_week()[0], "end_date": _future_of(_clean_week()[0], 2),
    })
    assert r.status_code == 201, r.text
    assert len(sent) == 1
    to_user, employee_name = sent[0][0], sent[0][1]
    assert to_user.id == admin_user.id
    assert employee_name == "Self Servicer"

    # Unset -> silently skipped, submission still succeeds.
    sent.clear()
    r = await client.put(
        f"/api/v1/tenants/{admin_user.default_tenant_id}", headers=headers,
        json={"hr_notify_user_id": None},
    )
    assert r.status_code == 200
    emp2 = await _create_employee(client, headers)
    created2 = await _mint(client, headers, emp2["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(created2)}/leave-request", json={
        "leave_type_id": types["annual"]["id"],
        "start_date": _clean_week()[0], "end_date": _future_of(_clean_week()[0], 2),
    })
    assert r.status_code == 201, r.text
    assert sent == []


@pytest.mark.asyncio
async def test_hr_notify_user_must_be_active(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.put(
        f"/api/v1/tenants/{admin_user.default_tenant_id}", headers=headers,
        json={"hr_notify_user_id": 999999},
    )
    assert r.status_code == 400


# ── Tenant derivation from the token ─────────────────────────────

@pytest.mark.asyncio
async def test_context_derives_tenant_from_employee(
    client: AsyncClient, admin_user: User, fern42_user: User,
):
    """The public route has no user and no tenant switch: a Fern42 employee's
    link must serve Fern42's leave types, whoever minted or opens it."""
    # Employee creation + type seeding are admin-only; the shared fern42_user is
    # a plain user, so make a throwaway Fern42 admin through the real API.
    farm_admin = await create_user_via_api(
        client, auth_headers(admin_user), fern42_user.default_tenant_id,
        "selfservice_fern42_admin@example.com", role="admin",
    )
    farm_headers = {"Authorization": f"Bearer {create_access_token(str(farm_admin['id']))}"}
    emp = await _create_employee(client, farm_headers, first_name="Farm", last_name="Hand")
    farm_types = await _seed_types(client, farm_headers)
    created = await _mint(client, farm_headers, emp["id"])

    r = await client.get(f"/api/v1/self/{_raw_token(created)}")
    assert r.status_code == 200
    body = r.json()
    assert body["company_name"] == "Fern42 (Pty) Ltd"
    returned_ids = {t["id"] for t in body["leave"]["types"]}
    assert returned_ids == {t["id"] for t in farm_types.values()}


# ── Hard delete removes the whole self-service trail ─────────────

@pytest.mark.asyncio
async def test_employee_hard_delete_cleans_leave_and_tokens(client: AsyncClient, admin_user: User):
    """4a's delete endpoint predates the leave module — an employee with leave
    requests/reviews/tokens used to die on an FK error. Fixed in 4f."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    types = await _seed_types(client, headers)
    review = await _open_review(client, headers, emp["id"])
    created = await _mint(client, headers, emp["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(created)}/leave-request", json={
        "leave_type_id": types["annual"]["id"],
        "start_date": _clean_week(3)[0], "end_date": _future_of(_clean_week(3)[0], 2),
    })
    assert r.status_code == 201, r.text
    prep = await _mint(client, headers, emp["id"], purpose="review_prep", review_id=review["id"])
    r = await client.post(f"/api/v1/self/{_raw_token(prep)}/review-prep/complete", json={
        "employee_general": "note",
    })
    assert r.status_code == 200, r.text

    r = await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)
    assert r.status_code == 204, r.text
    # The whole trail is gone with the employee.
    assert (await client.get(f"/api/v1/self/{_raw_token(created)}")).status_code == 404
    assert (await client.get(f"/api/v1/self/{_raw_token(prep)}")).status_code == 404
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/access-tokens", headers=headers)
    assert r.status_code == 404


# ── Rate limiter unit ────────────────────────────────────────────

def test_rate_limiter_blocks_after_window_budget():
    """The limiter moved to app/core/rate_limit.py in 16-B (the guest receipt
    route needed one too, and a second copy of the same twelve lines is how they
    drift). The claim under test is unchanged: a budget per IP, per window."""
    from fastapi import HTTPException

    def make_request(ip: str) -> StarletteRequest:
        return StarletteRequest({"type": "http", "client": (ip, 1234), "headers": []})

    limiter = self_service.rate_limit
    limiter.reset()
    for _ in range(limiter.max_requests):
        limiter(make_request("203.0.113.7"))
    with pytest.raises(HTTPException) as exc:
        limiter(make_request("203.0.113.7"))
    assert exc.value.status_code == 429
    # Another IP has its own budget.
    limiter(make_request("203.0.113.8"))
    limiter.reset()


def test_receipt_and_self_service_limiters_do_not_share_a_budget():
    """Separate buckets, on purpose (16-B).

    A busy Saturday at the till must not be able to lock an employee out of the
    leave form. Sharing one counter across every public route is the natural
    shortcut and would do exactly that.
    """
    from app.api.v1 import receipts

    def make_request(ip: str) -> StarletteRequest:
        return StarletteRequest({"type": "http", "client": (ip, 1234), "headers": []})

    self_service.rate_limit.reset()
    receipts.rate_limit.reset()
    for _ in range(self_service.rate_limit.max_requests):
        self_service.rate_limit(make_request("203.0.113.9"))
    # Same IP, exhausted on one route — the other is untouched.
    receipts.rate_limit(make_request("203.0.113.9"))
    self_service.rate_limit.reset()
    receipts.rate_limit.reset()
