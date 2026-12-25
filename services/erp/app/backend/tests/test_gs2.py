"""GS-2 (2026-10-09) — the Bitcoin link runs out after N days, the bell says so.

the operator, after the GS-BTC walkthrough on the box: "Der Link sollte nur 14 Tage
gültig sein, denn sie müssen ja im Voraus bezahlen. Falls sie das nicht tun,
müssen wir die Buchung stornieren und den Kalender wieder frei machen."

Scope-sync of the same day, pinned here:

  * 14 days from the day the link is made, never past the arrival day
    → `test_window_is_days_from_making_capped_at_arrival`
  * an instance value (`bitcoin_link_valid_days`), empty = arrival day as before
    → `test_without_the_instance_value_the_arrival_day_rules`
  * after the window: no pay page, the bell, NO automatic cancellation
    → `test_expired_link_is_dead_and_rings_the_bell`
  * "New link" gives a fresh window → same test, second half
  * the mail names the date → `test_mail_names_the_last_day`
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink
from app.models.property import Property
from app.services import booking_bitcoin, guest_automation, instance_values
from tests.conftest import auth_headers, create_user_via_api
from tests.test_gs_btc import _link, _set_instance, _stay, bitcoin_rule  # noqa: F401  (fixture)
from tests.test_gs1_guest_site import _booking
from tests.test_pos_bitcoin import btcpay_fake  # noqa: F401  (fixture)
from tests.test_properties import make_property


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture
async def fourteen_days(session_factory, bitcoin_rule):  # noqa: F811
    """14 days, as on the bot — removed again (shared test database)."""
    await _set_instance(session_factory, instance_values.BITCOIN_LINK_VALID_DAYS, "14")
    yield
    await _set_instance(session_factory, instance_values.BITCOIN_LINK_VALID_DAYS, None)


async def _age_link(db, booking_id: int, days: int) -> None:
    """Pretend the booking's link was made `days` ago."""
    for link in (await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == booking_id))).all():
        await db.refresh(link)
        link.created_at = datetime.utcnow() - timedelta(days=days)
        db.add(link)
    await db.commit()


@pytest.fixture(autouse=True)
def _uncapped_bell(monkeypatch):
    """The bell API shows five items per source, oldest first. In the full suite
    the shared database holds arrivals from other test files that push this
    file's item past the cut, so the test reads the whole list. The cap itself
    is pinned in test_notifications."""
    from app.api.v1 import notifications as notifications_api

    monkeypatch.setattr(notifications_api, "capped", lambda feeds, limit=None: feeds)


async def _bell(client, headers) -> list[dict]:
    r = await client.get("/api/v1/notifications", headers=headers)
    assert r.status_code == 200, r.text
    return next(s for s in r.json()["sources"] if s["key"] == "bookings")["items"]


def _expired_keys(items: list[dict]) -> set[str]:
    return {i["key"] for i in items if i["key"].endswith(":bitcoin_expired")}


# ── The rule, pure ───────────────────────────────────────────────────────────

def test_valid_days_parse_strictly():
    assert booking_bitcoin.parse_valid_days("14") == 14
    assert booking_bitcoin.parse_valid_days(" 14 ") == 14
    for broken in ("", "two weeks", "14.5", "0", "-3", "366"):
        assert booking_bitcoin.parse_valid_days(broken) is None, broken


def test_window_is_days_from_making_capped_at_arrival():
    today = date(2026, 10, 9)
    made = datetime(2026, 10, 9, 8, 0)          # naive UTC, 10:00 in Riverbend
    link = BookingPayLink(tenant_id=1, booking_id=1, nonce="n", token_hash="h", created_at=made)
    far = Booking(property_id=1, check_in=date(2026, 12, 3), check_out=date(2026, 12, 5), status="confirmed")
    near = Booking(property_id=1, check_in=date(2026, 10, 15), check_out=date(2026, 10, 17), status="confirmed")

    assert booking_bitcoin.valid_until(far, link, 14) == date(2026, 10, 23)
    assert booking_bitcoin.valid_until(near, link, 14) == date(2026, 10, 15)   # arrival first
    assert booking_bitcoin.valid_until(far, link, None) == date(2026, 12, 3)   # GS-BTC rule
    assert booking_bitcoin.valid_until(far, None, 14, today=today) == date(2026, 10, 23)

    assert booking_bitcoin.link_alive(far, link, 14, today=date(2026, 10, 23))
    assert not booking_bitcoin.link_alive(far, link, 14, today=date(2026, 10, 24))


# ── Through the API ──────────────────────────────────────────────────────────

async def test_expired_link_is_dead_and_rings_the_bell(
    client: AsyncClient, admin_user, tenants, fourteen_days, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GS2 Expiry", "4300.00")   # arrives in 40 days
    token = await _link(client, headers, b["id"])

    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    page = (await client.get(f"/api/v1/pay/{token}")).json()
    in_14 = (date.today() + timedelta(days=14)).isoformat()
    assert card["link_valid_until"] == page["valid_until"] == in_14
    assert card["link_expired"] is False
    assert not _expired_keys(await _bell(client, headers))

    # Day 15: the page is gone, the card says so, the bell rings.
    await _age_link(db, b["id"], 15)
    assert (await client.get(f"/api/v1/pay/{token}")).status_code == 404
    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert (card["link_expired"], card["link_url"], card["link_usable"]) == (True, None, True)
    items = await _bell(client, headers)
    assert _expired_keys(items) == {f"booking:{b['id']}:bitcoin_expired"}
    item = next(i for i in items if i["key"].endswith(":bitcoin_expired"))
    assert item["severity"] == "warn" and item["url"] == f"/rentals/bookings/{b['id']}"
    assert "Bitcoin link expired, unpaid" in item["title"]

    # Nothing cancels on its own (D32): the stay is still confirmed.
    assert (await client.get(f"/api/v1/bookings/{b['id']}", headers=headers)).json()["status"] == "confirmed"

    # "New link": a fresh 14 days, the bell is quiet again.
    r = await client.post(f"/api/v1/bookings/{b['id']}/bitcoin/link", headers=headers, json={"renew": True})
    assert r.status_code == 200, r.text
    assert (r.json()["link_expired"], r.json()["link_valid_until"]) == (False, in_14)
    new_token = r.json()["link_url"].rsplit("/", 1)[1]
    assert (await client.get(f"/api/v1/pay/{new_token}")).status_code == 200
    assert not _expired_keys(await _bell(client, headers))


async def test_cancelling_or_paying_quiets_the_bell(
    client: AsyncClient, admin_user, tenants, fourteen_days, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    cancelled = await _stay(client, headers, fern42.id, "GS2 Cancel", "4300.00")
    paid = await _stay(client, headers, fern42.id, "GS2 Paid", "4300.00")
    for b in (cancelled, paid):
        await _link(client, headers, b["id"])
        await _age_link(db, b["id"], 20)
    assert _expired_keys(await _bell(client, headers)) >= {
        f"booking:{cancelled['id']}:bitcoin_expired", f"booking:{paid['id']}:bitcoin_expired",
    }

    r = await client.post(f"/api/v1/bookings/{cancelled['id']}/cancel", headers=headers)
    assert r.status_code == 200, r.text
    # RENT-FIN-1: paid is a payment row now, not the retired field.
    r = await client.post(f"/api/v1/bookings/{paid['id']}/payments", headers=headers, json={
        "source": "eft", "paid_on": "2026-12-01", "amount": "4300.00"})
    assert r.status_code == 201, r.text
    keys = _expired_keys(await _bell(client, headers))
    assert f"booking:{cancelled['id']}:bitcoin_expired" not in keys
    assert f"booking:{paid['id']}:bitcoin_expired" not in keys


async def test_bell_is_scoped_to_held_companies(
    client: AsyncClient, admin_user, tenants, fourteen_days, db
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, umber.id, "GS2 Umber", "4300.00")
    await _link(client, headers, b["id"])
    await _age_link(db, b["id"], 20)
    assert f"booking:{b['id']}:bitcoin_expired" in _expired_keys(await _bell(client, headers))

    await create_user_via_api(client, headers, fern42.id, "gs2.iso@example.com", tenant_ids=[fern42.id])
    r = await client.post("/api/v1/auth/login", data={"username": "gs2.iso@example.com",
                                                     "password": "TestPass123"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert f"booking:{b['id']}:bitcoin_expired" not in _expired_keys(await _bell(client, other))


async def test_without_the_instance_value_the_arrival_day_rules(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, db  # noqa: F811
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GS2 No Days", "4300.00")
    token = await _link(client, headers, b["id"])
    await _age_link(db, b["id"], 30)
    page = await client.get(f"/api/v1/pay/{token}")
    assert page.status_code == 200
    assert page.json()["valid_until"] == b["check_in"]
    assert not _expired_keys(await _bell(client, headers))


async def test_short_notice_stay_keeps_the_arrival_day(
    client: AsyncClient, admin_user, tenants, fourteen_days
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS2 Soon", tenant_id=fern42.id)
    b = await _booking(client, headers, prop["id"], date.today() + timedelta(days=5),
                       guest_name="Soon Guest", booking_value="900.00")
    await _link(client, headers, b["id"])
    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert card["link_valid_until"] == b["check_in"]


async def test_settings_refuse_unreadable_days(client: AsyncClient, admin_user, session_factory):
    headers = auth_headers(admin_user)
    try:
        for bad in ("two weeks", "0", "1000"):
            r = await client.put("/api/v1/settings/bitcoin_link_valid_days", headers=headers, json={"value": bad})
            assert r.status_code == 422, bad
        r = await client.put("/api/v1/settings/bitcoin_link_valid_days", headers=headers, json={"value": "14"})
        assert r.status_code == 200, r.text
        r = await client.put("/api/v1/settings/bitcoin_link_valid_days", headers=headers, json={"value": ""})
        assert r.status_code == 200, r.text   # empty = until the arrival day
    finally:
        await _set_instance(session_factory, instance_values.BITCOIN_LINK_VALID_DAYS, None)


# ── The guest mail ───────────────────────────────────────────────────────────

async def test_mail_names_the_last_day(
    client: AsyncClient, admin_user, tenants, fourteen_days, btcpay_fake, db  # noqa: F811
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GS2 Mail", "2450.00", guest_email="tobias@umberworks.example")
    booking = await db.get(Booking, b["id"])
    prop = await db.get(Property, booking.property_id)

    values, _ = await guest_automation.render_context(db, booking, prop, None)
    # What a send does (BTC-PHANTOM-1): make the link, then mark it shared.
    values, link_id = await guest_automation.with_pay_link(db, b["id"], values, "en", "{{bitcoin_offer}}")
    await guest_automation.mark_pay_link_shared(db, link_id)
    expected = guest_automation.format_guest_date(date.today() + timedelta(days=14), "en")
    assert values["bitcoin_valid_until"] == expected
    html = guest_automation.render_placeholders("{{bitcoin_offer}}", values, escape_html=True)
    assert f"The link works until {expected}." in html

    # Ran out after reaching the guest: the mail gets NO link and the preview
    # does not quietly make one.
    await _age_link(db, b["id"], 15)
    before = len((await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == b["id"]))).all())
    values, _ = await guest_automation.render_context(db, booking, prop, None)
    assert values["bitcoin_pay_url"] == values["bitcoin_valid_until"] == values["bitcoin_offer"] == ""
    after = len((await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == b["id"]))).all())
    assert after == before
    # ...and the manual template warns about the empty link instead of sending a gap.
    assert "bitcoin_pay_url" in guest_automation.empty_placeholders(
        "", '<a href="{{bitcoin_pay_url}}">pay</a>', values
    )


def test_manual_template_names_the_date_not_the_arrival_day():
    from app.services.rental_templates import GUEST_TEMPLATES

    tpl = next(t for t in GUEST_TEMPLATES if t.touchpoint == "bitcoin_payment")
    for body in (tpl.body_html, tpl.body_html_de):
        assert "{{bitcoin_valid_until}}" in body
        assert "arrival day" not in body and "Anreisetag" not in body
    assert "bitcoin_valid_until" in guest_automation.KNOWN_PLACEHOLDERS


# ── Calendar colour per unit (point 4) ───────────────────────────────────────

async def test_unit_colour_is_data_with_building_and_auto_fallback(
    client: AsyncClient, admin_user, tenants
):
    """the operator: Cottage green, Meadow Side red, Lake Side blue — typed in the
    master data, not shipped (NI-1). Empty → the building's, else automatic."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="GS2 House", tenant_id=fern42.id, calendar_color="red")
    unit = await make_property(client, headers, name="GS2 Upstairs", tenant_id=fern42.id, parent_id=building["id"])
    loose = await make_property(client, headers, name="GS2 Loose", tenant_id=fern42.id)

    assert (building["calendar_color"], building["calendar_color_effective"]) == ("red", "red")
    assert (unit["calendar_color"], unit["calendar_color_effective"]) == (None, "red")   # from the building
    auto = ("blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red")[loose["id"] % 8]
    assert (loose["calendar_color"], loose["calendar_color_effective"]) == (None, auto)

    r = await client.put(f"/api/v1/properties/{unit['id']}", headers=headers, json={"calendar_color": "Green"})
    assert r.status_code == 200, r.text
    assert (r.json()["calendar_color"], r.json()["calendar_color_effective"]) == ("green", "green")

    # Only the eight validated tokens; a hex or a name outside the set is a 422.
    for bad in ("#00ff00", "pink"):
        r = await client.put(f"/api/v1/properties/{unit['id']}", headers=headers, json={"calendar_color": bad})
        assert r.status_code == 422, bad
    # Clearing it inherits again.
    r = await client.put(f"/api/v1/properties/{unit['id']}", headers=headers, json={"calendar_color": ""})
    assert (r.json()["calendar_color"], r.json()["calendar_color_effective"]) == (None, "red")


async def test_calendar_booking_entries_carry_the_unit_colour(
    client: AsyncClient, admin_user, tenants
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    building = await make_property(client, headers, name="GS2 Lake", tenant_id=fern42.id, calendar_color="blue")
    unit = await make_property(client, headers, name="GS2 Lake Side", tenant_id=fern42.id, parent_id=building["id"])
    cottage = await make_property(client, headers, name="GS2 Cottage", tenant_id=fern42.id, calendar_color="green")
    start = date.today() + timedelta(days=50)
    a = await _booking(client, headers, unit["id"], start, guest_name="Lake Guest")
    b = await _booking(client, headers, cottage["id"], start, guest_name="Cottage Guest")

    r = await client.get("/api/v1/calendar", headers=headers,
                         params={"start": start.isoformat(), "end": (start + timedelta(days=1)).isoformat()})
    assert r.status_code == 200, r.text
    colours = {e["id"].split("-")[1]: e["color"] for e in r.json()["entries"] if e["type"] == "booking"}
    assert colours[str(a["id"])] == "blue" and colours[str(b["id"])] == "green"
    assert all(e["color"] is None for e in r.json()["entries"] if e["type"] != "booking")


# ── Website prefill and "confirm now" (point 5, ERP side) ────────────────────

async def test_indemnity_link_is_prefilled_with_dates_and_first_name_only(
    client: AsyncClient, admin_user, tenants, db
):
    from app.models.indemnity import IndemnitySubmission

    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS2 Prefill", tenant_id=fern42.id, guest_slug="gs2-prefill")
    b = await _booking(client, headers, prop["id"], date(2026, 12, 3), nights=2,
                       guest_name="Tobias Test Hazel", guest_email="tobias@umberworks.example")
    booking = await db.get(Booking, b["id"])
    p = await db.get(Property, prop["id"])

    values, _ = await guest_automation.render_context(db, booking, p, None)
    assert values["indemnity_url"].endswith(
        "/guest/indemnity?unit=gs2-prefill&arrival=2026-12-03&departure=2026-12-05&first_name=Tobias"
    )
    # Scope-sync (b): no surname, no address in a URL that lands in logs.
    assert "Hazel" not in values["indemnity_url"] and "umberworks" not in values["indemnity_url"]
    assert values["booklet_url"].endswith("/guest/gs2-prefill")

    # Once the indemnity is in, the folder link says so; the website hides "confirm now".
    db.add(IndemnitySubmission(
        tenant_id=fern42.id, status="matched", booking_id=b["id"], property_id=prop["id"],
        unit_slug="gs2-prefill", arrival=date(2026, 12, 3), departure=date(2026, 12, 5),
    ))
    await db.commit()
    values, _ = await guest_automation.render_context(db, booking, p, None)
    assert values["booklet_url"].endswith("/guest/gs2-prefill?indemnity=done")

    # The booking's guest-site card hands out the same links (copy into WhatsApp).
    r = await client.get(f"/api/v1/bookings/{b['id']}/guest-site", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["links"]["guest_folder"] == values["booklet_url"]
    assert r.json()["links"]["indemnity"] == values["indemnity_url"]
