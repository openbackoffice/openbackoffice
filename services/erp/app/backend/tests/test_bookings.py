"""
Session 5 — bookings: CRUD + validation, overlap warning (never a block),
guest → CRM person (4g pattern), meter readings → auto-derived utility ledger
entries (idempotent recalc), cancel semantics, calendar layer across both
companies.
"""
from datetime import date, timedelta

from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_properties import make_property

# Far-future anchor keeps these bookings clear of today-dependent logic and of
# other tests' data, and stays valid no matter when the suite runs.
BASE = date(2030, 3, 10)


def _iso(d: date) -> str:
    return d.isoformat()


async def make_booking(client: AsyncClient, headers: dict, property_id: int, *,
                       start: date = BASE, nights: int = 4, **overrides) -> dict:
    payload = {
        "property_id": property_id,
        "check_in": _iso(start),
        "check_out": _iso(start + timedelta(days=nights)),
    }
    payload.update(overrides)
    r = await client.post("/api/v1/bookings", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def test_bookings_require_auth(client: AsyncClient):
    r = await client.get("/api/v1/bookings")
    assert r.status_code == 401


async def test_create_booking_basics(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Booking Basics House")
    booking = await make_booking(client, headers, prop["id"], nights=4)
    assert booking["nights"] == 4
    assert booking["source"] == "manual"
    assert booking["status"] == "confirmed"
    assert booking["property_name"] == "Booking Basics House"

    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    assert any(b["id"] == booking["id"] for b in r.json())


async def test_booking_date_validation(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Date Validation House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"],
        "check_in": _iso(BASE), "check_out": _iso(BASE),
    })
    assert r.status_code == 422


async def test_booking_on_missing_or_inactive_property(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": 99999, "check_in": _iso(BASE), "check_out": _iso(BASE + timedelta(days=1)),
    })
    assert r.status_code == 404

    prop = await make_property(client, headers, name="Inactive For Booking")
    await client.put(f"/api/v1/properties/{prop['id']}", headers=headers, json={"is_active": False})
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": _iso(BASE), "check_out": _iso(BASE + timedelta(days=1)),
    })
    assert r.status_code == 400


async def test_overlap_warns_but_never_blocks(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Overlap House")
    first = await make_booking(client, headers, prop["id"], start=BASE, nights=4)
    assert first["overlap_warning"] is False

    # Sharing nights → created anyway (201), flagged on both sides.
    second = await make_booking(client, headers, prop["id"],
                                start=BASE + timedelta(days=2), nights=4)
    assert second["overlap_warning"] is True
    assert first["id"] in second["overlapping_booking_ids"]

    # Back-to-back turnover (check_in == other's check_out) is NOT an overlap.
    third = await make_booking(client, headers, prop["id"],
                               start=BASE + timedelta(days=6), nights=2)
    assert third["overlap_warning"] is False


async def test_guest_becomes_crm_person_with_email_dedup(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="CRM Guest House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=30),
        guest_name="Anna de Wet", guest_email="anna.dewet@example.test",
        guest_phone="+27 82 000 0000",
    )
    person_id = booking["crm_person_id"]
    assert person_id is not None

    r = await client.get(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 200
    person = r.json()
    assert person["first_name"] == "Anna"
    assert person["last_name"] == "de Wet"
    assert person["primary_email"] == "anna.dewet@example.test"
    assert person["tenant_id"] == prop["tenant_id"]  # property's company as badge

    # Same email again (case-insensitive) → matched, not duplicated.
    second = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=60),
        guest_name="Anna De Wet", guest_email="Anna.DeWet@example.test",
    )
    assert second["crm_person_id"] == person_id


async def test_guest_without_email_still_becomes_crm_person(client: AsyncClient, admin_user):
    """Airbnb stopped handing out anonymised addresses (the operator, 2026-07-26), so
    an email may never arrive. A name is now enough."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="No Email House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=90),
        guest_name="Nomsa Khumalo",
    )
    person_id = booking["crm_person_id"]
    assert person_id is not None

    r = await client.get(f"/api/v1/persons/{person_id}", headers=headers)
    person = r.json()
    assert person["first_name"] == "Nomsa"
    assert person["last_name"] == "Khumalo"
    assert person["primary_email"] is None
    assert "Guest" in [t["name"] for t in person["tags"]]


async def test_booking_without_a_guest_name_creates_nothing(client: AsyncClient, admin_user):
    """The iCal path: a date block with no guest details must stay a date block.
    Imports never write guest_name, so this is what keeps them out of the CRM."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Bare Block House")
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=120))
    assert booking["crm_person_id"] is None

    # Details typed in later → the person appears then.
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers, json={
        "guest_name": "Late Arrival",
    })
    assert r.status_code == 200
    assert r.json()["crm_person_id"] is not None


async def test_corrected_booking_address_fills_only_an_empty_crm_slot(
    client: AsyncClient, admin_user
):
    """the operator, 2026-10-11: a booking address typed in later reaches the linked
    CRM person, but only into an EMPTY slot. Primary first, then secondary;
    nothing filled in is ever overwritten."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Email Gap House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=150),
        guest_name="Gap Filler",
    )
    person_id = booking["crm_person_id"]
    url = f"/api/v1/bookings/{booking['id']}"

    async def emails() -> tuple:
        p = (await client.get(f"/api/v1/persons/{person_id}", headers=headers)).json()
        return p["primary_email"], p["secondary_email"]

    assert await emails() == (None, None)

    r = await client.put(url, headers=headers, json={"guest_email": "first@example.com"})
    assert r.status_code == 200, r.text
    assert await emails() == ("first@example.com", None)

    # A corrected address lands in the free secondary slot; the primary stays.
    await client.put(url, headers=headers, json={"guest_email": "second@example.com"})
    assert await emails() == ("first@example.com", "second@example.com")

    # Both full: a third address is not written anywhere.
    await client.put(url, headers=headers, json={"guest_email": "third@example.com"})
    assert await emails() == ("first@example.com", "second@example.com")

    # An address already on file (any case) is not duplicated.
    await client.put(url, headers=headers, json={"guest_email": "FIRST@example.com"})
    assert await emails() == ("first@example.com", "second@example.com")


async def test_guest_email_must_look_like_an_address(client: AsyncClient, admin_user):
    """A booking on the bot held "Fay" in the email field (2026-10-11); the
    mail server was the first to object. Now the save does, by name."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Email Shape House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": _iso(BASE + timedelta(days=200)),
        "check_out": _iso(BASE + timedelta(days=202)), "guest_name": "Ann Fay",
        "guest_email": "Fay",
    })
    assert r.status_code == 422
    assert r.json()["detail"] == 'Guest email "Fay" is not an email address (name@domain.tld)'

    for bad in ("ann@fay", "ann fay@example.com", "@example.com", "ann@@example.com"):
        r = await client.post("/api/v1/bookings", headers=headers, json={
            "property_id": prop["id"], "check_in": _iso(BASE + timedelta(days=200)),
            "check_out": _iso(BASE + timedelta(days=202)), "guest_email": bad,
        })
        assert r.status_code == 422, bad

    # Blank is "none", surrounding spaces go.
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=210),
        guest_email="  ann.fay@example.com  ",
    )
    assert booking["guest_email"] == "ann.fay@example.com"
    url = f"/api/v1/bookings/{booking['id']}"
    r = await client.put(url, headers=headers, json={"guest_email": "Fay"})
    assert r.status_code == 422
    r = await client.put(url, headers=headers, json={"guest_email": "   "})
    assert r.status_code == 200 and r.json()["guest_email"] is None

    # A save that does not touch the address is not blocked by it.
    r = await client.put(url, headers=headers, json={"notes": "late arrival"})
    assert r.status_code == 200


async def test_returning_guest_matches_on_phone_then_name(client: AsyncClient, admin_user):
    """the operator’s rule (2026-07-26): email, phone OR name — one hit and it is the
    same person, with the new stay booked onto the existing contact."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Returning Guest House")
    first = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=150),
        guest_name="Pieter van Holm", guest_phone="082 555 1234",
    )
    person_id = first["crm_person_id"]
    assert person_id is not None

    # Same number written the international way, name spelled differently.
    second = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=180),
        guest_name="P. van Holm", guest_phone="+27 82 555 1234",
    )
    assert second["crm_person_id"] == person_id

    # No phone this time, but the name matches.
    third = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=210),
        guest_name="Pieter van Holm",
    )
    assert third["crm_person_id"] == person_id


async def test_save_reports_how_the_guest_was_matched(client: AsyncClient, admin_user):
    """D70 (14-C): the save response says WHICH anchor linked the guest —
    "created" for a fresh person, "email"/"phone" for hard evidence, "name"
    for the one case the UI must warn about (two same-named guests without an
    email would merge silently). It is a property of the SAVE, never stored:
    a plain GET carries null."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Match Basis House")

    first = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=300),
        guest_name="Lena Marlow", guest_email="lena.marlow@example.test",
        guest_phone="071 111 2233",
    )
    assert first["guest_match_basis"] == "created"

    by_email = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=305),
        guest_name="Lena M.", guest_email="Lena.Marlow@example.test",
    )
    assert by_email["guest_match_basis"] == "email"
    assert by_email["crm_person_id"] == first["crm_person_id"]

    by_phone = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=310),
        guest_name="L. Marlow", guest_phone="+27 71 111 2233",
    )
    assert by_phone["guest_match_basis"] == "phone"
    assert by_phone["crm_person_id"] == first["crm_person_id"]

    by_name = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=315),
        guest_name="Lena Marlow",
    )
    assert by_name["guest_match_basis"] == "name"
    assert by_name["crm_person_id"] == first["crm_person_id"]

    # No guest details → nothing was decided on this save.
    bare = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=320))
    assert bare["guest_match_basis"] is None

    # Response-only: a plain GET reports null even though the link exists.
    r = await client.get(f"/api/v1/bookings/{by_name['id']}", headers=headers)
    assert r.status_code == 200
    assert r.json()["guest_match_basis"] is None

    # An edit that first adds the guest name reports its match too.
    r = await client.put(f"/api/v1/bookings/{bare['id']}", headers=headers, json={
        "guest_name": "Lena Marlow",
    })
    assert r.status_code == 200
    assert r.json()["guest_match_basis"] == "name"


async def test_two_addresses_beat_a_matching_name(client: AsyncClient, admin_user):
    """The one guard kept against name matching: two filled-in, different email
    addresses are positive proof of two different people, so the name hit is
    rejected rather than merging their files."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Namesake House")
    first = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=240),
        guest_name="John Smith", guest_email="john.smith@example.test",
    )
    second = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=270),
        guest_name="John Smith", guest_email="j.smith@other.test",
    )
    assert first["crm_person_id"] is not None
    assert second["crm_person_id"] is not None
    assert second["crm_person_id"] != first["crm_person_id"]


async def test_guest_tag_separates_guests_from_the_rest(client: AsyncClient, admin_user):
    """"Show me only the Airbnb guests" (the operator, 2026-07-26) rests entirely on
    the Guest tag being on the person, so this pins that down from both sides.

    The contact list itself partitions on the tag in the browser, so that each
    chip can carry a count of the WHOLE set rather than of the current
    filtering; these two params are the API-level equivalent and stay part of
    the contract the bot reads."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Guest Filter House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=300),
        guest_name="Thandi Mokoena", guest_email="thandi@example.test",
    )
    guest_id = booking["crm_person_id"]

    r = await client.get("/api/v1/persons", headers=headers, params={"tag": "Guest"})
    assert r.status_code == 200
    ids = [p["id"] for p in r.json()]
    assert guest_id in ids

    r = await client.get("/api/v1/persons", headers=headers, params={"exclude_tag": "Guest"})
    assert guest_id not in [p["id"] for p in r.json()]


async def test_meter_readings_derive_utility_expenses(client: AsyncClient, admin_user):
    """The required derivation test: consumption × fixed unit price lands as an
    auto expense with booking_id — electricity only since finetuning round 1
    (water is recorded manually in the ledger when needed)."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Utility House")  # 3.50/kWh
    start = BASE + timedelta(days=120)
    # Prepaid meters count DOWN: 1123.5 credit at check-in, 1000 left at
    # check-out → 123.5 kWh consumed.
    booking = await make_booking(
        client, headers, prop["id"], start=start, nights=4,
        electricity_meter_start="1123.5", electricity_meter_end="1000",
    )

    r = await client.get(f"/api/v1/properties/{prop['id']}/ledger", headers=headers)
    autos = [e for e in r.json() if e["is_auto"] and e["booking_id"] == booking["id"]]
    by_cat = {e["category"]: e for e in autos}
    assert set(by_cat) == {"utilities_electricity"}

    elec = by_cat["utilities_electricity"]
    assert elec["entry_type"] == "expense"
    assert elec["amount"] == "432.25"          # 123.5 kWh × R3.50
    assert elec["entry_date"] == booking["check_out"]

    # Water fields are gone from the schema entirely (extra=forbid → 422).
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"],
        "check_in": _iso(start + timedelta(days=30)),
        "check_out": _iso(start + timedelta(days=32)),
        "water_meter_start": "100",
    })
    assert r.status_code == 422


async def test_meter_correction_updates_entry_in_place(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Utility Correction House")
    start = BASE + timedelta(days=150)
    booking = await make_booking(
        client, headers, prop["id"], start=start,
        electricity_meter_start="1123.5", electricity_meter_end="1000",
    )

    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers, json={
        "electricity_meter_end": "1023.5",
    })
    assert r.status_code == 200

    r = await client.get(
        f"/api/v1/properties/{prop['id']}/ledger?booking_id={booking['id']}", headers=headers
    )
    autos = [e for e in r.json() if e["is_auto"] and e["category"] == "utilities_electricity"]
    assert len(autos) == 1                     # updated in place, no duplicate
    assert autos[0]["amount"] == "350.00"      # 100 kWh consumed × R3.50

    # Clearing a reading removes the derived entry (its basis is gone).
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers, json={
        "electricity_meter_end": None,
    })
    assert r.status_code == 200
    r = await client.get(
        f"/api/v1/properties/{prop['id']}/ledger?booking_id={booking['id']}", headers=headers
    )
    assert [e for e in r.json() if e["is_auto"]] == []


async def test_meter_end_above_start_rejected(client: AsyncClient, admin_user):
    """Prepaid meters count down — a rising reading is a typo (the operator’s test
    round: 'Kunden produzieren selten strom')."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Meter Validation House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"],
        "check_in": _iso(BASE + timedelta(days=180)),
        "check_out": _iso(BASE + timedelta(days=184)),
        "electricity_meter_start": "400", "electricity_meter_end": "500",
    })
    assert r.status_code == 422
    assert "count down" in r.json()["detail"]


async def test_auto_entries_locked_against_manual_edit(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Auto Lock House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=210),
        electricity_meter_start="10", electricity_meter_end="0",
    )
    r = await client.get(
        f"/api/v1/properties/{prop['id']}/ledger?booking_id={booking['id']}", headers=headers
    )
    auto_id = next(e["id"] for e in r.json() if e["is_auto"])

    r = await client.patch(f"/api/v1/properties/ledger/{auto_id}", headers=headers,
                           json={"amount": "9999"})
    assert r.status_code == 409
    r = await client.delete(f"/api/v1/properties/ledger/{auto_id}", headers=headers)
    assert r.status_code == 409


async def test_cancel_booking_cleans_up(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    # A metered stay: the readings below are the point of the fixture, and
    # since OWN-ELEC the meter number is what brings the two reading items
    # into the attached list.
    prop = await make_property(client, headers, name="Cancel House",
                               electricity_meter_number="C-0001")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=240),
        electricity_meter_start="50", electricity_meter_end="0",
    )
    # GS-1: lists are attached by hand now.
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": seeded.json()["id"]})
    assert r.status_code == 201, r.text

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    items = r.json()
    assert len(items) >= 4                     # the attached default flow
    # Complete one item before cancelling — completed history must survive.
    done_id = items[0]["id"]
    await client.patch(f"/api/v1/checklists/items/{done_id}", headers=headers,
                       json={"completed": True})

    r = await client.post(f"/api/v1/bookings/{booking['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert r.json()["cancelled_at"] is not None

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    remaining = r.json()
    assert [i["id"] for i in remaining] == [done_id]   # open items gone, history kept

    r = await client.get(
        f"/api/v1/properties/{prop['id']}/ledger?booking_id={booking['id']}", headers=headers
    )
    assert [e for e in r.json() if e["is_auto"]] == []  # derived costs removed

    r = await client.post(f"/api/v1/bookings/{booking['id']}/cancel", headers=headers)
    assert r.status_code == 409
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"notes": "no edits after cancel"})
    assert r.status_code == 409


async def test_hard_delete_guarded_by_manual_ledger(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Delete Guard House")
    booking = await make_booking(client, headers, prop["id"], start=BASE + timedelta(days=270))

    r = await client.post(f"/api/v1/properties/{prop['id']}/ledger", headers=headers, json={
        "entry_type": "income", "category": "airbnb", "amount": "4500.00",
        "entry_date": _iso(BASE + timedelta(days=274)), "booking_id": booking["id"],
    })
    assert r.status_code == 201, r.text
    entry_id = r.json()["id"]

    r = await client.delete(f"/api/v1/bookings/{booking['id']}", headers=headers)
    assert r.status_code == 409                # real money references the booking

    await client.delete(f"/api/v1/properties/ledger/{entry_id}", headers=headers)
    r = await client.delete(f"/api/v1/bookings/{booking['id']}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/bookings/{booking['id']}", headers=headers)
    assert r.status_code == 404


async def test_bookings_appear_on_calendar_across_both_tenants(
    client: AsyncClient, admin_user, fern42_user, tenants
):
    """Cross-tenant calendar layer: a Fern42 booking shows for the Umber-active
    admin as ONE entry per stay (CAL-BARS-1), arrival to departure, both ends
    at mid-day."""
    _, fern42 = tenants
    farm_headers = auth_headers(fern42_user)
    prop = await make_property(
        client, farm_headers, name="Calendar Cottage", tenant_id=fern42.id
    )
    start = BASE + timedelta(days=300)
    booking = await make_booking(
        client, farm_headers, prop["id"], start=start, nights=3, guest_name="Cal Guest",
    )

    window = (f"start={_iso(start - timedelta(days=2))}"
              f"&end={_iso(start + timedelta(days=10))}")
    r = await client.get(f"/api/v1/calendar?{window}", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    mine = [e for e in r.json()["entries"] if e["id"] == f"booking-{booking['id']}"]
    assert len(mine) == 1, "one bar per stay, not one chip per night"
    entry = mine[0]
    assert entry["type"] == "booking"
    assert (entry["entry_date"], entry["end_date"]) == (_iso(start), _iso(start + timedelta(days=3)))
    assert entry["start_half"] is True and entry["end_half"] is True
    assert entry["group_key"] == f"property-{prop['id']}"
    assert entry["title"] == "Calendar Cottage, Cal Guest"


async def test_calendar_stay_is_returned_while_its_departure_morning_is_on_screen(
    client: AsyncClient, admin_user
):
    """The bar ends at mid-day of departure, so a window that starts ON the
    departure day still has to receive the stay (until CAL-BARS-1 the query
    cut it, which was right only while the departure day was not drawn). One
    day later it is gone."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Morning Cottage")
    start = BASE + timedelta(days=320)
    booking = await make_booking(client, headers, prop["id"], start=start, nights=2)
    departure = start + timedelta(days=2)

    def ids(resp) -> set[str]:
        return {e["id"] for e in resp.json()["entries"]}

    r = await client.get("/api/v1/calendar", headers=headers,
                         params={"start": _iso(departure), "end": _iso(departure + timedelta(days=6))})
    assert f"booking-{booking['id']}" in ids(r)
    r = await client.get("/api/v1/calendar", headers=headers,
                         params={"start": _iso(departure + timedelta(days=1)), "end": _iso(departure + timedelta(days=7))})
    assert f"booking-{booking['id']}" not in ids(r)


async def test_calendar_turnover_is_two_bars_meeting_on_one_day(client: AsyncClient, admin_user):
    """A same-day turnover: the first stay's end and the next one's start fall
    on the same date, both as half days, so the widget draws them touching.
    An owner block wears no unit colour."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Turnover Cottage")
    start = BASE + timedelta(days=340)
    first = await make_booking(client, headers, prop["id"], start=start, nights=2, guest_name="First")
    block = await make_booking(client, headers, prop["id"], start=start + timedelta(days=2),
                               nights=2, status="blocked")
    r = await client.get("/api/v1/calendar", headers=headers,
                         params={"start": _iso(start), "end": _iso(start + timedelta(days=6))})
    by_id = {e["id"]: e for e in r.json()["entries"]}
    a, b = by_id[f"booking-{first['id']}"], by_id[f"booking-{block['id']}"]
    assert a["end_date"] == b["entry_date"] == _iso(start + timedelta(days=2))
    assert a["end_half"] and b["start_half"]
    assert a["group_key"] == b["group_key"]
    assert a["color"] is not None
    assert b["color"] is None and b["title"] == "Turnover Cottage, blocked"


async def test_channel_and_guest_chat_url_roundtrip(client: AsyncClient, admin_user):
    """The business channel is free text with suggestions (property-type
    pattern) and independent of `source`; the chat URL is a plain deep link."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Channel House")

    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=400),
        channel="direct", guest_chat_url="https://wa.me/27821234567",
    )
    assert booking["channel"] == "direct"
    assert booking["guest_chat_url"] == "https://wa.me/27821234567"
    assert booking["source"] == "manual"       # channel and source are separate axes

    # Free text is allowed beyond the suggestions; partial update keeps the rest.
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"channel": "walk-in"})
    assert r.status_code == 200
    assert r.json()["channel"] == "walk-in"
    assert r.json()["guest_chat_url"] == "https://wa.me/27821234567"

    r = await client.get("/api/v1/bookings/channels", headers=headers)
    assert r.status_code == 200
    assert r.json() == ["direct", "airbnb", "booking_com", "referral"]


async def test_booking_value_derives_auto_income(client: AsyncClient, admin_user):
    """Test round P4: the booking value lands as an auto income entry with the
    category taken from the channel; changing the channel moves the entry in
    place; clearing the value removes it; manual entries live alongside."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Value House")
    booking = await make_booking(
        client, headers, prop["id"], start=BASE + timedelta(days=500),
        channel="airbnb", booking_value="4500",
    )

    def autos(entries):
        return [e for e in entries if e["is_auto"] and e["entry_type"] == "income"]

    r = await client.get(f"/api/v1/properties/{prop['id']}/ledger", headers=headers)
    income = autos(r.json())
    assert len(income) == 1
    assert income[0]["category"] == "airbnb"
    assert income[0]["amount"] == "4500.00"
    assert income[0]["entry_date"] == booking["check_out"]

    # Channel change → same entry, new category (no duplicate).
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"channel": "walk-in"})
    assert r.status_code == 200
    r = await client.get(f"/api/v1/properties/{prop['id']}/ledger", headers=headers)
    income = autos(r.json())
    assert len(income) == 1 and income[0]["category"] == "other"

    # A manual income entry coexists untouched.
    r = await client.post(f"/api/v1/properties/{prop['id']}/ledger", headers=headers, json={
        "entry_type": "income", "category": "direct", "amount": "999",
        "entry_date": _iso(BASE + timedelta(days=500)),
    })
    assert r.status_code == 201

    # Clearing the value removes only the derived entry.
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"booking_value": None})
    assert r.status_code == 200
    r = await client.get(f"/api/v1/properties/{prop['id']}/ledger", headers=headers)
    assert autos(r.json()) == []
    assert any(e["entry_type"] == "income" and not e["is_auto"] for e in r.json())
