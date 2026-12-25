"""Session 24-PRE-2 — the change log for personnel PII, contract terms and rights.

Two things this file is really testing, beyond "does it write a row":

  * **the masking rule** — a bank account number must not land here in the clear,
    because a log that keeps every account the company has ever held is a second
    permanent copy of the thing the log exists to protect
  * **the two gates** — the personnel half needs `staff:manage` even though it is
    a GET (the router-level rule would derive `view`), and the rights half is
    fixed to rights entries so an admin without Staff cannot reach pay history
    through the settings screen
"""
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.change_log import ChangeLogEntry
from app.services.change_log import mask_value, render_value
from tests.conftest import auth_headers, create_user_via_api


async def _make_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Edwin",
        "last_name": "Ndlovu",
        "employment_type": "permanent",
        "hire_date": "2024-03-01",
        "bank_name": "Example Bank",
        "bank_account_number": "1234567890",
        "id_number": "8801010000886",
        "salary_amount": "12000.00",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _log(client: AsyncClient, headers: dict, employee_id: int) -> dict:
    r = await client.get(
        f"/api/v1/staff/employees/{employee_id}/change-log", headers=headers
    )
    assert r.status_code == 200, r.text
    return r.json()


# ── Masking ─────────────────────────────────────────────────────────────────

def test_mask_keeps_only_the_last_four():
    assert mask_value("1234567890") == "••••••7890"


def test_mask_hides_a_number_too_short_to_redact():
    """Showing the last four of a five-character value reveals the value."""
    assert mask_value("12345") == "•••••"
    assert mask_value("1234") == "••••"


def test_render_treats_empty_as_nothing():
    """An empty list and a blank string are "was empty", not "was []"."""
    assert render_value([]) is None
    assert render_value("   ") is None
    assert render_value(None) is None
    assert render_value(False) == "no"          # a real value, not emptiness
    assert render_value(Decimal("1200.00")) == "1200.00"


# ── Employee fields ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_bank_change_is_logged_masked(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_bank@example.com")

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"bank_account_number": "9876543210"},
    )
    assert r.status_code == 200, r.text

    page = await _log(client, headers, emp["id"])
    assert page["total"] == 1
    entry = page["entries"][0]
    assert entry["field"] == "bank_account_number"
    assert entry["field_label"] == "Bank account number"
    assert entry["masked"] is True
    # The old value is recoverable only as a shape, and the NEW value is not
    # here at all — it is on the employee row where it belongs.
    assert entry["old_value"] == "••••••7890"
    assert "1234567890" not in r.text
    assert entry["actor_name"] == admin_user.name


@pytest.mark.asyncio
async def test_salary_is_logged_in_full(client: AsyncClient, admin_user):
    """Pay is not masked: an old salary is not a credential, and "was it raised
    or lowered" is unanswerable without the figure."""
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_pay@example.com")

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"salary_amount": "13500.00"},
    )
    assert r.status_code == 200, r.text

    entry = (await _log(client, headers, emp["id"]))["entries"][0]
    assert entry["field"] == "salary_amount"
    assert entry["old_value"] == "12000.00"
    assert entry["masked"] is False


@pytest.mark.asyncio
async def test_untracked_field_writes_nothing(client: AsyncClient, admin_user):
    """An address change is not what this log is for. Logging every column would
    bury the eight fields that matter."""
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_addr@example.com")

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"address": "12 Beach Road", "phone": "0821234567"},
    )
    assert r.status_code == 200, r.text
    assert (await _log(client, headers, emp["id"]))["total"] == 0


@pytest.mark.asyncio
async def test_resaving_the_same_value_writes_nothing(client: AsyncClient, admin_user):
    """The comparison runs on the RENDERED value, so Decimal("12000") and
    Decimal("12000.00") do not count as a raise. Without that, every save of an
    unchanged form would add a row."""
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_same@example.com")

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"salary_amount": "12000.00", "bank_account_number": "1234567890"},
    )
    assert r.status_code == 200, r.text
    assert (await _log(client, headers, emp["id"]))["total"] == 0


@pytest.mark.asyncio
async def test_a_rejected_edit_leaves_no_entry(client: AsyncClient, admin_user):
    """A rejected edit must not leave a log line claiming it happened.

    Two mechanisms hold that up, and this exercises the first: the recorder runs
    AFTER validation, so a 400 never reaches it. The second is that it shares
    the caller's session, so anything that fails later — a unique-constraint
    violation at commit — rolls the entries back with the write. Stated rather
    than asserted, because provoking the second means forcing a 500, and a test
    that pins a 500 pins the wrong thing.
    """
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_rollback@example.com")

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"salary_amount": "99999.00", "employment_type": "not_a_type"},
    )
    assert r.status_code == 400, r.text
    assert (await _log(client, headers, emp["id"]))["total"] == 0


# ── Contract terms ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_contract_change_lands_on_the_employees_log(client: AsyncClient, admin_user):
    """A contract entry carries the CONTRACT's id but the EMPLOYEE's, so the
    personnel file shows both kinds in one list."""
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_contract@example.com")

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={"start_date": "2024-03-01", "salary_amount": "12000.00"},
    )
    assert r.status_code == 201, r.text
    contract = r.json()

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{contract['id']}",
        headers=headers,
        json={"salary_amount": "14000.00", "department": "Maintenance"},
    )
    assert r.status_code == 200, r.text

    page = await _log(client, headers, emp["id"])
    fields = {e["field"]: e for e in page["entries"]}
    assert fields["salary_amount"]["old_value"] == "12000.00"
    assert fields["salary_amount"]["entity_type"] == "employment_contract"
    assert fields["salary_amount"]["entity_id"] == contract["id"]
    assert fields["salary_amount"]["employee_id"] == emp["id"]
    # department went from unset to "Maintenance": null means "was empty".
    assert fields["department"]["old_value"] is None


# ── Rights ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_permission_change_is_logged(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, headers, umber.id, "cl_rights@example.com", full_access=False
    )

    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=headers,
        json={
            "role_preset": "accountant",
            "modules": {"finance": "manage", "contacts": "view"},
            "tenant_ids": [umber.id, fern42.id],
        },
    )
    assert r.status_code == 200, r.text

    r = await client.get(
        f"/api/v1/users/change-log?user_id={created['id']}", headers=headers
    )
    assert r.status_code == 200, r.text
    by_field = {e["field"]: e for e in r.json()["entries"]}
    # A grant that did not exist before reads as "was: nothing".
    assert by_field["module.finance"]["old_value"] is None
    assert by_field["module.finance"]["field_label"] == "Finance access"
    assert by_field["companies"]["old_value"] == str(umber.id)
    assert by_field["role_preset"]["old_value"] is None

    # Second edit: now the OLD value is the level that was just granted.
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=headers,
        json={
            "role_preset": "accountant",
            "modules": {"finance": "view", "contacts": "view"},
            "tenant_ids": [umber.id, fern42.id],
        },
    )
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/api/v1/users/change-log?user_id={created['id']}", headers=headers
    )
    newest = r.json()["entries"][0]
    assert newest["field"] == "module.finance"
    assert newest["old_value"] == "manage"


@pytest.mark.asyncio
async def test_an_unchanged_permission_save_writes_nothing(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, headers, umber.id, "cl_rights_noop@example.com", full_access=False
    )
    payload = {
        "role_preset": None,
        "modules": {"contacts": "view"},
        "tenant_ids": [umber.id],
    }
    for _ in range(2):
        r = await client.put(
            f"/api/v1/users/{created['id']}/permissions", headers=headers, json=payload
        )
        assert r.status_code == 200, r.text

    r = await client.get(
        f"/api/v1/users/change-log?user_id={created['id']}", headers=headers
    )
    # One row from the first save (contacts went from nothing to view), none
    # from the second.
    assert r.json()["total"] == 1


# ── The two gates ───────────────────────────────────────────────────────────

async def _login(client: AsyncClient, email: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": "TestPass123"}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.asyncio
async def test_staff_view_only_cannot_read_the_change_log(
    client: AsyncClient, admin_user, tenants
):
    """The point of the explicit check. A GET on the staff router derives `view`
    from the method, and `view` is not enough for a table of former bank
    details — while the same account can still open the personnel file itself.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_gate@example.com")
    await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"bank_account_number": "5555444433"},
    )

    created = await create_user_via_api(
        client, headers, umber.id, "cl_staffview@example.com", full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=headers,
        json={"role_preset": None, "modules": {"staff": "view"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    viewer = await _login(client, "cl_staffview@example.com")

    # Reads the file itself: allowed.
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}", headers=viewer)
    assert r.status_code == 200, r.text
    # Reads its history: refused.
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/change-log", headers=viewer
    )
    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_change_log_404s_across_companies(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    """Tenant isolation, the Staff way: a foreign company's id 404s rather than
    403s, so nobody can probe the other company's headcount."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)          # active company: Umber
    emp = await _make_employee(client, headers, email="cl_tenant@example.com")
    await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"salary_amount": "20000.00"},
    )

    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/change-log",
        headers=auth_headers(fern42_user),      # active company: Fern42
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_rights_log_never_serves_personnel_entries(
    client: AsyncClient, admin_user
):
    """`entity_type` is fixed in the handler, not a query parameter. An admin who
    does not hold Staff reads rights changes here and pay history nowhere — and
    a stray query string cannot change that."""
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_leak@example.com")
    await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"salary_amount": "31337.00"},
    )

    r = await client.get("/api/v1/users/change-log", headers=headers)
    assert r.status_code == 200, r.text
    assert all(e["entity_type"] == "user_permissions" for e in r.json()["entries"])
    assert "31337.00" not in r.text

    # extra='forbid' does not apply to query strings, so prove the smuggle fails
    # by being ignored rather than by being rejected.
    r = await client.get(
        "/api/v1/users/change-log?entity_type=employee", headers=headers
    )
    assert r.status_code == 200, r.text
    assert all(e["entity_type"] == "user_permissions" for e in r.json()["entries"])


@pytest.mark.asyncio
async def test_rights_log_is_admin_only(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await create_user_via_api(
        client, headers, umber.id, "cl_notadmin@example.com", full_access=True
    )
    plain = await _login(client, "cl_notadmin@example.com")
    r = await client.get("/api/v1/users/change-log", headers=plain)
    assert r.status_code == 403, r.text


# ── Lifecycle ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_deleting_an_employee_takes_its_change_log(
    client: AsyncClient, admin_user, session_factory
):
    """ON DELETE CASCADE, declared in the MODEL as well as the migration — the
    suite builds its schema from the models, so a rule that lived only in
    Alembic would be a rule these tests never exercise (the D120 finding).

    Reads through its own short-lived session rather than `fixture_session`:
    that fixture is session-scoped and belongs to fixture setup, and borrowing
    it from inside a test is what produced the teardown failure Session 21
    spent an hour chasing.
    """
    headers = auth_headers(admin_user)
    emp = await _make_employee(client, headers, email="cl_delete@example.com")
    await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"bank_account_number": "1111222233"},
    )
    assert (await _log(client, headers, emp["id"]))["total"] == 1

    r = await client.delete(f"/api/v1/staff/employees/{emp['id']}", headers=headers)
    assert r.status_code == 204, r.text

    async with session_factory() as s:
        rows = (
            await s.exec(
                select(ChangeLogEntry).where(ChangeLogEntry.employee_id == emp["id"])
            )
        ).all()
    assert rows == []
