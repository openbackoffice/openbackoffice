"""Bolt Card at the till (POS-BTC-2).

The card's link is chosen by whoever made the card, so most of this file is
about where the backend may NOT go: http, private and Tailscale addresses, a
name that resolves to one public and one private address, redirects, a huge
answer. The rest is the LNURL-withdraw exchange (LUD-03) against a fake issuer
and the till route on top of the POS-BTC-1 BTCPay fake.

No physical Bolt Card was available on 2026-10-01 (the operator: "wir bauen unter
der Annahme, dass es geht"); the browser half was measured on the Bitcoinize
(Web NFC in Cromite starts and reports a reading error for a non-NDEF card).
The first real tap is still owed — see SESSION-OUTCOMES, POS-BTC-2.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Callable, Optional
from urllib.parse import parse_qs

import httpx
import pytest

from app.core import config
from app.services import arming_probes, boltcard, instance_arming, outbound_http
from tests.conftest import auth_headers
from app.models.app_setting import AppSetting
from app.services import instance_values
from tests.test_pos_bitcoin import _payment, _sell_btc, btcpay_fake  # noqa: F401 (fixture)

CARD_HOST = "card.example.com"
PUBLIC_IP = "93.184.216.34"
CARD_LINK = f"lnurlw://{CARD_HOST}/ln?p=AABBCC&c=DDEEFF"


@pytest.fixture(autouse=True)
async def lightning_is_on(session_factory):
    """A Bolt Card pays over LNURL, so the sale needs a LIGHTNING invoice.

    Since BTC-GAP an invoice offers exactly one method, and with no limit set
    that method is on-chain — then there is no bolt11, and `card_offer`
    correctly refuses. Autouse because every test in this file is about the
    card, so every one of them depends on it.

    This is not scaffolding around a bug, it is a fact worth stating: on a till
    whose `bitcoin_lightning_max_amount` is empty, the Bolt Card is off, and it
    is off silently, because "Bolt Card not set up" is deliberately not shown
    under the QR (see `card_offer`).
    """
    key = instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT
    async with session_factory() as s:
        row = await s.get(AppSetting, key)
        if row is None:
            s.add(AppSetting(key=key, value="100000"))
        else:
            row.value = "100000"
            s.add(row)
        await s.commit()
    yield
    async with session_factory() as s:
        row = await s.get(AppSetting, key)
        if row is not None:
            await s.delete(row)
            await s.commit()


class FakeIssuer:
    """A Bolt Card issuer: answers the card link with a withdrawRequest and
    the callback with OK, recording what it was asked."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.paid: list[str] = []
        self.max_msat = 5_000_000_000
        self.first: Optional[Callable[[httpx.Request], httpx.Response]] = None
        self.second: Optional[Callable[[httpx.Request], httpx.Response]] = None
        self.on_pay: Optional[Callable[[str], None]] = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/ln":
            if self.first:
                return self.first(request)
            return httpx.Response(200, json={
                "tag": "withdrawRequest", "callback": f"https://{CARD_HOST}/cb?card=7",
                "k1": "K1-ONCE", "minWithdrawable": 1000, "maxWithdrawable": self.max_msat,
                "defaultDescription": "Bolt Card",
            })
        if request.url.path == "/cb":
            if self.second:
                return self.second(request)
            q = parse_qs(request.url.query.decode())
            assert q["k1"] == ["K1-ONCE"] and q["card"] == ["7"]
            self.paid.append(q["pr"][0])
            if self.on_pay:
                self.on_pay(q["pr"][0])
            return httpx.Response(200, json={"status": "OK"})
        return httpx.Response(404, json={"status": "ERROR", "reason": "unknown path"})


@pytest.fixture
def issuer(monkeypatch):
    fake = FakeIssuer()
    answers = {CARD_HOST: [PUBLIC_IP]}

    async def resolve(host: str, port: int) -> list[str]:
        if host not in answers:
            raise OSError("no such host")
        return answers[host]

    monkeypatch.setattr(boltcard, "_resolve", resolve)
    monkeypatch.setattr(outbound_http, "_transport", httpx.MockTransport(fake.handler))
    fake.answers = answers  # type: ignore[attr-defined]
    return fake


# ── The link on the card ─────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("lnurlw://card.example.com/ln?p=1&c=2", "https://card.example.com/ln?p=1&c=2"),
    ("LNURLW://card.example.com/ln?p=1", "https://card.example.com/ln?p=1"),
    ("https://card.example.com/ln?p=1", "https://card.example.com/ln?p=1"),
])
def test_card_link_becomes_https(raw, expected):
    assert str(boltcard.card_url(raw)) == expected


@pytest.mark.parametrize("raw", [
    "http://card.example.com/ln",          # LUD-17: plain http only for .onion
    "lnurlw://abc.onion/ln",               # this box has no Tor
    "javascript:alert(1)",
    "lnurlp://card.example.com/pay",       # a pay link, not a withdraw card
    "https://user:pw@card.example.com/ln", # credentials in a stranger's link
    "",
])
def test_anything_else_is_not_a_card(raw):
    with pytest.raises(boltcard.BoltCardError):
        boltcard.card_url(raw)


# ── Where the backend may go ─────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("addresses", [
    ["10.0.0.6"],            # the bot itself
    ["127.0.0.1"],
    ["10.0.0.1"],
    ["100.64.0.20"],          # Tailscale (CGNAT 100.64/10)
    ["169.254.169.254"],         # link-local / cloud metadata
    ["::1"],
    ["fd00::1"],
    [PUBLIC_IP, "10.0.0.6"], # one public, one private: refused, not a coin toss
])
async def test_private_addresses_are_refused(issuer, addresses):
    issuer.answers[CARD_HOST] = addresses
    with pytest.raises(boltcard.BoltCardError, match="private network"):
        await boltcard.withdraw(CARD_LINK, bolt11="lnbc1", amount_msat=1_000_000)
    assert issuer.requests == []  # refused before any connection


@pytest.mark.asyncio
async def test_a_literal_private_ip_on_the_card_is_refused(issuer):
    with pytest.raises(boltcard.BoltCardError, match="private network"):
        await boltcard.withdraw("lnurlw://10.0.0.6:9443/api", bolt11="lnbc1", amount_msat=1_000_000)
    assert issuer.requests == []


@pytest.mark.asyncio
async def test_the_call_goes_to_the_checked_ip_under_the_real_name(issuer):
    """No second DNS lookup between the check and the connection (rebinding):
    the socket opens to the vetted IP, TLS and Host still carry the name."""
    await boltcard.withdraw(CARD_LINK, bolt11="lnbc1test", amount_msat=1_000_000)
    first, second = issuer.requests
    for request in (first, second):
        assert request.url.host == PUBLIC_IP
        assert request.headers["host"] == CARD_HOST
        assert request.extensions["sni_hostname"] == CARD_HOST
    assert first.url.query.decode() == "p=AABBCC&c=DDEEFF"
    assert issuer.paid == ["lnbc1test"]


@pytest.mark.asyncio
async def test_a_callback_into_the_lan_is_refused(issuer):
    """The FIRST answer can name any callback; it is held to the same rules."""
    issuer.answers["evil.example.com"] = ["10.0.0.6"]
    issuer.first = lambda r: httpx.Response(200, json={
        "tag": "withdrawRequest", "callback": "https://evil.example.com/cb", "k1": "K",
        "minWithdrawable": 1, "maxWithdrawable": 10**12,
    })
    with pytest.raises(boltcard.BoltCardError, match="private network"):
        await boltcard.withdraw(CARD_LINK, bolt11="lnbc1", amount_msat=1_000_000)
    assert issuer.paid == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,match", [
    (httpx.Response(200, json={"status": "ERROR", "reason": "card disabled"}), "declined: card disabled"),
    (httpx.Response(302, headers={"Location": "https://10.0.0.6/"}), "no usable answer"),
    (httpx.Response(200, json={"tag": "payRequest"}), "not a payment card"),
    (httpx.Response(200, json={"tag": "withdrawRequest", "k1": "K"}), "incomplete"),
    (httpx.Response(200, content=b"x" * (boltcard.MAX_ANSWER_BYTES + 10)), "too much data"),
    (httpx.Response(200, json={"tag": "withdrawRequest", "callback": "http://card.example.com/cb",
                               "k1": "K", "minWithdrawable": 1, "maxWithdrawable": 10**12}), "https"),
])
async def test_issuer_answers_that_stop_the_payment(issuer, answer, match):
    issuer.first = lambda r: answer
    with pytest.raises(boltcard.BoltCardError, match=match):
        await boltcard.withdraw(CARD_LINK, bolt11="lnbc1", amount_msat=1_000_000)
    assert issuer.paid == []


@pytest.mark.asyncio
async def test_the_cards_own_limit_is_respected(issuer):
    issuer.max_msat = 500_000  # 500 sats
    with pytest.raises(boltcard.BoltCardError, match="at most 500 sats"):
        await boltcard.withdraw(CARD_LINK, bolt11="lnbc1", amount_msat=1_000_000)
    assert issuer.paid == []


@pytest.mark.asyncio
async def test_an_issuer_that_does_not_confirm_is_not_a_payment(issuer):
    issuer.second = lambda r: httpx.Response(200, json={"status": "ERROR", "reason": "insufficient balance"})
    with pytest.raises(boltcard.BoltCardError, match="insufficient balance"):
        await boltcard.withdraw(CARD_LINK, bolt11="lnbc1", amount_msat=1_000_000)


# ── At the till ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_tapped_card_pays_the_open_invoice(client, fern42_user, btcpay_fake, issuer):  # noqa: F811
    """Frontend → API → issuer → BTCPay → API: the card pays the SAME Lightning
    invoice the QR shows, and the sale settles the usual way."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card Lager", "45.00")
    pay = await _payment(client, headers, sale["id"])
    assert pay["card_ready"] is True and pay["card_note"] is None

    invoice_id = sale["payment_reference"]
    issuer.on_pay = lambda pr: btcpay_fake.set(invoice_id, "Settled", payments=("Settled",))
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 200, r.text
    assert issuer.paid == [pay["bolt11"]]
    assert r.json()["payment_status"] == "settled"
    assert r.json()["card_ready"] is False  # paid: stop listening


@pytest.mark.asyncio
async def test_without_a_lightning_limit_the_card_is_silently_off(
    client, fern42_user, btcpay_fake, issuer, session_factory  # noqa: F811
):
    """The operational consequence of BTC-GAP, pinned so nobody rediscovers it.

    With no Lightning limit an invoice is on-chain only, there is no bolt11, and
    a card has nothing to pay. `card_offer` is right to refuse — but it refuses
    with `card_note: None`, because "Bolt Card not set up" is deliberately not
    shown under every QR. So the till simply stops offering the card and says
    nothing about why.

    This cost three red tests on 2026-11-02 and would have cost a confused
    afternoon at the counter. The fix is not in the code, it is the value in
    Settings -> Instance; this test exists to name that out loud.
    """
    async with session_factory() as s:
        row = await s.get(AppSetting, instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT)
        row.value = ""          # the autouse fixture put it there; "" means off
        s.add(row)
        await s.commit()

    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card No Limit Lager", "45.00")
    pay = await _payment(client, headers, sale["id"])
    assert pay["bolt11"] is None                 # on-chain only, so nothing to pay
    assert pay["card_ready"] is False
    assert pay["card_note"] is None              # and nothing says why
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 409
    assert issuer.requests == []                 # the issuer is never dialled


@pytest.mark.asyncio
async def test_above_the_limit_the_card_is_not_offered(client, fern42_user, btcpay_fake, issuer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config.settings, "boltcard_max_amount", 40.0)
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card Big Lager", "50.00")
    pay = await _payment(client, headers, sale["id"])
    assert pay["card_ready"] is False
    assert "card limit of 40.00" in pay["card_note"]
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 409 and "card limit" in r.json()["detail"]
    assert issuer.requests == []


@pytest.mark.asyncio
async def test_a_declined_card_leaves_the_qr_up(client, fern42_user, btcpay_fake, issuer):  # noqa: F811
    issuer.second = lambda r: httpx.Response(200, json={"status": "ERROR", "reason": "card limit reached"})
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card Declined Lager")
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 409 and "card limit reached" in r.json()["detail"]
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "pending" and pay["card_ready"] is True


@pytest.mark.asyncio
async def test_after_cancel_no_card(client, fern42_user, btcpay_fake, issuer):  # noqa: F811
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card Cancel Lager")
    await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/cancel", headers=headers)
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 409
    assert issuer.requests == []


@pytest.mark.asyncio
async def test_card_route_is_tenant_bound(client, fern42_user, admin_user, btcpay_fake, issuer):  # noqa: F811
    sale = await _sell_btc(client, auth_headers(fern42_user), "Card Isolated Lager")
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=auth_headers(admin_user), json={"link": CARD_LINK})
    assert r.status_code == 404
    assert issuer.requests == []


@pytest.mark.asyncio
async def test_unarmed_boltcard_is_not_offered_and_refused(
    client, fern42_user, btcpay_fake, issuer, monkeypatch  # noqa: F811
):
    """Enforce mode with `boltcard` disarmed: the QR still works, the card
    does not — the reason it is a channel of its own."""
    monkeypatch.setattr(config.settings, "arming_enforce", True)
    state = instance_arming.get_state()
    channels = {k: v for k, v in state["channels"].items() if k != "boltcard"}
    instance_arming.set_state({"channels_in_use": None, "channels": channels})
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "Card Unarmed Lager")
    pay = await _payment(client, headers, sale["id"])
    assert pay["card_ready"] is False and pay["payment_uri"]
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/boltcard",
                          headers=headers, json={"link": CARD_LINK})
    assert r.status_code == 409
    assert issuer.requests == []


# ── Test & arm ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_probe_checks_settings_and_needs_btcpay_armed(btcpay_fake, monkeypatch):  # noqa: F811
    result = await arming_probes.probe_channel(None, "boltcard")  # type: ignore[arg-type]
    assert result.ok and "no network call" in result.attempts[0].target

    state = instance_arming.get_state()
    channels = {k: v for k, v in state["channels"].items() if k != "btcpay"}
    instance_arming.set_state({"channels_in_use": None, "channels": channels})
    result = await arming_probes.probe_channel(None, "boltcard")  # type: ignore[arg-type]
    assert not result.ok and "arm BTCPay first" in result.attempts[0].error


@pytest.mark.asyncio
async def test_without_bitcoin_there_is_nothing_to_arm():
    """Configured = BTCPay configured and a cap above zero. The suite blanks
    BTCPay, so: not configured, zero attempts, not a pass."""
    assert config.settings.boltcard_configured is False
    result = await arming_probes.probe_channel(None, "boltcard")  # type: ignore[arg-type]
    assert result.attempts == [] and not result.ok


def test_cap_refusal_words():
    assert boltcard.refusal(Decimal("1000.00")) is None
    assert "card limit of 1000.00" in boltcard.refusal(Decimal("1000.01"))
