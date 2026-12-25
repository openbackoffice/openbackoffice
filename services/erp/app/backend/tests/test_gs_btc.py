"""GS-BTC (2026-10-08) — Bitcoin is 2 % cheaper, at the till and for a stay.

What the operator’s acceptance asks for, and where each piece is pinned:

  * the same booking with card, EFT and BTC shows the right amounts
    → `test_card_eft_and_bitcoin_amounts_for_one_booking`
  * percentage changed → every place shows the new value without a deploy
    → `test_changed_percentage_reaches_every_place`
  * the pay page shows the amount, opens an invoice and sees the payment
    → `test_pay_page_opens_invoice_and_sees_the_payment`
  * amount never from the URL, token with expiry
    → `test_amount_from_the_request_is_ignored`, `test_link_is_dead_after_arrival_*`

Plus the operator’s addendum of the same day: NightsBridge bookings did not write the
CRM booking note (seen on three guests) → `test_nightsbridge_booking_writes_the_crm_note`.

The own-site mail fixture is the REAL booking mail of NB-120000013 from the
box, anonymised (name, address, phone, flight, ids). It is what carries the
deposit line and "The credit card was submitted to the PAYBRIDGE gateway",
which the Booking.com fixture from GS-1 does not have.

The two instance values live in `app_settings` of the SHARED test database, so
the fixture that sets them removes them again; test_pos_bitcoin would
otherwise see a discount it never asked for.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.app_setting import AppSetting
from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink, BookingPayment
from app.models.crm_note import CrmNote
from app.models.property_ledger import PropertyLedgerEntry
from app.services import (
    bitcoin_pricing,
    booking_bitcoin,
    btcpay,
    guest_automation,
    instance_values,
    nightsbridge_mail,
    user_purge,
)
from tests.conftest import auth_headers, create_user_via_api
from tests.test_gs1_guest_site import NB_BOOKING, _add_mail, _booking, _nb_new
from tests.test_pos_bitcoin import _product, btcpay_fake  # noqa: F401  (fixture)
from tests.test_properties import make_property

FIXTURES = Path(__file__).parent / "fixtures"
NB_OWN_SITE = (FIXTURES / "nightsbridge_booking_own_site.html").read_text(encoding="utf-8")
OWN_SITE_SUBJECT = "Booking for Hilltop Studios (10001) - Ben Example, Wednesday, 1 December 2027"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _set_instance(session_factory, key: str, value: str | None) -> None:
    async with session_factory() as s:
        row = await s.get(AppSetting, key)
        if value is None:
            if row is not None:
                await s.delete(row)
        elif row is None:
            s.add(AppSetting(key=key, value=value))
        else:
            row.value = value
            s.add(row)
        await s.commit()


@pytest.fixture
async def bitcoin_rule(session_factory):
    """2 % and R1000, as on the bot — removed again afterwards."""
    await _set_instance(session_factory, instance_values.BITCOIN_DISCOUNT_PERCENT, "2")
    await _set_instance(session_factory, instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT, "1000")
    yield
    await _set_instance(session_factory, instance_values.BITCOIN_DISCOUNT_PERCENT, None)
    await _set_instance(session_factory, instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT, None)


def _future(days: int) -> date:
    return date.today() + timedelta(days=days)


# ── The rule, pure ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("amount, percent, btc, discount", [
    ("2450.00", "2", "2401.00", "49.00"),        # the concept's example
    ("10575.00", "2", "10363.00", "212.00"),     # an open rest: floored to whole rand
    ("35.00", "2", "34.00", "1.00"),             # small till sale: in the guest's favour
    ("1000.00", "2.5", "975.00", "25.00"),
    ("2450.00", "0", "2450.00", "0.00"),         # no discount configured
])
def test_bitcoin_price_is_floored_to_whole_rand(amount, percent, btc, discount):
    q = bitcoin_pricing.price(Decimal(amount), Decimal(percent))
    assert (str(q.amount), str(q.discount)) == (btc, discount)
    assert q.amount + q.discount == Decimal(amount)


def test_broken_values_read_as_off_never_as_something_else():
    assert bitcoin_pricing.parse_percent("") == 0
    assert bitcoin_pricing.parse_percent("abc") == 0
    assert bitcoin_pricing.parse_percent("60") == 0          # a typo for 6, not a policy
    assert bitcoin_pricing.parse_percent("2,5") == Decimal("2.5")
    assert bitcoin_pricing.parse_limit("") is None
    assert bitcoin_pricing.parse_limit("-1") is None
    assert bitcoin_pricing.label(Decimal("2.00")) == "2 %"
    assert bitcoin_pricing.label(Decimal("2.5")) == "2.5 %"


def test_lightning_only_up_to_the_limit():
    limit = Decimal("1000")
    assert bitcoin_pricing.methods_for(Decimal("1000.00"), limit) == ("BTC-LN",)
    assert bitcoin_pricing.methods_for(Decimal("0.01"), limit) == ("BTC-LN",)
    assert bitcoin_pricing.methods_for(Decimal("1000.01"), limit) == ("BTC-CHAIN",)
    # No limit set: on-chain, which can always arrive. Lightning is what the
    # operator has to switch on by saying how much the channel can receive.
    assert bitcoin_pricing.methods_for(Decimal("99999"), None) == ("BTC-CHAIN",)
    assert bitcoin_pricing.methods_for(Decimal("1.00"), None) == ("BTC-CHAIN",)


def test_an_invoice_never_offers_both_methods():
    """BTC-GAP, the rule the whole fix rests on.

    BTCPay derives the on-chain address of every method an invoice offers, so
    two methods on one invoice means an address nobody pays. Twenty of those in
    a row and a BIP-44 wallet stops finding the account. Pinned over the amount
    range rather than at the edges: this went wrong as a missing BRANCH, not as
    an off-by-one, and the earlier test above would still pass if the function
    returned both for, say, everything under a hundred.
    """
    for limit in (None, Decimal("0.5"), Decimal("53"), Decimal("1000"), Decimal("100000")):
        for amount in ("0.01", "1", "52.99", "53", "53.01", "999.99", "1000", "1000.01", "99999"):
            methods = bitcoin_pricing.methods_for(Decimal(amount), limit)
            assert len(methods) == 1, f"{amount} at limit {limit} offered {methods}"
            assert methods[0] in bitcoin_pricing.btcpay.PAYMENT_METHODS


# ── The NightsBridge mail, real ──────────────────────────────────────────────

def test_parse_own_site_mail_reads_deposit_and_card():
    p = nightsbridge_mail.parse_mail(OWN_SITE_SUBJECT, NB_OWN_SITE)
    assert (p.total_amount, p.deposit_amount) == (Decimal("21150.00"), Decimal("10575.00"))
    assert p.payment_info == "card_deposit"
    assert nightsbridge_mail.channel_of(p.source_label) == "direct"   # "Own web site." with the stop
    row = SimpleNamespace(payment_info=p.payment_info, total_amount=p.total_amount,
                          deposit_amount=p.deposit_amount)
    assert nightsbridge_mail.prepaid_of(row) == Decimal("10575.00")


def test_parse_booking_com_mail_is_platform_prepaid():
    p = nightsbridge_mail.parse_mail(
        "Booking for Fern42 (10001) - Booking.com, Saturday, 11 December 2027", NB_BOOKING
    )
    assert p.payment_info == "platform_prepaid"
    row = SimpleNamespace(payment_info=p.payment_info, total_amount=p.total_amount,
                          deposit_amount=p.deposit_amount)
    assert nightsbridge_mail.prepaid_of(row) == p.total_amount


def test_mail_without_a_payment_line_is_nothing_paid():
    """EFT chosen at checkout: no card line, no platform line."""
    body = NB_OWN_SITE.replace("The credit card was submitted to the PAYBRIDGE gateway.", "")
    p = nightsbridge_mail.parse_mail(OWN_SITE_SUBJECT, body)
    assert p.payment_info is None and p.deposit_amount == Decimal("10575.00")


async def test_nightsbridge_booking_writes_the_crm_note(client: AsyncClient, admin_user, tenants, db):
    """the operator, 2026-10-08: 'die neuen Buchungen … legen zwar einen Kontakt an,
    aber der Link und die Info zur Buchung fehlt'."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GSBTC Own Site Studio", tenant_id=fern42.id)
    body = (NB_OWN_SITE.replace("Meadow Side Studio", "GSBTC Own Site Studio")
            .replace("NB-120000003", "NB-140000001")
            .replace("ben.example@example.org", "gsbtc.note@example.org"))
    await _add_mail(db, fern42.id, OWN_SITE_SUBJECT, body, sender="booking@nightsbridge.co.za")
    await nightsbridge_mail.ingest_pending(db)

    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    [b] = r.json()
    assert b["channel"] == "direct"
    # RENT-FIN-1: the mail says "card deposit", so we collect; the deposit
    # itself is the PayBridge mail's row, and that mail is not part of this test.
    assert b["collection"] == "we_collect"
    assert b["amount_prepaid"] == "0.00"
    r = await client.get(f"/api/v1/persons/{b['crm_person_id']}/history", headers=headers)
    assert r.status_code == 200, r.text
    notes = [e for e in r.json()["entries"] if f"/rentals/bookings/{b['id']})" in e["content"]]
    assert len(notes) == 1
    assert notes[0]["author_name"] == "NightsBridge mail"
    assert "Direct booking 01.12.2027 → 10.12.2027, GSBTC Own Site Studio" in notes[0]["content"]


async def test_a_human_note_still_blocks_the_purge(client: AsyncClient, admin_user, tenants, db):
    """author_id became nullable for SYSTEM notes; a person's note must still
    block deleting their account instead of turning anonymous."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    user = await create_user_via_api(client, headers, umber.id, "gsbtc.purge@example.com")
    db.add(CrmNote(tenant_id=umber.id, target_type="person", target_id=1,
                   content="gsbtc purge probe", author_id=user["id"]))
    await db.commit()
    plan = await user_purge.build_purge_plan(user["id"], db)
    assert any(b["table"] == "crm_notes" for b in plan.blockers)
    assert not any(c["table"] == "crm_notes" for c in plan.clears)


# ── Booking card: card, EFT and Bitcoin for one stay ─────────────────────────

async def _stay(client, headers, tenant_id: int, name: str, value: str, **extra) -> dict:
    prop = await make_property(client, headers, name=name, tenant_id=tenant_id)
    return await _booking(client, headers, prop["id"], _future(40), nights=3,
                          guest_name="Gsbtc Guest", booking_value=value, **extra)


async def test_card_eft_and_bitcoin_amounts_for_one_booking(
    client: AsyncClient, admin_user, tenants, bitcoin_rule
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Amounts", "2450.00")
    r = await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)
    assert r.status_code == 200, r.text
    out = r.json()
    # Card and EFT pay the open amount, Bitcoin 2 % less, floored.
    assert out["open_amount"] == "2450.00"
    assert (out["bitcoin_amount"], out["discount_amount"], out["discount_label"]) == ("2401.00", "49.00", "2 %")
    assert out["lightning"] is False                  # above R1000 → on-chain only
    assert out["stage"] == "open" and out["link_url"] is None   # GET makes no link

    # A card deposit recorded on the booking: only the rest is open.
    # RENT-FIN-1: a payment row instead of the retired field.
    r = await client.post(f"/api/v1/bookings/{b['id']}/payments", headers=headers, json={
        "source": "paybridge_card", "paid_on": "2026-12-01", "amount": "1225.00"})
    assert r.status_code == 201, r.text
    out = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert (out["open_amount"], out["bitcoin_amount"]) == ("1225.00", "1200.00")


async def test_changed_percentage_reaches_every_place(
    client: AsyncClient, admin_user, fern42_user, tenants, bitcoin_rule, btcpay_fake
):
    """Changed in Settings → Instance (the generic writer), read live by the
    booking card, the pay page and the till — no deploy, no restart."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Percent", "2450.00")
    r = await client.post(f"/api/v1/bookings/{b['id']}/bitcoin/link", headers=headers, json={})
    token = r.json()["link_url"].rsplit("/", 1)[1]

    r = await client.put("/api/v1/settings/bitcoin_discount_percent", headers=headers, json={"value": "3"})
    assert r.status_code == 200, r.text

    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    page = (await client.get(f"/api/v1/pay/{token}")).json()
    assert card["bitcoin_amount"] == page["bitcoin_amount"] == "2376.00"   # 2450 × 0.97 = 2376.50 → 2376
    assert page["discount_label"] == "3 %"

    till = auth_headers(fern42_user)
    methods = (await client.get("/api/v1/pos/payment-methods", headers=till)).json()
    assert next(m for m in methods if m["code"] == "bitcoin")["discount_percent"] == "3.00" or \
        Decimal(next(m for m in methods if m["code"] == "bitcoin")["discount_percent"]) == 3
    product = await _product(client, till, "GSBTC Percent Wine", "100.00")
    r = await client.post("/api/v1/pos/sales", headers=till, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 201, r.text
    assert (r.json()["total_amount"], r.json()["discount_amount"]) == ("97.00", "3.00")

    # A typo is refused rather than read as "no discount".
    r = await client.put("/api/v1/settings/bitcoin_discount_percent", headers=headers, json={"value": "two"})
    assert r.status_code == 422


# ── The pay page ─────────────────────────────────────────────────────────────

async def _link(client, headers, booking_id: int) -> str:
    r = await client.post(f"/api/v1/bookings/{booking_id}/bitcoin/link", headers=headers, json={})
    assert r.status_code == 200, r.text
    return r.json()["link_url"].rsplit("/", 1)[1]


async def test_pay_page_opens_invoice_and_sees_the_payment(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Pay Page", "900.00")
    token = await _link(client, headers, b["id"])

    page = (await client.get(f"/api/v1/pay/{token}")).json()
    assert page["stage"] == "open" and page["unit_name"] == "GSBTC Pay Page"
    assert (page["open_amount"], page["bitcoin_amount"]) == ("900.00", "882.00")
    assert page["lightning"] is True and page["invoice"] is None
    # The guest's name (Durchspiel 2026-10-09), never their contact details.
    assert page["guest_name"] == "Gsbtc Guest"
    assert "@" not in str(page)

    r = await client.post(f"/api/v1/pay/{token}/invoice")
    assert r.status_code == 200, r.text
    page = r.json()
    created = btcpay_fake.created[-1]
    # BTC-GAP: R882 is under the limit, so Lightning ALONE. Asking for both
    # here is what used to make BTCPay derive an address nobody paid.
    assert created["amount"] == "882.00" and created["checkout"]["paymentMethods"] == ["BTC-LN"]
    # "Name der Gäste müssen auf die Invoice" — BTCPay's own buyer and item fields.
    assert created["metadata"]["buyerName"] == "Gsbtc Guest"
    assert created["metadata"]["itemDesc"].startswith("GSBTC Pay Page, ")
    assert page["stage"] == "awaiting_payment" and page["invoice"]["payment_uri"].startswith("lightning:")
    assert page["invoice"]["onchain_address"] is None     # none was derived, which is the point
    # A second click while it runs is the SAME invoice, not a new one.
    again = await client.post(f"/api/v1/pay/{token}/invoice")
    assert len([c for c in btcpay_fake.created if c["metadata"].get("bookingId") == b["id"]]) == 1
    assert again.json()["invoice"]["payment_uri"] == page["invoice"]["payment_uri"]

    btcpay_fake.set(created["id"], "Settled", payments=("Settled",))
    await _age(db, b["id"])
    page = (await client.get(f"/api/v1/pay/{token}/status")).json()
    assert page["stage"] == "paid" and page["open_amount"] == "0.00" and page["paid_amount"] == "900.00"

    # The ledger income is what arrived: 900 less the 18 discount.
    income = (await db.exec(select(PropertyLedgerEntry).where(
        PropertyLedgerEntry.booking_id == b["id"], PropertyLedgerEntry.entry_type == "income"
    ))).one()
    await db.refresh(income)
    assert income.amount == Decimal("882.00") and "Bitcoin discount" in income.note

    card = (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=headers)).json()
    assert card["stage"] == "paid" and card["payments"][0]["status"] == "settled"
    # Paid stays visible until the arrival day; a new invoice is refused.
    r = await client.post(f"/api/v1/pay/{token}/invoice")
    assert r.status_code == 409


async def _age(db, booking_id: int) -> None:
    for p in (await db.exec(select(BookingPayment).where(BookingPayment.booking_id == booking_id))).all():
        await db.refresh(p)
        p.last_checked_at = datetime.utcnow() - timedelta(seconds=10)
        db.add(p)
    await db.commit()


async def test_above_the_lightning_limit_is_on_chain_only(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Onchain", "5000.00")
    token = await _link(client, headers, b["id"])
    r = await client.post(f"/api/v1/pay/{token}/invoice")
    assert r.status_code == 200, r.text
    assert btcpay_fake.created[-1]["checkout"]["paymentMethods"] == ["BTC-CHAIN"]
    assert r.json()["invoice"]["lightning"] is False


async def test_amount_from_the_request_is_ignored(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake
):
    """No endpoint takes an amount. A query string is ignored, a body is not
    even read — the invoice is the booking's open amount minus the discount."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Url Amount", "600.00")
    token = await _link(client, headers, b["id"])
    page = (await client.get(f"/api/v1/pay/{token}?amount=1&discount_percent=99")).json()
    assert page["bitcoin_amount"] == "588.00"
    r = await client.post(f"/api/v1/pay/{token}/invoice?amount=1", json={"amount": "1.00"})
    assert r.status_code == 200, r.text
    assert btcpay_fake.created[-1]["amount"] == "588.00"


async def test_link_is_dead_after_arrival_and_after_renew(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Expiry", "700.00")
    token = await _link(client, headers, b["id"])
    unknown = await client.get("/api/v1/pay/" + "x" * 43)
    assert unknown.status_code == 404

    # "New link": the old one answers exactly like an unknown one.
    r = await client.post(f"/api/v1/bookings/{b['id']}/bitcoin/link", headers=headers, json={"renew": True})
    new_token = r.json()["link_url"].rsplit("/", 1)[1]
    assert new_token != token
    old = await client.get(f"/api/v1/pay/{token}")
    assert (old.status_code, old.json()) == (unknown.status_code, unknown.json())
    assert (await client.get(f"/api/v1/pay/{new_token}")).status_code == 200

    # The arrival day is the last day; the day after it is gone.
    booking = await db.get(Booking, b["id"])
    booking.check_in = date.today() - timedelta(days=1)
    booking.check_out = date.today() + timedelta(days=2)
    db.add(booking)
    await db.commit()
    gone = await client.get(f"/api/v1/pay/{new_token}")
    assert (gone.status_code, gone.json()) == (unknown.status_code, unknown.json())


async def test_cancelled_stay_has_no_pay_page(client: AsyncClient, admin_user, tenants, bitcoin_rule):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Cancelled", "700.00")
    token = await _link(client, headers, b["id"])
    r = await client.post(f"/api/v1/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/v1/pay/{token}")).status_code == 404


async def test_token_is_derived_and_only_its_hash_is_stored(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Token", "700.00")
    token = await _link(client, headers, b["id"])
    link = (await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == b["id"]))).one()
    assert token not in (link.token_hash, link.nonce)
    assert booking_bitcoin.token_for(link) == token        # the next mail shows the same link
    assert len(token) >= 43                                  # 256 bits


async def test_booking_bitcoin_is_scoped_to_held_companies(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Isolation", "700.00")
    user = await create_user_via_api(client, headers, umber.id, "gsbtc.iso@example.com",
                                     tenant_ids=[umber.id])
    r = await client.post("/api/v1/auth/login", data={"username": "gsbtc.iso@example.com",
                                                     "password": "TestPass123"})
    token = r.json()["access_token"]
    other = {"Authorization": f"Bearer {token}"}
    assert (await client.get(f"/api/v1/bookings/{b['id']}/bitcoin", headers=other)).status_code in (403, 404)
    assert (await client.post(f"/api/v1/bookings/{b['id']}/bitcoin/link", headers=other,
                              json={})).status_code in (403, 404)


async def test_booking_with_an_invoice_cannot_be_deleted(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Delete", "700.00")
    token = await _link(client, headers, b["id"])
    await client.post(f"/api/v1/pay/{token}/invoice")
    r = await client.delete(f"/api/v1/bookings/{b['id']}", headers=headers)
    assert r.status_code == 409


# ── The money mapping ────────────────────────────────────────────────────────

def _snap(status: str, extra: str = "None", paid: tuple[str, ...] = ()):
    prompt = btcpay.PaymentPrompt(
        method_id="BTC-CHAIN", activated=True, destination="bc1q", payment_link="", amount=Decimal("0.001"),
        due=Decimal("0"), payments=tuple(btcpay.PromptPayment(status=s, value=Decimal("0.001"), id=f"tx{i}")
                                         for i, s in enumerate(paid)),
    )
    return btcpay.InvoiceSnapshot(id="INV", status=status, additional_status=extra, amount=Decimal("1"),
                                  currency="ZAR", expires_at=None, monitoring_expires_at=None,
                                  order_id=None, prompts=(prompt,))


def _payment(status="pending"):
    return BookingPayment(tenant_id=1, booking_id=1, currency="ZAR", list_amount=Decimal("100"),
                          discount_percent=Decimal("2"), discount_amount=Decimal("2"),
                          amount=Decimal("98"), methods="BTC-CHAIN", status=status, invoice_id="INV")


@pytest.mark.parametrize("start, status, extra, paid, end, flag", [
    ("pending", "New", "None", (), "pending", None),
    ("pending", "Processing", "None", ("Processing",), "pending", None),
    ("pending", "Settled", "None", ("Settled",), "settled", None),
    ("pending", "Expired", "None", (), "failed", None),
    ("pending", "Expired", "PaidPartial", ("Settled",), "failed", "partial_payment"),
    ("pending", "Expired", "PaidLate", ("Processing",), "pending", None),     # still confirming
    ("pending", "Expired", "PaidLate", ("Settled",), "settled", "paid_after_expiry"),
    ("failed", "Expired", "PaidLate", ("Settled",), "settled", "paid_after_expiry"),  # D2: payment wins
    ("pending", "Invalid", "None", (), "failed", None),
    ("settled", "Invalid", "None", (), "settled", None),                      # settled is final
])
def test_apply_snapshot_mapping(start, status, extra, paid, end, flag):
    p = _payment(start)
    booking_bitcoin.apply_snapshot(p, _snap(status, extra, paid))
    assert (p.status, p.flag) == (end, flag)


# ── Guest mail ───────────────────────────────────────────────────────────────

async def test_offer_paragraph_in_the_guest_mail(
    client: AsyncClient, admin_user, tenants, bitcoin_rule, btcpay_fake, db
):
    """{{bitcoin_offer}} is a whole paragraph with the link, or nothing at all
    (pre-paid stay) — never a sentence that ends in a gap."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _stay(client, headers, fern42.id, "GSBTC Mail", "2450.00", guest_email="tobias@umberworks.example")
    booking = await db.get(Booking, b["id"])
    from app.models.property import Property

    prop = await db.get(Property, booking.property_id)
    values, language = await guest_automation.render_context(db, booking, prop, None)
    assert language == "en"
    # The send makes the link first (BTC-PHANTOM-1); a bare render shows the sample.
    assert booking_bitcoin.SAMPLE_LINK in values["bitcoin_pay_url"]
    values, _ = await guest_automation.with_pay_link(db, b["id"], values, language, "{{bitcoin_offer}}")
    assert booking_bitcoin.SAMPLE_LINK not in values["bitcoin_pay_url"]
    assert values["bitcoin_amount"] == "R 2,401"
    assert values["bitcoin_pay_url"].startswith("http") and "/pay/" in values["bitcoin_pay_url"]
    html = guest_automation.render_placeholders("<p>Hi</p>{{bitcoin_offer}}", values, escape_html=True)
    assert f'<a href="{values["bitcoin_pay_url"]}">Pay R 2,401 with Bitcoin</a>' in html
    assert "2 % off" in html and "R 2,450" in html
    assert guest_automation.empty_placeholders("", "{{bitcoin_offer}}", values) == []

    # Fully pre-paid: the paragraph drops out, and no warning is raised for it.
    # RENT-FIN-1: a payment row instead of the retired field.
    r = await client.post(f"/api/v1/bookings/{b['id']}/payments", headers=headers, json={
        "source": "eft", "paid_on": "2026-12-01", "amount": "2450.00"})
    assert r.status_code == 201, r.text
    values, _ = await guest_automation.render_context(db, booking, prop, None)
    assert values["bitcoin_offer"] == "" and values["bitcoin_pay_url"] == ""
    assert guest_automation.empty_placeholders("", "{{bitcoin_offer}}", values) == []


def test_bitcoin_only_in_its_own_manual_template():
    """Durchspiel 2026-10-09: 'non-Bitcoin-Kunden möchte ich das nicht aufs Auge
    drücken' — the ordinary mails carry no Bitcoin; the manual template does."""
    from app.models.guest_message import MANUAL_TOUCHPOINTS
    from app.services.rental_templates import GUEST_TEMPLATES

    with_bitcoin = {
        t.touchpoint for t in GUEST_TEMPLATES
        if any("{{bitcoin_" in text for text in (t.subject, t.body_html, t.subject_de, t.body_html_de))
    }
    # RENT-FIN-3: the payment reminder carries {{bitcoin_offer}} too, but it is
    # sent by hand from the booking and the paragraph stays empty unless the
    # person ticks "Also offer a Bitcoin link" (test_rent_fin_3 holds that).
    # No mail of the series, and nothing sent by itself, offers Bitcoin.
    assert with_bitcoin == {"bitcoin_payment", "balance_reminder"}
    assert "bitcoin_payment" in MANUAL_TOUCHPOINTS
    from app.models.guest_message import AUTO_TOUCHPOINTS, SCHEDULED_TOUCHPOINTS
    assert not with_bitcoin & set(SCHEDULED_TOUCHPOINTS + AUTO_TOUCHPOINTS)
    tpl = next(t for t in GUEST_TEMPLATES if t.touchpoint == "bitcoin_payment")
    for body in (tpl.body_html, tpl.body_html_de):
        assert '<a href="{{bitcoin_pay_url}}">' in body and "{{bitcoin_amount}}" in body


def test_german_defaults_are_informal():
    """the operator switched every German template to 'Du' on 2026-10-08 and asked for
    them as the defaults; seven 'Sie' were left over (mostly subjects)."""
    import re

    from app.services.rental_templates import GUEST_TEMPLATES

    formal = re.compile(r"\b(Sie|Ihr|Ihre|Ihren|Ihrem|Ihrer|Möchten)\b")
    for tpl in GUEST_TEMPLATES:
        for text in (tpl.subject_de, tpl.body_html_de):
            # "Sie ersetzt das Papierformular" — the indemnity, not the guest.
            hits = [m for m in formal.findall(text.replace("Sie ersetzt", "")) if m]
            assert hits == [], (tpl.touchpoint, hits)


# ── Till ─────────────────────────────────────────────────────────────────────

async def test_till_takes_the_discount_and_prints_it(
    client: AsyncClient, fern42_user, bitcoin_rule, btcpay_fake
):
    till = auth_headers(fern42_user)
    product = await _product(client, till, "GSBTC Till Beer", "35.00")
    r = await client.post("/api/v1/pos/sales", headers=till, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 201, r.text
    sale = r.json()
    assert (sale["total_amount"], sale["discount_amount"]) == ("34.00", "1.00")
    assert sale["lines"][0]["line_total"] == "35.00"       # shelf price stays on the line
    assert btcpay_fake.created[-1]["amount"] == "34.00"
    assert Decimal(sale["subtotal_amount"]) + Decimal(sale["vat_amount"]) == Decimal("34.00")

    # BTC-GAP: R34 is under the limit, so Lightning ALONE. This is the shape of
    # sale that used to take a fresh address out of the xpub on its way past
    # the till and leave it unused, twenty of which hid the account from its
    # own wallet app.
    assert btcpay_fake.created[-1]["checkout"]["paymentMethods"] == ["BTC-LN"]
    pay = (await client.get(f"/api/v1/pos/sales/{sale['id']}/payment", headers=till)).json()
    assert pay["onchain_address"] is None
    assert pay["payment_uri"].startswith("lightning:")

    # Cash is never discounted.
    r = await client.post("/api/v1/pos/sales", headers=till, json={
        "payment_method": "cash", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert (r.json()["total_amount"], r.json()["discount_amount"]) == ("35.00", "0.00")

    # Above the Lightning limit the till QR is on-chain only too.
    big = await _product(client, till, "GSBTC Till Case", "1500.00")
    r = await client.post("/api/v1/pos/sales", headers=till, json={
        "payment_method": "bitcoin", "lines": [{"product_id": big["id"], "quantity": "1"}],
    })
    assert r.status_code == 201, r.text
    assert btcpay_fake.created[-1]["checkout"]["paymentMethods"] == ["BTC-CHAIN"]

    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/receipt", headers=till)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf")


async def test_day_end_counts_the_discount(
    client: AsyncClient, fern42_user, bitcoin_rule, btcpay_fake, session_factory
):
    from tests.test_pos import mark
    from tests.test_pos_bitcoin import _journal

    till = auth_headers(fern42_user)
    before = Decimal((await _journal(client, till))["total_discount"])
    product = await _product(client, till, "GSBTC Day End", "100.00")
    r = await client.post("/api/v1/pos/sales", headers=till, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    sale = r.json()
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    from app.services import pos_bitcoin

    await pos_bitcoin.run_reconcile_tick()
    await mark(client, till, sale["id"])
    after = Decimal((await _journal(client, till))["total_discount"])
    assert after - before == Decimal("2.00")
    r = await client.get("/api/v1/pos/journal/export", headers=till)
    assert "sale_discount" in r.text.splitlines()[0]
