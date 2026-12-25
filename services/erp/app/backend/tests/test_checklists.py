"""
Session 5 — checklists: idempotent seeding, admin-gated template maintenance,
instantiation with relative due dates (prep −2d is the operator’s fixed requirement),
property-specific override, SHARED completion (first completer wins for all
three users), re-anchoring on date moves.
"""
from datetime import date, timedelta

from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_bookings import make_booking, _iso
from tests.test_properties import make_property

BASE = date(2031, 5, 10)


async def attach(client: AsyncClient, headers: dict, booking_id: int, template_id: int) -> list:
    """GS-1: lists are attached to a stay by hand; nothing arrives on its own."""
    r = await client.post(f"/api/v1/bookings/{booking_id}/checklists", headers=headers,
                          json={"template_id": template_id})
    assert r.status_code == 201, r.text
    return r.json()


async def test_seed_defaults_idempotent(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r1 = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    assert r1.status_code == 200, r1.text
    r2 = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    assert r2.json()["id"] == r1.json()["id"]
    assert len(r2.json()["items"]) == 4
    kinds = {i["kind"] for i in r2.json()["items"]}
    assert {"meter_reading_start", "meter_reading_end"} <= kinds


async def test_template_mutations_open_to_all_users(client: AsyncClient, fern42_user):
    """Opened in the test round 2026-07-23 (#31): a colleague/a colleague maintain
    checklists too — template mutations are no longer admin-gated."""
    headers = auth_headers(fern42_user)   # role: user
    r = await client.post("/api/v1/checklists/templates", headers=headers,
                          json={"name": "User-made flow", "items": [{"title": "Step"}]})
    assert r.status_code == 201, r.text
    template_id = r.json()["id"]
    r = await client.delete(f"/api/v1/checklists/templates/{template_id}", headers=headers)
    assert r.status_code == 204
    r = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    assert r.status_code == 200


async def test_attached_default_flow_carries_offsets(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    # The meter number is what makes the two reading reminders appear at all
    # (OWN-ELEC); this test is about their anchors, so the unit carries one.
    prop = await make_property(client, headers, name="Offsets House",
                               electricity_meter_number="B-0815")
    start = BASE
    booking = await make_booking(client, headers, prop["id"], start=start, nights=4)
    await attach(client, headers, booking["id"], seeded.json()["id"])

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    items = {i["title"]: i for i in r.json()}
    assert len(items) == 4
    prep = items["Prepare unit for guest"]
    assert prep["due_date"] == _iso(start - timedelta(days=2))   # the fixed -2d rule
    meter_end = items["Read electricity meter (after guest)"]
    assert meter_end["due_date"] == booking["check_out"]
    assert all(i["completed_at"] is None for i in items.values())
    # Every instantiated item carries its list name (grouping snapshot).
    assert all(i["group_name"] == "Guest stay — default" for i in items.values())


async def test_new_booking_gets_no_checklist_on_its_own(client: AsyncClient, admin_user):
    """GS-1 review round (the operator, 2026-10-08): a long list per guest is
    ignored, so none is created. Neither the default flow nor a list pinned to
    the unit arrives with a new stay; both stay attachable by hand."""
    headers = auth_headers(admin_user)
    await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await make_property(client, headers, name="Override House")
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Override flow", "property_id": prop["id"],
        "items": [{"title": "Special step only", "anchor": "check_in", "offset_days": -1}],
    })
    assert r.status_code == 201, r.text
    override_id = r.json()["id"]

    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=30))
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    assert r.json() == []
    attached = await attach(client, headers, booking["id"], override_id)
    assert [i["title"] for i in attached] == ["Special step only"]


async def test_blocked_booking_gets_no_checklist(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await make_property(client, headers, name="Blocked House")
    booking = await make_booking(client, headers, prop["id"],
                                 start=BASE + timedelta(days=60), status="blocked")
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    assert r.json() == []


async def test_shared_completion_first_wins(client: AsyncClient, admin_user, fern42_user):
    """The core: any user completes; the item closes for everyone; a repeated
    tick never steals the completion."""
    admin_headers = auth_headers(admin_user)
    farm_headers = auth_headers(fern42_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=admin_headers)
    prop = await make_property(client, admin_headers, name="Shared Completion House")
    booking = await make_booking(client, admin_headers, prop["id"],
                                 start=BASE + timedelta(days=90))
    await attach(client, admin_headers, booking["id"], seeded.json()["id"])

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=admin_headers)
    item_id = r.json()[0]["id"]

    # The OTHER user completes it…
    r = await client.patch(f"/api/v1/checklists/items/{item_id}", headers=farm_headers,
                           json={"completed": True})
    assert r.status_code == 200
    assert r.json()["completed_by_name"] == "Fern42 User"

    # …admin sees it done (shared visibility), and re-ticking keeps the completer.
    r = await client.patch(f"/api/v1/checklists/items/{item_id}", headers=admin_headers,
                           json={"completed": True})
    assert r.json()["completed_by_name"] == "Fern42 User"

    # Reopening is an explicit correction and clears both fields.
    r = await client.patch(f"/api/v1/checklists/items/{item_id}", headers=admin_headers,
                           json={"completed": False})
    assert r.json()["completed_at"] is None and r.json()["completed_by_name"] is None


async def test_date_move_reanchors_open_items_only(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await make_property(client, headers, name="Reanchor House")
    start = BASE + timedelta(days=120)
    booking = await make_booking(client, headers, prop["id"], start=start, nights=4)
    await attach(client, headers, booking["id"], seeded.json()["id"])

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    items = r.json()
    prep = next(i for i in items if i["title"] == "Prepare unit for guest")
    done = next(i for i in items if i["id"] != prep["id"])
    await client.patch(f"/api/v1/checklists/items/{done['id']}", headers=headers,
                       json={"completed": True})

    new_start = start + timedelta(days=5)
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers, json={
        "check_in": _iso(new_start), "check_out": _iso(new_start + timedelta(days=4)),
    })
    assert r.status_code == 200

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    after = {i["id"]: i for i in r.json()}
    assert after[prep["id"]]["due_date"] == _iso(new_start - timedelta(days=2))  # re-anchored
    assert after[done["id"]]["due_date"] == done["due_date"]                     # history untouched


async def test_adhoc_standalone_property_item(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Adhoc House")
    r = await client.post(f"/api/v1/properties/{prop['id']}/checklist", headers=headers,
                          json={"title": "Fix the gate latch"})
    assert r.status_code == 201
    assert r.json()["booking_id"] is None

    r = await client.get(
        f"/api/v1/properties/{prop['id']}/checklist?standalone_only=true", headers=headers
    )
    assert any(i["title"] == "Fix the gate latch" for i in r.json())

    r = await client.delete(f"/api/v1/checklists/items/{r.json()[0]['id']}", headers=headers)
    assert r.status_code == 204


async def test_template_update_replaces_items_and_keeps_instances(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Template Update House")
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Replace flow", "property_id": prop["id"],
        "items": [{"title": "Old step", "anchor": "check_in", "offset_days": 0}],
    })
    template_id = r.json()["id"]
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=150))
    await attach(client, headers, booking["id"], template_id)

    r = await client.put(f"/api/v1/checklists/templates/{template_id}", headers=headers, json={
        "name": "Replace flow v2", "property_id": prop["id"],
        "items": [{"title": "New step", "anchor": "check_out", "offset_days": 1}],
    })
    assert r.status_code == 200
    assert [i["title"] for i in r.json()["items"]] == ["New step"]

    # The already-instantiated item survives as an instance (provenance nulled).
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    assert [i["title"] for i in r.json()] == ["Old step"]

    r = await client.delete(f"/api/v1/checklists/templates/{template_id}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    assert [i["title"] for i in r.json()] == ["Old step"]   # still standing after delete


async def test_standalone_list_rounds_and_recurrence(client: AsyncClient, admin_user):
    """Finetuning round 1: a standalone list runs as rounds. The first round is
    a human action; once fully completed, the next one materialises lazily on
    read, due <last due + interval> (recurrence on completion, no scheduler)."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Maintenance House")

    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Quarterly maintenance", "property_id": prop["id"],
        "kind": "standalone", "recurrence_months": 3,
        "items": [{"title": "Service the geyser"}, {"title": "Check gutters"}],
    })
    assert r.status_code == 201, r.text
    template = r.json()
    assert template["kind"] == "standalone"

    # No round yet: reading the checklist does NOT auto-start the first one.
    r = await client.get(f"/api/v1/properties/{prop['id']}/checklist", headers=headers,
                         params={"standalone_only": True})
    assert r.json() == []

    # Start the first round deliberately.
    due = _iso(BASE + timedelta(days=200))
    r = await client.post(f"/api/v1/properties/{prop['id']}/checklist/rounds", headers=headers,
                          json={"template_id": template["id"], "due_date": due})
    assert r.status_code == 201, r.text
    round_items = r.json()
    assert len(round_items) == 2
    assert all(i["group_name"] == "Quarterly maintenance" for i in round_items)
    assert all(i["due_date"] == due for i in round_items)

    # A second round while one is open → 409.
    r = await client.post(f"/api/v1/properties/{prop['id']}/checklist/rounds", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 409

    # Complete the round …
    for item in round_items:
        r = await client.patch(f"/api/v1/checklists/items/{item['id']}", headers=headers,
                               json={"completed": True})
        assert r.status_code == 200

    # … and the next one appears on the next read, due +3 months.
    r = await client.get(f"/api/v1/properties/{prop['id']}/checklist", headers=headers,
                         params={"standalone_only": True, "open_only": True})
    fresh = r.json()
    assert len(fresh) == 2
    expected = (BASE + timedelta(days=200)).replace(
        month=((BASE + timedelta(days=200)).month - 1 + 3) % 12 + 1,
        year=(BASE + timedelta(days=200)).year + ((BASE + timedelta(days=200)).month - 1 + 3) // 12,
    )
    assert all(i["due_date"] == _iso(expected) for i in fresh)
    # Reading again does not stack another round while this one is open.
    r = await client.get(f"/api/v1/properties/{prop['id']}/checklist", headers=headers,
                         params={"standalone_only": True, "open_only": True})
    assert len(r.json()) == 2


async def test_default_standalone_list_runs_on_every_property(client: AsyncClient, admin_user):
    """the operator’s find 2026-07-23: a "Default — all properties" standalone list
    (property_id NULL) must be startable on ANY property — before, the round
    endpoint required template.property_id == property_id, so defaults appeared
    nowhere and could not be started."""
    headers = auth_headers(admin_user)
    prop_a = await make_property(client, headers, name="Default Standalone A")
    prop_b = await make_property(client, headers, name="Default Standalone B")

    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Annual maintenance (all)", "property_id": None,
        "kind": "standalone", "recurrence_months": 12,
        "items": [{"title": "Service geyser"}, {"title": "Fresh paint"}],
    })
    assert r.status_code == 201, r.text
    template = r.json()
    assert template["property_id"] is None

    # Startable on BOTH properties, each round scoped to its own property.
    for prop in (prop_a, prop_b):
        r = await client.post(f"/api/v1/properties/{prop['id']}/checklist/rounds", headers=headers,
                              json={"template_id": template["id"], "due_date": _iso(BASE + timedelta(days=100))})
        assert r.status_code == 201, r.text
        items = r.json()
        assert len(items) == 2
        assert all(i["property_id"] == prop["id"] for i in items)   # round belongs to the property
        assert all(i["group_name"] == "Annual maintenance (all)" for i in items)

    # The default round shows in property A's standalone checklist.
    r = await client.get(f"/api/v1/properties/{prop_a['id']}/checklist", headers=headers,
                         params={"standalone_only": True})
    assert any(i["group_name"] == "Annual maintenance (all)" for i in r.json())

    # A second round on A while one is open → 409 (per-property tracking).
    r = await client.post(f"/api/v1/properties/{prop_a['id']}/checklist/rounds", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 409

    # A template pinned to a DIFFERENT property is still rejected.
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "B-only list", "property_id": prop_b["id"], "kind": "standalone",
        "items": [{"title": "x"}],
    })
    pinned = r.json()
    r = await client.post(f"/api/v1/properties/{prop_a['id']}/checklist/rounds", headers=headers,
                          json={"template_id": pinned["id"]})
    assert r.status_code == 422


async def test_standalone_kind_validation(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Kind Validation House")
    # Anchors are a booking concept.
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Bad list", "property_id": prop["id"], "kind": "standalone",
        "items": [{"title": "X", "anchor": "check_in"}],
    })
    assert r.status_code == 422
    # Recurrence only applies to standalone lists.
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Bad flow", "property_id": prop["id"], "kind": "booking",
        "recurrence_months": 3, "items": [],
    })
    assert r.status_code == 422
    # Standalone lists never join a booking's checklist.
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Amenities", "property_id": prop["id"], "kind": "standalone",
        "items": [{"title": "Coffee machine"}, {"title": "Towels x6"}],
    })
    assert r.status_code == 201
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=300))
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    groups = {i["group_name"] for i in r.json()}
    assert "Amenities" not in groups


async def test_attach_checklist_to_existing_booking(client: AsyncClient, admin_user):
    """Test round #23/#25: lists created AFTER a booking exists can be attached
    by hand — dues derive from the anchors against the booking's dates."""
    headers = auth_headers(admin_user)
    await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await make_property(client, headers, name="Attach House")
    start = BASE + timedelta(days=400)
    booking = await make_booking(client, headers, prop["id"], start=start, nights=4)

    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Inventory", "property_id": prop["id"],
        "items": [{"title": "Count towels", "anchor": "check_out", "offset_days": 0}],
    })
    template = r.json()

    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 201, r.text
    attached = r.json()
    assert attached[0]["group_name"] == "Inventory"
    assert attached[0]["due_date"] == _iso(start + timedelta(days=4))  # check_out anchor

    # Attaching the same list twice → 409; standalone lists are rejected.
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 409
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "Amenities master", "property_id": prop["id"], "kind": "standalone",
        "items": [{"title": "Coffee machine"}],
    })
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": r.json()["id"]})
    assert r.status_code == 422


# ── OWN-ELEC (2026-12-21): the meter number is the switch ─────────


async def test_unit_without_a_meter_gets_no_reading_reminders(
    client: AsyncClient, admin_user
):
    """the operator’s studios draw their electricity through our own connection since
    2026-12, so no stay is metered any more. A unit with no meter number gets
    the turnover list WITHOUT the two reading items — a reminder to read a
    meter that is not there can only be ticked off as a lie."""
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    # make_property deliberately sets a tariff but NO meter number: a unit can
    # carry a price per kWh for the yearly bill and still not be read per guest.
    prop = await make_property(client, headers, name="Own Connection Studio")
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=300))
    attached = await attach(client, headers, booking["id"], seeded.json()["id"])

    kinds = {i["kind"] for i in attached}
    assert kinds == {"generic"}, kinds
    assert len(attached) == 2
    # The TEMPLATE is untouched — it stays the operator's, and a unit that
    # gains a meter number gets its reminders back on the next stay.
    assert len(seeded.json()["items"]) == 4


async def test_unit_with_a_meter_still_gets_them(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await make_property(client, headers, name="Prepaid Studio",
                               electricity_meter_number="U-0042")
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=330))
    attached = await attach(client, headers, booking["id"], seeded.json()["id"])

    assert {"meter_reading_start", "meter_reading_end"} <= {i["kind"] for i in attached}
    assert len(attached) == 4


async def test_meter_on_the_building_switches_its_units_on(
    client: AsyncClient, admin_user
):
    """The common case the switch must not break: ONE prepaid meter on the
    building's wall, several apartments under that roof. `electricity_meter_number`
    is an inherited field, and the EFFECTIVE value decides."""
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    building = await make_property(client, headers, name="Own Elec Building",
                                   electricity_meter_number="B-0001")
    unit = await make_property(client, headers, name="Own Elec Unit",
                               parent_id=building["id"])
    assert unit["electricity_meter_number"] == "B-0001"       # inherited in the response
    assert "electricity_meter_number" in unit["inherited_fields"]

    booking = await make_booking(client, headers, unit["id"], start=BASE + timedelta(days=360))
    attached = await attach(client, headers, booking["id"], seeded.json()["id"])
    assert {"meter_reading_start", "meter_reading_end"} <= {i["kind"] for i in attached}
