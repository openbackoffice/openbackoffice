"""
Session 9 — guest-communication automation: schedule windows (D31), template
override resolution (D30), placeholder rendering + save-time validation,
per-booking activation rules, the hourly runner's send/skip/retry semantics,
the mandatory negative ("off NEVER sends"), the configurable team signature
(D33) and cross-tenant visibility (rentals-style module class 5).

No SMTP server: delivery is monkeypatched at mail_smtp._deliver (the single
blocking touchpoint). The runner is driven through process_with_session with
a frozen local "now".

Isolation strategy: every runner test uses its own far-future stay month, so
the runner's horizon filter (check_out >= today−6) keeps other tests'
bookings invisible at each test's frozen now — assertions can stay exact.
"""
import smtplib
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers
from tests.test_properties import make_property
from app.models.booking import Booking
from app.models.guest_message import GUEST_TOUCHPOINTS, GuestMessageSend
from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.models.property import Property
from app.models.tenant import Tenant
from app.services import guest_automation, mail_smtp
from app.services.guest_automation import (
    TouchpointWindow,
    process_with_session,
    render_placeholders,
    touchpoint_schedule,
    unknown_placeholders,
    window_state,
)
from app.services.mail_accounts import MailAccount

#: the bot's zone, which every test runs on (conftest `regional_as_the bot`).
#: Until NI-2 b2 this was the module constant `guest_automation.SEND_TZ`.
SEND_TZ = ZoneInfo("Africa/Johannesburg")

FARM_ACCOUNT = MailAccount(
    key="fern42", tenant_name="fern42",
    address="info@fern42.example", display_name="Fern42",
    imap_host="imap.test", imap_port=993,
    imap_user="info@fern42.example", imap_password="x",
    smtp_host="smtp.test", smtp_port=465,
    smtp_user="info@fern42.example", smtp_password="x",
)

# A PERSONAL mailbox sitting on the same company — the automation must never
# reach for it (Session 18): a guest gets mail from info@, not from whichever
# colleague happens to have registered a private address on that tenant.
PERSONAL_ACCOUNT = MailAccount(
    key="u9-fern42", tenant_name="fern42",
    address="rupert@fern42.example", display_name="Rupert",
    imap_host="imap.test", imap_port=993,
    imap_user="rupert@fern42.example", imap_password="x",
    smtp_host="smtp.test", smtp_port=465,
    smtp_user="rupert@fern42.example", smtp_password="x",
    scope="personal", owner_user_id=9,
)


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (conftest pattern)."""
    async with session_factory() as s:
        yield s


@pytest.fixture
def smtp_capture(monkeypatch):
    sent: list = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: sent.append(msg))
    return sent


@pytest.fixture
def farm_account(monkeypatch):
    """Route account resolution to the fake Fern42 account regardless of the
    property's tenant badge."""
    async def _company_account(session, tenant_id):  # noqa: ARG001
        return FARM_ACCOUNT

    monkeypatch.setattr(guest_automation, "get_company_account_for_tenant", _company_account)
    return FARM_ACCOUNT


def _now(d: date, hour: int = 10) -> datetime:
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=SEND_TZ)


def _iso(d: date) -> str:
    return d.isoformat()


async def make_guest_booking(
    client: AsyncClient, headers: dict, property_id: int, *,
    start: date, nights: int = 7, email: str, name: str = "Anna Guest", **overrides,
) -> dict:
    payload = {
        "property_id": property_id,
        "check_in": _iso(start),
        "check_out": _iso(start + timedelta(days=nights)),
        "guest_email": email,
        "guest_name": name,
    }
    payload.update(overrides)
    r = await client.post("/api/v1/bookings", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def seed_global_templates(client: AsyncClient, headers: dict) -> None:
    """Global defaults for three touchpoints — during_stay is deliberately
    left unseeded (test_runner_no_template_fails_visibly depends on that)."""
    for tp in ("before_7d", "before_1d", "after_3d"):
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": None,
            "touchpoint": tp,
            "subject": f"[{tp}] {{{{property_name}}}} — hello {{{{guest_first_name}}}}",
            "body_html": (
                "<p>Dear {{guest_name}}, your stay at {{property_name}} runs "
                "{{check_in}} to {{check_out}} ({{nights}} nights).</p>"
            ),
        })
        assert r.status_code == 200, r.text


async def sends_for(db, booking_id: int) -> dict[str, GuestMessageSend]:
    result = await db.exec(
        select(GuestMessageSend).where(GuestMessageSend.booking_id == booking_id)
    )
    return {row.touchpoint: row for row in result.all()}


# ── Schedule (pure) ──────────────────────────────────────────────


def test_schedule_windows_seven_nights():
    s = touchpoint_schedule(date(2026, 12, 4), date(2026, 12, 11))
    assert s["before_7d"].due == date(2026, 11, 27)
    assert s["before_7d"].last_valid == date(2026, 11, 30)   # check_in − 4
    assert s["before_1d"].due == date(2026, 12, 3)
    assert s["before_1d"].last_valid == date(2026, 12, 4)    # check-in day itself
    assert s["during_stay"].due == date(2026, 12, 7)         # check_in + 7//2
    assert s["during_stay"].last_valid == date(2026, 12, 9)
    assert s["after_3d"].due == date(2026, 12, 14)
    assert s["after_3d"].last_valid == date(2026, 12, 16)


def test_schedule_short_stay_drops_during_stay():
    # D31: under 3 nights the mid-stay mail does not exist at all.
    assert "during_stay" not in touchpoint_schedule(date(2026, 12, 4), date(2026, 12, 6))
    three = touchpoint_schedule(date(2026, 12, 4), date(2026, 12, 7))
    assert three["during_stay"].due == date(2026, 12, 5)
    # Window never reaches past the last occupied night.
    assert three["during_stay"].last_valid == date(2026, 12, 6)


def test_window_state_pending_due_missed():
    w = TouchpointWindow("before_7d", date(2026, 12, 1), date(2026, 12, 4))
    assert window_state(w, _now(date(2026, 11, 30))) == "pending"
    assert window_state(w, _now(date(2026, 12, 1), hour=8)) == "pending"  # before 09:00
    assert window_state(w, _now(date(2026, 12, 1), hour=9)) == "due"
    assert window_state(w, _now(date(2026, 12, 4), hour=23)) == "due"     # last valid day
    assert window_state(w, _now(date(2026, 12, 5), hour=0)) == "missed"


# ── Placeholders ─────────────────────────────────────────────────


def test_placeholder_rendering_and_escaping():
    values = {"guest_name": 'Bob <script>alert("x")</script>', "nights": "4"}
    body = render_placeholders(
        "<p>Hi {{guest_name}}, {{ nights }} nights.</p>", values, escape_html=True
    )
    assert "<script>" not in body
    assert "Bob &lt;script&gt;" in body
    assert "4 nights" in body
    subject = render_placeholders("Hi {{guest_name}}", values, escape_html=False)
    assert subject == 'Hi Bob <script>alert("x")</script>'  # headers are plain text


def test_unknown_placeholders_detected():
    assert unknown_placeholders("Hi {{gest_name}}", "ok {{guest_name}}") == ["gest_name"]
    assert unknown_placeholders("no placeholders") == []


def test_first_name_prefers_crm_person_over_token_guess():
    """Bookings carry ONE free-text guest_name (no first/last split, the operator
    2026-07-24): with a linked CRM person her real first_name wins; without
    one the first token of guest_name is the fallback."""
    from datetime import date as d

    from app.models.booking import Booking as B
    from app.models.person import Person
    from app.models.property import Property as P

    booking = B(property_id=1, check_in=d(2031, 1, 10), check_out=d(2031, 1, 14),
                guest_name="Dr. Anna Smith", guest_email="a@example.com")
    prop = P(tenant_id=1, name="X House")

    fallback = guest_automation.placeholder_values(booking, prop)
    assert fallback["guest_first_name"] == "Dr."  # token guess, best effort

    person = Person(first_name="Anna", last_name="Smith")
    with_crm = guest_automation.placeholder_values(booking, prop, person)
    assert with_crm["guest_first_name"] == "Anna"
    assert with_crm["guest_name"] == "Dr. Anna Smith"  # booking field stays authoritative


# ── Templates API (D30) ──────────────────────────────────────────


async def test_template_upsert_override_resolution_and_delete(
    client: AsyncClient, admin_user, db
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Template Resolution House")
    await seed_global_templates(client, headers)

    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"],
        "touchpoint": "before_7d",
        "subject": "Override for {{property_name}}",
        "body_html": "<p>Property-specific arrival info.</p>",
    })
    assert r.status_code == 200
    override_id = r.json()["id"]
    assert r.json()["property_name"] == "Template Resolution House"

    resolved = await guest_automation.resolve_template(db, prop["id"], "before_7d")
    assert resolved is not None and resolved.property_id == prop["id"]

    # Upsert: saving the same slot again updates, never duplicates.
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"],
        "touchpoint": "before_7d",
        "subject": "Override v2",
        "body_html": "<p>Updated.</p>",
    })
    assert r.status_code == 200 and r.json()["id"] == override_id

    r = await client.get("/api/v1/guest-templates", headers=headers)
    rows = [t for t in r.json()["templates"]
            if t["property_id"] == prop["id"] and t["touchpoint"] == "before_7d"]
    assert len(rows) == 1 and rows[0]["subject"] == "Override v2"
    assert r.json()["placeholders"] == guest_automation.KNOWN_PLACEHOLDERS

    r = await client.delete(f"/api/v1/guest-templates/{override_id}", headers=headers)
    assert r.status_code == 204
    resolved = await guest_automation.resolve_template(db, prop["id"], "before_7d")
    assert resolved is not None and resolved.property_id is None  # back to global


async def test_template_unknown_placeholder_rejected(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": None,
        "touchpoint": "before_1d",
        "subject": "Hi {{gest_name}}",
        "body_html": "<p>x</p>",
    })
    assert r.status_code == 422
    assert "gest_name" in r.json()["detail"]


# ── Activation rules ─────────────────────────────────────────────


async def test_activation_requires_guest_email_and_name(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Activation Rules House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"],
        "check_in": "2032-01-10", "check_out": "2032-01-14",
    })
    booking = r.json()

    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 422 and "guest email" in r.json()["detail"]

    await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                     json={"guest_email": "rules@example.com"})
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 422 and "guest name" in r.json()["detail"]

    await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                     json={"guest_name": "Ruth Rules"})
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 200 and r.json()["mode"] == "full_series"

    # Cleanup: deactivate so this far-future booking never haunts the runner.
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=headers, json={"mode": "off"})


async def test_activation_rejected_on_blocked_booking(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Blocked Activation House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "status": "blocked",
        "check_in": "2032-02-10", "check_out": "2032-02-14",
    })
    booking = r.json()
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 422 and "blocked" in r.json()["detail"]


async def test_custom_mode_validation(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Custom Mode House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2032, 3, 10),
        email="custom@example.com", name="Carl Custom",
    )
    url = f"/api/v1/bookings/{booking['id']}/automation"

    r = await client.patch(url, headers=headers, json={"mode": "custom", "touchpoints": []})
    assert r.status_code == 422

    r = await client.patch(url, headers=headers,
                           json={"mode": "custom", "touchpoints": ["banana"]})
    assert r.status_code == 422

    r = await client.patch(url, headers=headers,
                           json={"mode": "custom", "touchpoints": ["after_3d", "before_1d"]})
    assert r.status_code == 200
    # Stored in canonical order, echoed by the status response.
    assert r.json()["touchpoints_selected"] == ["before_1d", "after_3d"]
    by_tp = {t["touchpoint"]: t for t in r.json()["touchpoints"]}
    assert by_tp["before_1d"]["enabled"] and by_tp["after_3d"]["enabled"]
    assert not by_tp["before_7d"]["enabled"] and by_tp["before_7d"]["state"] == "off"

    await client.patch(url, headers=headers, json={"mode": "off"})


async def test_status_marks_during_stay_inapplicable_on_short_stay(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Short Stay House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2032, 4, 10), nights=2,
        email="short@example.com", name="Sam Short",
    )
    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation",
                         headers=auth_headers(admin_user))
    by_tp = {t["touchpoint"]: t for t in r.json()["touchpoints"]}
    assert by_tp["during_stay"]["applicable"] is False
    assert by_tp["during_stay"]["due_date"] is None
    assert by_tp["before_7d"]["applicable"] is True


# ── Runner ───────────────────────────────────────────────────────


async def test_runner_never_sends_for_off_mode(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    """THE mandatory negative: automation_mode 'off' (the default) never mails
    anyone, even with guest data present, templates configured and the
    touchpoint squarely due."""
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Off Mode House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 8, 10),
        email="off-mode@example.com", name="Olga Off",
    )
    assert booking["id"]

    report = await process_with_session(db, _now(date(2031, 8, 3)))  # before_7d due
    assert await sends_for(db, booking["id"]) == {}
    assert all("off-mode@example.com" not in str(m["To"]) for m in smtp_capture)
    assert report["sent"] == 0 and report["failed"] == 0


async def test_runner_sends_due_touchpoint_with_team_signature(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Send Flow House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 3, 10),
        email="send-flow@example.com", name="Sven Sender",
    )
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 200

    report = await process_with_session(db, _now(date(2031, 3, 3)))  # before_7d due
    assert report["sent"] == 1

    rows = await sends_for(db, booking["id"])
    assert set(rows) == {"before_7d"}
    row = rows["before_7d"]
    assert row.status == "sent" and row.mail_id is not None and row.error is None
    assert row.due_date == date(2031, 3, 3)

    assert len(smtp_capture) == 1
    msg = smtp_capture[0]
    assert msg["To"] == "send-flow@example.com"
    assert msg["Subject"] == "[before_7d] Send Flow House — hello Sven"
    html = msg.get_body(("html",)).get_content()
    assert "Dear Sven Sender" in html
    assert "Mon, 10 Mar 2031 to Mon, 17 Mar 2031 (7 nights)" in html
    assert "The Fern42 Team" in html  # D33 default team signature, no person

    # The Sent record is a system send: no user attached.
    mail = await db.get(Mail, row.mail_id)
    assert mail is not None and mail.sent_by_user_id is None
    assert mail.imap_folder == "Sent"

    # Status endpoint reflects it.
    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    by_tp = {t["touchpoint"]: t for t in r.json()["touchpoints"]}
    assert by_tp["before_7d"]["state"] == "sent"
    assert by_tp["before_7d"]["mail_id"] == row.mail_id
    assert by_tp["before_1d"]["state"] == "scheduled"

    # Idempotency: the same hour again — nothing new.
    report = await process_with_session(db, _now(date(2031, 3, 3), hour=11))
    assert report["sent"] == 0
    assert len(smtp_capture) == 1


async def test_runner_skips_missed_window_never_backsends(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    """Scope-sync guarantee: activating 3 days before arrival must NOT fire
    the 'one week to go' mail after the fact."""
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Late Activation House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 4, 10),
        email="late@example.com", name="Lena Late",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=headers, json={"mode": "full_series"})

    # now = check_in − 3: before_7d window [Apr 3 .. Apr 6] already closed.
    report = await process_with_session(db, _now(date(2031, 4, 7)))
    rows = await sends_for(db, booking["id"])
    assert rows["before_7d"].status == "skipped"
    assert "window missed" in rows["before_7d"].error.lower()
    assert "before_1d" not in rows  # still pending, no row yet
    assert len(smtp_capture) == 0
    assert report["skipped"] == 1 and report["sent"] == 0

    # …and the skip is terminal: the next run does not resurrect it.
    await process_with_session(db, _now(date(2031, 4, 7), hour=11))
    assert len(smtp_capture) == 0


async def test_runner_custom_subset_only_sends_chosen(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Subset House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 5, 10), nights=4,
        email="subset@example.com", name="Nadia Narrow",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation", headers=headers,
                       json={"mode": "custom", "touchpoints": ["after_3d"]})

    # before_7d due — but not chosen: nothing at all (not even a skip row).
    await process_with_session(db, _now(date(2031, 5, 3)))
    assert await sends_for(db, booking["id"]) == {}
    assert len(smtp_capture) == 0

    # after_3d due (check_out May 14 + 3): exactly one send.
    await process_with_session(db, _now(date(2031, 5, 17)))
    rows = await sends_for(db, booking["id"])
    assert set(rows) == {"after_3d"} and rows["after_3d"].status == "sent"
    assert len(smtp_capture) == 1


async def test_runner_ignores_cancelled_booking(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Cancelled House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 6, 10),
        email="cancelled@example.com", name="Carla Cancel",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=headers, json={"mode": "full_series"})
    r = await client.post(f"/api/v1/bookings/{booking['id']}/cancel", headers=headers)
    assert r.status_code == 200

    report = await process_with_session(db, _now(date(2031, 6, 3)))
    assert await sends_for(db, booking["id"]) == {}
    assert len(smtp_capture) == 0
    assert report["sent"] == 0


async def test_runner_failed_send_retries_on_next_run(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account, monkeypatch
):
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Retry House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 7, 10),
        email="retry@example.com", name="Rita Retry",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=headers, json={"mode": "full_series"})

    def broken(account, msg):
        raise RuntimeError("SMTP down for maintenance")

    monkeypatch.setattr(mail_smtp, "_deliver", broken)
    report = await process_with_session(db, _now(date(2031, 7, 3)))
    rows = await sends_for(db, booking["id"])
    failed = rows["before_7d"]
    assert failed.status == "failed" and "SMTP down" in failed.error
    assert report["failed"] == 1

    # Next hourly run, SMTP back: the SAME row flips to sent.
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: smtp_capture.append(msg))
    report = await process_with_session(db, _now(date(2031, 7, 3), hour=11))
    rows = await sends_for(db, booking["id"])
    assert rows["before_7d"].id == failed.id
    assert rows["before_7d"].status == "sent" and rows["before_7d"].error is None
    assert len(smtp_capture) == 1 and report["sent"] == 1


async def test_runner_no_template_fails_visibly_then_recovers(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    """during_stay has no global template (deliberate seed gap): the runner
    records a visible failure, retries hourly, and succeeds once the template
    exists — never a silent skip."""
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="No Template House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 9, 10), nights=6,
        email="no-template@example.com", name="Nora Notemplate",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation", headers=headers,
                       json={"mode": "custom", "touchpoints": ["during_stay"]})

    # during_stay due = Sep 13 (check_in + 3).
    await process_with_session(db, _now(date(2031, 9, 13)))
    rows = await sends_for(db, booking["id"])
    assert rows["during_stay"].status == "failed"
    assert "No template configured" in rows["during_stay"].error
    assert len(smtp_capture) == 0

    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": None, "touchpoint": "during_stay",
        "subject": "How is your stay at {{property_name}}?",
        "body_html": "<p>Hi {{guest_first_name}}, all good?</p>",
    })
    assert r.status_code == 200
    template_id = r.json()["id"]

    await process_with_session(db, _now(date(2031, 9, 13), hour=11))
    rows = await sends_for(db, booking["id"])
    assert rows["during_stay"].status == "sent"
    assert len(smtp_capture) == 1
    assert smtp_capture[0]["Subject"] == "How is your stay at No Template House?"

    # Remove the global during_stay template again — later tests rely on the gap.
    await client.delete(f"/api/v1/guest-templates/{template_id}", headers=headers)


async def test_team_signature_is_configurable_with_image(
    client: AsyncClient, admin_user, tenants, db, smtp_capture, farm_account
):
    """D33: custom team signature HTML + image URL (the future WhatsApp QR
    slot) from tenants.settings replaces the default block."""
    headers = auth_headers(admin_user)
    await seed_global_templates(client, headers)
    prop = await make_property(client, headers, name="Signature House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2031, 10, 10),
        email="signature@example.com", name="Sig Nature",
    )
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=headers, json={"mode": "full_series"})

    # The property carries the admin's default tenant badge — configure THAT
    # tenant's signature via the settings JSON.
    prop_row = await db.get(Property, prop["id"])
    tenant = await db.get(Tenant, prop_row.tenant_id)
    original = dict(tenant.settings or {})
    tenant.settings = {**original, "guest_signature": {
        "html": "<strong>Warm greetings from the whole crew</strong>",
        "image_url": "https://fern42.example/wa-qr.png",
    }}
    db.add(tenant)
    await db.commit()
    try:
        await process_with_session(db, _now(date(2031, 10, 3)))
        assert len(smtp_capture) == 1
        html = smtp_capture[0].get_body(("html",)).get_content()
        assert "Warm greetings from the whole crew" in html
        assert 'src="https://fern42.example/wa-qr.png"' in html
        assert "The Fern42 Team" not in html  # custom replaces the default
    finally:
        tenant.settings = original
        db.add(tenant)
        await db.commit()


async def test_run_endpoint_and_cross_tenant_visibility(
    client: AsyncClient, admin_user, fern42_user, monkeypatch
):
    """Module class 5 (rentals style): the OTHER company's user reads and
    edits templates and per-booking automation, and may trigger the runner."""
    admin_headers = auth_headers(admin_user)      # default tenant: Umber
    farm_headers = auth_headers(fern42_user)      # default tenant: Fern42

    prop = await make_property(client, admin_headers, name="Cross Tenant Comm House")
    booking = await make_guest_booking(
        client, admin_headers, prop["id"], start=date(2032, 6, 10),
        email="cross@example.com", name="Chris Cross",
    )

    # Fern42 user activates the Umber-badged booking's series…
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=farm_headers, json={"mode": "full_series"})
    assert r.status_code == 200
    # …reads its status…
    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation",
                         headers=farm_headers)
    assert r.status_code == 200 and r.json()["mode"] == "full_series"
    # …and maintains templates.
    r = await client.put("/api/v1/guest-templates", headers=farm_headers, json={
        "property_id": prop["id"], "touchpoint": "before_1d",
        "subject": "See you tomorrow at {{property_name}}!",
        "body_html": "<p>Bags packed, {{guest_first_name}}?</p>",
    })
    assert r.status_code == 200
    override_id = r.json()["id"]

    # Manual runner trigger (far-future booking: nothing is due — the point
    # here is the endpoint contract, the send paths are covered above).
    r = await client.post("/api/v1/guest-automation/run", headers=farm_headers)
    assert r.status_code == 200
    body = r.json()
    assert {"bookings_checked", "sent", "failed", "skipped"} <= set(body)

    # Preview renders with the booking's real values for either user.
    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/before_1d",
        headers=farm_headers,
    )
    assert r.status_code == 200
    assert r.json()["subject"] == "See you tomorrow at Cross Tenant Comm House!"
    assert "Bags packed, Chris?" in r.json()["body_html"]
    assert r.json()["template_source"] == "property"

    await client.delete(f"/api/v1/guest-templates/{override_id}", headers=admin_headers)
    await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                       headers=admin_headers, json={"mode": "off"})


# ── Delete cascades (S5 flush lesson: no ORM topology, children first) ──


async def test_booking_hard_delete_removes_send_log(
    client: AsyncClient, admin_user, db
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Delete Cascade House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2032, 8, 10),
        email="cascade@example.com", name="Del Cascade",
    )
    db.add(GuestMessageSend(
        booking_id=booking["id"], touchpoint="before_7d",
        status="skipped", due_date=date(2032, 8, 3),
    ))
    await db.commit()

    r = await client.delete(f"/api/v1/bookings/{booking['id']}", headers=headers)
    assert r.status_code in (200, 204), r.text
    assert await sends_for(db, booking["id"]) == {}


async def test_property_hard_delete_removes_template_overrides(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Override Cascade House")
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "after_3d",
        "subject": "Thanks from {{property_name}}",
        "body_html": "<p>Bye {{guest_first_name}}!</p>",
    })
    assert r.status_code == 200

    r = await client.delete(f"/api/v1/properties/{prop['id']}", headers=headers)
    assert r.status_code in (200, 204), r.text

    r = await client.get("/api/v1/guest-templates", headers=headers)
    assert all(t["property_id"] != prop["id"] for t in r.json()["templates"])


# ── Session 21: the brand-leak fallback, and the manual touchpoint ──


async def test_fallback_never_borrows_the_other_companys_mailbox(
    client: AsyncClient, admin_user, db, smtp_capture, monkeypatch
):
    """The regression this round was opened for.

    `account_for_tenant_id` used to fall back to "the only configured mailbox"
    whenever the property's own company had none. That was correct in Session 9,
    when exactly one existed. With two company mailboxes it became a BRAND LEAK:
    a Fern42 guest would receive their arrival mail from info@umberworks.example —
    no error, no `failed` row, just the wrong letterhead.

    The set-up is the exact shape of the bug: TWO companies exist, the property's
    company has no usable mailbox, and another company's mailbox is configured
    and perfectly sendable. Nothing may go out, and the send log must say so.
    """
    umber_account = MailAccount(
        key="umber", tenant_name="umber_works",
        address="info@umberworks.example", display_name="Umber Works",
        imap_host="imap.test", imap_port=993,
        imap_user="info@umberworks.example", imap_password="x",
        smtp_host="smtp.test", smtp_port=465,
        smtp_user="info@umberworks.example", smtp_password="x",
    )

    async def _no_account_for_this_company(session, tenant_id):  # noqa: ARG001
        return None

    async def _all_accounts(session):  # noqa: ARG001
        return (umber_account,)

    monkeypatch.setattr(
        guest_automation, "get_company_account_for_tenant", _no_account_for_this_company
    )
    monkeypatch.setattr(guest_automation, "get_mail_accounts", _all_accounts)

    # Guard the premise rather than assume it: the fallback is gated on the
    # number of COMPANIES, so this test only means anything with more than one.
    tenant_count = len((await db.exec(select(Tenant.id))).all())
    assert tenant_count > 1, "fixture must provide both companies"

    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Brand Leak House")
    tenant_id = (await db.get(Property, prop["id"])).tenant_id
    assert await guest_automation.account_for_tenant_id(db, tenant_id) is None

    # And end to end: the runner records a failure instead of sending.
    await seed_global_templates(client, headers)
    start = date(2033, 3, 10)
    booking = await make_guest_booking(
        client, headers, prop["id"], start=start,
        email="leak@example.com", name="Lea Kproof",
    )
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 200

    report = await process_with_session(db, _now(start - timedelta(days=7)))
    assert report["sent"] == 0
    assert smtp_capture == []
    rows = await sends_for(db, booking["id"])
    assert rows["before_7d"].status == "failed"
    assert "company" in (rows["before_7d"].error or "").lower()


async def test_on_booking_is_manual_and_absent_from_the_schedule():
    """A manual touchpoint has no window — that is what makes it manual."""
    schedule = touchpoint_schedule(date(2033, 5, 1), date(2033, 5, 8))
    assert "on_booking" not in schedule
    # …and the scheduled set now ends with the review nudge, a clear week after
    # the thank-you so the two never arrive together.
    assert schedule["review_7d"].due == date(2033, 5, 15)
    assert schedule["after_3d"].due == date(2033, 5, 11)


async def test_runner_never_sends_the_manual_touchpoint(
    client: AsyncClient, admin_user, db, farm_account, smtp_capture
):
    """Even on full_series, and on every day of the stay: nothing that only a
    person can trigger may go out on a timer."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Manual Only House")
    start = date(2033, 6, 10)
    booking = await make_guest_booking(
        client, headers, prop["id"], start=start,
        email="manual@example.com", name="Manny Ual",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed: {{property_name}}",
        "body_html": "<p>Booklet: {{booklet_url}}</p>",
    })
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 200

    for day in (start - timedelta(days=30), start, start + timedelta(days=7)):
        await process_with_session(db, _now(day))
    assert "on_booking" not in await sends_for(db, booking["id"])


async def test_manual_send_delivers_and_refuses_a_silent_resend(
    client: AsyncClient, admin_user, db, farm_account, smtp_capture
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Booklet House")
    # The booklet link is a property field so {{booklet_url}} can resolve.
    r = await client.put(f"/api/v1/properties/{prop['id']}", headers=headers, json={
        "guest_booklet_url": "https://example.com/booklet",
    })
    assert r.status_code == 200, r.text
    assert r.json()["guest_booklet_url"] == "https://example.com/booklet"

    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 7, 10),
        email="booklet@example.com", name="Bo Oklet",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Your stay at {{property_name}} is confirmed",
        "body_html": '<p>Booklet: <a href="{{booklet_url}}">{{booklet_url}}</a></p>',
    })

    # Automation stays OFF throughout: the manual mail is independent of the
    # series, which is the point of it existing.
    url = f"/api/v1/bookings/{booking['id']}/automation/send/on_booking"
    r = await client.post(url, headers=headers, json={"confirm_resend": False})
    assert r.status_code == 200, r.text
    assert len(smtp_capture) == 1
    assert "Booklet House" in str(smtp_capture[0])

    rows = await sends_for(db, booking["id"])
    assert rows["on_booking"].status == "sent"
    row = next(t for t in r.json()["touchpoints"] if t["touchpoint"] == "on_booking")
    assert row["manual"] is True and row["state"] == "sent"

    # A second press without confirmation is refused, and sends nothing.
    r = await client.post(url, headers=headers, json={"confirm_resend": False})
    assert r.status_code == 409
    assert len(smtp_capture) == 1

    # With confirmation it goes again — deliberate, not accidental.
    r = await client.post(url, headers=headers, json={"confirm_resend": True})
    assert r.status_code == 200
    assert len(smtp_capture) == 2


async def test_guest_mail_reaches_the_crm_person_after_an_address_change(
    client: AsyncClient, admin_user, db, farm_account, smtp_capture
):
    """Paul Hasel, 2026-10-11: the booking address was corrected after the CRM
    person existed, the confirmation went to the new address, and the contact
    page showed nothing, because the address matcher only knew the old one.
    The booking names its guest, so the mail is linked by the booking."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Address Change House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 8, 10),
        email="paul.old@example.com", name="Paul Changed",
    )
    person_id = booking["crm_person_id"]
    # Both slots taken, so the corrected address stays on the booking only:
    # the case the address matcher can never solve on its own.
    r = await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={
        "secondary_email": "paul.work@example.com",
    })
    assert r.status_code == 200, r.text
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers, json={
        "guest_email": "paul.new@example.com",
    })
    assert r.status_code == 200, r.text

    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Your stay at {{property_name}} is confirmed",
        "body_html": "<p>See you soon.</p>",
    })
    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/on_booking",
        headers=headers, json={"confirm_resend": False},
    )
    assert r.status_code == 200, r.text
    assert len(smtp_capture) == 1

    # What the contact page asks for: Sent mails linked to this person.
    r = await client.get("/api/v1/mail/inbox", headers=headers, params={
        "folder": "Sent", "contact_person_id": person_id,
    })
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [m["to_addrs"] for m in items] == [["paul.new@example.com"]]

    # Exactly one link, even though a later address match could add another.
    row = (await sends_for(db, booking["id"]))["on_booking"]
    links = (await db.exec(
        select(MailContactLink).where(MailContactLink.mail_id == row.mail_id)
    )).all()
    assert [(l.person_id, l.match_type) for l in links] == [(person_id, "booking")]


async def test_manual_send_rejects_scheduled_touchpoints_and_missing_address(
    client: AsyncClient, admin_user, farm_account, smtp_capture
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Manual Guard House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 8, 10),
        email="guard@example.com", name="Gu Ard",
    )
    # A scheduled touchpoint may not be hand-driven: the runner owns that row,
    # and a `sent` it did not write would close a window it still needs.
    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/before_7d",
        headers=headers, json={},
    )
    assert r.status_code == 422

    # No address, nothing to send to.
    await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                     json={"guest_email": None})
    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/on_booking",
        headers=headers, json={},
    )
    assert r.status_code == 422
    assert smtp_capture == []


async def test_a_name_in_the_address_field_never_reaches_the_mail_server(
    client: AsyncClient, admin_user, db, farm_account, smtp_capture
):
    """A booking on the bot (2026-10-11) carried "Fay" as its guest email. The
    send button tried anyway, the server refused, and the 502 that said so was
    swapped by Cloudflare for its own page. A stored bad address (saved before
    the shape check on bookings) is now refused before any connection."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Bad Address House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 9, 10),
        email="fay@example.com", name="Ann Fay",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed", "body_html": "<p>Hi</p>",
    })
    # The legacy state: written past the API, as it was before the check.
    row = await db.get(Booking, booking["id"])
    row.guest_email = "Fay"
    db.add(row)
    await db.commit()

    url = f"/api/v1/bookings/{booking['id']}/automation/send/on_booking"
    r = await client.post(url, headers=headers, json={})
    assert r.status_code == 422
    assert '"Fay" is not an email address' in r.json()["detail"]
    assert smtp_capture == []
    assert "on_booking" not in await sends_for(db, booking["id"])

    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 422
    assert '"Fay"' in r.json()["detail"]


async def test_a_refused_recipient_answers_422_with_the_servers_words(
    client: AsyncClient, admin_user, db, farm_account, monkeypatch
):
    """An address of the right shape can still be refused (unknown mailbox).
    That is the booking's data, not an outage: 422, which the tunnel passes
    through, instead of a 502 that Cloudflare replaces with its own page."""
    def _refuse(account, msg):  # noqa: ARG001
        raise smtplib.SMTPRecipientsRefused(
            {"nobody@example.com": (550, b"5.1.1 mailbox unavailable")}
        )
    monkeypatch.setattr(mail_smtp, "_deliver", _refuse)

    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Refused House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 10, 10),
        email="nobody@example.com", name="No Body",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed", "body_html": "<p>Hi</p>",
    })
    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/on_booking",
        headers=headers, json={},
    )
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert "refused the guest address \"nobody@example.com\"" in detail
    assert "mailbox unavailable" in detail
    assert (await sends_for(db, booking["id"]))["on_booking"].status == "failed"


async def test_status_warns_about_placeholders_that_would_render_empty(
    client: AsyncClient, admin_user, farm_account
):
    """A template can be VALID and still incomplete for one booking.

    The browser found it: the seeded confirmation says "our guest booklet has
    everything: {{booklet_url}}", and on a property without a booklet link that
    sentence ends in a colon and stops. Every placeholder is spelled correctly,
    so save-time validation has nothing to object to — only the booking knows.
    """
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="No Booklet House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 11, 10),
        email="empty@example.com", name="Emma Ty",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed: {{property_name}}",
        "body_html": "<p>Booklet: {{booklet_url}} — map: {{google_maps_url}}</p>",
    })

    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    row = next(t for t in r.json()["touchpoints"] if t["touchpoint"] == "on_booking")
    assert row["empty_placeholders"] == ["booklet_url", "google_maps_url"]

    # Fill the booklet in and the warning narrows to what is still missing —
    # it tracks the booking, not the template.
    await client.put(f"/api/v1/properties/{prop['id']}", headers=headers,
                     json={"guest_booklet_url": "https://example.com/guide"})
    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    row = next(t for t in r.json()["touchpoints"] if t["touchpoint"] == "on_booking")
    assert row["empty_placeholders"] == ["google_maps_url"]

    # A placeholder the template does not use is never reported, however empty.
    assert "guests_count" not in row["empty_placeholders"]


async def test_suggested_templates_pass_the_same_validation_as_a_hand_written_one(
    client: AsyncClient, admin_user
):
    """The seeded texts go into the database through a migration, which does not
    run the API's placeholder check. Without this test a typo in a suggestion
    would sit in the default set until a guest mail rendered "Hi ," — and the
    save-time validation that exists precisely to stop that would never see it.

    It also pins the set: one suggestion per touchpoint, none missing.
    """
    from app.services.rental_templates import GUEST_TEMPLATES

    assert {t.touchpoint for t in GUEST_TEMPLATES} == set(GUEST_TOUCHPOINTS)

    headers = auth_headers(admin_user)
    for suggestion in GUEST_TEMPLATES:
        assert unknown_placeholders(
            suggestion.subject, suggestion.body_html,
            suggestion.subject_de, suggestion.body_html_de,
        ) == []
        # Round-trip through the real endpoint, which is the check that matters.
        # GS-1: the German version goes through the same validation.
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": None,
            "touchpoint": suggestion.touchpoint,
            "subject": suggestion.subject,
            "body_html": suggestion.body_html,
            "subject_de": suggestion.subject_de,
            "body_html_de": suggestion.body_html_de,
        })
        assert r.status_code == 200, f"{suggestion.touchpoint}: {r.text}"

    # And the list endpoint hands them to the editor for the "use suggested
    # text" button, including on scopes the seed migration left alone.
    r = await client.get("/api/v1/guest-templates", headers=headers)
    assert {s["touchpoint"] for s in r.json()["suggestions"]} == set(GUEST_TOUCHPOINTS)
    # GS-1 added the indemnity reminder, manual for the D32 reason; GS-BTC the
    # Bitcoin payment link, manual because only a guest who asked gets it.
    assert r.json()["manual_touchpoints"] == ["on_booking", "indemnity_reminder", "bitcoin_payment"]


async def test_custom_mode_refuses_a_manual_touchpoint(client: AsyncClient, admin_user):
    """Refused, not silently dropped: a selection the runner would ignore looks
    exactly like one it honours on the screen."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Custom Guard House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2033, 10, 10),
        email="customguard@example.com", name="Cu Guard",
    )
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers,
                           json={"mode": "custom", "touchpoints": ["on_booking"]})
    assert r.status_code == 422
    assert "on_booking" in r.text
