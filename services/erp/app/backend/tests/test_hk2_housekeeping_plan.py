"""HK-2 (2026-12-25) — the read-only plan for whoever cleans.

the operator: housekeepers see the booking calendar and the week sheet with the
booking notes, "aber ohne finance, ohne den leuten mails schicken zu können".

What is pinned here:
  * the response has exactly the agreed fields: no amount, no contact, no channel
  * the router is GET-only, so "manage" on this key can do nothing
  * the key opens nothing else: rentals, bookings, payments and mail stay shut
  * tenant isolation, on the units and on the stays
  * the window rules of the week sheet: a departure on the first day is in
  * our own import line is not shown as if somebody had written a note
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from app.api.v1 import housekeeping_plan
from app.core import instance
from app.core.permissions import MODULES, PRESET_EXCLUDED, PRESETS
from app.models.booking_mail import BookingMailImport
from app.services import booking_bitcoin, housekeeping_links, nightsbridge_mail
from tests.conftest import auth_headers
from tests.test_hk1_housekeeping import _stay
from tests.test_permissions import _make_restricted_user
from tests.test_properties import make_property

PLAN = "/api/v1/housekeeping-plan"


async def _housekeeper(client, admin_user, tenant, email, *, tenant_ids=None, level="view") -> dict:
    _, headers = await _make_restricted_user(
        client, auth_headers(admin_user), tenant.id, email,
        modules={"housekeeping": level}, tenant_ids=tenant_ids or [tenant.id],
    )
    return headers


def _window(first: date, days: int = 6) -> dict:
    return {"start": first.isoformat(), "end": (first + timedelta(days=days)).isoformat()}


async def test_a_housekeeper_sees_the_stay_and_nothing_about_money_or_contact(
    client: AsyncClient, admin_user, tenants,
):
    umber, _ = tenants
    office = auth_headers(admin_user)
    prop = await make_property(client, office, name="HK2 Cottage", tenant_id=umber.id)
    today = booking_bitcoin.local_today()
    stay = await _stay(
        client, office, prop["id"], today, guest_name="Ada Example", guests_count=2,
        guest_phone="+27 82 555 0142", guest_email="ada.hk2@example.com",
        guest_chat_url="https://guests.example.org/thread/hk2", channel="direct",
        channel_ref="HK2REF99", booking_value="4321.00", arrival_time="16:30",
        notes="Baby cot please",
    )
    headers = await _housekeeper(client, admin_user, umber, "hk2_plan@example.com")

    r = await client.get(PLAN, headers=headers, params=_window(today))
    assert r.status_code == 200, r.text
    seen = next(s for s in r.json()["stays"] if s["id"] == stay["id"])
    assert seen["guest_name"] == "Ada Example"
    assert seen["guests_count"] == 2
    assert seen["notes"] == "Baby cot please"
    assert seen["arrival_time"] == "16:30:00"
    assert seen["departure_time"] is None and seen["departure_time_effective"] == "10:00:00"
    assert seen["checklist_url"].endswith(f"/hk/{housekeeping_links.token_for(stay['id'])}")

    for secret in ("555 0142", "5550142", "ada.hk2", "guests.example.org", "HK2REF99", "4321", "direct"):
        assert secret not in r.text, secret


def test_the_agreed_fields_and_no_others():
    """A field added here reaches everybody who cleans. This test is the place
    where that becomes a decision instead of a side effect."""
    assert set(housekeeping_plan.PlanStayOut.model_fields) == {
        "id", "property_id", "property_name", "status", "guest_name", "guests_count",
        "check_in", "check_out", "nights", "arrival_time", "arrival_time_effective",
        "departure_time", "departure_time_effective", "bed_can_be_split", "bed_setup",
        "notes", "checklist_url",
    }
    assert set(housekeeping_plan.PlanUnitOut.model_fields) == {"id", "name", "calendar_color"}


def test_the_router_cannot_write():
    methods = {m for route in housekeeping_plan.router.routes for m in route.methods}
    assert methods == {"GET"}


def test_the_preset_is_this_key_and_the_broad_presets_leave_it_out():
    assert PRESETS["housekeeping"] == {"housekeeping": "view"}
    assert "housekeeping" in PRESET_EXCLUDED
    assert "housekeeping" not in PRESETS["full_access"]
    assert "housekeeping" not in PRESETS["service_readonly"]


async def test_even_manage_on_this_key_opens_nothing_else(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    office = auth_headers(admin_user)
    prop = await make_property(client, office, name="HK2 Shut", tenant_id=umber.id)
    stay = await _stay(
        client, office, prop["id"], booking_bitcoin.local_today(),
        guest_name="Ben Example", guest_email="ben.hk2@example.com", booking_value="1000",
    )
    headers = await _housekeeper(client, admin_user, umber, "hk2_manage@example.com", level="manage")
    assert (await client.get(PLAN, headers=headers)).status_code == 200

    booking = f"/api/v1/bookings/{stay['id']}"
    for path in (
        "/api/v1/bookings", "/api/v1/bookings/week", booking, f"{booking}/payments",
        f"{booking}/automation", f"{booking}/balance-reminder", f"{booking}/bitcoin",
        "/api/v1/properties", "/api/v1/properties/roi/summary",
        f"/api/v1/properties/{prop['id']}/ledger", "/api/v1/guest-templates",
        "/api/v1/rental-payments/review", "/api/v1/rental-documents", "/api/v1/booking-imports",
        "/api/v1/indemnities", "/api/v1/mail/inbox", "/api/v1/persons", "/api/v1/invoices",
    ):
        r = await client.get(path, headers=headers)
        assert r.status_code == 403, f"{path}: {r.status_code}"
    r = await client.put(booking, headers=headers, json={"notes": "changed"})
    assert r.status_code == 403
    r = await client.post(f"{booking}/cancel", headers=headers)
    assert r.status_code == 403
    r = await client.post("/api/v1/mail/send", headers=headers, data={"to": "x@example.com"})
    assert r.status_code in (403, 404, 405)
    # No mailbox of their own either: the profile page offered one until
    # 2026-12-25, and only the server stood in the way.
    r = await client.get(
        "/api/v1/mail/accounts/manage", headers=headers, params={"scope": "personal"}
    )
    assert r.status_code == 403
    r = await client.post("/api/v1/mail/accounts", headers=headers, json={
        "scope": "personal", "tenant_id": umber.id, "address": "info@example.com",
    })
    assert r.status_code == 403

    # The surfaces that gather other modules' data answer, but without rentals.
    r = await client.get("/api/v1/search", headers=headers, params={"q": "Ben Example"})
    assert "Ben Example" not in r.text.replace('"q":"Ben Example"', "")
    r = await client.get("/api/v1/notifications", headers=headers)
    assert "Ben Example" not in r.text


async def test_only_the_companies_the_housekeeper_holds(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    office = auth_headers(admin_user)
    today = booking_bitcoin.local_today()
    mine = await make_property(client, office, name="HK2 Mine", tenant_id=umber.id)
    other = await make_property(client, office, name="HK2 Other", tenant_id=fern42.id)
    await _stay(client, office, mine["id"], today, guest_name="Mine Guest")
    await _stay(client, office, other["id"], today, guest_name="Other Guest")

    one = await _housekeeper(client, admin_user, umber, "hk2_one@example.com")
    r = await client.get(PLAN, headers=one, params=_window(today))
    assert "Mine Guest" in r.text and "HK2 Mine" in r.text
    assert "Other Guest" not in r.text and "HK2 Other" not in r.text

    both = await _housekeeper(
        client, admin_user, umber, "hk2_both@example.com", tenant_ids=[umber.id, fern42.id])
    r = await client.get(PLAN, headers=both, params=_window(today))
    assert "Mine Guest" in r.text and "Other Guest" in r.text


async def test_window_cancelled_blocked_and_buildings(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    office = auth_headers(admin_user)
    building = await make_property(client, office, name="HK2 Building", tenant_id=umber.id)
    unit = await make_property(
        client, office, name="HK2 Unit", tenant_id=umber.id, parent_id=building["id"])
    monday = date(2027, 3, 1)
    leaves = await _stay(client, office, unit["id"], monday - timedelta(days=2), guest_name="Leaves Monday")
    before = await _stay(client, office, unit["id"], monday - timedelta(days=9), guest_name="Long Gone")
    after = await _stay(client, office, unit["id"], monday + timedelta(days=7), guest_name="Next Week")
    gone = await _stay(client, office, unit["id"], monday + timedelta(days=1), guest_name="Cancelled One")
    assert (await client.post(f"/api/v1/bookings/{gone['id']}/cancel", headers=office)).status_code == 200
    block = await _stay(client, office, unit["id"], monday + timedelta(days=3), status="blocked")

    headers = await _housekeeper(client, admin_user, umber, "hk2_window@example.com")
    body = (await client.get(PLAN, headers=headers, params=_window(monday))).json()
    by_id = {s["id"]: s for s in body["stays"]}
    assert leaves["id"] in by_id
    assert not {before["id"], after["id"], gone["id"]} & set(by_id)
    assert by_id[block["id"]]["status"] == "blocked"
    assert by_id[block["id"]]["checklist_url"] is None
    names = {u["name"] for u in body["units"]}
    assert "HK2 Unit" in names and "HK2 Building" not in names

    default = (await client.get(PLAN, headers=headers)).json()
    first = date.fromisoformat(default["start"])
    assert first.weekday() == 0
    assert date.fromisoformat(default["end"]) == first + timedelta(days=6)

    r = await client.get(PLAN, headers=headers, params=_window(monday, days=-1))
    assert r.status_code == 422
    r = await client.get(PLAN, headers=headers, params=_window(monday, days=400))
    assert r.status_code == 422


async def test_an_expired_checklist_link_is_not_offered(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    office = auth_headers(admin_user)
    prop = await make_property(client, office, name="HK2 Past", tenant_id=umber.id)
    first = booking_bitcoin.local_today() - timedelta(days=30)
    stay = await _stay(client, office, prop["id"], first, guest_name="Past Guest")
    headers = await _housekeeper(client, admin_user, umber, "hk2_past@example.com")
    body = (await client.get(PLAN, headers=headers, params=_window(first))).json()
    seen = next(s for s in body["stays"] if s["id"] == stay["id"])
    assert seen["checklist_url"] is None


async def test_rentals_switched_off_closes_the_plan(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = await _housekeeper(client, admin_user, umber, "hk2_off@example.com")
    before = instance._enabled_modules
    try:
        instance.set_enabled_modules(frozenset(MODULES) - {"rentals"})
        assert (await client.get(PLAN, headers=headers)).status_code == 404
    finally:
        instance.set_enabled_modules(before)


@pytest.mark.parametrize("source, ota", [
    ("Booking.com", "6100000101"), ("Airbnb", None), (None, "6100000102"), (None, None),
])
def test_our_own_import_line_is_not_a_note(source, ota):
    line = nightsbridge_mail._note(BookingMailImport(
        tenant_id=1, kind="new", nb_ref="NB-100000001", source_label=source, ota_ref=ota))
    clean = nightsbridge_mail.without_import_note
    assert clean(line) is None
    assert clean(f"{line} Comes late. Needs a cot.") == "Comes late. Needs a cot."
    assert clean(f"Allergic to feathers.\n{line}") == "Allergic to feathers."
    assert clean("Imported furniture arrives.") == "Imported furniture arrives."
    assert clean(None) is None
