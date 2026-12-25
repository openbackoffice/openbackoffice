"""Pre-design optimization round (2026-07-25) — the operator’s feedback + D49–D52.

Covers the parts of this round that can break silently:

  * D49  service accounts are capped at read, whatever their permission rows say
  * D50  the weekend shift, and that recurrence keeps its anchor
  * D52  a profile save creates ONE CRM person and then keeps updating it
  * T2   people can be recorded from the company end
  * T10  the affiliation shows on both cards
  * purge  the three buckets, and the refusal when a record still needs an owner

Profile and purge tests deliberately work on throwaway users created through the
real admin API: `admin_user` is session-scoped, so mutating it (which
`PATCH /users/me/profile` does, permanently, by linking a person) would leak
into every other test file.
"""
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.companies import CARD_PEOPLE_LIMIT
from app.core.permissions import PRESETS, Permissions
from app.models.person import Person
from app.models.task import Task
from app.models.user import User
from app.services.task_scheduling import effective_due_date
from app.services.user_profile import split_name
from app.services.user_purge import build_purge_plan
from tests.conftest import auth_headers, create_user_via_api


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the TEST's own event loop (conftest pattern).

    Not the session-scoped `fixture_session`: with NullPool its connection is
    created lazily in whichever loop first touches it, so a test using it leaves
    the session-scoped fixture holding a connection from a loop that is closed
    by teardown time. That surfaces as an error on whatever test happens to run
    last — which is exactly how it showed up here."""
    async with session_factory() as s:
        yield s


async def _login(client: AsyncClient, email: str, password: str = "TestPass123") -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ── D49: the the bot service account ────────────────────────────────────────


def test_service_readonly_preset_grants_view_on_every_module():
    preset = PRESETS["service_readonly"]
    assert set(preset) == set(PRESETS["full_access"]), "must cover every module"
    assert set(preset.values()) == {"view"}, "and never more than view"


def test_service_account_cannot_write_even_when_its_rows_say_manage():
    """The guarantee D49 actually bought.

    Storing view-only rows is enough on a good day. This is the bad day: an
    admin ticks "manage" for the bot, or a future backfill repeats the
    Session-12 one that put every existing account on full access.
    """
    perms = Permissions(
        user_id=99,
        is_admin=False,
        modules={"finance": "manage", "contacts": "manage"},
        tenant_ids=frozenset({1}),
        employee_ids=(),
        is_service=True,
    )
    assert perms.has("finance", "view") is True
    assert perms.has("finance", "manage") is False
    assert perms.has("contacts", "manage") is False


def test_non_service_account_is_unaffected_by_the_cap():
    perms = Permissions(
        user_id=1, is_admin=True, modules={"finance": "manage"},
        tenant_ids=frozenset({1}), employee_ids=(), is_service=False,
    )
    assert perms.has("finance", "manage") is True


# ── D50: payroll on the 24th, paid by the Friday ────────────────────────────


@pytest.mark.parametrize(
    "due,expected",
    [
        # January 2028: 21st Fri, 22nd Sat, 23rd Sun, 24th Mon.
        ("2028-01-22", "2028-01-21"),  # Saturday -> Friday
        ("2028-01-23", "2028-01-21"),  # Sunday   -> Friday
        ("2028-01-24", "2028-01-24"),  # Monday   -> unchanged
        ("2028-01-21", "2028-01-21"),  # Friday   -> unchanged
    ],
)
def test_weekend_shift_only_ever_moves_backwards(due, expected):
    dt = datetime.fromisoformat(f"{due}T12:00:00")
    assert effective_due_date(dt, True).date().isoformat() == expected


def test_weekend_shift_is_opt_in():
    saturday = datetime.fromisoformat("2028-01-22T12:00:00")
    assert effective_due_date(saturday, False) == saturday


def test_no_due_date_is_left_alone():
    assert effective_due_date(None, True) is None


async def test_staff_reminder_reports_its_effective_date(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        headers=auth_headers(admin_user),
        json={
            "title": "Payroll — pay salaries",
            "due_date": "2028-01-22T12:00:00",  # a Saturday
            "recurrence": "monthly",
            "shift_weekend_to_friday": True,
            "module": "staff",
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["due_date"].startswith("2028-01-22"), "the nominal date is preserved"
    assert body["effective_due_date"].startswith("2028-01-21"), "and shown on the Friday"
    assert body["module"] == "staff"


async def test_reminders_view_filters_to_the_staff_module(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    for title, module in [("S13 Payroll", "staff"), ("S13 Landlord", None)]:
        r = await client.post(
            "/api/v1/tasks",
            headers=headers,
            json={
                "title": title, "due_date": "2028-02-24T12:00:00",
                "recurrence": "monthly", "module": module,
            },
        )
        assert r.status_code == 201, r.text

    r = await client.get("/api/v1/tasks", headers=headers, params={"module": "staff"})
    assert r.status_code == 200, r.text
    titles = [t["title"] for t in r.json()]
    assert "S13 Payroll" in titles
    assert "S13 Landlord" not in titles


async def test_task_module_must_be_a_known_module(client: AsyncClient, admin_user):
    r = await client.post(
        "/api/v1/tasks",
        headers=auth_headers(admin_user),
        json={"title": "Bogus", "module": "not-a-module"},
    )
    assert r.status_code == 422, r.text


async def test_completing_a_reminder_carries_the_rule_to_the_next_one(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """Otherwise the second payroll reminder loses both its home and its rule."""
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/tasks",
        headers=headers,
        json={
            "title": "S13 Recurring payroll", "due_date": "2028-01-24T12:00:00",
            "recurrence": "monthly", "shift_weekend_to_friday": True, "module": "staff",
        },
    )
    assert r.status_code == 201, r.text
    task_id = r.json()["id"]

    r = await client.put(
        f"/api/v1/tasks/{task_id}",
        headers=headers,
        json={"completed_at": "2028-01-24T15:00:00"},
    )
    assert r.status_code == 200, r.text

    spawned = (await db.exec(
        select(Task).where(Task.recurrence_parent_id == task_id)
    )).all()
    assert len(spawned) == 1
    assert spawned[0].module == "staff"
    assert spawned[0].shift_weekend_to_friday is True
    # Advanced from the NOMINAL date, so the series stays anchored on the 24th
    # instead of drifting backwards every time it lands on a weekend.
    assert spawned[0].due_date.date().isoformat() == "2028-02-24"


# ── D52: the profile is a CRM person ────────────────────────────────────────


@pytest.mark.parametrize(
    "full,expected",
    [
        ("Tobias Hazel", ("Tobias", "Hazel")),
        ("Maria van der Merwe", ("Maria", "van der Merwe")),
        ("Cher", ("Cher", "Cher")),
        ("   ", ("?", "?")),
    ],
)
def test_split_name(full, expected):
    assert split_name(full) == expected


async def test_saving_a_profile_creates_one_person_and_then_reuses_it(
    client: AsyncClient, admin_user
):
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id,
        "s13-profile@example.com", name="Sipho Ndlovu",
    )
    headers = await _login(client, "s13-profile@example.com")

    r = await client.patch(
        "/api/v1/users/me/profile",
        headers=headers,
        json={"phone": "+27 82 111 2222", "birthday": "1980-05-04"},
    )
    assert r.status_code == 200, r.text
    person_id = r.json()["person_id"]
    assert person_id is not None

    r = await client.get(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["first_name"] == "Sipho"
    assert body["last_name"] == "Ndlovu"
    assert body["phone"] == "+27 82 111 2222"
    assert body["birthday"] == "1980-05-04"
    assert "Team" in [t["name"] for t in body["tags"]]

    # A second save updates the SAME person. A create-only copy (the 4g employee
    # pattern) would leave the directory stale, which is exactly why D52 chose a
    # live sync instead.
    r = await client.patch(
        "/api/v1/users/me/profile",
        headers=headers,
        json={"phone": "+27 82 999 8888", "address": "Riverbend"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["person_id"] == person_id

    body = (await client.get(f"/api/v1/persons/{person_id}", headers=headers)).json()
    assert body["phone"] == "+27 82 999 8888"
    assert body["address"] == "Riverbend"


async def test_profile_save_adopts_an_existing_contact_with_the_same_email(
    client: AsyncClient, admin_user, db: AsyncSession
):
    """Someone already in the CRM must not gain a second card on first login."""
    admin_headers = auth_headers(admin_user)
    email = "s13-adopt@example.com"
    existing = Person(
        first_name="Wrong", last_name="Name",
        primary_email=email, tenant_id=admin_user.default_tenant_id,
    )
    db.add(existing)
    await db.commit()
    await db.refresh(existing)

    await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id, email, name="Right Name",
    )
    headers = await _login(client, email)

    r = await client.patch("/api/v1/users/me/profile", headers=headers, json={"phone": "123"})
    assert r.status_code == 200, r.text
    assert r.json()["person_id"] == existing.id, "matched on email, not duplicated"

    # The account name is authoritative — it is what colleagues will search for.
    body = (await client.get(f"/api/v1/persons/{existing.id}", headers=headers)).json()
    assert (body["first_name"], body["last_name"]) == ("Right", "Name")


async def test_profile_person_carries_no_personnel_data(client: AsyncClient, admin_user):
    """The directory answers "what is her number", never "what does she earn".

    `bank_account_number` USED TO BE on this list — it lived only on `Employee`
    then, so its appearance on a `persons` response would have been a payroll
    leak from the wrong table. FB2 gave `Person` its own bank fields (for a
    one-person supplier the CRM pays without opening a Company), and this test
    now checks a DIFFERENT thing: the payroll-only columns still cannot appear
    on the ordinary CRM directory. If someone types their supplier bank into
    the profile page one day, that is a CRM edit, not a payroll leak — which
    is why the assertion is on the field NAME rather than on emptiness.
    """
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id, "s13-nopii@example.com",
    )
    headers = await _login(client, "s13-nopii@example.com")
    r = await client.patch("/api/v1/users/me/profile", headers=headers, json={"phone": "123"})
    person_id = r.json()["person_id"]

    body = (await client.get(f"/api/v1/persons/{person_id}", headers=headers)).json()
    for leaked in ("salary", "id_number", "tax_number"):
        assert leaked not in body


# ── T2: recording people from the company end ───────────────────────────────


async def _make_company(client: AsyncClient, headers: dict, tenant_id: int, name: str) -> int:
    r = await client.post(
        "/api/v1/companies", headers=headers, json={"name": name, "tenant_id": tenant_id}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_company_page_can_create_and_link_a_new_person(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    company_id = await _make_company(
        client, headers, admin_user.default_tenant_id, "S13 Riverbend Co"
    )
    r = await client.post(
        f"/api/v1/companies/{company_id}/relationships",
        headers=headers,
        json={
            "first_name": "Tyron", "last_name": "Ward",
            "primary_email": "s13-tyron@example.com", "role": "Director",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["person_first_name"] == "Tyron"
    assert r.json()["role"] == "Director"

    rels = (await client.get(
        f"/api/v1/companies/{company_id}/relationships", headers=headers
    )).json()
    assert [x["person_last_name"] for x in rels] == ["Ward"]


async def test_company_page_can_link_an_existing_person(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    company_id = await _make_company(
        client, headers, admin_user.default_tenant_id, "S13 Pathworks"
    )
    person = (await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Derek", "last_name": "Underhill"},
    )).json()

    r = await client.post(
        f"/api/v1/companies/{company_id}/relationships",
        headers=headers,
        json={"person_id": person["id"], "role": "Consultant"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["person_id"] == person["id"]


@pytest.mark.parametrize(
    "payload",
    [
        {},                                                       # neither shape
        {"first_name": "Only"},                                   # half a name
        {"person_id": 1, "first_name": "Both", "last_name": "Shapes"},
        {"person_id": 1, "primary_email": "x@example.com"},       # detail on the link
    ],
)
async def test_company_relationship_rejects_ambiguous_input(
    client: AsyncClient, admin_user, payload
):
    headers = auth_headers(admin_user)
    company_id = await _make_company(
        client, headers, admin_user.default_tenant_id, f"S13 Ambiguous {len(payload)}"
    )
    r = await client.post(
        f"/api/v1/companies/{company_id}/relationships", headers=headers, json=payload
    )
    assert r.status_code == 422, r.text


async def test_person_created_from_a_company_inherits_its_company_badge(
    client: AsyncClient, admin_user, tenants
):
    """Badging them as the CREATOR's active company would be arbitrary."""
    headers = auth_headers(admin_user)
    _, fern42 = tenants
    assert fern42.id != admin_user.default_tenant_id
    company_id = await _make_company(client, headers, fern42.id, "S13 Other Co")

    r = await client.post(
        f"/api/v1/companies/{company_id}/relationships",
        headers=headers,
        json={"first_name": "Badge", "last_name": "Test"},
    )
    assert r.status_code == 201, r.text
    person = (await client.get(
        f"/api/v1/persons/{r.json()['person_id']}", headers=headers
    )).json()
    assert person["tenant_id"] == fern42.id


# ── T10: affiliations on both cards ─────────────────────────────────────────


async def test_affiliation_shows_on_both_the_person_and_the_company_card(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    company_id = await _make_company(
        client, headers, admin_user.default_tenant_id, "S13 QMC Consultants"
    )
    r = await client.post(
        f"/api/v1/companies/{company_id}/relationships",
        headers=headers,
        json={"first_name": "Cardboth", "last_name": "Directions", "role": "Accountant"},
    )
    assert r.status_code == 201, r.text

    companies = (await client.get("/api/v1/companies", headers=headers)).json()
    card = next(c for c in companies if c["id"] == company_id)
    assert [p["last_name"] for p in card["people"]] == ["Directions"]
    assert card["people"][0]["role"] == "Accountant"
    assert card["person_count"] == 1

    persons = (await client.get("/api/v1/persons", headers=headers)).json()
    person_card = next(p for p in persons if p["last_name"] == "Directions")
    assert [c["name"] for c in person_card["companies"]] == ["S13 QMC Consultants"]
    assert person_card["companies"][0]["role"] == "Accountant"


async def test_company_card_caps_its_people_but_not_its_count(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    company_id = await _make_company(
        client, headers, admin_user.default_tenant_id, "S13 Crowded Ltd"
    )
    for i in range(CARD_PEOPLE_LIMIT + 3):
        r = await client.post(
            f"/api/v1/companies/{company_id}/relationships",
            headers=headers,
            json={"first_name": f"Crowd{i}", "last_name": f"Person{i:02d}"},
        )
        assert r.status_code == 201, r.text

    companies = (await client.get("/api/v1/companies", headers=headers)).json()
    card = next(c for c in companies if c["id"] == company_id)
    assert len(card["people"]) == CARD_PEOPLE_LIMIT
    assert card["person_count"] == CARD_PEOPLE_LIMIT + 3


# ── User purge ──────────────────────────────────────────────────────────────


async def test_purge_plan_puts_permission_rows_in_the_delete_bucket(
    client: AsyncClient, admin_user, db: AsyncSession
):
    created = await create_user_via_api(
        client, auth_headers(admin_user), admin_user.default_tenant_id,
        "s13-purge-buckets@example.com",
    )
    plan = await build_purge_plan(created["id"], db)
    tables = {e["table"] for e in plan.deletes}
    assert "user_tenant_permissions" in tables
    assert "user_module_permissions" in tables
    assert not plan.blocked


async def test_purge_is_refused_while_the_account_still_owns_a_task(
    client: AsyncClient, admin_user
):
    """Reassigning silently would move someone's private tasks. Refuse instead."""
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id, "s13-purge-owner@example.com",
    )
    r = await client.post(
        "/api/v1/tasks",
        headers=admin_headers,
        json={"title": "S13 Theirs", "owner_user_id": created["id"]},
    )
    assert r.status_code == 201, r.text
    await client.put(
        f"/api/v1/users/{created['id']}", headers=admin_headers, json={"is_active": False}
    )

    r = await client.delete(f"/api/v1/users/{created['id']}", headers=admin_headers)
    assert r.status_code == 409, r.text
    assert any(b["table"] == "tasks" for b in r.json()["detail"]["blockers"])


async def test_purge_requires_deactivation_first(client: AsyncClient, admin_user):
    admin_headers = auth_headers(admin_user)
    created = await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id, "s13-purge-active@example.com",
    )
    r = await client.delete(f"/api/v1/users/{created['id']}", headers=admin_headers)
    assert r.status_code == 400, r.text
    assert "Deactivate" in r.json()["detail"]


async def test_purge_removes_the_account_and_clears_its_stamps(
    client: AsyncClient, admin_user, db: AsyncSession
):
    admin_headers = auth_headers(admin_user)
    email = "s13-purge-clean@example.com"
    created = await create_user_via_api(
        client, admin_headers, admin_user.default_tenant_id, email,
    )
    user_id = created["id"]

    # An audit stamp that must SURVIVE the purge, just unattributed.
    headers = await _login(client, email)
    r = await client.post(
        "/api/v1/persons", headers=headers,
        json={"first_name": "Left", "last_name": "Behind"},
    )
    assert r.status_code == 201, r.text
    person_id = r.json()["id"]

    await client.put(
        f"/api/v1/users/{user_id}", headers=admin_headers, json={"is_active": False}
    )
    r = await client.delete(f"/api/v1/users/{user_id}", headers=admin_headers)
    assert r.status_code == 204, r.text

    assert await db.get(User, user_id) is None
    survivor = await db.get(Person, person_id)
    assert survivor is not None, "the contact stays"
    assert survivor.created_by_user_id is None, "it just no longer names a ghost"


async def test_purge_refuses_self(client: AsyncClient, admin_user):
    r = await client.delete(
        f"/api/v1/users/{admin_user.id}", headers=auth_headers(admin_user)
    )
    assert r.status_code == 400, r.text


async def test_purge_preview_is_admin_only(client: AsyncClient, admin_user, fern42_user):
    created = await create_user_via_api(
        client, auth_headers(admin_user), admin_user.default_tenant_id,
        "s13-purge-notadmin@example.com",
    )
    r = await client.get(
        f"/api/v1/users/{created['id']}/purge-preview", headers=auth_headers(fern42_user)
    )
    assert r.status_code == 403, r.text
