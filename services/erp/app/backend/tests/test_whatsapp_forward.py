"""WA-FWD-1: WhatsApp Business notifications from the Fern42 phone.

What the gates hold, grouped the way the feature is:

  * the phone's token can deliver and do NOTHING else — not even read;
  * a delivery is idempotent (the app retries with the same event_id) and
    only WhatsApp Business is accepted;
  * the matcher links by number, then by exact name, and never guesses;
  * the bot's outbox is read, acked once, and respects the tenant axis;
  * the CRM card lists, links and unlinks, also across the tenant axis.
"""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.api.v1 import whatsapp as whatsapp_api
from app.models.booking import Booking
from app.models.person import Person
from app.models.property import Property
from app.models.whatsapp_message import WhatsAppMessage
from app.services import whatsapp_inbox
from tests.conftest import auth_headers, create_user_via_api

WA = whatsapp_inbox.WHATSAPP_BUSINESS_PACKAGE


@pytest.fixture(autouse=True)
def _za_and_fresh_limit(monkeypatch):
    # The test DB has no regional settings, so the fallback locale is en-GB and
    # a local "082…" would read as British. the bot is en-ZA.
    monkeypatch.setattr(whatsapp_inbox, "default_calling_code", lambda: "27")
    whatsapp_api.inbound_rate_limit.reset()
    yield
    whatsapp_api.inbound_rate_limit.reset()


async def _token(client: AsyncClient, admin_user, scope: str, user_id: int | None = None) -> dict:
    issued = await client.post(
        "/api/v1/api-tokens", headers=auth_headers(admin_user),
        json={"user_id": user_id or admin_user.id, "label": f"WA-FWD-1 {scope}", "scope": scope},
    )
    assert issued.status_code == 201, issued.text
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _event(**extra) -> dict:
    body = {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "device_id": str(uuid.uuid4()),
        "device_code": "fern42-phone",
        "message_type": "notification",
        "channel_id": "individual_chat_defaults_3",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "source": WA,
        "source_name": "WA Business",
        "title": f"Guest {uuid.uuid4().hex[:8]}",
        "text": "Hi, is the cottage free on 3 November?",
    }
    body.update(extra)
    return body


async def _deliver(client, headers, body, tenant="fern42"):
    return await client.post(f"/api/v1/whatsapp/inbound?tenant={tenant}", headers=headers, json=body)


async def _row(session_factory, event_id: str):
    async with session_factory() as s:
        return (await s.exec(select(WhatsAppMessage).where(WhatsAppMessage.event_id == event_id))).first()


async def _person(session_factory, tenant_id: int, first: str, last: str, **extra) -> int:
    async with session_factory() as s:
        p = Person(tenant_id=tenant_id, first_name=first, last_name=last, **extra)
        s.add(p)
        await s.commit()
        await s.refresh(p)
        return p.id


def _unique_number() -> tuple[str, str]:
    """("+27 8x xxx xxxx", "278x…") — a number no other test uses."""
    tail = f"{uuid.uuid4().int % 10**7:07d}"
    return f"+27 83 {tail[:3]} {tail[3:]}", f"2783{tail}"


# ── Pure helpers ─────────────────────────────────────────────────────────────

def test_normalize_phone_reads_the_three_spellings_alike():
    assert whatsapp_inbox.normalize_phone("+27 82 123 4567", "27") == "27821234567"
    assert whatsapp_inbox.normalize_phone("0027 82 123 4567", "27") == "27821234567"
    assert whatsapp_inbox.normalize_phone("082 123 4567", "27") == "27821234567"
    # A foreign number keeps its own code; too few digits is not a number.
    assert whatsapp_inbox.normalize_phone("+41 79 555 12 12", "27") == "41795551212"
    assert whatsapp_inbox.normalize_phone("12 34", "27") is None
    assert whatsapp_inbox.normalize_phone(None, "27") is None


def test_label_helpers_split_names_from_numbers():
    assert whatsapp_inbox.clean_sender_label("Anna Müller (2 messages)") == "Anna Müller"
    assert whatsapp_inbox.clean_sender_label("Anna Müller (3 Nachrichten)") == "Anna Müller"
    assert whatsapp_inbox.sender_phone_from_label("+27 82 123 4567") == "27821234567"
    assert whatsapp_inbox.sender_phone_from_label("Room 12") is None
    assert whatsapp_inbox.sender_phone_from_label("Anna Müller") is None
    assert whatsapp_inbox.is_summary("WhatsApp Business", None)
    assert whatsapp_inbox.is_summary("WA Business", "WA Business")
    assert whatsapp_inbox.is_summary("  ", None)
    assert not whatsapp_inbox.is_summary("Anna Müller", "WhatsApp Business")


# ── The phone's token ────────────────────────────────────────────────────────

async def test_whatsapp_token_delivers_and_reads_nothing(client: AsyncClient, admin_user, session_factory):
    phone = await _token(client, admin_user, "whatsapp")
    body = _event()
    r = await _deliver(client, phone, body)
    assert r.status_code == 200, r.text
    # Message487's acknowledgement contract, exactly.
    assert r.json() == {"status": "accepted", "event_id": body["event_id"]}
    assert (await _row(session_factory, body["event_id"])) is not None

    # ⚠️ The point of the scope. Every other token reads what its user reads;
    # this one lives on a phone and must read NOTHING — not its own outbox,
    # not a contact, not the user's profile.
    for path in ("/api/v1/whatsapp/notices", "/api/v1/persons", "/api/v1/auth/me",
                 f"/api/v1/whatsapp/messages?unassigned=true"):
        refused = await client.get(path, headers=phone)
        assert refused.status_code == 403, (path, refused.text)
        assert "may only deliver" in refused.json()["detail"]
    # ...and writes nowhere else either.
    ack = await client.post("/api/v1/whatsapp/notices/ack", headers=phone, json={"ids": [1]})
    assert ack.status_code == 403


async def test_inbound_only_takes_the_whatsapp_token(client: AsyncClient, admin_user):
    # A browser session may POST in general — but every row must name the
    # phone's credential, so a session is refused here explicitly.
    session = await _deliver(client, auth_headers(admin_user), _event())
    assert session.status_code == 403
    assert "WhatsApp forwarding token" in session.json()["detail"]
    for scope in ("read", "propose", "publish"):
        other = await _deliver(client, await _token(client, admin_user, scope), _event())
        assert other.status_code == 403, scope
    anonymous = await _deliver(client, {}, _event())
    assert anonymous.status_code == 401


def test_scope_tables_name_exactly_the_new_paths():
    from app.api.v1.deps import TOKEN_WRITE_ONLY_SCOPES, TOKEN_WRITE_PATHS, token_may_write
    from app.models.api_token import TOKEN_SCOPES

    assert "whatsapp" in TOKEN_SCOPES
    assert TOKEN_WRITE_PATHS["whatsapp"] == frozenset({("POST", "/api/v1/whatsapp/inbound")})
    assert TOKEN_WRITE_ONLY_SCOPES == frozenset({"whatsapp"})
    assert token_may_write("whatsapp", "GET", "/api/v1/persons") is False
    assert token_may_write("whatsapp", "POST", "/api/v1/whatsapp/notices/ack") is False
    assert token_may_write("publish", "POST", "/api/v1/whatsapp/notices/ack") is True
    assert token_may_write("publish", "POST", "/api/v1/whatsapp/inbound") is False
    # The other scopes keep their read half.
    assert token_may_write("read", "GET", "/api/v1/persons") is True


async def test_revoked_token_delivers_nothing(client: AsyncClient, admin_user):
    issued = await client.post(
        "/api/v1/api-tokens", headers=auth_headers(admin_user),
        json={"user_id": admin_user.id, "label": "WA-FWD-1 lost phone", "scope": "whatsapp"},
    )
    phone = {"Authorization": f"Bearer {issued.json()['token']}"}
    revoked = await client.post(f"/api/v1/api-tokens/{issued.json()['id']}/revoke", headers=auth_headers(admin_user))
    assert revoked.status_code == 200
    assert (await _deliver(client, phone, _event())).status_code == 401


# ── What a delivery means ────────────────────────────────────────────────────

async def test_retry_with_the_same_event_id_is_one_row(client: AsyncClient, admin_user, session_factory):
    phone = await _token(client, admin_user, "whatsapp")
    body = _event()
    first = await _deliver(client, phone, body)
    again = await _deliver(client, phone, body)
    assert first.json() == again.json() == {"status": "accepted", "event_id": body["event_id"]}
    async with session_factory() as s:
        rows = (await s.exec(select(WhatsAppMessage).where(WhatsAppMessage.event_id == body["event_id"]))).all()
    assert len(rows) == 1


async def test_same_text_from_same_sender_moments_later_is_one_message(
    client: AsyncClient, admin_user, session_factory
):
    """WhatsApp re-posts a notification when the chat updates; the app then
    sends a NEW event_id with the same content."""
    phone = await _token(client, admin_user, "whatsapp")
    first = _event()
    repost = _event(title=first["title"], text=first["text"])
    assert (await _deliver(client, phone, first)).status_code == 200
    assert (await _deliver(client, phone, repost)).json()["status"] == "accepted"
    assert await _row(session_factory, first["event_id"]) is not None
    assert await _row(session_factory, repost["event_id"]) is None


async def test_only_whatsapp_business_and_no_sms(client: AsyncClient, admin_user, session_factory):
    phone = await _token(client, admin_user, "whatsapp")
    bank = _event(source="com.fnb.banking", title="FNB", text="R5000 paid")
    r = await _deliver(client, phone, bank)
    assert r.status_code == 422
    assert "Untick every other app" in r.json()["detail"]
    sms = _event(message_type="sms", source="android", title=None, sender="+27820000000")
    r = await _deliver(client, phone, sms)
    assert r.status_code == 422
    assert await _row(session_factory, bank["event_id"]) is None
    assert await _row(session_factory, sms["event_id"]) is None


async def test_unknown_field_is_refused(client: AsyncClient, admin_user):
    # extra='forbid', as everywhere. A future app version that adds a field
    # shows up as a 422 in the app's journal instead of being silently eaten.
    phone = await _token(client, admin_user, "whatsapp")
    r = await _deliver(client, phone, _event(surprise="x"))
    assert r.status_code == 422


async def test_summary_is_dropped_and_pictures_are_not_kept(client: AsyncClient, admin_user, session_factory):
    phone = await _token(client, admin_user, "whatsapp")
    summary = _event(title="WhatsApp Business", text="3 new messages")
    assert (await _deliver(client, phone, summary)).json()["status"] == "accepted"
    assert await _row(session_factory, summary["event_id"]) is None

    picture = _event(text="📷 Photo", images=[{
        "mime_type": "image/jpeg", "width": 10, "height": 10,
        "data_base64": "aGVsbG8=", "kind": "attachment", "presentation": "big_picture",
    }])
    assert (await _deliver(client, phone, picture)).status_code == 200
    row = await _row(session_factory, picture["event_id"])
    assert row.had_images is True
    assert row.body == "📷 Photo"  # the picture itself is nowhere


async def test_connection_test_reaches_the_outbox_but_no_card(
    client: AsyncClient, admin_user, session_factory
):
    phone = await _token(client, admin_user, "whatsapp")
    probe = _event(message_type="test", source=None, source_name=None, title=None, text="Connection check")
    assert (await _deliver(client, phone, probe)).status_code == 200
    row = await _row(session_factory, probe["event_id"])
    assert row.message_type == "test"
    assert row.sender_label == "fern42-phone"
    publish = await _token(client, admin_user, "publish")
    box = (await client.get("/api/v1/whatsapp/notices", headers=publish)).json()["notices"]
    assert any(n["id"] == row.id and n["kind"] == "test" for n in box)
    unassigned = await client.get("/api/v1/whatsapp/messages?unassigned=true", headers=auth_headers(admin_user))
    assert row.id not in [m["id"] for m in unassigned.json()]


# ── Matching ─────────────────────────────────────────────────────────────────

async def test_number_title_matches_the_contact_with_that_number(
    client: AsyncClient, admin_user, tenants, session_factory
):
    fern42 = tenants[1]
    shown, digits = _unique_number()
    local = "0" + digits[2:]  # stored the South African way: 083…
    person_id = await _person(session_factory, fern42.id, "Wa", "Phone", phone=local)
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(title=shown)
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert row.sender_phone == digits
    assert (row.person_id, row.match_type) == (person_id, "phone")


async def test_number_on_a_booking_links_the_booking_guest(
    client: AsyncClient, admin_user, tenants, session_factory
):
    fern42 = tenants[1]
    shown, digits = _unique_number()
    person_id = await _person(session_factory, fern42.id, "Wa", "Guest")
    async with session_factory() as s:
        prop = Property(tenant_id=fern42.id, name=f"WA cottage {uuid.uuid4().hex[:6]}")
        s.add(prop)
        await s.commit()
        await s.refresh(prop)
        s.add(Booking(
            property_id=prop.id, check_in=date(2026, 11, 3), check_out=date(2026, 11, 5),
            guest_phone=shown, crm_person_id=person_id,
        ))
        await s.commit()
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(title=shown)
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert (row.person_id, row.match_type) == (person_id, "booking_phone")


async def test_exact_name_links_only_when_unique(client: AsyncClient, admin_user, tenants, session_factory):
    umber, fern42 = tenants
    last = f"Unique{uuid.uuid4().hex[:6]}"
    person_id = await _person(session_factory, fern42.id, "Anna", last)
    # The same name at the OTHER company does not count: the phone is Fern42's.
    await _person(session_factory, umber.id, "Anna", last)
    phone = await _token(client, admin_user, "whatsapp")

    body = _event(title=f"anna  {last.lower()} (2 messages)")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert row.sender_label == f"anna  {last.lower()}"
    assert (row.person_id, row.match_type) == (person_id, "name")

    # A second Fern42 namesake: now nobody is linked, rather than a guess.
    await _person(session_factory, fern42.id, "Anna", last)
    body = _event(title=f"Anna {last}", text="second message")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert (row.person_id, row.match_type) == (None, None)


async def test_number_matching_two_contacts_links_neither(
    client: AsyncClient, admin_user, tenants, session_factory
):
    fern42 = tenants[1]
    shown, digits = _unique_number()
    await _person(session_factory, fern42.id, "Wa", "One", phone=shown)
    await _person(session_factory, fern42.id, "Wa", "Two", phone_secondary="+" + digits)
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(title=shown)
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert row.person_id is None


# ── the bot's outbox ─────────────────────────────────────────────────────────

async def test_outbox_lists_once_and_ack_is_publish_only(
    client: AsyncClient, admin_user, tenants, session_factory
):
    fern42 = tenants[1]
    shown, digits = _unique_number()
    person_id = await _person(session_factory, fern42.id, "Wa", "Notice", phone=shown)
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(title=shown, text="Arriving at 3")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])

    publish = await _token(client, admin_user, "publish")
    read = await _token(client, admin_user, "read")
    box = await client.get("/api/v1/whatsapp/notices", headers=publish)
    assert box.status_code == 200
    ours = [n for n in box.json()["notices"] if n["id"] == row.id]
    assert ours == [{
        "id": row.id, "kind": "notification", "tenant_name": "Fern42 (Pty) Ltd",
        "sender_label": shown, "sender_phone": digits, "body": "Arriving at 3",
        "had_images": False, "occurred_at": ours[0]["occurred_at"],
        "person_id": person_id, "person_name": "Wa Notice", "match_type": "phone",
        "link_path": f"/contacts/persons/{person_id}",
    }]

    assert (await client.post("/api/v1/whatsapp/notices/ack", headers=read, json={"ids": [row.id]})).status_code == 403
    ack = await client.post("/api/v1/whatsapp/notices/ack", headers=publish, json={"ids": [row.id]})
    assert ack.json() == {"acked": 1}
    again = await client.post("/api/v1/whatsapp/notices/ack", headers=publish, json={"ids": [row.id]})
    assert again.json() == {"acked": 0}
    box = await client.get("/api/v1/whatsapp/notices", headers=publish)
    assert row.id not in [n["id"] for n in box.json()["notices"]]


async def test_outbox_leaves_out_what_waited_too_long(client: AsyncClient, admin_user, tenants, session_factory):
    async with session_factory() as s:
        old = WhatsAppMessage(
            tenant_id=tenants[1].id, event_id=str(uuid.uuid4()), sender_label="Old", body="old",
            occurred_at=datetime.utcnow() - timedelta(days=10),
            received_at=datetime.utcnow() - whatsapp_api.NOTICE_WINDOW - timedelta(minutes=1),
        )
        s.add(old)
        await s.commit()
        await s.refresh(old)
    publish = await _token(client, admin_user, "publish")
    box = await client.get("/api/v1/whatsapp/notices", headers=publish)
    assert old.id not in [n["id"] for n in box.json()["notices"]]


# ── Tenant isolation ─────────────────────────────────────────────────────────

async def _umber_only_user(client: AsyncClient, admin_user, tenants) -> dict:
    umber = tenants[0]
    created = await create_user_via_api(
        client, auth_headers(admin_user), umber.id, f"wa-umber-{uuid.uuid4().hex[:6]}@example.com",
        full_access=False,
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin_user),
        json={"role_preset": None, "modules": {"contacts": "manage"}, "tenant_ids": [umber.id]},
    )
    assert r.status_code == 200, r.text
    login = await client.post(
        "/api/v1/auth/login", data={"username": created["email"], "password": "TestPass123"}
    )
    assert login.status_code == 200, login.text
    return {"id": created["id"], "headers": {"Authorization": f"Bearer {login.json()['access_token']}"}}


async def test_tenant_isolation(client: AsyncClient, admin_user, tenants, session_factory):
    """A user without Fern42 can neither deliver into it, nor see its messages
    in the outbox or on a card, nor link them."""
    umber, fern42 = tenants
    outsider = await _umber_only_user(client, admin_user, tenants)

    # Delivering: a phone token issued for the outsider cannot write Fern42.
    their_phone = await _token(client, admin_user, "whatsapp", user_id=outsider["id"])
    r = await _deliver(client, their_phone, _event(), tenant="fern42")
    assert r.status_code == 404
    r = await _deliver(client, their_phone, _event(), tenant="no-such-company")
    assert r.status_code == 404

    # A Fern42 message, linked to a Fern42 contact.
    person_id = await _person(session_factory, fern42.id, "Wa", f"Iso{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(text="private to fern42")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    linked = await client.put(
        f"/api/v1/whatsapp/messages/{row.id}/link", headers=auth_headers(admin_user), json={"person_id": person_id}
    )
    assert linked.status_code == 200, linked.text

    headers = outsider["headers"]
    unassigned = await client.get("/api/v1/whatsapp/messages?unassigned=true", headers=headers)
    assert unassigned.status_code == 200
    assert all(m["tenant_id"] != fern42.id for m in unassigned.json())
    card = await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)
    assert card.status_code == 404
    relink = await client.put(
        f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers, json={"person_id": person_id}
    )
    assert relink.status_code == 404
    unlink = await client.delete(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers)
    assert unlink.status_code == 404

    # The outbox, read on the outsider's own publish token.
    publish = await _token(client, admin_user, "publish", user_id=outsider["id"])
    box = await client.get("/api/v1/whatsapp/notices", headers=publish)
    assert row.id not in [n["id"] for n in box.json()["notices"]]
    ack = await client.post("/api/v1/whatsapp/notices/ack", headers=publish, json={"ids": [row.id]})
    assert ack.json() == {"acked": 0}


# ── The CRM card ─────────────────────────────────────────────────────────────

async def test_card_lists_links_and_unlinks(client: AsyncClient, admin_user, tenants, session_factory):
    fern42 = tenants[1]
    person_id = await _person(session_factory, fern42.id, "Wa", f"Card{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(text="please call me")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    headers = auth_headers(admin_user)

    unassigned = await client.get("/api/v1/whatsapp/messages?unassigned=true", headers=headers)
    assert row.id in [m["id"] for m in unassigned.json()]

    linked = await client.put(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers, json={"person_id": person_id})
    assert linked.json()["match_type"] == "manual"
    assert linked.json()["linked_by_name"] == "Test Admin"
    card = await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)
    assert [m["id"] for m in card.json()] == [row.id]

    unlinked = await client.delete(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers)
    assert unlinked.json()["person_id"] is None
    card = await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)
    assert card.json() == []

    assert (await client.get("/api/v1/whatsapp/messages", headers=headers)).status_code == 400


async def test_linking_needs_contacts_manage(client: AsyncClient, admin_user, tenants, session_factory):
    fern42 = tenants[1]
    created = await create_user_via_api(
        client, auth_headers(admin_user), fern42.id, f"wa-view-{uuid.uuid4().hex[:6]}@example.com",
        full_access=False,
    )
    await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin_user),
        json={"role_preset": None, "modules": {"contacts": "view"}, "tenant_ids": [fern42.id]},
    )
    login = await client.post("/api/v1/auth/login", data={"username": created["email"], "password": "TestPass123"})
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}
    person_id = await _person(session_factory, fern42.id, "Wa", f"View{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event()
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    assert (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=viewer)).status_code == 200
    r = await client.put(f"/api/v1/whatsapp/messages/{row.id}/link", headers=viewer, json={"person_id": person_id})
    assert r.status_code == 403


async def test_deleting_the_contact_keeps_the_message_unassigned(
    client: AsyncClient, admin_user, tenants, session_factory
):
    fern42 = tenants[1]
    shown, _ = _unique_number()
    person_id = await _person(session_factory, fern42.id, "Wa", "Deleted", phone=shown)
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(title=shown)
    await _deliver(client, phone, body)
    assert (await _row(session_factory, body["event_id"])).person_id == person_id

    deleted = await client.delete(f"/api/v1/persons/{person_id}", headers=auth_headers(admin_user))
    assert deleted.status_code == 204, deleted.text
    row = await _row(session_factory, body["event_id"])
    assert row is not None
    assert (row.person_id, row.match_type) == (None, None)


async def test_inbound_is_rate_limited(client: AsyncClient, admin_user, monkeypatch):
    monkeypatch.setattr(whatsapp_api.inbound_rate_limit, "max_requests", 2)
    phone = await _token(client, admin_user, "whatsapp")
    assert (await _deliver(client, phone, _event())).status_code == 200
    assert (await _deliver(client, phone, _event())).status_code == 200
    assert (await _deliver(client, phone, _event())).status_code == 429


# ── Our pasted reply (2026-10-25) ────────────────────────────────────────────


async def test_a_reply_pasted_at_linking_sits_under_its_message(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """the operator: "bei link a message im whatsapp block wäre schön, wenn man auch
    die antwort reinkopieren könnte". The answer is a record on the card,
    nested under the message it answers — and NEVER news on Telegram."""
    fern42 = tenants[1]
    person_id = await _person(session_factory, fern42.id, "Wa", f"Reply{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event(text="Is the cottage free on 3 November?")
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    headers = auth_headers(admin_user)

    linked = await client.put(
        f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers,
        json={"person_id": person_id, "reply": "  Yes, it is free. Shall I hold it?  "},
    )
    assert linked.status_code == 200, linked.text
    card = (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)).json()
    assert [(m["message_type"], m["reply_to_id"]) for m in card] == [("notification", None), ("reply", row.id)]
    reply = card[1]
    assert reply["body"] == "Yes, it is free. Shall I hold it?"
    assert reply["linked_by_name"] == "Test Admin" and reply["person_id"] is None

    # Another guest's answer never shows on this card.
    other_person = await _person(session_factory, fern42.id, "Wa", f"Other{uuid.uuid4().hex[:6]}")
    other = _event(text="Do you take Bitcoin?")
    await _deliver(client, phone, other)
    other_row = await _row(session_factory, other["event_id"])
    await client.put(f"/api/v1/whatsapp/messages/{other_row.id}/link", headers=headers,
                     json={"person_id": other_person, "reply": "Yes, Lightning too."})
    card = (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)).json()
    assert [m["id"] for m in card] == [row.id, reply["id"]]

    # Not in the Telegram outbox, not "to be linked".
    publish = await _token(client, admin_user, "publish")
    box = (await client.get("/api/v1/whatsapp/notices", headers=publish)).json()["notices"]
    assert reply["id"] not in [n["id"] for n in box]
    unassigned = (await client.get("/api/v1/whatsapp/messages?unassigned=true", headers=headers)).json()
    assert reply["id"] not in [m["id"] for m in unassigned]

    # It follows its message: off the card on unlink, back on relink.
    await client.delete(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers)
    assert (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)).json() == []
    await client.put(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers, json={"person_id": person_id})
    card = (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)).json()
    assert [m["id"] for m in card] == [row.id, reply["id"]]


async def test_a_reply_added_later_and_removed(client: AsyncClient, admin_user, tenants, session_factory):
    fern42 = tenants[1]
    person_id = await _person(session_factory, fern42.id, "Wa", f"Later{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event()
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    headers = auth_headers(admin_user)
    url = f"/api/v1/whatsapp/messages/{row.id}/replies"

    early = await client.post(url, headers=headers, json={"body": "Yes"})
    assert early.status_code == 409, "an unlinked message has no card to put the answer on"
    await client.put(f"/api/v1/whatsapp/messages/{row.id}/link", headers=headers, json={"person_id": person_id})
    assert (await client.post(url, headers=headers, json={"body": ""})).status_code == 422
    assert (await client.post(url, headers=headers, json={"body": "x" * 4001})).status_code == 422
    made = await client.post(url, headers=headers, json={"body": "Yes, see you then."})
    assert made.status_code == 201, made.text
    reply_id = made.json()["id"]
    async with session_factory() as s:
        stored = await s.get(WhatsAppMessage, reply_id)
    assert stored.message_type == "reply" and stored.notified_at is not None  # lock 1

    # Lock 2, on its own: even a reply that somehow lost its notified_at never
    # reaches the Telegram outbox, because the outbox reads inbound kinds only.
    async with session_factory() as s:
        stale = await s.get(WhatsAppMessage, reply_id)
        stale.notified_at = None
        s.add(stale)
        await s.commit()
    publish = await _token(client, admin_user, "publish")
    box = (await client.get("/api/v1/whatsapp/notices", headers=publish)).json()["notices"]
    assert reply_id not in [n["id"] for n in box]

    # A reply to a reply, or deleting an incoming message, is refused.
    assert (await client.post(f"/api/v1/whatsapp/messages/{reply_id}/replies", headers=headers,
                              json={"body": "no"})).status_code == 404
    assert (await client.delete(f"/api/v1/whatsapp/replies/{row.id}", headers=headers)).status_code == 404
    assert (await client.delete(f"/api/v1/whatsapp/replies/{reply_id}", headers=headers)).status_code == 204
    card = (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}", headers=headers)).json()
    assert [m["id"] for m in card] == [row.id]


async def test_a_reply_needs_contacts_manage_and_the_company(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """Tenant isolation for the two new routes, and the module level."""
    fern42 = tenants[1]
    person_id = await _person(session_factory, fern42.id, "Wa", f"Guard{uuid.uuid4().hex[:6]}")
    phone = await _token(client, admin_user, "whatsapp")
    body = _event()
    await _deliver(client, phone, body)
    row = await _row(session_factory, body["event_id"])
    admin = auth_headers(admin_user)
    await client.put(f"/api/v1/whatsapp/messages/{row.id}/link", headers=admin,
                     json={"person_id": person_id, "reply": "Ours"})
    reply_id = (await client.get(f"/api/v1/whatsapp/messages?person_id={person_id}",
                                 headers=admin)).json()[1]["id"]

    outsider = (await _umber_only_user(client, admin_user, tenants))["headers"]
    assert (await client.post(f"/api/v1/whatsapp/messages/{row.id}/replies", headers=outsider,
                              json={"body": "x"})).status_code == 404
    assert (await client.delete(f"/api/v1/whatsapp/replies/{reply_id}", headers=outsider)).status_code == 404

    created = await create_user_via_api(
        client, admin, fern42.id, f"wa-rview-{uuid.uuid4().hex[:6]}@example.com", full_access=False,
    )
    await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=admin,
        json={"role_preset": None, "modules": {"contacts": "view"}, "tenant_ids": [fern42.id]},
    )
    login = await client.post("/api/v1/auth/login", data={"username": created["email"], "password": "TestPass123"})
    viewer = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await client.post(f"/api/v1/whatsapp/messages/{row.id}/replies", headers=viewer,
                              json={"body": "x"})).status_code == 403
    assert (await client.delete(f"/api/v1/whatsapp/replies/{reply_id}", headers=viewer)).status_code == 403
