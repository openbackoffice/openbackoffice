"""Subscribed calendars (CAL-MULTI): who sees which, what never leaves the
server, and that one dead calendar takes nobody else's down.

The privacy test at the top is the reason this file exists. It asks every
surface that aggregates other people's data, not just the calendar.
"""
import json
import logging
from datetime import date, datetime, timedelta

import httpx
import pytest
from sqlmodel import select

from app.models.external_calendar import ExternalCalendar
from app.models.user import User
from app.services.permission_loading import load_permissions
from app.services import arming_probes, external_calendars, notifications_feed, outbound_http, public_host
from tests.conftest import auth_headers, create_user_via_api

pytestmark = pytest.mark.asyncio

API = "/api/v1/calendars"
SOON = date.today() + timedelta(days=9)


def ics(title: str, start: str | None = None, extra: str = "") -> bytes:
    start = start or f"DTSTART;VALUE=DATE:{SOON:%Y%m%d}"
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{title}@test\r\nSUMMARY:{title}\r\n{start}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


@pytest.fixture
def feeds(monkeypatch):
    """`feeds[host] = bytes | status | callable`. Every host is public unless
    `feeds.ips` says otherwise. `feeds.calls` records what was requested."""

    class Feeds(dict):
        ips: dict[str, list[str]] = {}
        calls: list[str] = []

    served = Feeds()
    served.ips, served.calls = {}, []

    async def resolve(host, port):
        return served.ips.get(host, ["93.184.216.34"])

    def answer(request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        served.calls.append(host)
        what = served.get(host, 404)
        if callable(what):
            return what(request)
        if isinstance(what, int):
            return httpx.Response(what)
        return httpx.Response(200, content=what)

    monkeypatch.setattr(public_host, "_resolve", resolve)
    monkeypatch.setattr(outbound_http, "_transport", httpx.MockTransport(answer))
    external_calendars.clear_cache()
    yield served
    external_calendars.clear_cache()


@pytest.fixture(autouse=True)
async def no_calendars(session_factory):
    async def wipe():
        async with session_factory() as s:
            for row in (await s.exec(select(ExternalCalendar))).all():
                await s.delete(row)
            await s.commit()

    await wipe()
    yield
    await wipe()


async def _user(client, admin, tenant_id, email, modules=None, tenant_ids=None):
    created = await create_user_via_api(
        client, auth_headers(admin), tenant_id, email, full_access=False
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin),
        json={
            "role_preset": None, "modules": modules or {"dashboard": "view"},
            "tenant_ids": tenant_ids or [tenant_id],
        },
    )
    assert r.status_code == 200, r.text
    return created["id"]


async def _load(session_factory, user_id) -> User:
    async with session_factory() as s:
        return await s.get(User, user_id)


async def _add(client, headers, host, scope="personal", **more):
    r = await client.post(API, headers=headers, json={
        "scope": scope, "name": more.pop("name", host), "url": f"https://{host}/private-SECRET/basic.ics",
        **more,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _titles(client, headers) -> set[str]:
    r = await client.get("/api/v1/calendar?days=30", headers=headers)
    assert r.status_code == 200, r.text
    return {e["title"] for e in r.json()["entries"] if e["type"] == "external"}


async def _lookahead(session_factory, user_id) -> str:
    async with session_factory() as s:
        user = await s.get(User, user_id)
        perms = await load_permissions(s, user)
        return repr(await notifications_feed.build_lookahead(s, user, perms))


# ── Privacy ──────────────────────────────────────────────────────────────────

async def test_a_personal_calendar_reaches_nobody_else_on_any_surface(
    client, session_factory, admin_user, tenants, feeds
):
    """Account A sees its calendar; B, holding every module and company, and the
    admin see neither the events nor that the calendar exists."""
    umber, farm = tenants
    every = {m: "manage" for m in ("dashboard", "mail", "contacts", "collaboration", "board",
                                   "knowledge", "finance", "rentals", "staff", "pos")}
    a_id = await _user(client, admin_user, umber.id, "cal_a@example.com")
    b_id = await _user(client, admin_user, umber.id, "cal_b@example.com", every, [umber.id, farm.id])
    a, b = await _load(session_factory, a_id), await _load(session_factory, b_id)
    feeds["a.example"] = ics("Dentist-of-A")
    row = await _add(client, auth_headers(a), "a.example", name="Private-of-A")

    # The owner gets it, on the calendar and in the weekly digest. Without this
    # half the rest would pass on a feature that shows nobody anything.
    assert await _titles(client, auth_headers(a)) == {"Dentist-of-A"}
    assert "Dentist-of-A" in await _lookahead(session_factory, a_id)

    for other in (b, admin_user):
        headers = auth_headers(other)
        for path in (
            "/api/v1/calendar?days=30", f"{API}?scope=personal", f"{API}?scope=shared",
            "/api/v1/notifications", "/api/v1/cockpit", "/api/v1/search?q=Dentist",
            "/api/v1/search?q=Private", "/api/v1/bridge/briefing", "/api/v1/tasks",
        ):
            r = await client.get(path, headers=headers)
            assert r.status_code == 200, f"{path}: {r.status_code} {r.text}"
            assert "of-A" not in r.text, path
        assert "of-A" not in await _lookahead(session_factory, other.id)
        assert (await client.patch(f"{API}/{row['id']}", headers=headers, json={"name": "x"})).status_code == 404
        assert (await client.delete(f"{API}/{row['id']}", headers=headers)).status_code == 404
    assert "of-A" not in (await client.get("/api/v1/settings", headers=auth_headers(admin_user))).text
    assert "of-A" not in (await client.get("/api/v1/instance", headers=auth_headers(admin_user))).text


async def test_a_shared_calendar_follows_the_company(client, session_factory, admin_user, tenants, feeds):
    umber, farm = tenants
    admin = auth_headers(admin_user)
    feeds["all.example"], feeds["farm.example"] = ics("For-everyone"), ics("Farm-only")
    await _add(client, admin, "all.example", "shared")
    await _add(client, admin, "farm.example", "shared", tenant_id=farm.id)
    inside = await _load(session_factory, await _user(client, admin_user, farm.id, "cal_farm@example.com"))
    outside = await _load(session_factory, await _user(client, admin_user, umber.id, "cal_umber@example.com"))

    assert await _titles(client, auth_headers(inside)) == {"For-everyone", "Farm-only"}
    assert await _titles(client, auth_headers(outside)) == {"For-everyone"}
    assert "Farm-only" not in await _lookahead(session_factory, outside.id)
    assert "farm.example" not in (await client.get(f"{API}?scope=shared", headers=auth_headers(outside))).text


async def test_only_admins_change_shared_calendars(client, session_factory, admin_user, tenants, feeds):
    umber, _ = tenants
    feeds["all.example"] = ics("Team")
    row = await _add(client, auth_headers(admin_user), "all.example", "shared")
    user = auth_headers(await _load(session_factory, await _user(client, admin_user, umber.id, "cal_plain@example.com")))

    assert (await client.patch(f"{API}/{row['id']}", headers=user, json={"active": False})).status_code == 403
    assert (await client.delete(f"{API}/{row['id']}", headers=user)).status_code == 403
    r = await client.post(API, headers=user, json={"scope": "shared", "name": "x", "url": "https://all.example/x"})
    assert r.status_code == 403
    # Off is off for everybody.
    assert (await client.patch(f"{API}/{row['id']}", headers=auth_headers(admin_user), json={"active": False})).status_code == 200
    assert await _titles(client, user) == set()


async def test_deleting_the_account_takes_its_calendars_along(client, session_factory, admin_user, tenants, feeds):
    """Clearing the owner instead would turn it into one shared with everybody."""
    from app.services.user_purge import purge_user_references

    user_id = await _user(client, admin_user, tenants[0].id, "cal_gone@example.com")
    feeds["a.example"] = ics("Gone")
    await _add(client, auth_headers(await _load(session_factory, user_id)), "a.example")
    async with session_factory() as s:
        await purge_user_references(user_id, s)
        assert (await s.exec(select(ExternalCalendar))).all() == []
        await s.rollback()


# ── The address ──────────────────────────────────────────────────────────────

async def test_the_address_is_encrypted_and_never_comes_back(
    client, session_factory, admin_user, feeds, caplog
):
    headers = auth_headers(admin_user)
    feeds["all.example"] = ics("Team")
    with caplog.at_level(logging.INFO):
        row = await _add(client, headers, "all.example", "shared")
        changed = await client.patch(f"{API}/{row['id']}", headers=headers, json={"color": "red"})
        # The failing path logs too.
        feeds["all.example"] = 404
        external_calendars.clear_cache()
        failing = await client.get(f"{API}?scope=shared", headers=headers)
        seen = [json.dumps(row), changed.text, failing.text,
                (await client.get("/api/v1/calendar", headers=headers)).text,
                (await client.get("/api/v1/settings", headers=headers)).text]
    assert "404" in failing.json()[0]["error"]
    assert not [s for s in seen if "SECRET" in s or "url" in s.lower().replace("logo_url", "")
                and "all.example/private" in s]
    assert "404" in caplog.text  # something was logged, and still:
    assert "SECRET" not in caplog.text
    async with session_factory() as s:
        stored = (await s.exec(select(ExternalCalendar))).one()
        assert stored.url_enc and "all.example" not in stored.url_enc


async def test_the_old_settings_key_is_refused(client, admin_user):
    r = await client.put("/api/v1/settings/google_cal_ics_url", headers=auth_headers(admin_user),
                         json={"value": "https://calendar.google.com/x.ics"})
    assert r.status_code == 400


@pytest.mark.parametrize("url", [
    "http://cal.example/x.ics", "ftp://cal.example/x.ics", "file:///etc/passwd", "", "cal.example/x.ics",
    "https://user:pw@cal.example/x.ics", "https://10.0.0.6/x.ics", "https://127.0.0.1/x.ics",
    "https://[::1]/x.ics", "https://nas.example/x.ics", "https://mixed.example/x.ics",
])
async def test_addresses_this_server_will_not_fetch(client, admin_user, feeds, url):
    feeds.ips["nas.example"] = ["10.0.0.112"]
    feeds.ips["mixed.example"] = ["93.184.216.34", "10.0.0.5"]
    r = await client.post(API, headers=auth_headers(admin_user),
                          json={"scope": "personal", "name": "x", "url": url})
    assert r.status_code == 422, r.text
    assert feeds.calls == []


async def test_a_redirect_cannot_lead_into_the_local_network(client, admin_user, feeds):
    feeds.ips["nas.example"] = ["10.0.0.112"]
    feeds["cal.example"] = lambda _: httpx.Response(302, headers={"location": "https://nas.example/admin"})
    row = await _add(client, auth_headers(admin_user), "cal.example")
    assert "local network" in row["error"]
    assert feeds.calls == ["cal.example"]


async def test_a_public_redirect_and_webcal_work(client, admin_user, feeds):
    feeds["cal.example"] = lambda _: httpx.Response(301, headers={"location": "https://new.example/x.ics"})
    feeds["new.example"] = ics("Moved")
    r = await client.post(API, headers=auth_headers(admin_user), json={
        "scope": "personal", "name": "Apple", "url": "webcal://cal.example/x.ics"})
    assert r.status_code == 201 and r.json()["error"] is None
    assert await _titles(client, auth_headers(admin_user)) == {"Moved"}


# ── One calendar's failure is its own ────────────────────────────────────────

def _boom(_request):
    raise httpx.ConnectError("https://dead.example/private-SECRET/basic.ics")


@pytest.mark.parametrize("broken", [500, 404, b"<html>not a calendar</html>", _boom,
                                    ics("x", extra="RRULE:FREQ=SECONDLY\r\n")])
async def test_a_broken_calendar_does_not_disturb_the_others(client, admin_user, feeds, broken):
    headers = auth_headers(admin_user)
    feeds["good.example"], feeds["dead.example"] = ics("Still-here"), broken
    await _add(client, headers, "good.example", "shared")
    dead = await _add(client, headers, "dead.example")
    assert dead["error"] and "SECRET" not in dead["error"]

    r = (await client.get("/api/v1/calendar", headers=headers)).json()
    assert {c["name"]: c["failing"] for c in r["calendars"]} == {"good.example": False, "dead.example": True}
    assert await _titles(client, headers) == {"Still-here"}
    # Asked once, not on every dashboard load.
    assert feeds.calls.count("dead.example") == 1


async def test_a_calendar_that_stops_answering_keeps_its_last_events(client, admin_user, feeds):
    headers = auth_headers(admin_user)
    feeds["cal.example"] = ics("Known")
    row = await _add(client, headers, "cal.example")
    feeds["cal.example"] = 500
    external_calendars._cache[row["id"]].checked_at -= external_calendars.CACHE_SECONDS + 1
    r = (await client.get("/api/v1/calendar", headers=headers)).json()
    assert r["calendars"][0]["failing"] is True
    assert "Known" in {e["title"] for e in r["entries"]}


async def test_a_new_address_replaces_the_old_events(client, admin_user, feeds):
    headers = auth_headers(admin_user)
    feeds["old.example"], feeds["new.example"] = ics("Old"), ics("New")
    row = await _add(client, headers, "old.example")
    assert await _titles(client, headers) == {"Old"}
    r = await client.patch(f"{API}/{row['id']}", headers=headers, json={"url": "https://new.example/x.ics"})
    assert r.status_code == 200
    assert await _titles(client, headers) == {"New"}


# ── Events ───────────────────────────────────────────────────────────────────

async def test_times_are_shown_in_the_installations_zone(client, admin_user, feeds):
    """Outlook exports UTC. 22:30 UTC is already the next day in Johannesburg."""
    from app.core.timezone import business_tz

    headers = auth_headers(admin_user)
    feeds["cal.example"] = ics("Late-call", f"DTSTART:{SOON:%Y%m%d}T223000Z")
    await _add(client, headers, "cal.example", color="green", name="Work")
    expected = datetime.fromisoformat(f"{SOON}T22:30:00+00:00").astimezone(business_tz())
    window = f"start={expected.date()}&end={expected.date()}"
    entries = (await client.get(f"/api/v1/calendar?{window}", headers=headers)).json()["entries"]
    entry = next(e for e in entries if e["title"] == "Late-call")
    assert entry["entry_date"] == expected.date().isoformat()
    assert entry["time"] == expected.strftime("%H:%M")
    assert (entry["color"], entry["calendar_name"]) == ("green", "Work")


async def test_the_same_meeting_in_two_calendars_has_two_ids(client, admin_user, feeds):
    headers = auth_headers(admin_user)
    feeds["one.example"] = feeds["two.example"] = ics("Meeting")
    await _add(client, headers, "one.example")
    await _add(client, headers, "two.example")
    entries = (await client.get("/api/v1/calendar", headers=headers)).json()["entries"]
    ids = [e["id"] for e in entries if e["title"] == "Meeting"]
    assert len(ids) == 2 == len(set(ids))


# ── Arming ───────────────────────────────────────────────────────────────────

async def test_the_arming_test_does_not_name_a_personal_calendar(client, session_factory, admin_user, feeds):
    """With only personal calendars the channel must still be armable, by an
    admin who learns nothing about them, and past one dead address."""
    headers = auth_headers(admin_user)
    feeds["alive.example"], feeds["dead.example"] = ics("x"), 404
    await _add(client, headers, "dead.example", name="Mistress")
    await _add(client, headers, "alive.example", name="Doctor")
    async with session_factory() as s:
        assert (await arming_probes.configured_channels(s))["feeds"] is True
        result = arming_probes.ProbeResult(channel="feeds")
        await arming_probes._probe_feeds(s, result)
    assert [(a.target, a.ok) for a in result.attempts] == [("personal calendars", True)]


@pytest.mark.parametrize("body", [
    {"scope": "personal", "name": " ", "url": "https://cal.example/x"},
    {"scope": "personal", "name": "x", "color": "pink", "url": "https://cal.example/x"},
    {"scope": "personal", "name": "x", "tenant_id": 1, "url": "https://cal.example/x"},
    {"scope": "personal", "name": "x", "url": "https://cal.example/x", "owner_user_id": 1},
])
async def test_what_a_calendar_must_look_like(client, admin_user, feeds, body):
    assert (await client.post(API, headers=auth_headers(admin_user), json=body)).status_code == 422
