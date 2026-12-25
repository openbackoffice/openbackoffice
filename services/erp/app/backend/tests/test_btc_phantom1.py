"""BTC-PHANTOM-1 (2026-10-24) — a Bitcoin link only exists once it reaches the guest.

On the bot the bell said "Bitcoin link expired, unpaid: Paul Hasel ... Cancel
the booking to free the calendar" for three ordinary platform stays. None of
them was ever sent a Bitcoin link: opening the booking's guest-communication
status or a preview made one, committed it, and 14 days later it "ran out".

Scope sync with the operator, the same day, pinned here:

  * status screen and preview make no link; the preview shows a marked sample
    → `test_status_screen_and_preview_make_no_link`
  * a send without a Bitcoin placeholder makes none
    → `test_send_without_a_bitcoin_placeholder_makes_no_link`
  * a send with one makes it, puts the real address in the mail, marks it shared
    → `test_send_with_a_bitcoin_placeholder_makes_and_shares_the_link`
  * "Copy for chat" reaches the guest: it makes the link (sample in preview,
    real on copy) → `test_copy_for_chat_makes_a_shared_link`
  * the bell warns only about links that went out
    → `test_bell_ignores_a_link_that_never_went_out`
  * a link that never went out and ran out is replaced by the next send
    → `test_dead_unshared_link_is_replaced_by_the_send`
  * a text that still carries the sample is never sent
    → `test_sender_refuses_a_text_that_still_carries_the_sample`

Delivery is monkeypatched at mail_smtp._deliver (test_guest_automation's
fixtures); see GUEST for the address.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink
from app.models.mail import Mail
from app.models.property import Property
from app.services import booking_bitcoin
from tests.conftest import auth_headers, create_user_via_api
from tests.test_gs1_guest_site import _booking
from tests.test_gs2 import _age_link, _bell, _expired_keys, _uncapped_bell, fourteen_days  # noqa: F401
from tests.test_gs_btc import _future, bitcoin_rule  # noqa: F401  (fixture)
from tests.test_guest_automation import farm_account, sends_for, smtp_capture  # noqa: F401
from tests.test_pos_bitcoin import btcpay_fake  # noqa: F401  (fixture)
from tests.test_properties import make_property

#: Delivery is mocked (smtp_capture), so nothing leaves the suite. Not the operator’s
#: address: a booking with it links to a CRM person whose first name then
#: shows up in other files' tests (test_gs2 expects "the operator").
#: Its own name too: the CRM matches guests by name, and test_gs2 gives
#: "Gsbtc Guest" the operator’s address.
GUEST = "phantom-guest@example.com"
WITH_LINK = '<p>Pay with Bitcoin: <a href="{{bitcoin_pay_url}}">{{bitcoin_amount}}</a></p>'
WITHOUT_LINK = "<p>Hello {{guest_first_name}}, see you on {{check_in}}.</p>"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _links(db, booking_id: int) -> list[BookingPayLink]:
    rows = (await db.exec(
        select(BookingPayLink).where(BookingPayLink.booking_id == booking_id).order_by(BookingPayLink.id)
    )).all()
    for row in rows:
        await db.refresh(row)
    return list(rows)


async def _templates(client, headers, property_id: int) -> None:
    """on_booking without Bitcoin (like template 5 on the bot), bitcoin_payment
    with it (template 8)."""
    for touchpoint, body in (("on_booking", WITHOUT_LINK), ("bitcoin_payment", WITH_LINK)):
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": property_id, "touchpoint": touchpoint,
            "subject": f"[{touchpoint}] Your stay", "body_html": body,
        })
        assert r.status_code == 200, r.text


async def _stay(client, headers, tenant_id: int, name: str, value: str, **extra) -> dict:
    prop = await make_property(client, headers, name=name, tenant_id=tenant_id)
    return await _booking(client, headers, prop["id"], _future(40), nights=3,
                          guest_name="Phantom Guest", booking_value=value, **extra)


async def _stay_with_templates(client, headers, tenant_id: int, name: str) -> dict:
    b = await _stay(client, headers, tenant_id, name, "2450.00", guest_email=GUEST)
    await _templates(client, headers, b["property_id"])
    return b


async def _sent_body(db, booking_id: int, touchpoint: str) -> str:
    row = (await sends_for(db, booking_id))[touchpoint]
    assert row.status == "sent", row.error
    mail = await db.get(Mail, row.mail_id)
    return mail.body_html


# ── Reading makes nothing ────────────────────────────────────────────────────

async def test_status_screen_and_preview_make_no_link(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, farm_account, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Read")

    r = await client.get(f"/api/v1/bookings/{b['id']}/automation", headers=headers)
    assert r.status_code == 200, r.text
    row = next(t for t in r.json()["touchpoints"] if t["touchpoint"] == "bitcoin_payment")
    # The sample fills the gap: no "would render empty" warning for a link
    # the send is going to make.
    assert row["empty_placeholders"] == []

    for touchpoint in ("on_booking", "bitcoin_payment"):
        r = await client.get(f"/api/v1/bookings/{b['id']}/automation/preview/{touchpoint}", headers=headers)
        assert r.status_code == 200, r.text
    preview = r.json()
    assert booking_bitcoin.SAMPLE_LINK in preview["body_html"]
    assert booking_bitcoin.SAMPLE_LINK in preview["chat_text"]
    assert preview["sample_link"] is True          # the modal says so in words
    assert "R 2,401" in preview["body_html"]       # the amount is real

    assert await _links(db, b["id"]) == []
    # And the booking card agrees: nothing to show, nothing expired.
    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert (card["link_url"], card["link_expired"]) == (None, False)


# ── Sending ──────────────────────────────────────────────────────────────────

async def test_send_without_a_bitcoin_placeholder_makes_no_link(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, farm_account, smtp_capture, db
):
    """The confirmation of a Booking.com stay (#33, #47, #48): no Bitcoin in
    the template, so no link, so nothing to run out."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Plain Send")

    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/on_booking",
                          headers=headers, json={})
    assert r.status_code == 200, r.text
    assert len(smtp_capture) == 1
    assert await _links(db, b["id"]) == []


async def test_send_with_a_bitcoin_placeholder_makes_and_shares_the_link(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, farm_account, smtp_capture, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Bitcoin Send")

    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/bitcoin_payment",
                          headers=headers, json={})
    assert r.status_code == 200, r.text
    links = await _links(db, b["id"])
    assert len(links) == 1
    link = links[0]
    assert link.shared_at is not None and link.revoked_at is None
    body = await _sent_body(db, b["id"], "bitcoin_payment")
    assert booking_bitcoin.public_url(link) in body
    assert booking_bitcoin.SAMPLE_LINK not in body
    # The address in the mail opens the pay page.
    token = booking_bitcoin.public_url(link).rsplit("/", 1)[1]
    assert (await client.get(f"/api/v1/pay/{token}")).status_code == 200

    # The next mail with the link carries the SAME one, no second row.
    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/bitcoin_payment",
                          headers=headers, json={"confirm_resend": True})
    assert r.status_code == 200, r.text
    assert [x.id for x in await _links(db, b["id"])] == [link.id]


async def test_copy_for_chat_makes_a_shared_link(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, farm_account, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Chat")

    # A chat text without Bitcoin makes nothing either.
    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/chat-text/on_booking", headers=headers)
    assert r.status_code == 200, r.text
    assert await _links(db, b["id"]) == []

    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/chat-text/bitcoin_payment", headers=headers)
    assert r.status_code == 200, r.text
    (link,) = await _links(db, b["id"])
    assert link.shared_at is not None
    assert booking_bitcoin.public_url(link) in r.json()["chat_text"]
    assert booking_bitcoin.SAMPLE_LINK not in r.json()["chat_text"]
    assert r.json()["sample_link"] is False

    # The preview now shows the real link too: it exists.
    r = await client.get(f"/api/v1/bookings/{b['id']}/automation/preview/bitcoin_payment", headers=headers)
    assert booking_bitcoin.public_url(link) in r.json()["body_html"]


async def test_copy_for_chat_is_scoped_to_held_companies(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, db
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Chat Iso")
    await create_user_via_api(client, headers, umber.id, "phantom.iso@example.com", tenant_ids=[umber.id])
    r = await client.post("/api/v1/auth/login", data={"username": "phantom.iso@example.com",
                                                     "password": "TestPass123"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/chat-text/bitcoin_payment", headers=other)
    assert r.status_code in (403, 404)
    assert await _links(db, b["id"]) == []


# ── The bell ─────────────────────────────────────────────────────────────────

async def _quiet(client, headers, booking_id: int) -> None:
    """Cancel a stay this file left ringing: the bell is shared across files,
    and test_gs2 starts from a quiet one."""
    r = await client.post(f"/api/v1/bookings/{booking_id}/cancel", headers=headers)
    assert r.status_code == 200, r.text


async def _system_link(db, booking_id: int) -> BookingPayLink:
    """A link the old code made on a render: by nobody, never shared."""
    booking = await db.get(Booking, booking_id)
    prop = await db.get(Property, booking.property_id)
    link = await booking_bitcoin._create_link(db, booking, prop.tenant_id, None)
    await db.commit()
    return link


async def test_bell_ignores_a_link_that_never_went_out(
    client: AsyncClient, admin_user, tenants, fourteen_days, btcpay_fake, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "Phantom Bell", "4300.00")
    link = await _system_link(db, b["id"])
    await _age_link(db, b["id"], 20)
    assert f"booking:{b['id']}:bitcoin_expired" not in _expired_keys(await _bell(client, headers))

    # The same link, had it reached the guest, rings.
    await db.refresh(link)
    link.shared_at = datetime.utcnow() - timedelta(days=20)
    db.add(link)
    await db.commit()
    assert f"booking:{b['id']}:bitcoin_expired" in _expired_keys(await _bell(client, headers))
    await _quiet(client, headers, b["id"])


async def test_dead_unshared_link_is_replaced_by_the_send(
    client: AsyncClient, admin_user, tenants, fourteen_days, btcpay_fake, farm_account, smtp_capture, db
):
    """#45 on the 26th: its phantom ran out on the 25th. A Bitcoin mail sent
    then must carry a working link, not an empty paragraph."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Replace")
    old = await _system_link(db, b["id"])
    await _age_link(db, b["id"], 20)

    # The preview does not pretend the dead link is the guest's.
    r = await client.get(f"/api/v1/bookings/{b['id']}/automation/preview/bitcoin_payment", headers=headers)
    assert booking_bitcoin.SAMPLE_LINK in r.json()["body_html"]

    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/bitcoin_payment",
                          headers=headers, json={})
    assert r.status_code == 200, r.text
    first, fresh = await _links(db, b["id"])
    assert first.id == old.id and first.revoked_at is not None
    assert fresh.revoked_at is None and fresh.shared_at is not None
    body = await _sent_body(db, b["id"], "bitcoin_payment")
    assert booking_bitcoin.public_url(fresh) in body
    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert card["link_expired"] is False and card["link_url"] == booking_bitcoin.public_url(fresh)


async def test_dead_shared_link_is_not_replaced_by_the_send(
    client: AsyncClient, admin_user, tenants, fourteen_days, btcpay_fake, farm_account, smtp_capture, db
):
    """GS-2 stays: the guest had the link and let it run out. A fresh window
    is a person's "New link", never a side effect of the next mail."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Keep")
    r = await client.post(f"/api/v1/bookings/{b['id']}/bitcoin/link", headers=headers, json={})
    assert r.status_code == 200, r.text
    await _age_link(db, b["id"], 20)

    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/bitcoin_payment",
                          headers=headers, json={})
    assert r.status_code == 200, r.text
    assert len(await _links(db, b["id"])) == 1
    body = await _sent_body(db, b["id"], "bitcoin_payment")
    assert "/pay/" not in body
    await _quiet(client, headers, b["id"])


async def test_sender_refuses_a_text_that_still_carries_the_sample(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, farm_account, smtp_capture,
    monkeypatch, db,
):
    """The last net: should the link step ever be skipped, the guest gets no
    mail rather than one whose Bitcoin link leads nowhere."""
    from app.services import guest_automation

    async def _skipped(session, booking_id, values, language, *texts):  # noqa: ARG001
        return values, None

    monkeypatch.setattr(guest_automation, "with_pay_link", _skipped)
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay_with_templates(client, headers, fern42.id, "Phantom Guard")
    r = await client.post(f"/api/v1/bookings/{b['id']}/automation/send/bitcoin_payment",
                          headers=headers, json={})
    assert r.status_code == 502, r.text
    assert "Bitcoin link could not be made" in r.json()["detail"]
    assert smtp_capture == []
    assert (await sends_for(db, b["id"]))["bitcoin_payment"].status == "failed"
