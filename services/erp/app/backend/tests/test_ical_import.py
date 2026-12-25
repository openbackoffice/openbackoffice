"""
Session 5 — iCal import: parsing, upsert reconciliation (create / move /
reactivate), block detection, future-only cancellation, and the sync endpoint
with the network monkeypatched away (no adapter without a real sample would
have been the Bank-CSV rule — here the operator explicitly wanted the import built,
so synthetic feeds stand in until a live feed URL exists).
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_properties import make_property
from app.services import ical_import


def _feed(*events: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        "PRODID:-//Airbnb Inc//Hosting Calendar 1.0//EN\r\n"
        + "".join(events)
        + "END:VCALENDAR\r\n"
    )


def _event(uid: str, start: date, end: date, summary: str) -> str:
    return (
        "BEGIN:VEVENT\r\n"
        f"DTSTAMP:20260701T120000Z\r\n"
        f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}\r\n"
        f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}\r\n"
        f"UID:{uid}\r\n"
        f"SUMMARY:{summary}\r\n"
        "END:VEVENT\r\n"
    )


# Future-anchored so the "cancel only future stays" rule sees them as upcoming
# no matter when the suite runs.
D0 = date.today() + timedelta(days=40)
RESERVED = _event("res-1@airbnb.test", D0, D0 + timedelta(days=4), "Reserved")
BLOCKED = _event("blk-1@airbnb.test", D0 + timedelta(days=10), D0 + timedelta(days=13),
                 "Airbnb (Not available)")


def test_parse_feed_events_and_blocks():
    events, skipped = ical_import.parse_feed(_feed(RESERVED, BLOCKED))
    assert skipped == 0
    assert len(events) == 2
    reserved = next(e for e in events if e.uid == "res-1@airbnb.test")
    assert reserved.check_in == D0
    assert reserved.check_out == D0 + timedelta(days=4)   # DTEND exclusive, kept as-is
    assert ical_import._event_status(reserved.summary) == "confirmed"
    assert ical_import._event_status("Airbnb (Not available)") == "blocked"
    assert ical_import._event_status("CLOSED - Not available") == "blocked"


def test_parse_feed_skips_broken_events():
    no_uid = (
        "BEGIN:VEVENT\r\nDTSTART;VALUE=DATE:20300101\r\n"
        "DTEND;VALUE=DATE:20300102\r\nSUMMARY:Reserved\r\nEND:VEVENT\r\n"
    )
    inverted = _event("bad@x", D0, D0, "Reserved")        # end <= start
    events, skipped = ical_import.parse_feed(_feed(no_uid, inverted, RESERVED))
    assert skipped == 2
    assert [e.uid for e in events] == ["res-1@airbnb.test"]


@pytest.fixture
def feed_stub(monkeypatch):
    """Redirect the module-level fetcher at a mutable holder."""
    holder = {"text": _feed(RESERVED, BLOCKED)}

    async def fake_fetch(url: str) -> str:
        value = holder["text"]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(ical_import, "fetch_feed", fake_fetch)
    return holder


@pytest.fixture(autouse=True)
def ical_sync_on(monkeypatch):
    """The sync is off by default since GS-1 (NightsBridge mails replace it);
    these tests exercise the code that stays for installations without them."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "ical_sync_enabled", True)


async def test_sync_is_refused_while_switched_off(client: AsyncClient, admin_user, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "ical_sync_enabled", False)
    headers = auth_headers(admin_user)
    prop = await _synced_property(client, headers)
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.status_code == 409
    assert "NightsBridge" in r.json()["detail"]


async def _synced_property(client, headers) -> dict:
    prop = await make_property(
        client, headers, name=f"iCal House {date.today().isoformat()}",
        ical_url_airbnb="https://example.test/feed.ics",
    )
    return prop


async def test_sync_creates_updates_and_cancels(client: AsyncClient, admin_user, feed_stub):
    headers = auth_headers(admin_user)
    seeded = await client.post("/api/v1/checklists/templates/seed-defaults", headers=headers)
    prop = await _synced_property(client, headers)

    # Round 1: both events land. Since GS-1 neither gets a checklist on its own.
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.status_code == 200, r.text
    result = r.json()[0]
    assert (result["source"], result["created"], result["errors"]) == ("ical_airbnb", 2, [])

    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    by_uid = {b["ical_uid"]: b for b in r.json()}
    reserved = by_uid["res-1@airbnb.test"]
    blocked = by_uid["blk-1@airbnb.test"]
    assert reserved["status"] == "confirmed" and reserved["source"] == "ical_airbnb"
    assert reserved["guest_name"] is None                  # feeds carry no guest details
    assert blocked["status"] == "blocked"

    r = await client.get(f"/api/v1/bookings/{reserved['id']}/checklist", headers=headers)
    assert r.json() == []
    r = await client.get(f"/api/v1/bookings/{blocked['id']}/checklist", headers=headers)
    assert r.json() == []
    # Attached by hand, so the re-anchoring below has items to move.
    r = await client.post(f"/api/v1/bookings/{reserved['id']}/checklists", headers=headers,
                          json={"template_id": seeded.json()["id"]})
    assert r.status_code == 201, r.text

    # Round 2: identical feed → no-op.
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["created"] == 0 and r.json()[0]["updated"] == 0

    # Round 3: the reservation moved by 3 days → updated, checklists re-anchored.
    moved = _event("res-1@airbnb.test", D0 + timedelta(days=3), D0 + timedelta(days=7), "Reserved")
    feed_stub["text"] = _feed(moved, BLOCKED)
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["updated"] == 1
    r = await client.get(f"/api/v1/bookings/{reserved['id']}", headers=headers)
    assert r.json()["check_in"] == (D0 + timedelta(days=3)).isoformat()
    r = await client.get(f"/api/v1/bookings/{reserved['id']}/checklist", headers=headers)
    prep = next(i for i in r.json() if i["title"] == "Prepare unit for guest")
    assert prep["due_date"] == (D0 + timedelta(days=1)).isoformat()   # new check_in - 2d

    # Round 4: the reservation is gone from the feed (future stay) → cancelled,
    # open checklist items removed.
    feed_stub["text"] = _feed(BLOCKED)
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["cancelled"] == 1
    r = await client.get(f"/api/v1/bookings/{reserved['id']}", headers=headers)
    assert r.json()["status"] == "cancelled"
    r = await client.get(f"/api/v1/bookings/{reserved['id']}/checklist", headers=headers)
    assert r.json() == []

    # Round 5: it reappears → reactivated (no fresh checklist since GS-1).
    feed_stub["text"] = _feed(moved, BLOCKED)
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["updated"] == 1
    r = await client.get(f"/api/v1/bookings/{reserved['id']}", headers=headers)
    assert r.json()["status"] == "confirmed"
    r = await client.get(f"/api/v1/bookings/{reserved['id']}/checklist", headers=headers)
    assert r.json() == []


async def test_import_sets_channel_but_never_overwrites_it(
    client: AsyncClient, admin_user, feed_stub
):
    """Import CREATE knows the business channel by construction; feed updates
    must not clobber a channel the user refined by hand."""
    headers = auth_headers(admin_user)
    prop = await _synced_property(client, headers)

    await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    reserved = next(b for b in r.json() if b["ical_uid"] == "res-1@airbnb.test")
    assert reserved["channel"] == "airbnb"

    # The user refines the channel; a feed update (moved dates) keeps it.
    await client.put(f"/api/v1/bookings/{reserved['id']}", headers=headers,
                     json={"channel": "referral"})
    moved = _event("res-1@airbnb.test", D0 + timedelta(days=1), D0 + timedelta(days=5), "Reserved")
    feed_stub["text"] = _feed(moved, BLOCKED)
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["updated"] == 1
    r = await client.get(f"/api/v1/bookings/{reserved['id']}", headers=headers)
    assert r.json()["channel"] == "referral"


async def test_past_stays_survive_feed_disappearance(
    client: AsyncClient, admin_user, feed_stub
):
    """Platforms drop past events from feeds routinely — history must not be
    cancelled retroactively."""
    headers = auth_headers(admin_user)
    prop = await _synced_property(client, headers)
    past_start = date.today() - timedelta(days=30)
    past = _event("past-1@airbnb.test", past_start, past_start + timedelta(days=3), "Reserved")

    feed_stub["text"] = _feed(past)
    await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    feed_stub["text"] = _feed()                            # feed now empty
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["cancelled"] == 0

    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    past_booking = next(b for b in r.json() if b["ical_uid"] == "past-1@airbnb.test")
    assert past_booking["status"] == "confirmed"


async def test_sync_without_feed_url_400(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="No Feed House")
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.status_code == 400


async def test_sync_reports_feed_errors_inline(client: AsyncClient, admin_user, feed_stub):
    import httpx
    headers = auth_headers(admin_user)
    prop = await _synced_property(client, headers)
    feed_stub["text"] = httpx.ConnectError("connection refused")

    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.status_code == 200                            # not a 500 — reported inline
    assert r.json()[0]["errors"]


async def test_user_modified_bookings_survive_the_sync(
    client: AsyncClient, admin_user, feed_stub
):
    """Test round #20 (the critical one): once a human edits an imported
    booking (e.g. turning a Booking.com CLOSED block into a real curated stay),
    the sync must never revert status/summary, only follow date moves — and
    never auto-cancel it when the platform rotates the UID away."""
    headers = auth_headers(admin_user)
    prop = await _synced_property(client, headers)

    feed_stub["text"] = _feed(_event("bdc-1@test", D0, D0 + timedelta(days=3),
                                     "CLOSED - Not available"))
    await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    imported = next(b for b in r.json() if b["ical_uid"] == "bdc-1@test")
    assert imported["status"] == "blocked"

    # The human curates it into a real stay.
    r = await client.put(f"/api/v1/bookings/{imported['id']}", headers=headers, json={
        "status": "confirmed", "guest_name": "Nadia van Elm", "channel": "booking_com",
    })
    assert r.status_code == 200 and r.json()["user_modified"] is True

    # Re-sync with the same CLOSED event → status/guest stay as curated.
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["updated"] == 0
    r = await client.get(f"/api/v1/bookings/{imported['id']}", headers=headers)
    assert r.json()["status"] == "confirmed"
    assert r.json()["guest_name"] == "Nadia van Elm"

    # Date move in the feed still flows through.
    feed_stub["text"] = _feed(_event("bdc-1@test", D0 + timedelta(days=1),
                                     D0 + timedelta(days=4), "CLOSED - Not available"))
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["updated"] == 1
    r = await client.get(f"/api/v1/bookings/{imported['id']}", headers=headers)
    assert r.json()["check_in"] == (D0 + timedelta(days=1)).isoformat()
    assert r.json()["status"] == "confirmed"   # still curated

    # UID disappears (platform rotation) → NO auto-cancel for curated stays.
    feed_stub["text"] = _feed()
    r = await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    assert r.json()[0]["cancelled"] == 0
    r = await client.get(f"/api/v1/bookings/{imported['id']}", headers=headers)
    assert r.json()["status"] == "confirmed"

    # A deliberate manual cancel survives the feed listing it again.
    r = await client.post(f"/api/v1/bookings/{imported['id']}/cancel", headers=headers)
    assert r.status_code == 200
    feed_stub["text"] = _feed(_event("bdc-1@test", D0 + timedelta(days=1),
                                     D0 + timedelta(days=4), "CLOSED - Not available"))
    await client.post(f"/api/v1/properties/{prop['id']}/sync-ical", headers=headers)
    r = await client.get(f"/api/v1/bookings/{imported['id']}", headers=headers)
    assert r.json()["status"] == "cancelled"   # no zombie reactivation
