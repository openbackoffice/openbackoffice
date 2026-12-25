"""Session 23-A — the derived notification feed, its rights gate and the digest.

What these tests are actually protecting:

  1. **`available: false` is not an empty list.** The Session 12 rule for
     aggregation surfaces, and the mistake that is easiest to make here — a
     source the caller may not open must say so, or a bot (and a human) reads a
     quiet bell as a quiet week.
  2. **`since` means "became true".** The unread count is derived from it, so a
     wrong `since` shows up as a badge that never clears or never fills. Both
     directions are probed against a real `notifications_seen_at` stamp.
  3. **The feed reads; it never writes.** The finance source deliberately does
     NOT run the lazy sent->overdue flip the list endpoints do. Opening a bell
     must not mutate invoices.
  4. **A task with no company still reaches its owner** — `tenant_scope_or_global`
     versus `tenant_scope`, the D138 trap. `IN` is never true for NULL, so the
     wrong helper hides exactly the rows the user created themselves.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from types import SimpleNamespace

from httpx import AsyncClient
from sqlmodel import select

from app.models.user import User
from app.services.notification_digest import (
    NOTHING_AT_ALL,
    _sections,
    digest_anchor,
    is_digest_owed,
    send_weekly_digests,
)
from app.services import notifications_feed
from app.services.notifications_feed import MAX_ITEMS_PER_SOURCE, build_feed, capped
from app.services.permission_loading import load_permissions
from app.core.timezone import business_today
from tests.conftest import auth_headers, create_user_via_api

#: the bot's zone, which every test runs on (conftest `regional_as_the bot`).
#: Until NI-2 b2 this was the module constant `core.timezone.BUSINESS_TZ`.
BUSINESS_TZ = ZoneInfo("Africa/Johannesburg")


async def _login_headers(
    client: AsyncClient, email: str, password: str = "TestPass123"
) -> dict:
    """Bearer headers for a throwaway account, through the real login.

    Form body, not JSON — the endpoint takes `username`/`password` as form
    fields, which is the trip-up documented in `known-context.md`.
    """
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _uncapped(session_factory, user, source: str) -> list:
    """The items of one source WITHOUT the display cap.

    ⚠️ Use this for "is my row in the feed", never the HTTP response.
    `MAX_ITEMS_PER_SOURCE` is 5, and the bell shows `visibility == "company" OR
    owner == me` (D158) — so every company task any other test file leaves in
    Umber competes for those five slots. Four task tests failed in the full run
    for exactly that reason while passing alone:

        assert 'Notif due today' in ['Send invoice INV_U_COLLISION_BULK_RETRY4',
            'Follow up: Dennis Sampson', 'Send invoice INV_U_COLLISION_BULK_RETRY5',
            'Briefing: overdue', 'Notif overdue']

    Three of those five belong to three other files. Nothing was broken, and no
    single-file run could ever show it — the worst property a red test can have,
    because it teaches people that red is normal.

    A fresh USER does not help, which is the trap worth writing down: the
    competing rows are company-visible, so anybody holding Umber sees them.
    Isolation would need a company of its own, and that is a heavier fixture
    than the problem deserves.

    `test_the_feed_never_writes` already solved this the same way and said so in
    a comment; these four simply never got converted. The cap is presentation,
    and these tests are about content.
    """
    async with session_factory() as session:
        perms = await load_permissions(session, user)
        feeds = await build_feed(session, user, perms)
    return next(f for f in feeds if f.key == source).items


def _feed(body: dict, source: str) -> dict:
    return next(s for s in body["sources"] if s["key"] == source)


def _titles(body: dict, source: str) -> list[str]:
    return [i["title"] for i in _feed(body, source)["items"]]


# ── Shape and defaults ───────────────────────────────────────────────────────

async def test_feed_lists_every_source_by_default(client: AsyncClient, admin_user):
    """A fresh account has chosen nothing, and NULL means everything.

    The opposite default (nothing until you pick) produces a bell that is empty
    on the day somebody first notices it, which is the day they decide it is
    useless."""
    r = await client.get("/api/v1/notifications", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["key"] for s in body["sources"]] == [
        "tasks", "bookings", "finance", "staff_inbox", "suggestions", "newsletter",
        # UPD-1: admin-only, and `admin_user` is an admin. A non-admin is not
        # offered it at all (test_host_updates.py).
        "updates",
    ]
    assert all(s["available"] for s in body["sources"])


async def test_mail_and_streams_are_not_sources(client: AsyncClient, admin_user):
    """the operator’s rule (2026-08-01): what the sidebar already badges is not
    repeated in the header. Pinned as a test so a later session adding one has
    to delete this line and think about it."""
    r = await client.get("/api/v1/notifications", headers=auth_headers(admin_user))
    keys = {s["key"] for s in r.json()["sources"]}
    assert "mail" not in keys and "collaboration" not in keys


# ── The rights gate ──────────────────────────────────────────────────────────

async def test_source_without_the_module_is_unavailable_not_empty(
    client: AsyncClient, admin_user, tenants
):
    """Both directions since Session 27, and the second one is not decoration.

    This account holds `contacts: view` and nothing else. Four sources must come
    back unavailable — and the fifth, `suggestions`, must come back AVAILABLE,
    because its backing module is exactly the one this user has. Without that
    line the test would pass just as happily if the gate refused everyone, which
    is the D-B2b lesson from the SEC-B-18 fix in miniature.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    limited = await create_user_via_api(
        client, headers, umber.id,
        "notif-limited@example.com", full_access=False,
    )
    # Contacts only: no dashboard, no rentals, no finance, no staff.
    r = await client.put(
        f"/api/v1/users/{limited['id']}/permissions", headers=headers,
        json={"role_preset": None, "modules": {"contacts": "view"},
              "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text

    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "notif-limited@example.com", "password": "TestPass123"},
    )
    limited_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    feed = await client.get("/api/v1/notifications", headers=limited_headers)
    assert feed.status_code == 200, feed.text
    body = feed.json()
    by_key = {s["key"]: s for s in body["sources"]}

    for key in ("tasks", "bookings", "finance", "staff_inbox"):
        assert by_key[key]["available"] is False, key
        assert by_key[key]["items"] == []

    # The counter-probe: the one source whose module this account DOES hold.
    assert by_key["suggestions"]["available"] is True
    assert by_key["suggestions"]["items"] == []  # available, and simply nothing there

    assert body["unread"] == 0


async def test_an_account_with_no_modules_still_gets_the_bell(
    client: AsyncClient, admin_user, tenants
):
    """The reason this router has no module gate: an employee login (D47) holds
    zero modules and still renders the app header."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    nobody = await create_user_via_api(
        client, headers, umber.id,
        "notif-nobody@example.com", full_access=False,
    )
    assert nobody["id"]
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "notif-nobody@example.com", "password": "TestPass123"},
    )
    r = await client.get(
        "/api/v1/notifications",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert r.status_code == 200, r.text
    assert all(s["available"] is False for s in r.json()["sources"])


# ── Tasks ────────────────────────────────────────────────────────────────────

async def test_due_today_and_overdue_appear_but_future_does_not(
    client: AsyncClient, admin_user, tenants, session_factory
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    today = business_today()
    made = {}
    for label, due in (
        ("Notif due today", today),
        ("Notif overdue", today - timedelta(days=3)),
        ("Notif next week", today + timedelta(days=6)),
    ):
        r = await client.post("/api/v1/tasks", headers=headers, json={
            "title": label, "tenant_id": umber.id,
            "due_date": f"{due.isoformat()}T09:00:00", "owner_user_id": admin_user.id,
        })
        assert r.status_code == 201, r.text
        made[label] = r.json()["id"]

    items = await _uncapped(session_factory, admin_user, "tasks")
    titles = [i.title for i in items]
    assert "Notif due today" in titles
    assert "Notif overdue" in titles
    assert "Notif next week" not in titles

    overdue = next(i for i in items if i.title == "Notif overdue")
    assert overdue.severity == "warn"
    due_today = next(i for i in items if i.title == "Notif due today")
    assert due_today.severity == "info"

    for task_id in made.values():
        await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)


async def test_a_task_without_a_company_still_reaches_its_owner(
    client: AsyncClient, admin_user, session_factory
):
    """D138's trap: `tenant_scope` drops NULL rows because `IN` is never true
    for NULL, so the plain helper would hide a global task from everyone —
    including the person who just created it."""
    headers = auth_headers(admin_user)
    today = business_today()
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Notif global task", "tenant_id": None,
        "due_date": f"{today.isoformat()}T09:00:00", "owner_user_id": admin_user.id,
    })
    assert r.status_code == 201, r.text
    task_id = r.json()["id"]

    items = await _uncapped(session_factory, admin_user, "tasks")
    item = next(i for i in items if i.title == "Notif global task")
    assert item.tenant_id is None
    assert item.tenant_name is None

    await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)


async def test_a_company_task_of_someone_else_reaches_the_bell_named(
    client: AsyncClient, admin_user, fern42_user, tenants, session_factory
):
    """D158 (23-B). 23-A shipped the bell as `owner == me`; the operator’s a20 answer
    was that shared tasks belong in it too.

    The real argument is agreement: the task LIST on the same screen has always
    shown `visibility == "company" OR owner == me`, so a bell filtered more
    narrowly reported a quieter week than the dashboard right underneath it.

    Both halves are asserted, because only the second one distinguishes this
    change from "the bell shows everything": a company task of another user
    appears AND carries their name, while their PRIVATE task stays invisible.
    """
    umber, _ = tenants
    other = auth_headers(fern42_user)
    today = business_today()
    due = f"{today.isoformat()}T09:00:00"

    shared = await client.post("/api/v1/tasks", headers=other, json={
        "title": "D158 shared task", "tenant_id": umber.id, "due_date": due,
        "owner_user_id": fern42_user.id, "visibility": "company",
    })
    assert shared.status_code == 201, shared.text
    private = await client.post("/api/v1/tasks", headers=other, json={
        "title": "D158 private task", "tenant_id": umber.id, "due_date": due,
        "owner_user_id": fern42_user.id, "visibility": "private",
    })
    assert private.status_code == 201, private.text

    items = await _uncapped(session_factory, admin_user, "tasks")
    titles = [i.title for i in items]
    assert "D158 shared task" in titles
    assert "D158 private task" not in titles

    # Named, so the reader can place a line that is not about them. Without it
    # "Overdue since …" in a personal bell reads as an accusation.
    shown = next(i for i in items if i.title == "D158 shared task")
    assert fern42_user.name in shown.detail

    await client.delete(f"/api/v1/tasks/{shared.json()['id']}", headers=other)
    await client.delete(f"/api/v1/tasks/{private.json()['id']}", headers=other)


async def test_a_completed_task_leaves_the_feed_by_itself(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The whole argument for deriving rather than storing: nothing has to
    remember to delete a row."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    today = business_today()
    r = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Notif vanishing task", "tenant_id": umber.id,
        "due_date": f"{today.isoformat()}T09:00:00", "owner_user_id": admin_user.id,
    })
    task_id = r.json()["id"]

    before = await _uncapped(session_factory, admin_user, "tasks")
    assert "Notif vanishing task" in [i.title for i in before]

    await client.put(
        f"/api/v1/tasks/{task_id}", headers=headers,
        json={"completed_at": datetime.utcnow().isoformat()},
    )
    after = await _uncapped(session_factory, admin_user, "tasks")
    assert "Notif vanishing task" not in [i.title for i in after]

    await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)


# ── Unread marker ────────────────────────────────────────────────────────────

async def test_seen_clears_the_count_and_new_items_refill_it(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    today = business_today()
    first = (await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Notif unread one", "tenant_id": umber.id,
        "due_date": f"{today.isoformat()}T09:00:00", "owner_user_id": admin_user.id,
    })).json()["id"]

    before = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert before["unread"] > 0

    seen = await client.post("/api/v1/notifications/seen", headers=headers)
    assert seen.status_code == 200, seen.text
    # The response IS the fresh feed, so the client needs no second round trip.
    assert seen.json()["unread"] == 0
    assert seen.json()["seen_at"] is not None
    assert all(
        not item["unread"]
        for source in seen.json()["sources"]
        for item in source["items"]
    )

    # An item whose `since` is in the past (an overdue task became overdue
    # yesterday) must NOT re-arm the badge just because it was created now.
    second = (await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Notif already late", "tenant_id": umber.id,
        "due_date": f"{(today - timedelta(days=2)).isoformat()}T09:00:00",
        "owner_user_id": admin_user.id,
    })).json()["id"]
    after = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert after["unread"] == 0, "an item that became true before the visit is not new"

    for task_id in (first, second):
        await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)


# ── Finance ──────────────────────────────────────────────────────────────────

async def test_reading_the_feed_does_not_flip_invoice_status(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The list endpoints persist sent->overdue lazily on read (E7). The bell
    must not: a notification centre that writes to the database every time it is
    opened is a surprise nobody signed up for.

    Reads back through a session of its own — see the note on the digest test
    below for why `fixture_session` is not used from inside a test."""
    from app.models.invoice import Invoice

    umber, _ = tenants
    headers = auth_headers(admin_user)
    past = business_today() - timedelta(days=5)
    person = await client.post("/api/v1/persons", headers=headers,
                               json={"first_name": "Notif", "last_name": "Feed"})
    created = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": umber.id,
        "recipient_person_id": person.json()["id"],
        "issue_date": (past - timedelta(days=20)).isoformat(),
        "due_date": past.isoformat(),
        "line_items": [{"description": "Test", "quantity": 1, "unit_price": 100}],
    })
    assert created.status_code == 201, created.text
    invoice_id = created.json()["id"]
    flip = await client.put(f"/api/v1/invoices/{invoice_id}/status", headers=headers,
                            json={"status": "sent"})
    assert flip.status_code == 200, flip.text

    # Reading the endpoint is the subject of the test — it is what must not
    # write. Membership is checked against the UNCAPPED feed below, because the
    # response is capped at MAX_ITEMS_PER_SOURCE and by the time the whole suite
    # has run there are plenty of older overdue documents ahead of this one.
    # (That is how this test failed in the full run while passing alone.)
    listed = await client.get("/api/v1/notifications", headers=headers)
    assert listed.status_code == 200, listed.text

    async with session_factory() as check:
        perms = await load_permissions(check, admin_user)
        feeds = await build_feed(check, admin_user, perms)
        finance = next(f for f in feeds if f.key == "finance")
        assert any(i.key == f"invoice:{invoice_id}" for i in finance.items)

        row = (await check.exec(select(Invoice).where(Invoice.id == invoice_id))).first()
    assert row.status == "sent", "the feed must not have persisted an overdue flip"


def test_the_display_cap_shortens_the_list_but_not_the_truth():
    """No silent truncation: `items` is cut, `total` is not.

    Found in the browser — eleven overdue supplier invoices filled the whole
    panel and pushed tasks and bookings off it. The cap is why the panel can say
    "5 of 11" instead of stopping without a word, and why the badge (counted on
    the UNCAPPED feeds) does not go quiet while things pile up behind it.
    """
    from app.services.notifications_feed import NotificationItem, SourceFeed

    items = [
        NotificationItem(
            key=f"x:{i}", source="finance", title=f"Item {i}", detail=None,
            url="/finance", since=datetime(2026, 1, 1) + timedelta(days=i),
            severity="info", tenant_id=None, tenant_name=None,
        )
        for i in range(11)
    ]
    feed = SourceFeed("finance", "Finance", "finance", available=True, items=items, total=11)

    [shortened] = capped([feed])
    assert len(shortened.items) == MAX_ITEMS_PER_SOURCE
    assert shortened.total == 11, "the real number survives the cap"
    # Oldest first: what has waited longest is what stays. Keeping the newest
    # would bury a three-week-old overdue invoice under today's arrivals.
    assert [i.key for i in shortened.items] == [f"x:{i}" for i in range(MAX_ITEMS_PER_SOURCE)]


def test_cap_keeps_warnings_first_then_oldest():
    """GS-2 (the operator 2026-10-10): a fresh warning must not sit behind five
    arrivals. Warnings lead, each group stays oldest-first, total survives."""
    from app.services.notifications_feed import NotificationItem, SourceFeed

    def item(i: int, severity: str) -> NotificationItem:
        return NotificationItem(
            key=f"b:{i}", source="bookings", title=f"Item {i}", detail=None,
            url="/rentals", since=datetime(2026, 1, 1) + timedelta(days=i),
            severity=severity, tenant_id=None, tenant_name=None,
        )

    arrivals = [item(i, "info") for i in range(7)]
    warnings = [item(20, "warn"), item(10, "warn")]   # newer than every arrival
    feed = SourceFeed("bookings", "Bookings", "rentals", available=True,
                      items=arrivals + warnings, total=9)

    [shortened] = capped([feed])
    assert [i.key for i in shortened.items] == ["b:10", "b:20", "b:0", "b:1", "b:2"]
    assert shortened.total == 9


# ── Settings ─────────────────────────────────────────────────────────────────

async def test_settings_roundtrip_and_switching_a_source_off(
    client: AsyncClient, admin_user, tenants
):
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["bookings", "tasks"], "digest": "weekly_monday",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["digest"] == "weekly_monday"
    enabled = {s["key"] for s in body["sources"] if s["enabled"]}
    assert enabled == {"tasks", "bookings"}

    feed = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert [s["key"] for s in feed["sources"]] == ["tasks", "bookings"], \
        "a source switched off is absent, not empty — registry order is kept"

    # Back to everything, so the shared session-scoped admin user is unchanged
    # for whatever runs next.
    await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox", "suggestions"],
        "digest": "off",
    })


async def test_unknown_source_and_digest_are_refused(client: AsyncClient, admin_user):
    """`extra='forbid'` covers unknown FIELDS; these are unknown VALUES, which
    is a different mistake and needs its own validator."""
    headers = auth_headers(admin_user)
    bad_source = await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "telepathy"], "digest": "off",
    })
    assert bad_source.status_code == 422

    bad_digest = await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks"], "digest": "hourly",
    })
    assert bad_digest.status_code == 422


async def test_switching_everything_off_is_allowed(client: AsyncClient, admin_user):
    """"No bell, thank you" is a real answer and must survive the round trip.

    Under the FB9-1 storage this is the case that used to need NULL to mean
    something separate: sending `sources: []` now stores EVERY registered key in
    the off-set, which says the same thing without an overloaded NULL."""
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/notifications/settings", headers=headers,
                         json={"sources": [], "digest": "off"})
    assert r.status_code == 200, r.text
    feed = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert feed["sources"] == []
    assert feed["unread"] == 0

    await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox", "suggestions"],
        "digest": "off",
    })


async def test_a_source_added_later_is_on_for_someone_who_already_configured(
    client: AsyncClient, admin_user, monkeypatch
):
    """FB9-1, and this is the whole reason the column was inverted.

    The old storage held what was SELECTED, so a list written before a source
    existed switched that source OFF for its owner — while everyone who had
    never opened the settings got it. The attentive user was punished, and the
    punishment was silence, which is indistinguishable from a quiet week. That
    is exactly what happened to `suggestions` in Session 27.

    Simulated the only honest way: configure the bell against TODAY's registry,
    then add a source that did not exist at that moment and ask again.
    """
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": list(notifications_feed.SOURCES), "digest": "off",
    })
    assert r.status_code == 200, r.text

    future = dict(notifications_feed.SOURCES)
    future["telepathy"] = ("Telepathy", "dashboard")
    monkeypatch.setattr(notifications_feed, "SOURCES", future)

    user = SimpleNamespace(notification_sources_off=[])
    assert "telepathy" in notifications_feed.enabled_sources(user), \
        "a source added after this account configured its bell must default to ON"

    # ...and a source the person genuinely switched off stays off, which is the
    # half that must NOT change. Without this line the test would pass for an
    # implementation that simply ignores the stored value.
    user = SimpleNamespace(notification_sources_off=["finance"])
    enabled = notifications_feed.enabled_sources(user)
    assert "finance" not in enabled
    assert "telepathy" in enabled


def test_never_configured_and_no_opinion_both_mean_everything_on():
    """NULL is only on rows written before the migration; `[]` is what the app
    writes now. Neither may mute anything — the failure mode the migration's
    JSON-`null` guard exists for, pinned one layer up."""
    for stored in (None, []):
        user = SimpleNamespace(notification_sources_off=stored)
        assert notifications_feed.enabled_sources(user) == tuple(notifications_feed.SOURCES)


def test_a_dead_key_in_the_off_set_mutes_nothing():
    """A source REMOVED in a later session leaves a stale key behind. It must be
    inert rather than an error — the harmless direction, same tolerance
    `nav_order` and the widget config have."""
    user = SimpleNamespace(notification_sources_off=["a-source-we-deleted"])
    assert notifications_feed.enabled_sources(user) == tuple(notifications_feed.SOURCES)


# ── Digest ───────────────────────────────────────────────────────────────────

def test_the_digest_survives_the_nightly_shutdown():
    """The bug the operator caught in the boot log, pinned.

    The the production box is off between 22:00 and 08:00. The first cut fired when the
    local hour EQUALLED 7, so on that machine the digest would never have gone
    out at all — and the log line would still have said it was scheduled.

    What is asserted here is the replacement question: not "is it the hour" but
    "is this week's digest still owed", which is true from Monday 08:00 onwards
    and stays true until something is actually sent.
    """
    before = datetime(2026, 8, 3, 7, 59, tzinfo=BUSINESS_TZ)   # Monday, box asleep
    at_wake = datetime(2026, 8, 3, 8, 5, tzinfo=BUSINESS_TZ)   # Monday, box just up
    later = datetime(2026, 8, 3, 15, 0, tzinfo=BUSINESS_TZ)    # Monday afternoon
    tuesday = datetime(2026, 8, 4, 9, 0, tzinfo=BUSINESS_TZ)   # Monday was a blackout

    assert not is_digest_owed(None, before), "not owed before Monday 08:00"
    assert is_digest_owed(None, at_wake), "owed the moment the box is awake"
    assert is_digest_owed(None, later), "still owed later that day — no missed window"
    assert is_digest_owed(None, tuesday), "a blackout on Monday means late, not lost"

    # "Not owed" is decided by the STAMP, never by how late in the week it is.
    # The first version of this test asserted that a Sunday is not owed, which
    # was wrong about the design: with nothing ever sent, that week's Monday is
    # long past and its digest is still outstanding. What ends the obligation is
    # having sent one.
    sunday = datetime(2026, 8, 9, 12, 0, tzinfo=BUSINESS_TZ)
    assert is_digest_owed(None, sunday), "never sent means still outstanding"
    assert not is_digest_owed(digest_anchor(sunday) + timedelta(hours=1), sunday)

    # Once sent, not owed again until the next anchor.
    sent_at = digest_anchor(at_wake) + timedelta(minutes=10)
    assert not is_digest_owed(sent_at, later)
    assert not is_digest_owed(sent_at, tuesday)
    assert is_digest_owed(sent_at, datetime(2026, 8, 10, 8, 5, tzinfo=BUSINESS_TZ))


def test_the_anchor_is_business_time_not_container_time():
    """The separate original reason this is not an APScheduler cron entry: cron
    fires in the container's timezone, which is UTC. Monday 08:00 SAST is Monday
    06:00 UTC, and the anchor has to be stored in the same naive UTC as every
    other timestamp in this codebase."""
    anchor = digest_anchor(datetime(2026, 8, 5, 12, 0, tzinfo=BUSINESS_TZ))  # a Wednesday
    assert anchor == datetime(2026, 8, 3, 6, 0), anchor  # Monday 08:00 SAST
    assert anchor.tzinfo is None, "compared against naive-UTC stored timestamps"


def test_a_quiet_week_produces_no_sections():
    """A source with nothing in it renders no heading.

    ⚠️ This test used to be titled "nothing to say means nothing sent" and stood
    for the rule FB8 reversed (the mail now goes out every Monday regardless —
    see the docstring of `notification_digest`). What it protects is unchanged
    and still needed: `_sections` drops both the empty source and the one the
    reader may not open, so a quiet week renders the empty STATE rather than
    four bare headings with nothing under them.
    """
    from app.services.notifications_feed import SourceFeed

    feeds = [
        SourceFeed("tasks", "Tasks", "dashboard", available=True, items=[]),
        SourceFeed("finance", "Finance", "finance", available=False, items=[]),
    ]
    assert _sections(feeds) == []


# The digest is driven through a session of its OWN, built from
# `session_factory`, never through the session-scoped `fixture_session`. Using
# that one from inside a test is the Session 21 trap: it belongs to the fixture
# loop, and driving it from a test loop produces "got Future attached to a
# different loop" at TEARDOWN — reported against whichever test ran last, which
# is why the first fix attempt here (reordering the file) moved the error
# instead of removing it.
async def test_digest_only_considers_opted_in_users(
    client: AsyncClient, admin_user, tenants, session_factory, monkeypatch
):
    """Off is the default and nobody gets post they did not ask for.

    The send itself is captured rather than performed — see
    `system_email_never_leaves_the_suite` in conftest, and note that this test
    is the reason that guard exists: without it this call went out over a real
    SMTP connection.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)

    await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox", "suggestions"],
        "digest": "off",
    })
    async with session_factory() as digest_session:
        tally = await send_weekly_digests(digest_session)
    assert tally["considered"] == 0, "an opted-out account is never even considered"

    sent: list = []
    from app.services import email as email_service
    monkeypatch.setattr(
        email_service, "send_via", lambda config, to, message: sent.append((to, message))
    )

    # ⚠️ Deliberately the oldest overdue task in the database, and that is not
    # decoration. This assertion reads the RENDERED mail, which is capped at
    # `DIGEST_ITEMS_PER_SOURCE` (8) — and the digest, like the bell, carries
    # every company-visible task, so the invoice and CRM follow-ups other test
    # files leave in Umber compete for those eight slots. With a due date of
    # "today" this task sorted last and fell off the end in a full run while
    # passing alone. Items are sorted oldest-first by `since`, so an ancient due
    # date pins it to the top and the assertion measures the TEMPLATE rather
    # than how busy the shared fixtures happen to be.
    ancient = business_today() - timedelta(days=3650)
    task_id = (await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Notif digest task", "tenant_id": umber.id,
        "due_date": f"{ancient.isoformat()}T09:00:00",
        "owner_user_id": admin_user.id,
    })).json()["id"]

    await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox"],
        "digest": "weekly_monday",
    })
    # `force`, because switching the digest ON stamps "this week is dealt with"
    # so the first mail lands on the NEXT Monday rather than within the hour.
    # Without forcing, this account is legitimately `not_due` and the render
    # path would never be exercised.
    async with session_factory() as digest_session:
        not_forced = await send_weekly_digests(digest_session)
        assert not_forced["not_due"] == 1 and not_forced["sent"] == 0, not_forced
        tally = await send_weekly_digests(digest_session, force=True)
    assert tally["sent"] == 1 and tally["failed"] == 0, tally
    to_address, message = sent[0]
    assert to_address == admin_user.email
    assert message["Subject"] == "Your week at a glance"
    # The parts are base64 transfer-encoded, so the raw string does not contain
    # readable text — decode before looking for the task.
    bodies = "".join(
        part.get_payload(decode=True).decode("utf-8", "replace")
        for part in message.walk()
        if part.get_content_maintype() == "text"
    )
    assert "Notif digest task" in bodies

    await client.delete(f"/api/v1/tasks/{task_id}", headers=headers)
    await client.put("/api/v1/notifications/settings", headers=headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox", "suggestions"],
        "digest": "off",
    })


# ── FB8: the Monday heartbeat ────────────────────────────────────────────────
#
# What these four protect is one decision: silence is indistinguishable from
# failure, so a quiet week still produces a mail. The failure mode they exist to
# catch is a mail that goes out but says nothing useful — the exact outcome that
# would make the noise objection in the docstring come true.


async def test_a_quiet_subscriber_still_gets_a_mail(
    client: AsyncClient, admin_user, tenants, session_factory, monkeypatch
):
    """The heartbeat, and the honest empty state in BOTH bodies.

    The recipient is a fresh account with NO modules, which makes the quiet week
    deterministic rather than dependent on what other tests left in the
    database: every source comes back `available=False`, so there is nothing to
    report no matter how busy the shared fixtures are.

    It also pins the module gate on the lookahead. An account with no modules
    must not receive "Tasks ahead" — the digest is an aggregation surface and
    therefore the easiest place to hand out data the reader may not open.
    """
    umber, _ = tenants
    quiet = await create_user_via_api(
        client, auth_headers(admin_user), umber.id,
        email="fb8-quiet@example.com", name="Quiet Week", full_access=False,
    )
    quiet_headers = await _login_headers(client, quiet["email"])

    sent: list = []
    from app.services import email as email_service
    monkeypatch.setattr(
        email_service, "send_via", lambda config, to, message: sent.append((to, message))
    )

    await client.put("/api/v1/notifications/settings", headers=quiet_headers, json={
        "sources": ["tasks", "bookings", "finance", "staff_inbox"],
        "digest": "weekly_monday",
    })
    async with session_factory() as digest_session:
        tally = await send_weekly_digests(digest_session, force=True)

    assert tally["sent"] >= 1, tally
    assert tally["sent_without_items"] >= 1, (
        "a quiet week must count as SENT-but-empty, not as skipped", tally
    )
    assert "empty" not in tally, (
        "the old key must be gone rather than silently carrying the opposite meaning"
    )

    to_addresses = [to for to, _ in sent]
    assert quiet["email"] in to_addresses, to_addresses
    message = next(m for to, m in sent if to == quiet["email"])
    bodies = [
        part.get_payload(decode=True).decode("utf-8", "replace")
        for part in message.walk()
        if part.get_content_maintype() == "text"
    ]
    assert len(bodies) == 2, "a digest has a plain-text AND an HTML body"
    for body in bodies:
        # The text half is the one that rendered "Hi X, / Your week at a
        # glance: / Open OpenBackoffice" before FB8 — silence in a mail.
        assert NOTHING_AT_ALL in body, body

    # The empty state may not claim anything about sources. This account
    # switched none off and may open none, so a sentence like "we checked all
    # four sources" would be untrue twice over.
    for body in bodies:
        for word in ("Tasks", "Bookings", "Finance", "Staff inbox"):
            assert word not in body.split("Open OpenBackoffice")[0], (
                f"the quiet-week text names the source {word!r}", body
            )


async def test_a_tick_with_nobody_due_still_writes_a_tally(
    client: AsyncClient, admin_user, tenants, session_factory, caplog
):
    """The stumble of 2026-08-10, as a test.

    The job ran at 09:00 SAST, found nothing owed, and wrote no line at all —
    so proving it had run took hours and ended at a timestamp in a column
    nobody can see. The tally is now unconditional, and `not_due` is in it.
    """
    import logging

    umber, _ = tenants
    subscriber = await create_user_via_api(
        client, auth_headers(admin_user), umber.id,
        email="fb8-notdue@example.com", name="Not Due", full_access=False,
    )
    # Switching the digest ON stamps the week as dealt with (23-A), so this
    # account is legitimately not due — which is exactly the state under test.
    await client.put("/api/v1/notifications/settings",
                     headers=await _login_headers(client, subscriber["email"]),
                     json={"sources": ["tasks"], "digest": "weekly_monday"})

    with caplog.at_level(logging.INFO, logger="app.services.notification_digest"):
        async with session_factory() as digest_session:
            tally = await send_weekly_digests(digest_session)

    assert tally["not_due"] >= 1, tally
    assert tally["sent"] == 0, tally
    # `getMessage()` and not a hand-rolled `%`: the record carries a dict as its
    # single argument, and "%s" % {...} is a mapping-format, not a positional
    # one. The first attempt here raised TypeError instead of reading the line.
    lines = [r.getMessage() for r in caplog.records]
    assert any("Weekly digest" in line for line in lines), lines
    assert any("'not_due'" in line for line in lines), (
        "the tally must name the counter that was invisible on 2026-08-10", lines
    )


async def test_the_lookahead_starts_exactly_where_the_feed_stops(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """No task can appear twice in one mail, and none can fall between the two.

    The boundary is the whole design: the feed takes everything up to and
    including today, the lookahead everything strictly after. Deduplicating
    afterwards would be a second rule, and two rules for one boundary is how a
    task ends up in both lists or in neither.
    """
    from app.services.notifications_feed import build_lookahead

    umber, _ = tenants
    headers = auth_headers(admin_user)
    today = business_today()
    titles = {
        "today": "FB8 boundary due today",
        "tomorrow": "FB8 boundary due tomorrow",
    }
    for key, offset in (("today", 0), ("tomorrow", 1)):
        r = await client.post("/api/v1/tasks", headers=headers, json={
            "title": titles[key], "tenant_id": umber.id,
            "due_date": f"{(today + timedelta(days=offset)).isoformat()}T09:00:00",
            "owner_user_id": admin_user.id,
        })
        assert r.status_code == 201, r.text

    async with session_factory() as s:
        user = (await s.exec(select(User).where(User.id == admin_user.id))).one()
        perms = await load_permissions(s, user)
        feed_titles = [
            i.title for f in await build_feed(s, user, perms) for i in f.items
        ]
        ahead_titles = [
            i.title for f in await build_lookahead(s, user, perms) for i in f.items
        ]

    assert titles["today"] in feed_titles, feed_titles
    assert titles["today"] not in ahead_titles, (
        "a task due today belongs to the week, not to the lookahead", ahead_titles
    )
    assert titles["tomorrow"] not in feed_titles, (
        "a task that is not due yet must not read as due", feed_titles
    )
    assert not set(feed_titles) & set(ahead_titles), (
        "the two lists must not overlap at all",
        set(feed_titles) & set(ahead_titles),
    )
