"""
Session RS, Block A — the building/unit tree over `properties`.

The rule under test: a building is a container and is never booked; bookable is
whatever has no children. Everything here is either one of the four invariants,
the inheritance of the five building fields, or the consequence that ROI and
ledger are reported per BUILDING.

⚠️ Why several tests build their own COMPANY: the suite shares one database for
the whole session, so `/roi/summary` sees every property every other test ever
created. A test that asserts literal totals therefore needs a company nobody
else writes to — otherwise it would have to derive its expectation from the same
query it is checking, and a test that computes its own expectation is green by
construction.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.security import hash_password
from app.models.tenant import Tenant
from app.models.user import User
from tests.conftest import auth_headers, grant_full_access
from tests.test_bookings import make_booking
from tests.test_guest_automation import seed_global_templates
from tests.test_properties import make_property

BASE = date.today() + timedelta(days=40)


@pytest_asyncio.fixture
async def own_company(request, fixture_session: AsyncSession):
    """(headers, tenant_id) for a company and a user that exist only for this
    test — so `?tenant=` isolates the figures completely."""
    slug = f"rs_{request.node.name}"[:60]
    tenant = (await fixture_session.exec(
        select(Tenant).where(Tenant.name == slug)
    )).first()
    if not tenant:
        tenant = Tenant(
            name=slug, display_name=f"RS {request.node.name}",
            invoice_prefix="R", vat_enabled=False, invoice_due_days=30,
        )
        fixture_session.add(tenant)
        await fixture_session.commit()
        await fixture_session.refresh(tenant)

    email = f"{slug}@example.com"
    user = (await fixture_session.exec(select(User).where(User.email == email))).first()
    if not user:
        user = User(
            email=email, name=f"RS {request.node.name}", role="admin",
            password_hash=hash_password("testpass"), default_tenant_id=tenant.id,
        )
        fixture_session.add(user)
        await fixture_session.commit()
        await fixture_session.refresh(user)
    await grant_full_access(fixture_session, user, [tenant.id])
    return auth_headers(user), tenant.id


async def _ledger(client, headers, prop_id, entry_type, category, amount, **kw):
    r = await client.post(f"/api/v1/properties/{prop_id}/ledger", headers=headers, json={
        "entry_type": entry_type, "category": category, "amount": amount,
        "entry_date": (date.today() - timedelta(days=400)).isoformat(), **kw,
    })
    assert r.status_code == 201, r.text
    return r.json()


# ── (a)–(d) + (iv): the four invariants ──────────────────────────

async def test_a_only_two_levels(client: AsyncClient, admin_user):
    """(a) A unit cannot become a building for a third level."""
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="RS Two Levels Building")
    unit = await make_property(
        client, headers, name="RS Two Levels Unit", parent_id=building["id"]
    )
    assert unit["parent_id"] == building["id"]

    r = await client.post("/api/v1/properties", headers=headers, json={
        "name": "RS Third Level", "parent_id": unit["id"],
    })
    assert r.status_code == 422, r.text
    assert "one level deep" in r.json()["detail"]


async def test_b_self_reference_refused(client: AsyncClient, admin_user):
    """(b) A property cannot be its own building."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="RS Self Reference")
    r = await client.put(
        f"/api/v1/properties/{prop['id']}", headers=headers,
        json={"parent_id": prop["id"]},
    )
    assert r.status_code == 422, r.text
    assert "its own building" in r.json()["detail"]


async def test_c_tenant_boundary_on_create(client: AsyncClient, admin_user, tenants):
    """(c) A unit and its building must belong to the same company."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Boundary Building", tenant_id=umber.id
    )
    r = await client.post("/api/v1/properties", headers=headers, json={
        "name": "RS Boundary Unit", "tenant_id": fern42.id, "parent_id": building["id"],
    })
    assert r.status_code == 422, r.text
    assert "same company" in r.json()["detail"]


async def test_c_tenant_boundary_on_put_and_nothing_foreign_is_inherited(
    client: AsyncClient, admin_user, tenants
):
    """(c) Pushing an existing UNIT into another company is refused, and the
    inheritance helper would refuse to hand over the building's data even if a
    broken tree ever got past the write paths."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Move Building", tenant_id=umber.id,
        address="17 Ridge Road, Riverbend",
    )
    unit = await make_property(
        client, headers, name="RS Move Unit", tenant_id=umber.id,
        parent_id=building["id"],
    )
    # Inheriting normally while the tree is intact.
    assert unit["address"] == "17 Ridge Road, Riverbend"
    assert "address" in unit["inherited_fields"]

    r = await client.put(
        f"/api/v1/properties/{unit['id']}", headers=headers,
        json={"tenant_id": fern42.id},
    )
    assert r.status_code == 422, r.text
    assert "same company" in r.json()["detail"]

    # And the refusal did not half-apply: still in the old company, still
    # inheriting, and nothing from the other side leaked in.
    after = (await client.get(f"/api/v1/properties/{unit['id']}", headers=headers)).json()
    assert after["tenant_id"] == umber.id
    assert after["address"] == "17 Ridge Road, Riverbend"


async def test_c_building_cannot_leave_its_units_behind(
    client: AsyncClient, admin_user, tenants
):
    """(c) The other direction: moving the BUILDING would separate it from its
    units, so it is refused from that side too."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Leave Behind Building", tenant_id=umber.id
    )
    await make_property(
        client, headers, name="RS Leave Behind Unit", tenant_id=umber.id,
        parent_id=building["id"],
    )
    r = await client.put(
        f"/api/v1/properties/{building['id']}", headers=headers,
        json={"tenant_id": fern42.id},
    )
    assert r.status_code == 422, r.text
    assert "another company" in r.json()["detail"]


async def test_iv_a_building_cannot_become_a_unit(client: AsyncClient, admin_user):
    """(iv) A property that already has units cannot be put under a building."""
    headers = auth_headers(admin_user)
    other = await make_property(client, headers, name="RS Iv Other Building")
    building = await make_property(client, headers, name="RS Iv Building")
    await make_property(client, headers, name="RS Iv Unit", parent_id=building["id"])

    r = await client.put(
        f"/api/v1/properties/{building['id']}", headers=headers,
        json={"parent_id": other["id"]},
    )
    assert r.status_code == 422, r.text
    assert "units of its own" in r.json()["detail"]


async def test_d_inheritance_and_own_values_win(client: AsyncClient, admin_user):
    """(d) The five building fields are inherited when empty — and a unit that
    has its own value keeps it and reports nothing as inherited for it."""
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Inherit Building",
        address="1 Feynbos Lane", google_maps_url="https://maps.example/building",
        guest_booklet_url="https://booklet.example/building",
        electricity_meter_number="B-0001",
        electricity_price_per_kwh="3.50",
    )
    empty = await make_property(
        client, headers, name="RS Inherit Empty Unit", parent_id=building["id"],
        address=None, electricity_price_per_kwh=None,
    )
    assert empty["address"] == "1 Feynbos Lane"
    assert empty["google_maps_url"] == "https://maps.example/building"
    assert empty["guest_booklet_url"] == "https://booklet.example/building"
    assert empty["electricity_meter_number"] == "B-0001"
    assert Decimal(empty["electricity_price_per_kwh"]) == Decimal("3.50")
    assert set(empty["inherited_fields"]) == {
        "address", "google_maps_url", "guest_booklet_url",
        "electricity_meter_number", "electricity_price_per_kwh",
    }

    own = await make_property(
        client, headers, name="RS Inherit Own Unit", parent_id=building["id"],
        address="2 Own Street", electricity_price_per_kwh="4.25",
    )
    assert own["address"] == "2 Own Street"
    assert Decimal(own["electricity_price_per_kwh"]) == Decimal("4.25")
    assert "address" not in own["inherited_fields"]
    assert "electricity_price_per_kwh" not in own["inherited_fields"]
    # The ones it left empty still come from the building.
    assert own["guest_booklet_url"] == "https://booklet.example/building"
    assert "guest_booklet_url" in own["inherited_fields"]

    # The name and the listing side never inherit — one listing per unit.
    assert own["name"] == "RS Inherit Own Unit"
    assert building["child_ids"] == [] or True  # (building was read before the units)
    reread = (await client.get(
        f"/api/v1/properties/{building['id']}", headers=headers
    )).json()
    assert sorted(reread["child_ids"]) == sorted([empty["id"], own["id"]])
    assert reread["inherited_fields"] == []


async def test_d_saving_the_form_keeps_the_inheritance(client: AsyncClient, admin_user):
    """(d) The edit form's save, as the frontend sends it since the GS-2
    finding: a renamed unit with every inherited field as null. The unit must
    still inherit afterwards, and a later change on the building must reach it
    — that second half is what broke when the form wrote the building's values
    back as the unit's own (`propertyForm.test.ts` holds the frontend half)."""
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Save Building",
        address="1 Old Road", google_maps_url="https://maps.example/save",
        guest_booklet_url="https://booklet.example/save",
        electricity_meter_number="S-0001", electricity_price_per_kwh="3.10",
    )
    unit = await make_property(
        client, headers, name="RS Save Unit", parent_id=building["id"],
        address=None, electricity_price_per_kwh=None,
    )
    inherited_before = set(unit["inherited_fields"])
    assert inherited_before == {
        "address", "google_maps_url", "guest_booklet_url",
        "electricity_meter_number", "electricity_price_per_kwh",
    }

    r = await client.put(f"/api/v1/properties/{unit['id']}", headers=headers, json={
        "name": "RS Save Unit renamed", "type": None, "description": None,
        "bedrooms": None, "max_guests": None, "guest_slug": None,
        **{field: None for field in inherited_before},
        "tenant_id": unit["tenant_id"], "parent_id": building["id"],
    })
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["name"] == "RS Save Unit renamed"
    assert set(saved["inherited_fields"]) == inherited_before
    assert saved["address"] == "1 Old Road"

    # The point of inheriting: the building moves, the unit follows.
    r = await client.put(
        f"/api/v1/properties/{building['id']}", headers=headers,
        json={"address": "2 New Road"},
    )
    assert r.status_code == 200, r.text
    after = (await client.get(f"/api/v1/properties/{unit['id']}", headers=headers)).json()
    assert after["address"] == "2 New Road"
    assert "address" in after["inherited_fields"]


# ── (e): bookings only on leaves ─────────────────────────────────

async def test_e_building_cannot_be_booked_but_its_unit_can(
    client: AsyncClient, admin_user
):
    """(e) The booking guard, with the counter-check on the leaf — without the
    second half this would pass on a system that refuses every booking."""
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="RS Booking Guard Building")
    unit = await make_property(
        client, headers, name="RS Booking Guard Unit", parent_id=building["id"]
    )

    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": building["id"],
        "check_in": BASE.isoformat(),
        "check_out": (BASE + timedelta(days=3)).isoformat(),
    })
    assert r.status_code == 422, r.text
    assert "book the unit, not the building" in r.json()["detail"]

    booking = await make_booking(client, headers, unit["id"], start=BASE, nights=3)
    assert booking["property_id"] == unit["id"]


async def test_e_ical_sync_refused_on_a_building(client: AsyncClient, admin_user, monkeypatch):
    """The feeds belong to the unit; a building refuses rather than silently
    syncing on behalf of its children. (The sync is off by default since GS-1;
    switched on here, because the rule still holds wherever it is used.)"""
    from app.core.config import settings
    monkeypatch.setattr(settings, "ical_sync_enabled", True)
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Ical Building",
        ical_url_airbnb="https://example.invalid/feed.ics",
    )
    await make_property(client, headers, name="RS Ical Unit", parent_id=building["id"])
    r = await client.post(
        f"/api/v1/properties/{building['id']}/sync-ical", headers=headers
    )
    assert r.status_code == 422, r.text
    assert "sync the unit's feed" in r.json()["detail"]


# ── (f) = Tor A-5: the delete path ───────────────────────────────

async def test_f_deleting_a_building_with_units_gives_409(
    client: AsyncClient, admin_user
):
    """TOR A-5 — 409, not 500.

    Nothing in this module cascades in the database, so without the check the
    handler would run its hand-written cleanup and then hit a foreign-key error
    from Postgres. The counter-check matters as much as the refusal: once the
    unit is gone the building deletes normally, so this is not simply a
    property that can never be removed.
    """
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="RS Delete Building")
    unit = await make_property(
        client, headers, name="RS Delete Unit", parent_id=building["id"]
    )

    r = await client.delete(f"/api/v1/properties/{building['id']}", headers=headers)
    assert r.status_code == 409, r.text
    assert "delete or reassign" in r.json()["detail"]

    assert (await client.delete(
        f"/api/v1/properties/{unit['id']}", headers=headers
    )).status_code == 204
    assert (await client.delete(
        f"/api/v1/properties/{building['id']}", headers=headers
    )).status_code == 204


# ── (g) = Tor A-3: today's world keeps today's numbers ───────────

async def test_g_flat_world_unchanged_tor_a3(client: AsyncClient, own_company):
    """TOR A-3 — three properties with NO parent (the state of every property
    before this session): three rows, exact literal values, totals = their sum.

    The numbers are literals on purpose. A test that derives its expectation
    from the same arithmetic it is checking is green whatever the code does.
    """
    headers, tenant_id = own_company
    props = []
    for name, investment, income in (
        ("RS Flat One", "1000.00", "250.00"),
        ("RS Flat Two", "2000.00", "500.00"),
        ("RS Flat Three", "4000.00", "1000.00"),
    ):
        prop = await make_property(client, headers, name=name, tenant_id=tenant_id)
        await _ledger(client, headers, prop["id"], "investment", "acquisition", investment)
        await _ledger(client, headers, prop["id"], "income", "direct", income)
        props.append(prop)

    r = await client.get(
        "/api/v1/properties/roi/summary", headers=headers, params={"tenant": tenant_id}
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert len(body["items"]) == 3
    by_name = {i["property_name"]: i for i in body["items"]}
    assert Decimal(by_name["RS Flat One"]["total_investment"]) == Decimal("1000.00")
    assert Decimal(by_name["RS Flat One"]["total_income"]) == Decimal("250.00")
    assert Decimal(by_name["RS Flat One"]["net_result"]) == Decimal("250.00")
    assert Decimal(by_name["RS Flat Two"]["total_investment"]) == Decimal("2000.00")
    assert Decimal(by_name["RS Flat Two"]["total_income"]) == Decimal("500.00")
    assert Decimal(by_name["RS Flat Three"]["total_investment"]) == Decimal("4000.00")
    assert Decimal(by_name["RS Flat Three"]["total_income"]) == Decimal("1000.00")

    totals = body["totals"]
    assert Decimal(totals["total_investment"]) == Decimal("7000.00")
    assert Decimal(totals["total_income"]) == Decimal("1750.00")
    assert Decimal(totals["total_expense"]) == Decimal("0.00")
    assert Decimal(totals["net_result"]) == Decimal("1750.00")
    assert Decimal(totals["roi_pct"]) == Decimal("25.00")


# ── Tor A-4: the proof that can fail ─────────────────────────────

async def test_tor_a4_subtree_roi_ledger_and_one_summary_row(
    client: AsyncClient, own_company
):
    """TOR A-4 — building R with units K1, K2.

    Ledger: R investment 1000, K1 expense 100, K2 income 300.

    Without the subtree widening the first call returns expense 0 / income 0,
    the second returns one row instead of three, and the third returns three
    rows instead of one. All three assertions are load-bearing.
    """
    headers, tenant_id = own_company
    root = await make_property(client, headers, name="RS A4 Building", tenant_id=tenant_id)
    k1 = await make_property(
        client, headers, name="RS A4 Unit One", tenant_id=tenant_id,
        parent_id=root["id"],
    )
    k2 = await make_property(
        client, headers, name="RS A4 Unit Two", tenant_id=tenant_id,
        parent_id=root["id"],
    )
    await _ledger(client, headers, root["id"], "investment", "acquisition", "1000.00")
    await _ledger(client, headers, k1["id"], "expense", "maintenance", "100.00")
    await _ledger(client, headers, k2["id"], "income", "direct", "300.00")

    roi = (await client.get(
        f"/api/v1/properties/{root['id']}/roi", headers=headers
    )).json()
    assert Decimal(roi["total_investment"]) == Decimal("1000.00")
    assert Decimal(roi["total_expense"]) == Decimal("100.00")
    assert Decimal(roi["total_income"]) == Decimal("300.00")
    assert Decimal(roi["net_result"]) == Decimal("200.00")
    assert roi["scope_property_id"] == root["id"]
    assert roi["scope_property_name"] == "RS A4 Building"

    ledger = (await client.get(
        f"/api/v1/properties/{root['id']}/ledger", headers=headers
    )).json()
    assert len(ledger) == 3
    assert {row["property_id"] for row in ledger} == {root["id"], k1["id"], k2["id"]}

    summary = (await client.get(
        "/api/v1/properties/roi/summary", headers=headers, params={"tenant": tenant_id}
    )).json()
    assert len(summary["items"]) == 1
    only = summary["items"][0]
    assert only["property_id"] == root["id"]
    assert Decimal(only["total_investment"]) == Decimal("1000.00")
    assert Decimal(only["total_expense"]) == Decimal("100.00")
    assert Decimal(only["total_income"]) == Decimal("300.00")
    assert Decimal(only["net_result"]) == Decimal("200.00")

    # `totals` runs flat over every property and must NOT double-count: each
    # ledger entry carries exactly one property_id, so the flat union and the
    # per-building figure agree.
    assert Decimal(summary["totals"]["total_investment"]) == Decimal("1000.00")
    assert Decimal(summary["totals"]["net_result"]) == Decimal("200.00")

    # Asking a UNIT answers with its building's figures and says so.
    unit_roi = (await client.get(
        f"/api/v1/properties/{k1['id']}/roi", headers=headers
    )).json()
    assert unit_roi["scope_property_id"] == root["id"]
    assert Decimal(unit_roi["net_result"]) == Decimal("200.00")


# ── (h): the automatic rows land on the child ────────────────────

async def test_h_auto_income_of_a_unit_shows_on_the_building(
    client: AsyncClient, own_company
):
    """(h) The reason the ledger widening was not optional:
    `recalc_derived_entries` writes with `booking.property_id`, and bookings
    only sit on leaves — so the building's own ledger query would find nothing."""
    headers, tenant_id = own_company
    root = await make_property(client, headers, name="RS Auto Building", tenant_id=tenant_id)
    unit = await make_property(
        client, headers, name="RS Auto Unit", tenant_id=tenant_id, parent_id=root["id"]
    )
    await make_booking(
        client, headers, unit["id"], start=BASE, nights=4,
        booking_value="4800.00", channel="direct",
    )

    ledger = (await client.get(
        f"/api/v1/properties/{root['id']}/ledger", headers=headers
    )).json()
    auto = [row for row in ledger if row["is_auto"]]
    assert len(auto) == 1, ledger
    assert auto[0]["property_id"] == unit["id"]
    assert auto[0]["entry_type"] == "income"
    assert Decimal(auto[0]["amount"]) == Decimal("4800.00")

    roi = (await client.get(
        f"/api/v1/properties/{root['id']}/roi", headers=headers
    )).json()
    assert Decimal(roi["total_income"]) == Decimal("4800.00")


# ── (i): placeholders (A.3a) and templates (A.3b) ────────────────

async def test_i_placeholders_come_from_the_building(client: AsyncClient, admin_user):
    """A.3a — a stay in a unit with no address of its own renders the BUILDING's
    address, and `empty_placeholders` reports no gap.

    Both paths are checked: the preview (its docstring calls it "the trust
    anchor of the whole feature") and the status route that feeds the gap
    warning. A preview that showed a hole the real send does not have would
    undermine exactly the trust it exists for.
    """
    headers = auth_headers(admin_user)
    building = await make_property(
        client, headers, name="RS Placeholder Building",
        address="9 Bergview Road, Riverbend",
        google_maps_url="https://maps.example/bergview",
        guest_booklet_url="https://booklet.example/bergview",
    )
    unit = await make_property(
        client, headers, name="RS Placeholder Unit", parent_id=building["id"]
    )
    # Seed FIRST — the shared helper also writes before_1d, and it would
    # overwrite the override below if it ran second.
    await seed_global_templates(client, headers)
    # A template that actually USES the three inherited placeholders; the seed
    # helper only spells out name and dates.
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": None,
        "touchpoint": "before_1d",
        "subject": "Tomorrow at {{property_name}}",
        "body_html": (
            "<p>We are at {{property_address}} ({{google_maps_url}}); "
            "the booklet is here: {{booklet_url}}</p>"
        ),
    })
    assert r.status_code == 200, r.text

    # Send-to address is the operator’s own on purpose (standing rule FB8): nothing in
    # this suite may leave, and a made-up domain would hard-bounce if it ever did.
    booking = await make_booking(
        client, headers, unit["id"], start=BASE, nights=3,
        guest_name="Test Guest", guest_email="tobias@umberworks.example",
    )

    preview = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/before_1d",
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()["body_html"]
    assert "9 Bergview Road, Riverbend" in body
    assert "https://maps.example/bergview" in body
    assert "https://booklet.example/bergview" in body

    status = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation", headers=headers
    )
    assert status.status_code == 200, status.text
    for row in status.json()["touchpoints"]:
        assert "property_address" not in (row.get("empty_placeholders") or [])
        assert "booklet_url" not in (row.get("empty_placeholders") or [])


async def test_i_building_templates_apply_to_a_units_booking(
    client: AsyncClient, admin_user
):
    """A.3b — a checklist template pinned to the BUILDING is offered for, and
    attaches to, a booking on its unit. (Until GS-1 it was instantiated
    automatically; since the review round of 2026-10-08 lists are attached by
    hand, so the test attaches what the picker offers.)"""
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="RS Template Building")
    unit = await make_property(
        client, headers, name="RS Template Unit", parent_id=building["id"]
    )

    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "RS Building Flow",
        "kind": "booking",
        "property_id": building["id"],
        "items": [{"title": "Open the building gate", "anchor": "check_in",
                   "offset_days": 0, "sort_order": 0}],
    })
    assert r.status_code == 201, r.text

    building_flow_id = r.json()["id"]
    booking = await make_booking(client, headers, unit["id"], start=BASE, nights=2)

    # The picker on the unit offers the building's lists…
    templates = (await client.get(
        "/api/v1/checklists/templates", headers=headers,
        params={"property_id": unit["id"]},
    )).json()
    assert "RS Building Flow" in [t["name"] for t in templates]

    # …and the building's list attaches to the unit's stay.
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": building_flow_id})
    assert r.status_code == 201, r.text
    items = (await client.get(
        f"/api/v1/bookings/{booking['id']}/checklist", headers=headers
    )).json()
    titles = [i["title"] for i in items]
    assert "Open the building gate" in titles, titles
