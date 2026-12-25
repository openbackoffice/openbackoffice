"""
RENT-MAIL-1 (2026-10-14) — booking mails find renamed units, and what needs a
human is mailed.

The two fixtures are the real mails of the case with every value replaced
(guest, unit, dates, amounts, ids); the structure and the fields are untouched:

  NB-120000011  "Own web site."  Split Level Cottage  4 to 8 Dec 2027
  NB-120000012  "Airbnb"         Split Level Cottage  11 to 13 Dec 2027

Both waited with "No unit named 'Split Level Cottage'": the cottage is called
"Garden Retreat (Cottage)" in the ERP since GS-1, and NightsBridge still uses
the old name. The mail has no room id, so the fix is a remembered name per
unit (an alias), and the second failure — nobody noticed for days — is fixed by
one mail per case.

Shared test DB: "Split Level Cottage" is used by this file only, and the
alias is removed before the regression starts, so a re-run in the same
database cannot be matched by an earlier run's unit.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlmodel import delete, select

from app.core.timezone import business_today
from app.models.attention import MAX_ATTEMPTS, AttentionAlert
from app.models.booking_mail import BookingMailImport, PropertyRoomAlias
from app.models.guest_message import GuestMessageSend
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.services import attention, email as email_service, mail_transport, nightsbridge_mail as nb
from app.services import system_email
from app.services.notifications_feed import build_feed
from app.services.permission_loading import load_permissions
from tests.conftest import auth_headers, create_user_via_api
from tests.test_properties import make_property

FIXTURES = Path(__file__).parent / "fixtures"
OWN_SITE = (FIXTURES / "nightsbridge_rent_mail_1_own_site.html").read_text(encoding="utf-8")
AIRBNB = (FIXTURES / "nightsbridge_rent_mail_1_airbnb.html").read_text(encoding="utf-8")
OWN_SITE_SUBJECT = "Booking for Fern42 (10001) - Paul Example, Saturday, 4 December 2027"
AIRBNB_SUBJECT = "Booking for Fern42 (10001) - Airbnb, Saturday, 11 December 2027"
SENDER = "booking@nightsbridge.co.za"
#: The standing rule: anything that would send goes to this address, never to
#: an invented one. Nothing leaves the suite (conftest), but the value is real.
ALERT_TO = "tobias@umberworks.example"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _add_mail(db, tenant_id: int, subject: str, body: str, sender: str = SENDER) -> Mail:
    mail = Mail(
        tenant_id=tenant_id, account_key="fern42", imap_folder="INBOX",
        thread_id=f"rm1-{datetime.utcnow().timestamp()}-{subject[-24:]}",
        subject=subject, from_addr=sender, to_addrs=["info@fern42.example"],
        body_html=body, received_at=datetime.utcnow(),
    )
    db.add(mail)
    await db.commit()
    await db.refresh(mail)
    return mail


async def _import_for(db, mail_id: int) -> BookingMailImport:
    row = (await db.exec(select(BookingMailImport).where(BookingMailImport.mail_id == mail_id))).one()
    await db.refresh(row)
    return row


def _room_mail(body: str, room: str, ref: str) -> str:
    """One of the real mails with only the room name and the NB id swapped."""
    return body.replace("Split Level Cottage", room).replace("NB-120000011", ref).replace(
        "NB-120000012", ref)


# ── Matching (pure) ──────────────────────────────────────────────


@pytest.mark.parametrize("variant", [
    "Split Level Cottage", "split level cottage", "  Split   Level Cottage ",
    "Split-Level Cottage", "Split Level Cottage.", "SPLIT LEVEL COTTAGE (NightsBridge)",
    "Split_Level/Cottage",
])
def test_unit_key_absorbs_spelling_variants(variant):
    assert nb.unit_key(variant) == "split level cottage"


def test_unit_key_keeps_different_rooms_apart():
    assert nb.unit_key("Garden Retreat (Cottage)") == nb.unit_key("Garden Retreat") == "garden retreat"
    assert nb.unit_key("Sea & Mountain") == nb.unit_key("Sea and Mountain")
    assert nb.unit_key("Meadow Side Studio") != nb.unit_key("Lake Side Studio")
    assert nb.unit_key("Split Level Cottage") != nb.unit_key("Garden Retreat (Cottage)")
    assert nb.unit_key("()") == "" and nb.unit_key("") == ""


def test_the_real_mails_carry_no_room_id_only_names():
    """Measured, not assumed: what the importer can match on."""
    p = nb.parse_mail(OWN_SITE_SUBJECT, OWN_SITE)
    assert (p.nb_ref, p.source_label, p.room_name) == ("NB-120000011", "Own web site.", "Split Level Cottage")
    assert (p.arrival, p.departure) == (date(2027, 12, 4), date(2027, 12, 8))
    assert p.total_amount == Decimal("17600.00") and p.payment_info == "card_deposit"
    a = nb.parse_mail(AIRBNB_SUBJECT, AIRBNB)
    assert (a.nb_ref, a.source_label, a.room_name) == ("NB-120000012", "Airbnb", "Split Level Cottage")
    assert (a.arrival, a.departure) == (date(2027, 12, 11), date(2027, 12, 13))
    assert nb.channel_of(p.source_label) == "direct" and nb.channel_of(a.source_label) == "airbnb"
    lines = nb.mail_lines(OWN_SITE) + nb.mail_lines(AIRBNB)
    assert not [ln for ln in lines if "room id" in ln.lower() or "roomid" in ln.lower()]


# ── The regression: exactly the two cases ────────────────────────


async def test_hasel_and_arbor_birch_regression(client: AsyncClient, admin_user, tenants, db):
    """12.10. replayed, then fixed: the Airbnb mail waits, the unit is chosen
    once, the name is remembered; the own-site mail then finds the unit by
    itself and completes the stay that was already in the calendar instead of
    doubling it, keeping every value a human maintained."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    await db.exec(delete(PropertyRoomAlias).where(PropertyRoomAlias.name_key == "split level cottage"))
    await db.commit()
    cottage = await make_property(client, headers, name="RM1 Garden Retreat (Cottage)", tenant_id=fern42.id)
    # Hasel's stay, already in the calendar from the iCal days, with the value
    # the owner typed in — NOT the mail's R17,600.
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": cottage["id"], "check_in": "2027-12-04", "check_out": "2027-12-08",
        "guest_name": "Paul Example", "channel": "direct", "booking_value": "14250.00",
    })
    assert r.status_code == 201, r.text
    typed = r.json()

    # 1. Arbor-Birch: no unit has the NightsBridge name.
    airbnb = await _add_mail(db, fern42.id, AIRBNB_SUBJECT, AIRBNB)
    await nb.ingest_pending(db)
    row = await _import_for(db, airbnb.id)
    assert row.status == "unmatched" and "Split Level Cottage" in row.error

    # Choosing the unit creates the booking and teaches the name.
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers,
                           json={"property_id": cottage["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "created"
    r = await client.get(f"/api/v1/booking-imports/aliases?property_id={cottage['id']}", headers=headers)
    assert [(a["name"], a["origin"]) for a in r.json()] == [("Split Level Cottage", "learned")]
    await db.refresh(row)
    b = (await client.get(f"/api/v1/bookings/{row.booking_id}", headers=headers)).json()
    assert (b["platform_ref"], b["channel"], b["booking_value"]) == ("NB-120000012", "airbnb", "8800.00")
    assert (b["check_in"], b["check_out"]) == ("2027-12-11", "2027-12-13")

    # 2. Hasel: the next mail for the same room settles itself.
    own = await _add_mail(db, fern42.id, OWN_SITE_SUBJECT, OWN_SITE)
    await nb.ingest_pending(db)
    hasel = await _import_for(db, own.id)
    assert hasel.status == "merged", hasel.error
    assert hasel.booking_id == typed["id"]
    r = await client.get(f"/api/v1/bookings?property_id={cottage['id']}", headers=headers)
    assert len(r.json()) == 2                         # nothing doubled
    b = (await client.get(f"/api/v1/bookings/{typed['id']}", headers=headers)).json()
    assert b["platform_ref"] == "NB-120000011"        # a later cancellation finds it
    assert b["booking_value"] == "14250.00"           # maintained value kept
    assert b["channel"] == "direct" and b["guest_name"] == "Paul Example"
    assert b["guest_email"] == "guest.321@example.com"  # an empty field filled


async def test_a_dismissed_mail_can_be_reopened(client: AsyncClient, admin_user, tenants, db):
    """What happened to Hasel on 12.10.: dismissed, while its stay existed.
    Reopen applies it again; with the alias it completes the stay."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    unit = await make_property(client, headers, name="RM1 Reopen Unit", tenant_id=fern42.id)
    stay = (await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": unit["id"], "check_in": "2033-01-10", "check_out": "2033-01-14",
        "guest_name": "Kept Name", "booking_value": "1000.00",
    })).json()
    body = _room_mail(OWN_SITE, "RM1 Old NB Room", "NB-147700001").replace(
        "Saturday, 4 December 2027", "Monday, 10 January 2033").replace(
        "Wednesday, 8 December 2027", "Friday, 14 January 2033")
    mail = await _add_mail(db, fern42.id, "Booking for Fern42 (10001) - X, Monday, 10 January 2033", body)
    await nb.ingest_pending(db)
    row = await _import_for(db, mail.id)
    assert row.status == "unmatched"

    # Reopen is refused while it still waits: only a dismissed mail reopens.
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"reopen": True})
    assert r.status_code == 409
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"dismiss": True})
    assert r.json()["status"] == "dismissed"
    await nb.ingest_pending(db)                       # a dismissed mail is left alone
    assert (await _import_for(db, mail.id)).status == "dismissed"

    r = await client.post("/api/v1/booking-imports/aliases", headers=headers,
                          json={"property_id": unit["id"], "name": "RM1 Old NB Room"})
    assert r.status_code == 201, r.text
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"reopen": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "merged" and r.json()["booking_id"] == stay["id"]
    b = (await client.get(f"/api/v1/bookings/{stay['id']}", headers=headers)).json()
    assert (b["guest_name"], b["booking_value"], b["platform_ref"]) == ("Kept Name", "1000.00", "NB-147700001")
    # A mail that made its booking cannot be reopened.
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"reopen": True})
    assert r.status_code == 409


async def test_name_and_alias_on_two_units_is_no_match(client: AsyncClient, admin_user, tenants, db):
    """A unit called X and another unit with the alias X: picking one is a guess."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    await make_property(client, headers, name="RM1 Twin Name", tenant_id=fern42.id)
    other = await make_property(client, headers, name="RM1 Twin Other", tenant_id=fern42.id)
    async with db.begin_nested():
        db.add(PropertyRoomAlias(tenant_id=fern42.id, property_id=other["id"], name="RM1 Twin Name",
                                 name_key=nb.unit_key("RM1 Twin Name"), origin="manual"))
    await db.commit()
    assert await nb._unit_by_name(db, "RM1 Twin Name", fern42.id) is None
    assert (await nb._unit_by_name(db, "rm1 twin other", fern42.id)).id == other["id"]


async def test_alias_api_rules_and_company_scope(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    a = await make_property(client, headers, name="RM1 Alias A", tenant_id=fern42.id)
    b = await make_property(client, headers, name="RM1 Alias B", tenant_id=fern42.id)
    building = await make_property(client, headers, name="RM1 Alias Building", tenant_id=fern42.id)
    await make_property(client, headers, name="RM1 Alias Child", tenant_id=fern42.id,
                        parent_id=building["id"])

    url = "/api/v1/booking-imports/aliases"
    r = await client.post(url, headers=headers, json={"property_id": a["id"], "name": "RM1 Shared Room"})
    assert r.status_code == 201 and r.json()["origin"] == "manual"
    alias_id = r.json()["id"]
    # The same room for another unit is refused, also when spelt differently.
    r = await client.post(url, headers=headers, json={"property_id": b["id"], "name": "rm1-shared room."})
    assert r.status_code == 409 and "RM1 Alias A" in r.json()["detail"]
    r = await client.post(url, headers=headers, json={"property_id": a["id"], "name": "RM1 Alias A"})
    assert r.status_code == 422                       # its own name
    r = await client.post(url, headers=headers, json={"property_id": building["id"], "name": "RM1 Hall"})
    assert r.status_code == 422                       # a building is never booked
    r = await client.post(url, headers=headers, json={"property_id": a["id"], "name": "!!"})
    assert r.status_code == 422
    r = await client.post(url, headers=headers, json={"property_id": a["id"], "name": "x", "extra": 1})
    assert r.status_code == 422                       # extra='forbid'

    await create_user_via_api(client, headers, umber.id, "rm1_alias_umber@example.com",
                              tenant_ids=[umber.id])
    login = await client.post("/api/v1/auth/login", data={
        "username": "rm1_alias_umber@example.com", "password": "TestPass123"})
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = await client.get(f"{url}?property_id={a['id']}", headers=limited)
    assert r.status_code in (403, 404)
    r = await client.delete(f"{url}/{alias_id}", headers=limited)
    assert r.status_code in (403, 404)

    r = await client.delete(f"{url}/{alias_id}", headers=headers)
    assert r.status_code == 204
    r = await client.get(f"{url}?property_id={a['id']}", headers=headers)
    assert r.json() == []


# ── Needs-you mails ──────────────────────────────────────────────


@pytest.fixture
def outbox(monkeypatch):
    """Sends captured at `send_email`, with the outbound gate and the system
    mailbox stubbed open — the real SMTP path stays blocked by conftest."""
    sent: list[SimpleNamespace] = []

    def fake_send(to, subject, html_body, text_body, config=None):
        sent.append(SimpleNamespace(to=to, subject=subject, html=html_body, text=text_body))

    async def fake_resolve(session):
        return SimpleNamespace(configured=True)

    monkeypatch.setattr(email_service, "send_email", fake_send)
    monkeypatch.setattr(mail_transport, "mail_outbound_allowed", lambda: True)
    monkeypatch.setattr(system_email, "resolve", fake_resolve)
    return sent


@pytest.fixture
async def alert_addresses(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    for key in ("attention_email", "ops_alert_email"):
        r = await client.put(f"/api/v1/settings/{key}", headers=headers, json={"value": ALERT_TO})
        assert r.status_code == 200, r.text


async def _unmatched(db, tenant_id: int, room: str, ref: str) -> BookingMailImport:
    body = _room_mail(AIRBNB, room, ref)
    mail = await _add_mail(db, tenant_id, AIRBNB_SUBJECT.replace("Airbnb", room), body)
    await nb.ingest_pending(db)
    row = await _import_for(db, mail.id)
    assert row.status == "unmatched"
    return row


def _about(outbox, key_text: str) -> list:
    return [m for m in outbox if key_text in m.subject]


async def test_unmatched_booking_mail_is_mailed_once_with_a_link(
    client: AsyncClient, admin_user, tenants, db, outbox, alert_addresses
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    row = await _unmatched(db, fern42.id, "RM1 Alert Room", "NB-147700010")

    await attention.notify_pending(db)
    [mail] = [m for m in outbox if "RM1 Alert Room" in m.text]
    assert mail.to == ALERT_TO
    assert mail.subject.startswith("[ERP] Needs you: Booking mail needs a unit")
    assert "/rentals/booking-mails" in mail.text and "/rentals/booking-mails" in mail.html
    assert "—" not in mail.subject + mail.text   # no em dashes in user text

    # Every further pass: nothing new.
    before = len(outbox)
    await attention.notify_pending(db)
    await attention.notify_pending(db)
    assert len(outbox) == before

    # Settled on its own screen → resolved, no mail about the settling.
    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"dismiss": True})
    assert r.status_code == 200
    await attention.notify_pending(db)
    alert = (await db.exec(select(AttentionAlert).where(
        AttentionAlert.case_key == f"booking_import:{row.id}"))).one()
    await db.refresh(alert)
    assert alert.mailed_at is not None and alert.resolved_at is not None
    assert len(outbox) == before


async def test_cancellation_without_booking_is_a_case(tenants, db, outbox, alert_addresses):
    _, fern42 = tenants
    cancel = (FIXTURES / "nightsbridge_cancel.html").read_text(encoding="utf-8")
    body = cancel.replace("NB&#45;120000002", "NB-120000020").replace("NB-120000002", "NB-120000020")
    await _add_mail(db, fern42.id, "Cancellation of Booking ID - 120000020", body,
                    sender="noreply@nightsbridge.co.za")
    await nb.ingest_pending(db)
    await attention.notify_pending(db)
    assert len([m for m in outbox if "NB-120000020" in m.subject]) == 1
    assert _about(outbox, "Cancellation without a booking")


async def test_nothing_leaves_while_outbound_is_off(tenants, db, outbox, alert_addresses, monkeypatch):
    _, fern42 = tenants
    monkeypatch.setattr(mail_transport, "mail_outbound_allowed", lambda: False)
    row = await _unmatched(db, fern42.id, "RM1 Blocked Room", "NB-147700030")
    await attention.notify_pending(db)
    assert not [m for m in outbox if "RM1 Blocked Room" in m.text]
    alert = (await db.exec(select(AttentionAlert).where(
        AttentionAlert.case_key == f"booking_import:{row.id}"))).one()
    assert alert.mailed_at is None and alert.attempts == 0   # owed, not failed

    monkeypatch.setattr(mail_transport, "mail_outbound_allowed", lambda: True)
    await attention.notify_pending(db)
    assert len([m for m in outbox if "RM1 Blocked Room" in m.text]) == 1


async def test_a_failing_send_is_retried_then_given_up(tenants, db, outbox, alert_addresses, monkeypatch):
    _, fern42 = tenants
    row = await _unmatched(db, fern42.id, "RM1 Failing Room", "NB-147700040")
    key = f"booking_import:{row.id}"

    def broken(*args, **kwargs):
        raise RuntimeError("relay said no")

    monkeypatch.setattr(email_service, "send_email", broken)
    for _ in range(MAX_ATTEMPTS + 2):
        await attention.notify_pending(db)
    alert = (await db.exec(select(AttentionAlert).where(AttentionAlert.case_key == key))).one()
    await db.refresh(alert)
    assert alert.attempts == MAX_ATTEMPTS and alert.mailed_at is None
    assert "relay said no" in alert.last_error


async def test_switched_off_mailbox_also_reaches_ops(tenants, db, outbox, alert_addresses, client, admin_user):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/settings/attention_email", headers=headers,
                         json={"value": "tobias@umberworks.example, info@umberworks.example"})
    assert r.status_code == 200
    account = MailAccountConfig(
        key="rm1-off", tenant_id=fern42.id, address="rm1-off@example.com", active=False,
        disabled_reason="auth_failed", last_error_at=datetime.utcnow(),
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)

    await attention.notify_pending(db)
    mails = _about(outbox, "rm1-off@example.com")
    # ops is the same address as one of the primaries here: sent once, not twice.
    assert sorted(m.to for m in mails) == ["info@umberworks.example", "tobias@umberworks.example"]
    assert "/settings/integrations" in mails[0].text

    # Fixed, then switched off again: news again.
    account.disabled_reason = None
    db.add(account)
    await db.commit()
    await attention.notify_pending(db)
    account.disabled_reason = "auth_failed"
    db.add(account)
    await db.commit()
    await attention.notify_pending(db)
    assert len(_about(outbox, "rm1-off@example.com")) == 4
    r = await client.put("/api/v1/settings/attention_email", headers=headers, json={"value": ALERT_TO})
    assert r.status_code == 200


async def test_guest_mail_counts_only_once_its_window_closed(
    client: AsyncClient, admin_user, tenants, db, outbox, alert_addresses
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    today = business_today()
    unit = await make_property(client, headers, name="RM1 Guest Send Unit", tenant_id=fern42.id)

    async def failed(check_out: date, touchpoint: str) -> int:
        stay = (await client.post("/api/v1/bookings", headers=headers, json={
            "property_id": unit["id"], "check_in": (check_out - timedelta(days=2)).isoformat(),
            "check_out": check_out.isoformat(), "guest_name": f"RM1 Guest {touchpoint} {check_out}",
        })).json()
        row = GuestMessageSend(booking_id=stay["id"], touchpoint=touchpoint, status="failed",
                               due_date=today, error="SMTP said no")
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row.id

    closed = await failed(today - timedelta(days=7), "after_3d")    # window ended 2 days ago
    still_open = await failed(today - timedelta(days=4), "after_3d")  # window ends tomorrow
    long_gone = await failed(today - timedelta(days=60), "after_3d")
    manual = await failed(today - timedelta(days=7), "on_booking")  # no window: the clicker saw it

    keys = {c.key for c in await attention.open_cases(db, kinds=("guest_send",))}
    assert f"guest_send:{closed}" in keys
    assert not keys & {f"guest_send:{still_open}", f"guest_send:{long_gone}", f"guest_send:{manual}"}
    await attention.notify_pending(db)
    [mail] = _about(outbox, f"RM1 Guest after_3d {today - timedelta(days=7)}")
    assert "the thank-you mail" in mail.subject and "SMTP said no" in mail.text


async def test_bell_shows_the_case_within_company_scope(
    client: AsyncClient, admin_user, tenants, db, session_factory
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    row = await _unmatched(db, fern42.id, "RM1 Bell Room", "NB-147700050")
    key = f"attention:booking_import:{row.id}"

    async def keys(user) -> set[str]:
        async with session_factory() as s:
            perms = await load_permissions(s, user)
            feeds = await build_feed(s, user, perms)
        return {i.key for f in feeds if f.key == "bookings" for i in f.items}

    assert key in await keys(admin_user)
    await create_user_via_api(client, headers, umber.id, "rm1_bell_umber@example.com",
                                      tenant_ids=[umber.id])
    from app.models.user import User
    async with session_factory() as s:
        umber_user = (await s.exec(select(User).where(User.email == "rm1_bell_umber@example.com"))).one()
    assert key not in await keys(umber_user)

    r = await client.patch(f"/api/v1/booking-imports/{row.id}", headers=headers, json={"dismiss": True})
    assert r.status_code == 200
    assert key not in await keys(admin_user)          # a state: settled, gone


async def test_alert_address_settings_refuse_a_non_address(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    for key in ("attention_email", "ops_alert_email"):
        r = await client.put(f"/api/v1/settings/{key}", headers=headers, json={"value": "info at farm"})
        assert r.status_code == 422, r.text
        r = await client.put(f"/api/v1/settings/{key}", headers=headers, json={"value": ""})
        assert r.status_code == 200
