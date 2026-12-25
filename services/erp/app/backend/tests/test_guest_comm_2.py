"""
GUEST-COMM-2 (2026-10-14) — guest communication without a guest email.

Airbnb no longer passes on guest addresses, so messages go out through the
Airbnb chat or WhatsApp: the ERP renders the text for copying, and a person
marks the message as sent. Plus the WhatsApp link from the guest's number,
and "Remove list" for the checklists that arrived on their own before GS-1.

Delivery is monkeypatched at mail_smtp._deliver, as in test_guest_automation.
Each test uses its own far-future month so the runner's horizon keeps the
other tests' bookings out of its view.
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_with_modules
from tests.test_guest_automation import (  # noqa: F401  (fixtures by import)
    _iso,
    _now,
    db,
    farm_account,
    make_guest_booking,
    sends_for,
    smtp_capture,
)
from tests.test_properties import make_property
from app.services import guest_automation, phone_links
from app.services.guest_automation import process_with_session


# ── WhatsApp number (pure) ───────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    # The five forms stored on the live bookings on 2026-10-14.
    ("+49 1500 0000777", "4915000000777"),
    ("0041790000771", "41790000771"),
    ("+41790000772", "41790000772"),
    ("27820000773", "27820000773"),
    ("+27 83 000 0774", "27830000774"),
    # Other ways people write the same thing.
    ("+49 (0)1500 0000777", "4915000000777"),
    ("+49 (0) 1500-0000777", "4915000000777"),
    ("+27-82-123-4567", "27821234567"),
    ("(+27) 82 123 4567", None),           # "+" not in front: not trusted
    ("+27 82.123.4567", "27821234567"),
    ("+27 82 123 4567", "27821234567"),
    # Copied out of WhatsApp: bidi marks around it (dev booking 18).
    ("‪+44 7700 900775‬", "447700900775"),
    ("+27​82 123 4567", "27821234567"),
    # National form: the country is unknown, so no link (scope sync).
    ("082 123 4567", None),
    ("0821234567", None),
    ("01500 0000777", None),
    # Not a number at all, or impossible.
    ("", None),
    (None, None),
    ("call reception", None),
    ("+27 82 123 4567 ext 2", None),
    ("+0 82 123 4567", None),
    ("+27 12", None),
    ("+1234567890123456", None),           # 16 digits: over E.164
    ("+²7821234567", None),
])
def test_whatsapp_digits(raw, expected):
    assert phone_links.whatsapp_digits(raw) == expected


def test_whatsapp_url_has_no_plus():
    assert phone_links.whatsapp_url("+49 1500 0000777") == "https://wa.me/4915000000777"
    assert phone_links.whatsapp_url("082 123 4567") is None


async def test_booking_carries_the_whatsapp_link(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="WhatsApp House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-01-10", "check_out": "2034-01-14",
        "guest_name": "Paul Hasel", "guest_phone": "+49 1500 0000777",
        "guest_chat_url": "https://admin.booking.com/old-chat",
    })
    assert r.status_code == 201, r.text
    booking = r.json()
    assert booking["guest_whatsapp_url"] == "https://wa.me/4915000000777"
    # The platform link stays as it was; which one the button opens is the
    # screen's order (WhatsApp first), not a change to the data.
    assert booking["guest_chat_url"] == "https://admin.booking.com/old-chat"

    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"guest_phone": "082 123 4567"})
    assert r.status_code == 200, r.text
    assert r.json()["guest_whatsapp_url"] is None

    r = await client.get(f"/api/v1/bookings/{booking['id']}", headers=headers)
    assert r.json()["guest_whatsapp_url"] is None


# ── Chat text (pure) ─────────────────────────────────────────────

def test_chat_text_spells_out_links_and_keeps_paragraphs():
    body = (
        "<p>Hi Anna &amp; Ben,</p>"
        "<p>Everything is in our <a href=\"https://site.test/folder?a=1&amp;b=2\">guest folder</a>.</p>"
        "<p>Write to <a href=\"mailto:info@fern42.test\">info@fern42.test</a> or "
        "<a href=\"https://wa.me/27720000776\">send us a WhatsApp</a>.</p>"
        "<ul><li>Wifi</li><li>Braai</li></ul>"
        "<p>See you soon,</p>"
    )
    text = guest_automation.chat_text(body, "--\nThe Fern42 Team\ninfo@fern42.test")
    assert text == (
        "Hi Anna & Ben,\n\n"
        "Everything is in our guest folder (https://site.test/folder?a=1&b=2).\n\n"
        "Write to info@fern42.test or send us a WhatsApp (https://wa.me/27720000776).\n\n"
        "- Wifi\n- Braai\n\n"
        "See you soon,\n\n"
        "The Fern42 Team\ninfo@fern42.test"
    )
    assert "<" not in text and "&amp;" not in text


def test_chat_text_drops_an_empty_link_but_keeps_its_words():
    """A placeholder that rendered empty into the href ({{whatsapp_url}} with
    no WhatsApp number) must not leave "send us a WhatsApp ()"."""
    text = guest_automation.chat_text('<p>Or <a href="">send us a WhatsApp</a>.</p>')
    assert text == "Or send us a WhatsApp."


async def test_preview_offers_chat_text_for_a_booking_without_email(
    client: AsyncClient, admin_user, farm_account
):
    """The Airbnb case: no address at all, and the text is still there to copy,
    in the guest's words, with the links in it."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Airbnb Cottage")
    r = await client.put(f"/api/v1/properties/{prop['id']}", headers=headers,
                         json={"guest_booklet_url": "https://example.com/booklet"})
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-02-10", "check_out": "2034-02-14",
        "guest_name": "Nora Arbor-Birch", "channel": "airbnb",
    })
    assert r.status_code == 201, r.text
    booking = r.json()
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Your stay at {{property_name}} is confirmed",
        "body_html": (
            "<p>Hi {{guest_first_name}},</p>"
            '<p>Our <a href="{{booklet_url}}">guest folder</a>.</p>'
        ),
    })
    assert r.status_code == 200, r.text

    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/on_booking", headers=headers
    )
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["to_addr"] is None
    assert preview["chat_text"].startswith(
        "Hi Nora,\n\nOur guest folder (https://example.com/booklet"
    )
    assert "The Fern42 Team" in preview["chat_text"]   # the signature, as text
    assert "--" not in preview["chat_text"]
    assert "<" not in preview["chat_text"]

    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    prereq = r.json()["prerequisites"]
    assert prereq["guest_email"] is False and prereq["guest_email_valid"] is False


# ── Mark as sent manually ────────────────────────────────────────

def _row(status_json: dict, touchpoint: str) -> dict:
    return next(t for t in status_json["touchpoints"] if t["touchpoint"] == touchpoint)


async def test_mark_sent_by_hand_on_a_booking_without_email(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Mark House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-03-10", "check_out": "2034-03-14",
        "guest_name": "Chat Only", "channel": "airbnb",
    })
    booking = r.json()
    url = f"/api/v1/bookings/{booking['id']}/automation/mark-sent/on_booking"

    r = await client.post(url, headers=headers)
    assert r.status_code == 200, r.text
    row = _row(r.json(), "on_booking")
    assert row["state"] == "sent"
    assert row["sent_via"] == "manual"
    assert row["marked_by_name"] == admin_user.name
    assert row["mail_id"] is None
    assert smtp_capture == []                       # nothing was mailed

    stored = (await sends_for(db, booking["id"]))["on_booking"]
    assert stored.channel == "manual" and stored.marked_by_user_id == admin_user.id

    # A second mark changes nothing and says so.
    r = await client.post(url, headers=headers)
    assert r.status_code == 409
    assert "marked as sent by hand" in r.json()["detail"]

    # Undo: the button is back.
    r = await client.delete(url, headers=headers)
    assert r.status_code == 200, r.text
    row = _row(r.json(), "on_booking")
    assert row["state"] == "manual" and row["sent_via"] is None
    r = await client.delete(url, headers=headers)
    assert r.status_code == 404


async def test_a_manual_mark_stops_the_series_from_mailing_it(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    """the operator, scope sync: marking works for the scheduled series too, and the
    runner then leaves that step alone — the guest already has the text."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Series Mark House")
    for tp in ("before_7d", "before_1d"):
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": prop["id"], "touchpoint": tp,
            "subject": f"[{tp}] hello", "body_html": "<p>Hello {{guest_first_name}}</p>",
        })
        assert r.status_code == 200, r.text
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2034, 4, 10),
        email="series-mark@example.com", name="Sam Series",
    )
    r = await client.patch(f"/api/v1/bookings/{booking['id']}/automation",
                           headers=headers, json={"mode": "full_series"})
    assert r.status_code == 200, r.text

    url = f"/api/v1/bookings/{booking['id']}/automation/mark-sent/before_7d"
    r = await client.post(url, headers=headers)
    assert r.status_code == 200, r.text
    assert _row(r.json(), "before_7d")["state"] == "sent"
    assert (await sends_for(db, booking["id"]))["before_7d"].due_date == date(2034, 4, 3)

    report = await process_with_session(db, _now(date(2034, 4, 3)))   # before_7d due
    assert report["sent"] == 0
    assert smtp_capture == []

    # Undone inside the window, it is the runner's again and goes by mail.
    r = await client.delete(url, headers=headers)
    assert r.status_code == 200
    report = await process_with_session(db, _now(date(2034, 4, 3), hour=11))
    assert report["sent"] == 1
    assert len(smtp_capture) == 1
    row = (await sends_for(db, booking["id"]))["before_7d"]
    assert row.status == "sent" and row.channel == "email" and row.mail_id is not None


async def test_an_emailed_message_is_neither_marked_nor_unmarked(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    """The record of a real mail is not overwritten by "somebody pasted it",
    and a mail cannot be taken back."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Emailed House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2034, 5, 10),
        email="emailed@example.com", name="Eve Mailed",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed", "body_html": "<p>Hello</p>",
    })
    r = await client.post(f"/api/v1/bookings/{booking['id']}/automation/send/on_booking",
                          headers=headers, json={"confirm_resend": False})
    assert r.status_code == 200, r.text
    assert _row(r.json(), "on_booking")["sent_via"] == "email"

    url = f"/api/v1/bookings/{booking['id']}/automation/mark-sent/on_booking"
    r = await client.post(url, headers=headers)
    assert r.status_code == 409
    assert "sent by email" in r.json()["detail"]
    r = await client.delete(url, headers=headers)
    assert r.status_code == 404
    assert (await sends_for(db, booking["id"]))["on_booking"].channel == "email"


async def test_an_email_after_a_manual_mark_is_recorded_as_email(
    client: AsyncClient, admin_user, db, smtp_capture, farm_account
):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Both Ways House")
    booking = await make_guest_booking(
        client, headers, prop["id"], start=date(2034, 6, 10),
        email="both@example.com", name="Bo Th",
    )
    await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Confirmed", "body_html": "<p>Hello</p>",
    })
    base = f"/api/v1/bookings/{booking['id']}/automation"
    assert (await client.post(f"{base}/mark-sent/on_booking", headers=headers)).status_code == 200
    # Sending by mail as well still needs the resend confirmation.
    r = await client.post(f"{base}/send/on_booking", headers=headers, json={"confirm_resend": False})
    assert r.status_code == 409
    r = await client.post(f"{base}/send/on_booking", headers=headers, json={"confirm_resend": True})
    assert r.status_code == 200, r.text
    row = (await sends_for(db, booking["id"]))["on_booking"]
    assert row.channel == "email" and row.marked_by_user_id is None and row.mail_id is not None


async def test_mark_sent_refusals(client: AsyncClient, admin_user, farm_account):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Refusal House")
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-07-10", "check_out": "2034-07-12",
        "guest_name": "Short Stay",
    })
    booking = r.json()
    base = f"/api/v1/bookings/{booking['id']}/automation/mark-sent"

    r = await client.post(f"{base}/nonsense", headers=headers)
    assert r.status_code == 422
    # during_stay does not exist on a two-night stay.
    r = await client.post(f"{base}/during_stay", headers=headers)
    assert r.status_code == 422
    # The indemnity reminder is switched off (GS-IND-OFF default).
    r = await client.post(f"{base}/indemnity_reminder", headers=headers)
    assert r.status_code == 422

    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-07-20", "check_out": "2034-07-22",
        "status": "blocked",
    })
    blocked = r.json()
    r = await client.post(
        f"/api/v1/bookings/{blocked['id']}/automation/mark-sent/on_booking", headers=headers
    )
    assert r.status_code == 422


# ── Remove list ──────────────────────────────────────────────────

async def _attached_booking(client: AsyncClient, headers: dict, name: str, start: date) -> tuple:
    prop = await make_property(client, headers, name=name)
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "property_id": prop["id"], "name": f"{name} flow", "kind": "booking",
        "items": [
            {"title": "Prepare linen", "anchor": "check_in", "offset_days": -1},
            {"title": "Welcome", "anchor": "check_in", "offset_days": 0},
            {"title": "Clean", "anchor": "check_out", "offset_days": 0},
        ],
    })
    assert r.status_code == 201, r.text
    template = r.json()
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": _iso(start),
        "check_out": _iso(start + timedelta(days=3)), "guest_name": "List Guest",
    })
    booking = r.json()
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 201, r.text
    return booking, template, r.json()


async def test_remove_list_takes_open_items_and_keeps_ticked_ones(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    booking, template, items = await _attached_booking(
        client, headers, "Remove List House", date(2034, 8, 10)
    )
    assert len(items) == 3
    r = await client.patch(f"/api/v1/checklists/items/{items[0]['id']}", headers=headers,
                           json={"completed": True})
    assert r.status_code == 200, r.text
    # An ad-hoc item on the same stay carries no list name and stays.
    r = await client.post(f"/api/v1/properties/{booking['property_id']}/checklist",
                          headers=headers, json={"title": "Fix the gate", "booking_id": booking["id"]})
    assert r.status_code == 201, r.text

    r = await client.delete(f"/api/v1/bookings/{booking['id']}/checklists",
                            headers=headers, params={"name": template["name"]})
    assert r.status_code == 200, r.text
    assert r.json() == {"removed": 2, "kept_done": 1}

    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    left = r.json()
    named = [i for i in left if i["group_name"] == template["name"]]
    assert [i["id"] for i in named] == [items[0]["id"]]
    assert any(i["title"] == "Fix the gate" for i in left)

    # The template itself is untouched: the list can be attached again.
    r = await client.get("/api/v1/checklists/templates", headers=headers)
    assert any(t["id"] == template["id"] for t in r.json())

    r = await client.delete(f"/api/v1/bookings/{booking['id']}/checklists",
                            headers=headers, params={"name": "No such list"})
    assert r.status_code == 404
    r = await client.delete(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers)
    assert r.status_code == 422                     # the name is required


async def test_remove_list_respects_the_tenant(client: AsyncClient, admin_user, tenants):
    """Tenant isolation (mandatory per new route): a user who holds rentals
    for Umber Works only cannot strip a Fern42 stay's list."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Farm Only House", tenant_id=fern42.id)
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "property_id": prop["id"], "name": "Farm flow", "kind": "booking",
        "items": [{"title": "Prepare", "anchor": "check_in", "offset_days": -1}],
    })
    template = r.json()
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": prop["id"], "check_in": "2034-09-10", "check_out": "2034-09-13",
        "guest_name": "Farm Guest",
    })
    booking = r.json()
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": template["id"]})
    assert r.status_code == 201, r.text

    umber_only = await create_user_with_modules(
        client, headers, umber.id, "gc2-umber-only@example.com",
        modules={"rentals": "manage"},
    )
    r = await client.delete(f"/api/v1/bookings/{booking['id']}/checklists",
                            headers=umber_only, params={"name": "Farm flow"})
    assert r.status_code == 404
    r = await client.get(f"/api/v1/bookings/{booking['id']}/checklist", headers=headers)
    assert len(r.json()) == 1                        # still there
