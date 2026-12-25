"""Own companies as CRM cards, and who is listed on them (D168-D170).

The two halves are deliberately different in kind, and most of these tests
exist to hold that difference in place:

  * The CARD is a one-way projection of Company Settings. Editing the shared
    fields from the CRM has to FAIL, loudly and by name, or the VAT number on a
    contact card can disagree with the one printed on every invoice.
  * The LISTING is an ordinary CRM relationship. Employees get one at their
    employer automatically, users get one when an admin ticks the box, and the
    two paths must converge on ONE row rather than two.

The test DB accumulates rows across files (session-scoped engine), so nothing
here asserts absolute counts.
"""
import pytest
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers
from app.models.relationship import Relationship
from app.models.user import User


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the TEST's own event loop (conftest pattern).

    Deliberately not the session-scoped `fixture_session`: with NullPool its
    connection is created lazily in whichever loop first touches it, so using it
    from a test leaves the session-scoped fixture holding a connection from a
    closed loop — which surfaces as an error on whatever test happens to run
    last. Session 21 paid for that lesson.
    """
    async with session_factory() as s:
        yield s


async def _card_id(client: AsyncClient, headers: dict, tenant_id: int) -> int:
    """The tenant's CRM card, via Company Settings — which is also what creates
    it if this is the first time anyone has looked."""
    r = await client.get(f"/api/v1/tenants/{tenant_id}", headers=headers)
    assert r.status_code == 200, r.text
    card = r.json()["crm_company_id"]
    if card is None:
        # No save has happened in this test database yet. A no-op save is the
        # documented way the card comes into being (D168).
        r = await client.put(
            f"/api/v1/tenants/{tenant_id}", headers=headers, json={"invoice_due_days": 30}
        )
        assert r.status_code == 200, r.text
        card = r.json()["crm_company_id"]
    assert card is not None
    return card


# ── The card ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_company_settings_save_creates_and_syncs_the_card(
    client: AsyncClient, admin_user: User, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    r = await client.put(
        f"/api/v1/tenants/{umber.id}",
        headers=headers,
        json={
            "legal_name": "UMBER WORKS (PTY) LTD",
            "registration_no": "2021/000000/07",
            "vat_number": "4000000001",
            "physical_address": "100 Sample St, Riverbend Heights, 9999",
            "invoice_email": "info@umberworks.example",
        },
    )
    assert r.status_code == 200, r.text
    card_id = r.json()["crm_company_id"]
    assert card_id is not None

    card = (await client.get(f"/api/v1/companies/{card_id}", headers=headers)).json()
    assert card["name"] == "UMBER WORKS (PTY) LTD"
    assert card["registration"] == "2021/000000/07"
    assert card["vat_number"] == "4000000001"
    assert card["primary_address"] == "100 Sample St, Riverbend Heights, 9999"
    assert card["primary_email"] == "info@umberworks.example"
    # The flag the screen needs to explain why five fields are read-only.
    assert card["tenant_link_id"] == umber.id


@pytest.mark.asyncio
async def test_second_save_does_not_create_a_second_card(
    client: AsyncClient, admin_user: User, tenants
):
    """The whole point of `tenants.crm_company_id`: saving Company Settings is
    an everyday act and must not litter the contact list."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    first = await _card_id(client, headers, umber.id)
    r = await client.put(
        f"/api/v1/tenants/{umber.id}", headers=headers, json={"invoice_due_days": 45}
    )
    assert r.status_code == 200
    assert r.json()["crm_company_id"] == first


@pytest.mark.asyncio
async def test_settings_change_reaches_the_card(client: AsyncClient, admin_user: User, tenants):
    """One owner, so the sync runs on every save (D168) — the difference from
    the create-only employee copy of 4g."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, fern42.id)

    r = await client.put(
        f"/api/v1/tenants/{fern42.id}",
        headers=headers,
        json={"physical_address": "New Farm Road, Riverbend"},
    )
    assert r.status_code == 200
    card = (await client.get(f"/api/v1/companies/{card_id}", headers=headers)).json()
    assert card["primary_address"] == "New Farm Road, Riverbend"


@pytest.mark.asyncio
async def test_crm_refuses_to_edit_the_settings_owned_fields(
    client: AsyncClient, admin_user: User, tenants
):
    """Rejected by NAME, not ignored. A save that reports success and changes
    nothing is the worst of the three options (Session 16's 422-over-silence
    rule, applied to a 400)."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, umber.id)

    r = await client.put(
        f"/api/v1/companies/{card_id}", headers=headers, json={"vat_number": "9999999999"}
    )
    assert r.status_code == 400, r.text
    assert "vat_number" in r.json()["detail"]
    assert "Settings" in r.json()["detail"]

    # …and the value really did not move.
    card = (await client.get(f"/api/v1/companies/{card_id}", headers=headers)).json()
    assert card["vat_number"] != "9999999999"


@pytest.mark.asyncio
async def test_crm_still_owns_everything_else_on_the_card(
    client: AsyncClient, admin_user: User, tenants
):
    """The card is a normal contact in every other respect — that is what makes
    it useful to the people who cannot open Company Settings."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, umber.id)

    r = await client.put(
        f"/api/v1/companies/{card_id}",
        headers=headers,
        json={
            "website": "https://umberworks.example",
            "phone": "+27 21 555 0188",
            "industry": "Property holding",
            "notes": "Landlord for the Fern42 lease.",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["website"] == "https://umberworks.example"
    assert r.json()["phone"] == "+27 21 555 0188"


@pytest.mark.asyncio
async def test_bank_fields_on_an_own_card_are_settings_owned(
    client: AsyncClient, admin_user: User, tenants
):
    """FB2 — the bank is the same rule as the VAT number: it prints on every
    invoice, so a "corrected" number in the CRM that Finance does not know about
    is the drift D168 was built to stop. Same 400 with the same wording."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, umber.id)

    r = await client.put(
        f"/api/v1/companies/{card_id}",
        headers=headers,
        json={"bank_account_number": "0000000000"},
    )
    assert r.status_code == 400, r.text
    assert "bank_account_number" in r.json()["detail"]
    assert "Settings" in r.json()["detail"]


@pytest.mark.asyncio
async def test_own_card_cannot_be_deleted_from_the_contact_list(
    client: AsyncClient, admin_user: User, tenants
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, fern42.id)
    r = await client.delete(f"/api/v1/companies/{card_id}", headers=headers)
    assert r.status_code == 409, r.text


@pytest.mark.asyncio
async def test_card_is_a_normal_cross_tenant_contact(
    client: AsyncClient, admin_user: User, fern42_user: User, tenants
):
    """Fern42 is a debtor for Umber and the other way round (the operator), which only
    works because the CRM is cross-tenant: a Fern42 user must find Umber's card
    in the ordinary contact list."""
    umber, _ = tenants
    umber_card = await _card_id(client, auth_headers(admin_user), umber.id)
    r = await client.get("/api/v1/companies", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    assert umber_card in {c["id"] for c in r.json()}


@pytest.mark.asyncio
async def test_ordinary_contacts_carry_no_tenant_link(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/companies", headers=headers, json={"name": "Some Ordinary Supplier CC"}
    )
    assert r.status_code == 201, r.text
    assert r.json()["tenant_link_id"] is None
    # …and it stays editable, which is the control for the 400 above.
    r = await client.put(
        f"/api/v1/companies/{r.json()['id']}", headers=headers, json={"vat_number": "123"}
    )
    assert r.status_code == 200
    assert r.json()["vat_number"] == "123"


# ── Who is listed on it ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_recorded_employee_is_listed_at_their_employer(
    client: AsyncClient, admin_user: User, tenants
):
    """D169/D170: the tag says "staff somewhere", the relationship says WHERE,
    and the role is their real function where it is on file."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, umber.id)

    r = await client.post(
        "/api/v1/staff/employees",
        headers=headers,
        json={
            "first_name": "Listed",
            "last_name": "Atwork",
            "employment_type": "permanent",
            "hire_date": "2024-03-01",
            "position": "Head Gardener",
            "email": "listed.atwork@example.test",
        },
    )
    assert r.status_code == 201, r.text
    person_id = r.json()["crm_person_id"]

    card = (await client.get(f"/api/v1/companies/{card_id}", headers=headers)).json()
    listed = {p["id"]: p for p in card["people"]}
    # `people` is capped for the card, so fall back to the full relationship list
    # rather than asserting against a summary that may have filled up.
    if person_id not in listed:
        rels = (await client.get(
            f"/api/v1/persons/{person_id}/relationships", headers=headers
        )).json()
        match = [rel for rel in rels if rel["company_id"] == card_id]
        assert match, f"{person_id} not listed at {card_id}"
        assert match[0]["role"] == "Head Gardener"
    else:
        assert listed[person_id]["role"] == "Head Gardener"


@pytest.mark.asyncio
async def test_employee_without_a_position_falls_back(
    client: AsyncClient, admin_user: User, tenants
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    card_id = await _card_id(client, headers, fern42.id)
    r = await client.post(
        "/api/v1/staff/employees",
        headers=headers,
        json={
            "first_name": "Nopos",
            "last_name": "Ition",
            "employment_type": "casual",
            "tenant_id": fern42.id,
            "email": "nopos.ition@example.test",
        },
    )
    assert r.status_code == 201, r.text
    person_id = r.json()["crm_person_id"]
    rels = (await client.get(
        f"/api/v1/persons/{person_id}/relationships", headers=headers
    )).json()
    match = [rel for rel in rels if rel["company_id"] == card_id]
    assert match and match[0]["role"] == "Employee"


@pytest.mark.asyncio
async def test_user_listing_is_a_separate_axis_from_rights(
    client: AsyncClient, admin_user: User, tenants
):
    """The case that shaped the design: rights at both companies, listed at one
    (the operator). If the two shared a control this could not be expressed."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    umber_card = await _card_id(client, headers, umber.id)
    fern42_card = await _card_id(client, headers, fern42.id)

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "listed.oneside@example.com",
            "name": "Listed Oneside",
            "password": "Correct-Horse-42",
            "default_tenant_id": umber.id,
            "tenant_ids": [umber.id, fern42.id],
            "modules": {"contacts": "view"},
            "crm_staff_tenant_ids": [umber.id],
        },
    )
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]

    perms = (await client.get(f"/api/v1/users/{user_id}/permissions", headers=headers)).json()
    assert sorted(perms["tenant_ids"]) == sorted([umber.id, fern42.id])
    assert perms["crm_staff_tenant_ids"] == [umber.id]

    # And the CRM agrees, which is the half a stored second copy of the fact
    # could have disagreed with. Read the relationship lists, not the card's
    # `people` summary — that one is capped at four.
    people = (await client.get(
        "/api/v1/persons?search=listed.oneside@example.com", headers=headers
    )).json()
    assert len(people) == 1, people
    person_id = people[0]["id"]

    async def listed_at(card_id: int) -> set[int]:
        rels = (await client.get(
            f"/api/v1/companies/{card_id}/relationships", headers=headers
        )).json()
        return {rel["person_id"] for rel in rels}

    assert person_id in await listed_at(umber_card)
    assert person_id not in await listed_at(fern42_card)


@pytest.mark.asyncio
async def test_ticking_and_unticking_the_listing(
    client: AsyncClient, admin_user: User, tenants, db
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    fern42_card = await _card_id(client, headers, fern42.id)

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "toggle.listing@example.com",
            "name": "Toggle Listing",
            "password": "Correct-Horse-42",
            "default_tenant_id": fern42.id,
            "tenant_ids": [fern42.id],
            "modules": {"contacts": "view"},
        },
    )
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]

    async def set_listing(tenant_ids):
        res = await client.put(
            f"/api/v1/users/{user_id}/permissions",
            headers=headers,
            json={
                "role_preset": None,
                "modules": {"contacts": "view"},
                "tenant_ids": [fern42.id],
                "crm_staff_tenant_ids": tenant_ids,
            },
        )
        assert res.status_code == 200, res.text
        return res.json()

    body = await set_listing([fern42.id])
    assert body["crm_staff_tenant_ids"] == [fern42.id]
    assert body["crm_staff_warnings"] == []

    body = await set_listing([])
    assert body["crm_staff_tenant_ids"] == []

    # The bare row really is gone, not merely hidden.
    user = await db.get(User, user_id)
    rows = (await db.exec(
        select(Relationship).where(
            Relationship.person_id == user.person_id,
            Relationship.company_id == fern42_card,
        )
    )).all()
    assert rows == []


@pytest.mark.asyncio
async def test_omitting_the_listing_leaves_it_alone(
    client: AsyncClient, admin_user: User, tenants
):
    """`None` means "do not touch", `[]` means "nowhere". Without that split,
    every rights edit from a caller that predates the field would silently
    un-list somebody (the D138 model_fields_set reasoning)."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "untouched.listing@example.com",
            "name": "Untouched Listing",
            "password": "Correct-Horse-42",
            "default_tenant_id": umber.id,
            "tenant_ids": [umber.id],
            "modules": {"contacts": "view"},
            "crm_staff_tenant_ids": [umber.id],
        },
    )
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]

    r = await client.put(
        f"/api/v1/users/{user_id}/permissions",
        headers=headers,
        json={"role_preset": None, "modules": {"contacts": "manage"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["crm_staff_tenant_ids"] == [umber.id]


@pytest.mark.asyncio
async def test_a_listing_with_notes_is_kept_and_reported(
    client: AsyncClient, admin_user: User, tenants, db
):
    """Unticking a checkbox must not destroy something a human wrote. The row
    stays and the caller is told, so the screen never claims a removal it did
    not perform."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    umber_card = await _card_id(client, headers, umber.id)

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "curated.listing@example.com",
            "name": "Curated Listing",
            "password": "Correct-Horse-42",
            "default_tenant_id": umber.id,
            "tenant_ids": [umber.id],
            "modules": {"contacts": "view"},
            "crm_staff_tenant_ids": [umber.id],
        },
    )
    assert r.status_code == 201, r.text
    user_id = r.json()["id"]

    user = await db.get(User, user_id)
    rel = (await db.exec(
        select(Relationship).where(
            Relationship.person_id == user.person_id,
            Relationship.company_id == umber_card,
        )
    )).first()
    assert rel is not None
    rel.notes = "Signed the lease on behalf of the company."
    db.add(rel)
    await db.commit()

    r = await client.put(
        f"/api/v1/users/{user_id}/permissions",
        headers=headers,
        json={
            "role_preset": None,
            "modules": {"contacts": "view"},
            "tenant_ids": [umber.id],
            "crm_staff_tenant_ids": [],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["crm_staff_warnings"], "keeping a curated row must be reported"
    assert r.json()["crm_staff_tenant_ids"] == [umber.id]


@pytest.mark.asyncio
async def test_listing_does_not_duplicate_an_existing_relationship(
    client: AsyncClient, admin_user: User, tenants, db
):
    """A person already recorded as "Director" must not gain a second row saying
    "Team" — and their curated role must survive."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    fern42_card = await _card_id(client, headers, fern42.id)

    person = (await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Already", "last_name": "Director", "tenant_id": fern42.id,
              "primary_email": "already.director@example.com"},
    )).json()
    r = await client.post(
        f"/api/v1/companies/{fern42_card}/relationships",
        headers=headers,
        json={"person_id": person["id"], "role": "Director"},
    )
    assert r.status_code in (200, 201), r.text

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "already.director@example.com",
            "name": "Already Director",
            "password": "Correct-Horse-42",
            "default_tenant_id": fern42.id,
            "tenant_ids": [fern42.id],
            "modules": {"contacts": "view"},
            "crm_staff_tenant_ids": [fern42.id],
        },
    )
    assert r.status_code == 201, r.text

    rows = (await db.exec(
        select(Relationship).where(
            Relationship.person_id == person["id"],
            Relationship.company_id == fern42_card,
        )
    )).all()
    assert len(rows) == 1
    assert rows[0].role == "Director"
