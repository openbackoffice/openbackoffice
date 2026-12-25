"""Employee onboarding link (Session 26).

The two promises this session made, and the tests that measure them:

1. **The public payload carries no company data about the person.** Measured
   three ways, because a live link, a spent link and a revoked one fail
   differently. The live check cannot use the 4f needle list — "bank",
   "id_number", "tax" and "last_name" are LEGITIMATE echoes of what the new hire
   typed. So it seeds STOCK values on the employee (a salary, an old account
   number) and asserts those VALUES never appear.
2. **No public route writes into `employees`.** The transfer runs through the
   same service the PUT handler uses, so the change log and the CRM mirror see
   it; the tests assert both, on the two field groups that behave differently.

Plus the things that are only true if somebody checks: the purge really removes
files from disk, the OCR budget counts attempts, an employee has at most one live
link, and a hard delete survives an open submission.
"""
import io
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.api.v1 import self_competency, self_onboarding, self_service
from app.models.user import User

# 1x1 PNG — real magic bytes, so the SEC-A-10 signature check passes.
PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000100050001aa5c0f0000000049454e44ae426082"
)


@pytest.fixture(autouse=True, scope="module")
def _disable_rate_limit():
    """Both buckets. ASGITransport has no client IP, so every test in a run would
    otherwise share one bucket and trip it. The limiters themselves are unit
    tested in test_self_service.py."""
    from app.main import app
    app.dependency_overrides[self_onboarding.rate_limit] = lambda: None
    app.dependency_overrides[self_service.rate_limit] = lambda: None
    yield
    app.dependency_overrides.pop(self_onboarding.rate_limit, None)
    app.dependency_overrides.pop(self_service.rate_limit, None)


@pytest.fixture(autouse=True)
def _files_stay_in_tmp(tmp_path, monkeypatch):
    """No test may write into the real artefact tree (the 23-X rule).

    Two trees, because a transfer MOVES a file from one to the other: the
    onboarding corridor and the staff-documents tree it empties into. Both are
    real bind mounts — in dev `backend/data`, on the box the directory the
    nightly archive tars whole — so without this a suite run would leave test ID
    photos there that no row references and nothing cleans up.

    It also makes the assertions honest. `/app/data/staff-documents/{id}/` is not
    emptied between runs, so "exactly one file" would be measuring what previous
    runs left behind rather than what this transfer did.
    """
    from app.services import onboarding_files, staff_documents

    root = tmp_path / "data"
    monkeypatch.setattr(onboarding_files, "DATA_DIR", root)
    monkeypatch.setattr(onboarding_files, "ONBOARDING_DIR", root / "onboarding")
    monkeypatch.setattr(staff_documents, "DATA_DIR", root)
    monkeypatch.setattr(staff_documents, "STAFF_DOCS_DIR", root / "staff-documents")


@pytest.fixture
async def db(session_factory):
    """A session opened in the TEST's own event loop.

    The session-scoped `fixture_session` belongs to the bootstrap loop, and
    asyncpg futures cannot be awaited across loops — using it mid-test raises
    "got Future attached to a different loop", and the test that REPORTS that is
    the next one, not the one that caused it. Same pattern as test_mail.py.
    """
    async with session_factory() as s:
        yield s


# ── Helpers ──────────────────────────────────────────────────────

async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Nomsa",
        "last_name": "Dlamini",
        "employment_type": "permanent",
        "hire_date": "2026-08-01",
        "position": "Reception",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _mint(client: AsyncClient, headers: dict, employee_id: int, **extra) -> dict:
    r = await client.post(
        f"/api/v1/staff/employees/{employee_id}/access-tokens",
        headers=headers, json={"purpose": "onboarding", **extra},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _raw(created: dict) -> str:
    return created["url"].rsplit("/self/", 1)[1]


COMPLETE_DRAFT = {
    "id_number": "9102140001889",
    "date_of_birth": "1991-02-14",
    "address": "12 Beacon Road, Riverbend",
    "phone": "083 555 0101",
    "emergency_contact_name": "Thandi Dlamini",
    "emergency_contact_phone": "082 555 0102",
    "emergency_contact_relationship": "Sister",
    "bank_name": "Capitec",
    "bank_account_number": "1234567890",
    "bank_branch_code": "000103",
    "bank_account_holder": "Nomsa Dlamini",
}


async def _fill_and_submit(client: AsyncClient, token: str, **extra) -> None:
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={**COMPLETE_DRAFT, **extra})
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 200, r.text


async def _upload(client: AsyncClient, token: str, kind: str = "id_copy") -> dict:
    r = await client.post(
        f"/api/v1/self/{token}/onboarding/photos",
        data={"kind": kind},
        files={"file": ("id.png", PNG_BYTES, "image/png")},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ── Promise 1: what a public link may reveal ─────────────────────

@pytest.mark.asyncio
async def test_active_context_never_carries_stock_record_values(
    client: AsyncClient, admin_user: User
):
    """The live link shows what they typed and what HR asked them to check.

    Deliberately NOT the 4f needle list: in an onboarding echo the strings
    "bank", "id_number" and "last_name" are the new hire's own answers coming
    back. What must never appear is what the COMPANY holds — so the employee is
    seeded with a salary and an old account number, and those VALUES are the
    needles.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(
        client, headers,
        salary_amount="12345.67",
        hourly_rate="99.11",
        daily_rate="888.22",
        bank_account_number="999888777666",
        id_number="0000000000000",
    )
    created = await _mint(client, headers, emp["id"])
    token = _raw(created)

    r = await client.get(f"/api/v1/self/{token}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "active"
    assert body["purpose"] == "onboarding"
    ob = body["onboarding"]
    assert ob["employee_first_name"] == "Nomsa"
    assert ob["employee_last_name"] == "Dlamini"
    assert ob["position"] == "Reception"
    assert ob["include_competency_check"] is False
    # Pre-filled with what the office knows, and ONLY that: name and mail, all
    # marked as the office's. The employee in this test also carries a stored ID
    # number and account number, and neither is here.
    assert set(ob["payload"]) == {"first_name", "last_name"}
    assert set(ob["payload_origin"].values()) == {"office"}

    serialized = r.text
    for stock in ("12345.67", "99.11", "888.22", "999888777666", "0000000000000"):
        assert stock not in serialized, f"public context leaks the stored value {stock}"
    lowered = serialized.lower()
    # Field NAMES that have no business existing in this payload at all.
    for needle in ("salary", "hourly_rate", "daily_rate", "passport"):
        assert needle not in lowered, f"public context leaks '{needle}'"


@pytest.mark.asyncio
async def test_spent_and_revoked_links_carry_nothing_at_all(
    client: AsyncClient, admin_user: User
):
    """The case the live test cannot catch.

    A used token never expires (`resolve_token` checks `used_at` before
    `expires_at`), so a forwarded spent link lives forever. If it still served
    the payload, an ID number and a bank account would sit behind a URL somebody
    once pasted into WhatsApp.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token)

    r = await client.get(f"/api/v1/self/{token}")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "used"
    assert body["purpose"] == "onboarding"
    assert body["onboarding"] is None
    assert COMPLETE_DRAFT["id_number"] not in r.text
    assert COMPLETE_DRAFT["bank_account_number"] not in r.text

    # And the same for a revoked one. Reopen the process, mint a fresh link,
    # revoke it while it still holds the payload.
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/return",
        headers=headers, json={"note": "Please check the account number"},
    )
    assert r.status_code == 200, r.text
    second = await _mint(client, headers, emp["id"])
    r = await client.post(
        f"/api/v1/staff/access-tokens/{second['id']}/revoke", headers=headers
    )
    assert r.status_code == 200, r.text

    r = await client.get(f"/api/v1/self/{_raw(second)}")
    assert r.json()["state"] == "revoked"
    assert r.json()["onboarding"] is None
    assert COMPLETE_DRAFT["id_number"] not in r.text
    assert COMPLETE_DRAFT["bank_account_number"] not in r.text


# ── Provenance: who put which value into the draft ───────────────

@pytest.mark.asyncio
async def test_the_office_prefills_name_and_mail_and_nothing_else(
    client: AsyncClient, admin_user: User
):
    """the operator’s finding: the new hire retyped the name HR had just entered.

    The pre-fill is deliberately three fields. `id_number`, `date_of_birth`, the
    bank block, `address` and `phone` stay out even when HR has them — those are
    the values whose leak through a forwarded URL is the reason for D15, and for
    a NEW hire the office rarely has them anyway.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(
        client, headers,
        email="prefill@example.com",
        id_number="9102140001889",
        address="Somewhere the office already knows",
        phone="083 000 0000",
        bank_account_number="55554444",
    )
    token = _raw(await _mint(client, headers, emp["id"]))

    r = await client.get(f"/api/v1/self/{token}")
    ob = r.json()["onboarding"]
    assert ob["payload"] == {
        "first_name": "Nomsa", "last_name": "Dlamini", "email": "prefill@example.com",
    }
    assert ob["payload_origin"] == {
        "first_name": "office", "last_name": "office", "email": "office",
    }
    # And the fields that stayed out really did stay out — by VALUE, since a
    # forwarded link is the threat.
    for stock in ("9102140001889", "Somewhere the office already knows",
                  "083 000 0000", "55554444"):
        assert stock not in r.text


@pytest.mark.asyncio
async def test_provenance_follows_what_moved_not_what_was_sent(
    client: AsyncClient, admin_user: User
):
    """The wizard re-sends the whole draft on every step, so "present in the
    body" means nothing. Only a CHANGED value means a human acted."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, email="prefill-moved@example.com")
    token = _raw(await _mint(client, headers, emp["id"]))

    # Step one: re-send the office values untouched, plus something typed.
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={
        "first_name": "Nomsa", "last_name": "Dlamini", "email": "prefill-moved@example.com",
        "phone": "083 555 0101",
    })
    assert r.status_code == 200
    origin = (await client.get(f"/api/v1/self/{token}")).json()["onboarding"]["payload_origin"]
    assert origin["first_name"] == "office", "an untouched pre-fill stays the office's"
    assert origin["phone"] == "typed"

    # Step two: correct the office's spelling, and accept a scan for another.
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={
        "first_name": "Nomusa",
        "id_number": "9102140001889",
        "accepted_from_scan": ["id_number"],
    })
    assert r.status_code == 200
    origin = (await client.get(f"/api/v1/self/{token}")).json()["onboarding"]["payload_origin"]
    assert origin["first_name"] == "typed", "a corrected pre-fill belongs to the person"
    assert origin["id_number"] == "scan"
    assert origin["last_name"] == "office", "untouched, still the office's"


@pytest.mark.asyncio
async def test_the_review_table_says_where_each_value_came_from(
    client: AsyncClient, admin_user: User
):
    """Part D: without this the reviewer cannot tell a deliberate correction from
    something OCR read off a blurry photo."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, email="prefill-review@example.com")
    token = _raw(await _mint(client, headers, emp["id"]))
    await client.patch(f"/api/v1/self/{token}/onboarding", json={
        **COMPLETE_DRAFT, "accepted_from_scan": ["id_number", "date_of_birth"],
    })
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 200, r.text

    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    by_field = {f["field"]: f for f in detail["fields"]}
    assert by_field["last_name"]["origin"] == "office"
    assert by_field["id_number"]["origin"] == "scan"
    assert by_field["phone"]["origin"] == "typed"


# ── Promise 2: the transfer is the only way into the record ──────

@pytest.mark.asyncio
async def test_apply_writes_through_the_shared_path_log_and_card(
    client: AsyncClient, admin_user: User
):
    """One transfer, both consequences.

    `id_number` is in TRACKED_EMPLOYEE_FIELDS, so it must produce a change-log
    row. `address`/`phone`/`date_of_birth` are in identity_sync.SHARED_FIELDS, so
    they must reach the CRM card. The emergency contact is deliberately in
    neither, and that is asserted too — a field silently joining the change log
    would bury the eight rows that have money behind them.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, email="nomsa.onboard@example.com")
    # A CRM person exists for this employee (auto-created on hire), so the mirror
    # has somewhere to land.
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token)

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/apply",
        headers=headers,
        json={"fields": ["id_number", "address", "phone", "date_of_birth",
                         "emergency_contact_name", "emergency_contact_phone"],
              "photos": []},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied"

    after = (await client.get(f"/api/v1/staff/employees/{emp['id']}", headers=headers)).json()
    assert after["id_number"] == COMPLETE_DRAFT["id_number"]
    assert after["emergency_contact_name"] == "Thandi Dlamini"
    # Not transferred, because it was not ticked.
    assert after["bank_account_number"] is None

    log = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/change-log", headers=headers
    )).json()
    changed = {e["field"] for e in log["entries"]}
    assert "id_number" in changed
    assert "emergency_contact_name" not in changed, "the change log is bank/ID/pay, by design"

    person = (await client.get(
        f"/api/v1/persons/{after['crm_person_id']}", headers=headers
    )).json()
    assert person["address"] == COMPLETE_DRAFT["address"]
    assert person["phone"] == COMPLETE_DRAFT["phone"]


@pytest.mark.asyncio
async def test_banking_on_paper_is_shown_but_never_written(
    client: AsyncClient, admin_user: User
):
    """The one payload key with no column. Ticking it must not 500 and must not
    invent an attribute nobody persists."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    draft = {k: v for k, v in COMPLETE_DRAFT.items() if not k.startswith("bank_")}
    await _fill_and_submit(client, token, **{**draft, "banking_on_paper": True})

    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    row = next(f for f in detail["fields"] if f["field"] == "banking_on_paper")
    assert row["transferable"] is False
    assert row["submitted"] == "Yes"

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/apply",
        headers=headers, json={"fields": ["banking_on_paper", "phone"], "photos": []},
    )
    assert r.status_code == 200, r.text
    assert r.json()["applied_fields"] == ["phone"]
    after = (await client.get(f"/api/v1/staff/employees/{emp['id']}", headers=headers)).json()
    assert "banking_on_paper" not in after


@pytest.mark.asyncio
async def test_apply_refuses_an_email_that_belongs_to_someone_else(
    client: AsyncClient, admin_user: User
):
    """UNIQUE(tenant_id, email). Today's PUT returns a 500 here; this path names
    the field instead, because "HR typed one address and the new hire another" is
    an ordinary Tuesday."""
    headers = auth_headers(admin_user)
    await _employee(client, headers, first_name="Taken", email="clash@example.com")
    emp = await _employee(client, headers, first_name="Second")
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token, email="clash@example.com")

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/apply",
        headers=headers, json={"fields": ["email"], "photos": []},
    )
    assert r.status_code == 409, r.text
    assert "email" in r.json()["detail"]


# ── Token mechanics ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_draft_save_does_not_consume_but_submit_does(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))

    for _ in range(3):
        r = await client.patch(f"/api/v1/self/{token}/onboarding", json={"phone": "083 555 0101"})
        assert r.status_code == 200
    assert (await client.get(f"/api/v1/self/{token}")).json()["state"] == "active"

    await _fill_and_submit(client, token)
    assert (await client.get(f"/api/v1/self/{token}")).json()["state"] == "used"


@pytest.mark.asyncio
async def test_a_second_submit_with_the_same_link_is_410_not_409(
    client: AsyncClient, admin_user: User
):
    """The order of the three gates, measured.

    Liveness is checked before status, so pressing submit twice hits the SPENT
    TOKEN (410) rather than the submitted state (409). 409 carries only the other
    story: a link that is still alive pointed at a process HR already closed.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token)

    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 410
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={"phone": "1"})
    assert r.status_code == 410


@pytest.mark.asyncio
async def test_a_leave_link_cannot_reach_the_onboarding_routes(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "leave_request"},
    )
    token = _raw(r.json())
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={"phone": "1"})
    assert r.status_code == 404
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_at_most_one_live_onboarding_link_per_employee(
    client: AsyncClient, admin_user: User
):
    """Three mints, one submission, two revoked links.

    Nothing deduplicates links for the other two purposes and nothing needs to —
    a second leave link means a second leave request. Here both links would point
    at the SAME draft, so two devices could be typing into one form and revoking
    the link HR remembers would leave the other alive.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    first = _raw(await _mint(client, headers, emp["id"]))
    r = await client.patch(f"/api/v1/self/{first}/onboarding", json={"phone": "083 555 0101"})
    assert r.status_code == 200

    await _mint(client, headers, emp["id"])
    third = _raw(await _mint(client, headers, emp["id"]))

    rows = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens", headers=headers,
        params={"purpose": "onboarding"},
    )).json()
    assert len(rows) == 3
    assert sorted(r["state"] for r in rows) == ["active", "revoked", "revoked"]

    # The old link is dead ...
    assert (await client.patch(
        f"/api/v1/self/{first}/onboarding", json={"phone": "1"}
    )).status_code == 410
    assert (await client.post(f"/api/v1/self/{first}/onboarding/submit")).status_code == 410
    # ... and the new one still sees what was typed into it.
    ctx = (await client.get(f"/api/v1/self/{third}")).json()
    assert ctx["onboarding"]["payload"]["phone"] == "083 555 0101"

    status = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/status", headers=headers
    )).json()
    assert status["exists"] is True and status["status"] == "draft"


@pytest.mark.asyncio
async def test_minting_over_a_submitted_form_is_refused(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token)

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers, json={"purpose": "onboarding"},
    )
    assert r.status_code == 409
    assert "review" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_return_keeps_everything_and_reopens_the_process(
    client: AsyncClient, admin_user: User
):
    """The commonest real correction: one digit wrong.

    Without this route the only ways out of `submitted` are "accept wrong data"
    or "reject and delete", and the second means the person photographs their ID
    book again because of a typo.
    """
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    first = _raw(await _mint(client, headers, emp["id"]))
    await _upload(client, first)
    await _fill_and_submit(client, first)

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/return",
        headers=headers, json={"note": "Your account number is one digit short"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"

    second = _raw(await _mint(client, headers, emp["id"]))
    ctx = (await client.get(f"/api/v1/self/{second}")).json()["onboarding"]
    assert ctx["payload"]["id_number"] == COMPLETE_DRAFT["id_number"]
    assert len(ctx["photos"]) == 1
    assert ctx["review_note"] == "Your account number is one digit short"
    assert (await client.patch(
        f"/api/v1/self/{first}/onboarding", json={"phone": "1"}
    )).status_code == 410


@pytest.mark.asyncio
async def test_apply_reject_and_return_need_a_submitted_form(
    client: AsyncClient, admin_user: User
):
    """A too-early apply would transfer a half-filled draft AND delete the photos
    the new hire had just uploaded."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    await _mint(client, headers, emp["id"])
    for path, payload in (
        ("apply", {"fields": [], "photos": []}),
        ("reject", {"note": "no"}),
        ("return", {"note": "no"}),
    ):
        r = await client.post(
            f"/api/v1/staff/employees/{emp['id']}/onboarding/{path}",
            headers=headers, json=payload,
        )
        assert r.status_code == 409, f"{path}: {r.status_code}"
        assert "draft" in r.json()["detail"]


# ── Required fields ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_submit_lists_everything_that_is_missing(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 400
    detail = r.json()["detail"]
    for field in ("id number", "date of birth", "address", "phone"):
        assert field in detail
    # A failed submit must NOT spend the link — otherwise the fix for a missing
    # phone number is a phone call to the office (D14).
    assert (await client.get(f"/api/v1/self/{token}")).json()["state"] == "active"


@pytest.mark.asyncio
async def test_partial_bank_details_are_refused_but_on_paper_is_accepted(
    client: AsyncClient, admin_user: User
):
    """Three quarters of an account is not a payment instruction."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    partial = {k: v for k, v in COMPLETE_DRAFT.items() if k != "bank_branch_code"}
    await client.patch(f"/api/v1/self/{token}/onboarding", json=partial)
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 400
    assert "bank branch code" in r.json()["detail"]

    no_bank = {k: v for k, v in COMPLETE_DRAFT.items() if not k.startswith("bank_")}
    await client.patch(
        f"/api/v1/self/{token}/onboarding",
        json={**no_bank, "bank_name": None, "bank_account_number": None,
              "bank_branch_code": None, "bank_account_holder": None,
              "banking_on_paper": True},
    )
    assert (await client.post(f"/api/v1/self/{token}/onboarding/submit")).status_code == 200


@pytest.mark.asyncio
async def test_a_permit_holder_must_supply_the_permit(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await client.patch(
        f"/api/v1/self/{token}/onboarding",
        json={**COMPLETE_DRAFT, "work_permit_required": True},
    )
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 400
    assert "work permit number" in r.json()["detail"]


@pytest.mark.asyncio
async def test_the_draft_schema_forbids_anything_off_the_whitelist(
    client: AsyncClient, admin_user: User
):
    """extra="forbid" is the whole reason `salary_amount` cannot arrive here."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    r = await client.patch(
        f"/api/v1/self/{token}/onboarding", json={"salary_amount": "999999.00"}
    )
    assert r.status_code == 422
    r = await client.patch(f"/api/v1/self/{token}/onboarding", json={"is_active": False})
    assert r.status_code == 422


# ── Photos and the purge ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_photo_upload_rejects_bytes_that_are_not_an_image(
    client: AsyncClient, admin_user: User
):
    """SEC-A-10: the check is the file signature, not what the uploader claims."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    r = await client.post(
        f"/api/v1/self/{token}/onboarding/photos",
        data={"kind": "id_copy"},
        files={"file": ("evil.png", b"<html><script>alert(1)</script></html>", "image/png")},
    )
    assert r.status_code == 400
    # WebP is allowed for avatars and deliberately not here: it cannot be filed
    # as an EmployeeDocument, so it must not enter a corridor that leads there.
    r = await client.post(
        f"/api/v1/self/{token}/onboarding/photos",
        data={"kind": "id_copy"},
        files={"file": ("x.webp", b"RIFF0000WEBP", "image/webp")},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_apply_keeps_only_the_ticked_photos_and_empties_the_corridor(
    client: AsyncClient, admin_user: User
):
    """/app/data/onboarding is a corridor, not an archive.

    Without this, ID copies would sit on the disk and in every nightly backup
    because somebody left a checkbox unticked.
    """
    from app.services import onboarding_files

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    keep = await _upload(client, token, "id_copy")
    drop = await _upload(client, token, "bank_card")
    await _fill_and_submit(client, token)

    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    kinds = {p["kind"]: p["can_adopt"] for p in detail["photos"]}
    assert kinds == {"id_copy": True, "bank_card": False}, "a bank card is never filed (D15)"
    submission_id = detail["id"]

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/apply",
        headers=headers,
        json={"fields": ["id_number"],
              "photos": [{"id": keep["id"], "action": "adopt"},
                         {"id": drop["id"], "action": "discard"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["adopted_photos"] == 1

    docs = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/documents", headers=headers
    )).json()
    adopted = [d for d in docs if d["doc_type"] == "id_copy"]
    assert len(adopted) == 1
    assert adopted[0]["mime_type"] == "image/png"
    # DocumentOut deliberately withholds `file_path` (it is a location inside the
    # private staff area), so the file itself is checked on disk and through the
    # authenticated download route rather than through the list payload.
    from app.services import staff_documents
    filed = list((staff_documents.STAFF_DOCS_DIR / str(emp["id"])).iterdir())
    assert len(filed) == 1, "exactly the ticked photo, and only that one"
    r = await client.get(
        f"/api/v1/staff/documents/{adopted[0]['id']}/download", headers=headers
    )
    assert r.status_code == 200 and r.content == PNG_BYTES
    assert not onboarding_files.submission_dir(submission_id).exists()


@pytest.mark.asyncio
async def test_reject_deletes_the_files_the_payload_and_the_skills_result(
    client: AsyncClient, admin_user: User
):
    """What survives is THAT it happened, not what was in it.

    `competency_result` is nulled explicitly: without that rule the writing
    sample of a rejected applicant would outlive everything else about them, in
    clear text, indefinitely.
    """
    from sqlmodel import select
    from app.models.onboarding_submission import OnboardingSubmission
    from app.services import onboarding_files

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"], include_competency_check=True))
    photo = await _upload(client, token)
    await client.post(
        f"/api/v1/self/{token}/onboarding/competency/answers",
        json={"answers": [{"task_id": 1, "answer": "my written sample"}]},
    )
    await _fill_and_submit(client, token)

    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    submission_id = detail["id"]
    stored = onboarding_files.submission_dir(submission_id)
    assert stored.exists() and any(stored.iterdir())

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/reject",
        headers=headers, json={"note": "Not proceeding with this hire"},
    )
    assert r.status_code == 200, r.text

    assert not stored.exists()
    after = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    assert after["status"] == "rejected"
    assert after["fields"] == []
    assert after["competency_result"] is None
    assert after["photos"] == []
    assert after["review_note"] == "Not proceeding with this hire"
    assert photo["id"] is not None  # it existed; it does not now


@pytest.mark.asyncio
async def test_reject_requires_a_note(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await _fill_and_submit(client, token)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/reject",
        headers=headers, json={"note": ""},
    )
    assert r.status_code == 422


# ── OCR ──────────────────────────────────────────────────────────

@pytest.fixture
def no_ai_provider(monkeypatch):
    """Force the unconfigured path.

    ⚠️ It has to be forced. The dev container carries real `DOC_AI_*` credentials
    and the `ocr` task falls back to them, so `configured` is TRUE during a suite
    run — the same fact that made `ai_calls_never_leave_the_suite` necessary. A
    test that just assumed "no provider in tests" would be asserting against the
    developer's .env rather than against the code.

    Both modules read `ai_provider.resolve` off the module object, so one patch
    covers the context builder and the scan route.
    """
    from app.services import ai_provider

    async def unconfigured(session, task_key):
        return ai_provider.AiProviderConfig(
            task=task_key, base_url="", model="", api_key="",
            timeout_seconds=60, max_input_tokens=8000,
        )

    monkeypatch.setattr(ai_provider, "resolve", unconfigured)


@pytest.fixture
def an_ai_provider(monkeypatch):
    """The other half: a configured provider, whatever the environment holds.

    Without it the tests below passed only where somebody had put a real key
    into `.env`, and a fresh checkout has none. The address is reserved and the
    model call is replaced in each test, so nothing is ever sent.
    """
    from app.services import ai_provider

    async def configured(session, task_key):
        return ai_provider.AiProviderConfig(
            task=task_key, base_url="https://ai.example/v1", model="test-model",
            api_key="test-key", timeout_seconds=60, max_input_tokens=8000,
        )

    monkeypatch.setattr(ai_provider, "resolve", configured)


@pytest.mark.asyncio
async def test_the_wizard_works_with_no_ai_provider_at_all(
    client: AsyncClient, admin_user: User, no_ai_provider
):
    """AiNotConfigured means "off", never "broken": the context hides the button,
    the scan degrades with a 200, and the submit is not blocked."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    photo = await _upload(client, token)

    ctx = (await client.get(f"/api/v1/self/{token}")).json()["onboarding"]
    assert ctx["scan_available"] is False

    r = await client.post(f"/api/v1/self/{token}/onboarding/photos/{photo['id']}/scan")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "recognized": False, "reason": "unavailable", "document_kind": None,
        "fields": {}, "confidence": None, "notes": [],
    }
    await _fill_and_submit(client, token)


@pytest.mark.asyncio
async def test_a_provider_that_fails_degrades_instead_of_500ing(
    client: AsyncClient, admin_user: User, an_ai_provider, monkeypatch
):
    """Configured but broken is a different path from not configured, and it is
    the one that happens at 7am on a Monday. `_call_vision` is the seam, exactly
    as in document_scanner."""
    from app.services import identity_scanner

    async def explode(messages, config, *, user_id=None):
        raise identity_scanner.IdentityScanError("provider said no")

    monkeypatch.setattr(identity_scanner, "_call_vision", explode)

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    photo = await _upload(client, token)

    r = await client.post(f"/api/v1/self/{token}/onboarding/photos/{photo['id']}/scan")
    assert r.status_code == 200, r.text
    assert r.json()["recognized"] is False
    assert r.json()["reason"] == "failed"
    await _fill_and_submit(client, token)


@pytest.mark.asyncio
async def test_a_successful_scan_prefills_payload_names_not_scanner_names(
    client: AsyncClient, admin_user: User, an_ai_provider, monkeypatch
):
    """SCAN_TO_PAYLOAD is applied SERVER-side, so the wizard only ever knows one
    vocabulary and renaming a scanner field is not a frontend change."""
    from app.services import identity_scanner

    async def answer(messages, config, *, user_id=None):
        return (
            '{"is_recognized": true, "document_kind": "sa_id", '
            '"id_number": "9102140001889", "surname": "Dlamini", '
            '"given_names": "Nomsa Grace", "confidence": "high"}'
        )

    monkeypatch.setattr(identity_scanner, "_call_vision", answer)

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    photo = await _upload(client, token)

    r = await client.post(f"/api/v1/self/{token}/onboarding/photos/{photo['id']}/scan")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized"] is True
    assert body["fields"]["last_name"] == "Dlamini"       # not "surname"
    assert body["fields"]["first_name"] == "Nomsa Grace"  # not "given_names"
    assert body["fields"]["date_of_birth"] == "1991-02-14"
    assert set(body["fields"]) <= set(self_onboarding.ONBOARDING_FIELDS)
    # The scan is a SUGGESTION and stays one: the route wrote nothing. The draft
    # still holds exactly the office pre-fill, untouched — the wizard decides
    # what to do with the suggestion, and a conflicting one is offered rather
    # than applied.
    ctx = (await client.get(f"/api/v1/self/{token}")).json()["onboarding"]
    assert set(ctx["payload"]) == {"first_name", "last_name"}
    assert ctx["payload"]["last_name"] == "Dlamini"   # NOT the scanned value
    assert set(ctx["payload_origin"].values()) == {"office"}


@pytest.mark.asyncio
async def test_the_scan_budget_counts_attempts_and_says_so(
    client: AsyncClient, admin_user: User, no_ai_provider
):
    """Counting successes would be a budget an attacker never reaches, and a
    spent budget answers 200 rather than 429 — 429 is the rate limiter's word,
    and a wizard that cannot tell them apart retries forever."""
    from app.api.v1.self_onboarding import MAX_OCR_SCANS

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    photo = await _upload(client, token)

    for _ in range(MAX_OCR_SCANS):
        r = await client.post(f"/api/v1/self/{token}/onboarding/photos/{photo['id']}/scan")
        assert r.status_code == 200
        assert r.json()["reason"] == "unavailable"   # attempts, not successes

    r = await client.post(f"/api/v1/self/{token}/onboarding/photos/{photo['id']}/scan")
    assert r.status_code == 200
    assert r.json()["reason"] == "budget_exhausted"

    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    assert detail["ocr_scan_count"] == MAX_OCR_SCANS


def test_the_id_check_digit_is_a_hint_and_can_fill_the_birth_date():
    """Unit: the ID number carries its own checksum and its own birth date.

    Both are HINTS. A form that refuses a correct ID because the photo was blurry
    is worse than one that says "please double-check this".
    """
    from app.services.identity_scanner import (
        ScannedIdentity, birth_date_from_id, check_plausibility, luhn_ok,
    )

    assert luhn_ok("9102140001889") is True
    assert luhn_ok("9102140001880") is False
    assert birth_date_from_id("9102140001889") == date(1991, 2, 14)

    good = ScannedIdentity(is_recognized=True, document_kind="sa_id", id_number="9102140001889")
    assert check_plausibility(good, "sa_id") == []
    assert good.date_of_birth == date(1991, 2, 14), "a valid ID fills the birth date for free"

    bad = ScannedIdentity(is_recognized=True, document_kind="sa_id", id_number="9102140001880")
    warnings = check_plausibility(bad, "sa_id")
    assert warnings and "check digit" in warnings[0]
    assert bad.date_of_birth is None, "a failed checksum must not invent a birthday"

    mismatch = ScannedIdentity(
        is_recognized=True, document_kind="sa_id",
        id_number="9102140001889", date_of_birth=date(1990, 1, 1),
    )
    assert any("does not match" in w for w in check_plausibility(mismatch, "sa_id"))

    # NI-4: a company without a jurisdiction judges no number — the same bad
    # checksum passes without a hint, and no birthday is derived.
    neutral = ScannedIdentity(is_recognized=True, document_kind="sa_id", id_number="9102140001880")
    assert check_plausibility(neutral, None) == []
    unknown = ScannedIdentity(is_recognized=True, document_kind="sa_id", id_number="9102140001889")
    assert check_plausibility(unknown, None) == [] and unknown.date_of_birth is None


def test_the_scan_parser_survives_prose_and_missing_fields():
    from app.services.identity_scanner import parse_extraction

    scanned = parse_extraction(
        'Here you go:\n```json\n{"is_recognized": true, "document_kind": "sa_id", '
        '"id_number": "9102140001889", "surname": "Dlamini", "date_of_birth": "not a date"}\n```',
        "sa_id",
    )
    assert scanned.is_recognized is True
    assert scanned.surname == "Dlamini"
    assert scanned.date_of_birth == date(1991, 2, 14)  # derived, since the text was unusable
    assert parse_extraction('{"is_recognized": false}', "sa_id").is_recognized is False


# ── Rights ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_view_only_account_cannot_read_the_submission_or_its_photos(
    client: AsyncClient, admin_user: User, tenants
):
    """The router derives `view` from a GET. That default is wrong here: this
    detail holds an ID number and the photo IS an ID book. Same override as the
    change log (24-PRE-2)."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    emp = await _employee(client, admin_headers)
    token = _raw(await _mint(client, admin_headers, emp["id"]))
    photo = await _upload(client, token)
    await _fill_and_submit(client, token)

    created = await create_user_via_api(
        client, admin_headers, umber.id, "onboard_viewer@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin_headers,
        json={"role_preset": None, "modules": {"staff": "view"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post("/api/v1/auth/login", data={
        "username": "onboard_viewer@example.com", "password": "TestPass123",
    })
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=viewer
    )).status_code == 403
    assert (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/photos/{photo['id']}", headers=viewer
    )).status_code == 403
    # The dates-and-counters view IS open to them — that is what makes the card
    # renderable without handing over the contents.
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/status", headers=viewer
    )
    assert r.status_code == 200
    assert r.json()["status"] == "submitted"
    assert "id_number" not in r.text


@pytest.mark.asyncio
async def test_every_authenticated_surface_404s_across_tenants(
    client: AsyncClient, admin_user: User, fern42_user: User
):
    """Seven surfaces, one rule. The public context GET is deliberately NOT in
    this list: it is token-bound, has no user and no active company, and its
    protection is the purpose 404, not a tenant comparison."""
    headers = auth_headers(admin_user)
    other = auth_headers(fern42_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    photo = await _upload(client, token)
    await _fill_and_submit(client, token)

    base = f"/api/v1/staff/employees/{emp['id']}"
    gets = [
        f"{base}/onboarding",
        f"{base}/onboarding/status",
        f"{base}/onboarding/photos/{photo['id']}",
        f"{base}/access-tokens",
    ]
    for path in gets:
        assert (await client.get(path, headers=other)).status_code == 404, path
    posts = [
        (f"{base}/onboarding/apply", {"fields": [], "photos": []}),
        (f"{base}/onboarding/reject", {"note": "x"}),
        (f"{base}/onboarding/return", {"note": "x"}),
        (f"{base}/access-tokens", {"purpose": "onboarding"}),
    ]
    for path, payload in posts:
        assert (await client.post(path, headers=other, json=payload)).status_code == 404, path


@pytest.mark.asyncio
async def test_hard_delete_survives_an_open_submission(
    client: AsyncClient, admin_user: User
):
    """The comment at staff.py:1004 IS the list of tables that were forgotten as
    they were added. This one hangs off employees AND off a token, so it has to
    go before the tuple loop — and it owns files, so it needs its own block."""
    from app.services import onboarding_files

    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))
    await _upload(client, token, "id_copy")
    await _upload(client, token, "work_permit")
    detail_id = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/status", headers=headers
    )).json()
    assert detail_id["photo_count"] == 2

    await client.patch(f"/api/v1/self/{token}/onboarding", json=COMPLETE_DRAFT)
    r = await client.post(f"/api/v1/self/{token}/onboarding/submit")
    assert r.status_code == 200
    submission_id = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()["id"]
    assert onboarding_files.submission_dir(submission_id).exists()

    r = await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)
    assert r.status_code == 204, r.text
    assert not onboarding_files.submission_dir(submission_id).exists()


# ── Block B: the skills check ────────────────────────────────────

async def _seed_tasks(db) -> None:
    """Idempotent on purpose: four tests want the same pool, and the session-scoped
    database keeps rows between them. Re-inserting fixed ids would raise an
    IntegrityError that poisons the session, and the test that then reports the
    failure is the NEXT one — not the one that caused it."""
    from sqlmodel import select
    from app.models.competency_task import CompetencyTask

    existing = (await db.exec(
        select(CompetencyTask).where(CompetencyTask.id == 9001)
    )).first()
    if existing:
        return
    db.add_all([
        CompetencyTask(id=9001, section="numeracy", prompt="Change from R500 for R340?",
                       correct_answer="160", sort_order=1),
        CompetencyTask(id=9002, section="numeracy", prompt="4 bottles at R35?",
                       correct_answer="140", sort_order=2),
        CompetencyTask(id=9003, section="reading", prompt="Which cottage first?",
                       options=["Cottage 1", "Cottage 3"],
                       correct_answer="Cottage 3", sort_order=3),
        CompetencyTask(id=9004, section="writing", prompt="Describe a job you have done.",
                       correct_answer=None, sort_order=4),
    ])
    await db.commit()


@pytest.mark.asyncio
async def test_the_task_list_never_carries_the_answer(
    client: AsyncClient, admin_user: User, db
):
    """The hardest promise of Block B, asserted on the VALUE and not on a key
    name: the response is built field by field for exactly this reason."""
    await _seed_tasks(db)
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"], include_competency_check=True))

    r = await client.get(f"/api/v1/self/{token}/onboarding/competency")
    assert r.status_code == 200, r.text
    assert "correct_answer" not in r.text
    assert "160" not in r.text and "140" not in r.text
    sections = {t["section"] for t in r.json()["tasks"]}
    assert {"numeracy", "reading", "writing"} <= sections


@pytest.mark.asyncio
async def test_scoring_counts_sections_server_side_and_never_scores_writing(
    client: AsyncClient, admin_user: User, db
):
    await _seed_tasks(db)
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"], include_competency_check=True))

    r = await client.post(
        f"/api/v1/self/{token}/onboarding/competency/answers",
        json={"answers": [
            {"task_id": 9001, "answer": " 160 "},        # right, sloppy whitespace
            {"task_id": 9002, "answer": "150"},          # wrong
            {"task_id": 9003, "answer": "cottage 3"},    # right, wrong case
            {"task_id": 9004, "answer": "I worked at a lodge for two years."},
        ]},
    )
    assert r.status_code == 200, r.text
    # Saving answers does not consume the link.
    assert (await client.get(f"/api/v1/self/{token}")).json()["state"] == "active"

    await _fill_and_submit(client, token)
    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    sections = detail["competency_result"]["sections"]
    assert sections["numeracy"] == {"correct": 1, "total": 2}
    assert sections["reading"] == {"correct": 1, "total": 1}
    assert "writing" not in sections, "a measurement claims only what it measures"
    written = [a for a in detail["competency_result"]["answers"] if a["task_id"] == 9004]
    assert written[0]["answer"] == "I worked at a lodge for two years."


@pytest.mark.asyncio
async def test_without_the_check_the_competency_routes_do_not_exist(
    client: AsyncClient, admin_user: User, db
):
    await _seed_tasks(db)
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    token = _raw(await _mint(client, headers, emp["id"]))

    assert (await client.get(
        f"/api/v1/self/{token}/onboarding/competency"
    )).status_code == 404
    assert (await client.post(
        f"/api/v1/self/{token}/onboarding/competency/answers",
        json={"answers": [{"task_id": 9001, "answer": "160"}]},
    )).status_code == 404

    await _fill_and_submit(client, token)
    detail = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/onboarding", headers=headers
    )).json()
    assert detail["competency_result"] is None


@pytest.mark.asyncio
async def test_the_skills_flag_only_applies_to_onboarding_links(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/access-tokens",
        headers=headers,
        json={"purpose": "leave_request", "include_competency_check": True},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_after_a_return_the_new_link_sees_answers_but_never_scores(
    client: AsyncClient, admin_user: User, db
):
    """The reason the context hands back `competency_result["answers"]` and not
    "competency_result minus correct_answer": after a return the scores of the
    first attempt are already stored, and the score is manage-only."""
    await _seed_tasks(db)
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    first = _raw(await _mint(client, headers, emp["id"], include_competency_check=True))
    await client.post(
        f"/api/v1/self/{first}/onboarding/competency/answers",
        json={"answers": [{"task_id": 9001, "answer": "160"}]},
    )
    await _fill_and_submit(client, first)
    await client.post(
        f"/api/v1/staff/employees/{emp['id']}/onboarding/return",
        headers=headers, json={"note": "One more thing please"},
    )
    second = _raw(await _mint(client, headers, emp["id"], include_competency_check=True))

    r = await client.get(f"/api/v1/self/{second}")
    ctx = r.json()["onboarding"]
    assert ctx["competency_answers"][0]["answer"] == "160"
    assert "sections" not in r.text
    assert "correct" not in r.text
