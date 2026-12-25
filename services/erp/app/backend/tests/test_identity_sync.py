"""One human, one value (2026-08-07).

Three records describe the same colleague — the login, the CRM contact card and
the personnel file — and until this session only the login↔card edge stayed
together. These tests hold down the two halves the operator asked for:

1. **Recording an employee starts from a login**, taking the contact data that
   already exists instead of asking for it a third time.
2. **A change reaches every copy**, whichever screen it was made on: the CRM
   card, the profile, the self-service page, or the personnel file itself. The
   employment contract prints the address out of the personnel file, so a
   profile edit that stops at the contact card is a document that goes stale
   without anyone noticing.

The test DB accumulates rows across files (session-scoped engine), so nothing
here asserts on absolute counts.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api, create_user_with_modules
from app.models.person import Person
from app.models.user import User


async def _login_headers(client: AsyncClient, email: str, password: str = "TestPass123") -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Ident",
        "last_name": "Sync",
        "employment_type": "permanent",
        "hire_date": "2024-03-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _person(client: AsyncClient, headers: dict, person_id: int) -> dict:
    r = await client.get(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _employee(client: AsyncClient, headers: dict, employee_id: int) -> dict:
    r = await client.get(f"/api/v1/staff/employees/{employee_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _account(client: AsyncClient, admin_headers: dict, tenant_id: int, email: str, name: str):
    """A throwaway login with its own auth headers."""
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, name=name
    )
    return created, await _login_headers(client, email)


# ── Starting a personnel record from a login ─────────────────────

@pytest.mark.asyncio
async def test_candidates_carry_the_contact_data_that_already_exists(
    client: AsyncClient, admin_user: User, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "cand.one@identity.example.com", "Cand One"
    )
    # The login fills in its own profile — which lands on a CRM person (D52).
    r = await client.patch(
        "/api/v1/users/me/profile",
        headers=account_headers,
        json={"phone": "+27 82 555 0101", "address": "9 Candidate Lane", "birthday": "1990-06-05"},
    )
    assert r.status_code == 200, r.text

    r = await client.get("/api/v1/staff/employee-candidates", headers=headers)
    assert r.status_code == 200, r.text
    row = next(c for c in r.json() if c["user_id"] == account["id"])
    # Everything the New-employee form would otherwise ask a human to retype.
    assert row["email"] == "cand.one@identity.example.com"
    assert row["phone"] == "+27 82 555 0101"
    assert row["address"] == "9 Candidate Lane"
    assert row["date_of_birth"] == "1990-06-05"
    assert row["crm_person_id"] is not None
    assert row["employee_id_here"] is None


@pytest.mark.asyncio
async def test_candidates_flag_an_existing_record_that_was_never_linked(
    client: AsyncClient, admin_user: User, tenants
):
    """Found while measuring, not while reasoning: a colleague and a colleague have both
    an account and a personnel record, linked to neither (the open point at the
    end of FB6). Nothing in the data marks them as the same person, so the
    duplicate check cannot fire — and one click would have made a second file."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    existing = await _create_employee(
        client, headers, first_name="Never", last_name="Linked",
        email="never.linked@identity.example.com",
    )
    account, _ = await _account(
        client, headers, umber.id, "never.linked@identity.example.com", "Never Linked"
    )

    r = await client.get("/api/v1/staff/employee-candidates", headers=headers)
    row = next(c for c in r.json() if c["user_id"] == account["id"])
    assert row["employee_id_here"] is None            # genuinely not linked…
    assert row["unlinked_employee_id_here"] == existing["id"]  # …but plainly the same person


@pytest.mark.asyncio
async def test_candidates_need_staff_manage(client: AsyncClient, admin_user: User, tenants):
    """It assembles contact data per account, so it stays behind the same door as
    `POST /employees`, which is the only thing it feeds.

    That door was `admin_user` until the 2026-09-18 permission round and is
    `staff: manage` since — the point being that the two moved TOGETHER. The
    refusal below is not free: this is a GET, so the method rule in
    `require_module` derives "view", and without the explicit check in the
    handler a read-only Staff account would receive every login's name, address,
    phone and birthday.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)

    viewer = await create_user_with_modules(
        client, headers, umber.id, "cand.viewer@identity.example.com", {"staff": "view"}
    )
    r = await client.get("/api/v1/staff/employee-candidates", headers=viewer)
    assert r.status_code == 403, r.text

    # A full-access non-admin — a colleague’s shape — gets the list.
    _, plain_headers = await _account(
        client, headers, umber.id, "cand.plain@identity.example.com", "Cand Plain"
    )
    r = await client.get("/api/v1/staff/employee-candidates", headers=plain_headers)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_recording_from_a_login_reuses_its_contact_card(
    client: AsyncClient, admin_user: User, tenants
):
    """The expensive alternative is silent: without deriving the card from the
    login, `ensure_crm_person` falls through to its email match and a personnel
    address that differs from the login address mints a SECOND card."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "cand.two@identity.example.com", "Cand Two"
    )
    r = await client.patch(
        "/api/v1/users/me/profile", headers=account_headers, json={"address": "3 Reuse Street"}
    )
    assert r.status_code == 200, r.text
    person_id = r.json()["person_id"]
    assert person_id is not None

    emp = await _create_employee(
        client, headers,
        first_name="Cand", last_name="Two",
        # A DIFFERENT address on the personnel sheet, and deliberately no
        # crm_person_id in the request: the backend has to derive it.
        email="cand.two.work@identity.example.com",
        address="77 New Address Road",
        user_account_id=account["id"],
    )
    assert emp["crm_person_id"] == person_id

    # …and what HR just typed wins on the card, because the file was filled in
    # seconds ago and the card possibly years.
    person = await _person(client, headers, person_id)
    assert person["address"] == "77 New Address Road"


@pytest.mark.asyncio
async def test_one_login_cannot_back_two_records_at_the_same_company(
    client: AsyncClient, admin_user: User, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, _ = await _account(
        client, headers, umber.id, "cand.three@identity.example.com", "Cand Three"
    )
    await _create_employee(client, headers, last_name="First", user_account_id=account["id"])

    r = await client.post(
        "/api/v1/staff/employees",
        headers=headers,
        json={
            "first_name": "Cand", "last_name": "Duplicate",
            "employment_type": "permanent", "hire_date": "2024-03-01",
            "user_account_id": account["id"],
        },
    )
    # 409, not a silent second record: /me would otherwise resolve to whichever
    # row came back first and show a coin-flip leave balance.
    assert r.status_code == 409, r.text
    assert "already belongs" in r.json()["detail"]


# ── Write-through, in every direction ────────────────────────────

@pytest.mark.asyncio
async def test_contact_card_edit_reaches_the_personnel_file(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        first_name="Card", last_name="Edit",
        email="card.edit@identity.example.com", address="1 Old Road", phone="+27 82 111 0001",
    )
    r = await client.put(
        f"/api/v1/persons/{emp['crm_person_id']}",
        headers=headers,
        json={"address": "2 New Road", "phone": "+27 82 111 9999"},
    )
    assert r.status_code == 200, r.text

    fresh = await _employee(client, headers, emp["id"])
    assert fresh["address"] == "2 New Road"
    assert fresh["phone"] == "+27 82 111 9999"


@pytest.mark.asyncio
async def test_personnel_file_edit_reaches_the_contact_card(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        first_name="File", last_name="Edit",
        email="file.edit@identity.example.com", address="1 Old Road",
    )
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"address": "5 Newer Road", "date_of_birth": "1988-02-02"},
    )
    assert r.status_code == 200, r.text

    person = await _person(client, headers, emp["crm_person_id"])
    assert person["address"] == "5 Newer Road"
    assert person["birthday"] == "1988-02-02"


@pytest.mark.asyncio
async def test_a_patch_that_does_not_carry_a_field_cannot_blank_it(
    client: AsyncClient, admin_user: User
):
    """`exclude_unset` is what makes write-through safe: a screen that never
    shows `address` must not clear one on the other side."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, last_name="Untouched", email="untouched@identity.example.com",
        address="1 Kept Road",
    )
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}", headers=headers, json={"position": "Gardener"}
    )
    assert r.status_code == 200, r.text
    assert (await _person(client, headers, emp["crm_person_id"]))["address"] == "1 Kept Road"


@pytest.mark.asyncio
async def test_profile_save_reaches_the_personnel_file(
    client: AsyncClient, admin_user: User, tenants
):
    """The leg the complaint was actually about: the employment contract renders
    its address from the personnel file, and this is the only path an employee
    has to change it themselves."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "profile.leg@identity.example.com", "Profile Leg"
    )
    emp = await _create_employee(
        client, headers, last_name="Leg", user_account_id=account["id"],
        email="profile.leg@identity.example.com", address="1 Before Street",
    )
    r = await client.patch(
        "/api/v1/users/me/profile",
        headers=account_headers,
        json={"address": "42 After Street", "phone": "+27 71 000 4242"},
    )
    assert r.status_code == 200, r.text

    fresh = await _employee(client, headers, emp["id"])
    assert fresh["address"] == "42 After Street"
    assert fresh["phone"] == "+27 71 000 4242"


@pytest.mark.asyncio
async def test_self_service_may_correct_own_address_and_it_lands_everywhere(
    client: AsyncClient, admin_user: User, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "selfserv.contact@identity.example.com", "Selfserv Contact"
    )
    emp = await _create_employee(
        client, headers, last_name="Contact", user_account_id=account["id"],
        email="selfserv.contact@identity.example.com", address="1 Kiosk Road",
    )
    r = await client.patch(
        f"/api/v1/me/staff/{emp['id']}/contact",
        headers=account_headers,
        json={"address": "8 Self Street", "phone": "+27 60 123 4567"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["address"] == "8 Self Street"

    assert (await _employee(client, headers, emp["id"]))["address"] == "8 Self Street"
    assert (await _person(client, headers, emp["crm_person_id"]))["address"] == "8 Self Street"


@pytest.mark.asyncio
async def test_self_service_contact_refuses_a_foreign_record_and_the_bank_block(
    client: AsyncClient, admin_user: User, tenants
):
    """The module boundary D47 drew does not move because a field became
    writable."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "selfserv.limits@identity.example.com", "Selfserv Limits"
    )
    mine = await _create_employee(
        client, headers, last_name="Limits", user_account_id=account["id"],
        email="selfserv.limits@identity.example.com",
    )
    theirs = await _create_employee(
        client, headers, last_name="Somebody", email="selfserv.other@identity.example.com"
    )

    r = await client.patch(
        f"/api/v1/me/staff/{theirs['id']}/contact",
        headers=account_headers,
        json={"address": "Nice try"},
    )
    assert r.status_code == 404, r.text

    # Salary destination is not a self-service field: extra="forbid" refuses it
    # at the schema, so it can never reach the column.
    r = await client.patch(
        f"/api/v1/me/staff/{mine['id']}/contact",
        headers=account_headers,
        json={"bank_account_number": "1234567890"},
    )
    assert r.status_code == 422, r.text


# ── Bank details stay in the personnel file ──────────────────────

@pytest.mark.asyncio
async def test_crm_refuses_bank_edits_for_someone_with_a_personnel_file(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, last_name="Banked", email="banked@identity.example.com",
        bank_name="Example Bank", bank_account_number="00011122233",
    )
    r = await client.put(
        f"/api/v1/persons/{emp['crm_person_id']}",
        headers=headers,
        json={"bank_account_number": "99988877766"},
    )
    assert r.status_code == 400, r.text
    assert "personnel record" in r.json()["detail"]

    # A save that does NOT change a bank field still goes through — the CRM edit
    # form posts every field on every save, and refusing that would make the card
    # uneditable for everyone on staff.
    r = await client.put(
        f"/api/v1/persons/{emp['crm_person_id']}",
        headers=headers,
        json={"bank_account_number": None, "phone": "+27 82 222 0000"},
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_a_supplier_without_a_personnel_file_keeps_bank_fields(
    client: AsyncClient, admin_user: User
):
    """FB2's use case — Dennis Bramble, a one-person business we pay — must not
    be collateral damage of a rule written for colleagues."""
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Dennis", "last_name": "Supplier"},
    )
    assert r.status_code == 201, r.text
    person_id = r.json()["id"]
    r = await client.put(
        f"/api/v1/persons/{person_id}",
        headers=headers,
        json={"bank_name": "FNB", "bank_account_number": "555000111"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["bank_account_number"] == "555000111"


# ── Reconciling what drifted before this session ─────────────────

@pytest.mark.asyncio
async def test_diff_reports_the_drift_and_resolving_settles_it(
    client: AsyncClient, admin_user: User, session_factory
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, last_name="Drifted", email="drifted@identity.example.com",
        address="1 File Road",
    )
    # Force a difference the way the old world produced them: writing straight
    # into the card's columns, which before today reached nothing else. The bank
    # copy stands in for the legacy FB2 field set on a colleague's card.
    async with session_factory() as session:
        person = await session.get(Person, emp["crm_person_id"])
        person.address = "2 Card Road"
        person.bank_account_number = "44455566677"
        session.add(person)
        await session.commit()

    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/identity-diff", headers=headers)
    assert r.status_code == 200, r.text
    rows = {row["field"]: row for row in r.json()["rows"]}
    assert rows["address"]["file_value"] == "1 File Road"
    assert rows["address"]["card_value"] == "2 Card Road"
    assert rows["bank_account_number"]["kind"] == "bank"

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"address": "card", "bank_account_number": "card"}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == []  # nothing left to reconcile

    fresh = await _employee(client, headers, emp["id"])
    assert fresh["address"] == "2 Card Road"
    assert fresh["bank_account_number"] == "44455566677"
    # Either choice clears the card's bank copy: the file wins and the card
    # points at it, so there is no second salary account to go stale.
    person = await _person(client, headers, emp["crm_person_id"])
    assert person["bank_account_number"] is None


@pytest.mark.asyncio
async def test_moving_a_bank_number_is_recorded_in_the_change_log(
    client: AsyncClient, admin_user: User, session_factory
):
    """`bank_account_number` is in TRACKED_EMPLOYEE_FIELDS, and "who moved it,
    and from what" is the question that table exists for (24-PRE-2)."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, last_name="Logged", email="logged@identity.example.com",
        bank_account_number="11122233344",
    )
    async with session_factory() as session:
        person = await session.get(Person, emp["crm_person_id"])
        person.bank_account_number = "99900011122"
        session.add(person)
        await session.commit()

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"bank_account_number": "card"}},
    )
    assert r.status_code == 200, r.text

    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/change-log", headers=headers
    )
    assert r.status_code == 200, r.text
    entry = next(e for e in r.json()["entries"] if e["field"] == "bank_account_number")
    assert entry["masked"] is True
    assert entry["old_value"].endswith("3344")  # masked, and still the OLD one


@pytest.mark.asyncio
async def test_resolving_a_phone_also_reaches_the_login_row(
    client: AsyncClient, admin_user: User, tenants, session_factory
):
    """The fourth copy: the mail signature renders `users.phone`, not the card.
    `push_from_employee` returns early here because by then nothing differs any
    more, so the login column has to be written explicitly — otherwise it is the
    one left behind."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    account, account_headers = await _account(
        client, headers, umber.id, "phone.leg@identity.example.com", "Phone Leg"
    )
    r = await client.patch(
        "/api/v1/users/me/profile", headers=account_headers, json={"phone": "+27 11 000 0001"}
    )
    assert r.status_code == 200, r.text
    emp = await _create_employee(
        client, headers, last_name="PhoneLeg", user_account_id=account["id"],
        email="phone.leg@identity.example.com", phone="+27 11 000 0001",
    )
    async with session_factory() as session:
        person = await session.get(Person, emp["crm_person_id"])
        person.phone = "+27 11 999 9999"        # legacy drift, card side
        session.add(person)
        await session.commit()

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"phone": "card"}},
    )
    assert r.status_code == 200, r.text
    me = await client.get("/api/v1/auth/me", headers=account_headers)
    assert me.json()["phone"] == "+27 11 999 9999"


@pytest.mark.asyncio
async def test_an_empty_personnel_email_cannot_wipe_the_card(
    client: AsyncClient, admin_user: User
):
    """A record with no email is ordinary (two of the seven). "The record wins"
    would then EMPTY the card's address — the 4g match key and the mail module's
    auto-link key. Refused, with a sentence saying why."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, last_name="NoMail")  # no email at all
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/crm-person", headers=headers
    )
    assert r.status_code == 200, r.text
    person_id = r.json()["crm_person_id"]
    r = await client.put(
        f"/api/v1/persons/{person_id}",
        headers=headers,
        json={"primary_email": "nomail.card@identity.example.com"},
    )
    assert r.status_code == 200, r.text

    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"email": "file"}},
    )
    assert r.status_code == 400, r.text
    assert "remove the one on the contact card" in r.json()["detail"]

    # The other direction is fine: the card's address moves into the record.
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"email": "card"}},
    )
    assert r.status_code == 200, r.text
    assert (await _employee(client, headers, emp["id"]))["email"] == "nomail.card@identity.example.com"


@pytest.mark.asyncio
async def test_resolve_rejects_a_field_it_does_not_own(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers, last_name="Guarded", email="guarded@identity.example.com")
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"salary_amount": "file"}},
    )
    assert r.status_code == 400, r.text
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/identity-diff",
        headers=headers,
        json={"choices": {"address": "whichever"}},
    )
    assert r.status_code == 400, r.text
