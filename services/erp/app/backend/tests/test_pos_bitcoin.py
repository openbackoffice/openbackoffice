"""Bitcoin at the till through BTCPay (POS-BTC-1).

The fake below answers in the shapes of BTCPay Server v2.4.4 as read from its
SOURCE (InvoiceData.cs, InvoicePaymentMethodDataModel.cs, InvoiceWatcher.cs,
GreenfieldInvoiceController.cs) — the version running on the the Bitcoin box. Where a
test here encodes a BTCPay behaviour, the comment says which file it is from.

The two tests that matter most are the ones about money that arrives after the
till gave up (`test_late_payment_after_expiry_is_not_voided`,
`test_payment_after_cancel_wins_and_is_flagged`): the natural mapping
"Expired → failed" is exactly the one that voids a paid sale.
"""
from __future__ import annotations

import csv
import io
import itertools
import json
import ssl
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

import httpx
import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.core import config
from app.models.sale import PAYMENT_FAILED, PAYMENT_PENDING, PAYMENT_SETTLED, Sale
from app.models.sale_payment import SalePayment
from app.models.user import User
from app.services import btcpay, instance_arming, pos_bitcoin
from tests.conftest import auth_headers
from tests.test_pos import mark

STORE = "TestStore111"
ALL_METHODS = ("BTC-LN", "BTC-CHAIN")
_ids = itertools.count(1)


def _unix(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


class FakeBTCPay:
    """A BTCPay store with invoices whose status a test sets by hand."""

    def __init__(self) -> None:
        self.invoices: dict[str, dict] = {}
        self.created: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.permissions = [
            f"btcpay.store.cancreateinvoice:{STORE}",
            f"btcpay.store.canviewinvoices:{STORE}",
        ]
        self.lazy = False
        self.fail: Optional[Exception | int] = None
        self.fail_on: Optional[str] = None  # "create" | "get" | None = every call

    # ── state ─────────────────────────────────────────────────────
    def set(self, invoice_id: str, status: str, additional: str = "None",
            payments: tuple[str, ...] = ()) -> None:
        inv = self.invoices[invoice_id]
        inv["status"] = status
        inv["additionalStatus"] = additional
        # BTCPay lists the payments under the method they arrived on. The id in
        # the shape measured on the real server: on-chain `<txid>-<vout>`.
        # `[-1]`, not `[1]`: since BTC-GAP an invoice usually carries ONE
        # prompt, and which one depends on the amount.
        inv["paymentMethods"][-1]["payments"] = [
            {"id": f"{abs(hash(invoice_id)) + i:064x}-{i}", "status": s, "value": inv["paymentMethods"][-1]["amount"],
             "receivedDate": _unix(datetime.utcnow()), "fee": "0", "destination": "x"}
            for i, s in enumerate(payments)
        ]

    def only(self) -> str:
        assert len(self.created) >= 1
        return self.created[-1]["id"]

    # ── transport ─────────────────────────────────────────────────
    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        is_create = request.method == "POST" and path == f"/api/v1/stores/{STORE}/invoices"
        if self.fail is not None and (
            self.fail_on is None
            or (self.fail_on == "create" and is_create)
            or (self.fail_on == "get" and request.method == "GET" and "/invoices/" in path)
        ):
            if isinstance(self.fail, Exception):
                raise self.fail
            return httpx.Response(self.fail, json={"message": "nope"})
        assert request.headers["Authorization"] == "token test-key"

        if path == "/api/v1/api-keys/current":
            return httpx.Response(200, json={"permissions": self.permissions})
        if is_create:
            body = json.loads(request.content)
            # BTCPay offers, and therefore DERIVES, only the methods the
            # invoice asked for — an address exists per offered method, not per
            # paid one. The fake used to hand back both whatever was asked,
            # which made it blind to exactly the bug BTC-GAP is about.
            wanted = body.get("checkout", {}).get("paymentMethods") or list(ALL_METHODS)
            invoice_id = f"INV{next(_ids)}"
            now = datetime.utcnow()
            amount = Decimal(body["amount"])
            btc = (amount / Decimal("1384000")).quantize(Decimal("0.00000001"))
            self.invoices[invoice_id] = {
                "id": invoice_id, "storeId": STORE, "status": "New", "additionalStatus": "None",
                "amount": body["amount"], "currency": body["currency"], "metadata": body["metadata"],
                "expirationTime": _unix(now + timedelta(minutes=15)),
                "monitoringExpiration": _unix(now + timedelta(minutes=15, hours=24)),
                "paymentMethods": [pm for pm in (
                    {"paymentMethodId": "BTC-LN", "activated": not self.lazy,
                     "destination": "" if self.lazy else f"lnbc{invoice_id.lower()}xyz",
                     "paymentLink": "" if self.lazy else f"lightning:lnbc{invoice_id.lower()}xyz",
                     "amount": str(btc), "due": str(btc), "payments": []},
                    {"paymentMethodId": "BTC-CHAIN", "activated": not self.lazy,
                     "destination": "" if self.lazy else f"bc1q{invoice_id.lower()}",
                     "paymentLink": "" if self.lazy else f"bitcoin:bc1q{invoice_id.lower()}?amount={btc}",
                     "amount": str(btc), "due": str(btc), "payments": []},
                ) if pm["paymentMethodId"] in wanted],
            }
            self.created.append({"id": invoice_id, **body})
            return httpx.Response(200, json={"id": invoice_id, "status": "New"})
        prefix = f"/api/v1/stores/{STORE}/invoices/"
        if path.startswith(prefix) and path.endswith("/activate"):
            invoice_id, _, method = path[len(prefix):].split("/")[:3]
            for pm in self.invoices[invoice_id]["paymentMethods"]:
                if pm["paymentMethodId"] == method:
                    pm["activated"] = True
                    pm["destination"] = f"{'lnbc' if method == 'BTC-LN' else 'bc1q'}{invoice_id.lower()}"
                    pm["paymentLink"] = (
                        f"lightning:{pm['destination']}" if method == "BTC-LN"
                        else f"bitcoin:{pm['destination']}?amount={pm['amount']}"
                    )
            return httpx.Response(200, json={})
        if path.startswith(prefix) and request.method == "GET":
            invoice_id = path[len(prefix):]
            if invoice_id not in self.invoices:
                return httpx.Response(404, json={"code": "invoice-not-found"})
            # `includePaymentMethods` is what makes BTCPay add them at all
            # (GreenfieldInvoiceController.ToModel).
            data = dict(self.invoices[invoice_id])
            if request.url.params.get("includePaymentMethods") != "true":
                data.pop("paymentMethods")
            return httpx.Response(200, json=data)
        if path == f"/api/v1/stores/{STORE}/invoices" and request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"code": "not-found", "path": path})


@pytest.fixture
def btcpay_fake(monkeypatch):
    """BTCPay configured and answered by FakeBTCPay; no network, no real CA."""
    fake = FakeBTCPay()
    monkeypatch.setattr(config.settings, "btcpay_url", "https://btcpay.test")
    monkeypatch.setattr(config.settings, "btcpay_store_id", STORE)
    monkeypatch.setattr(config.settings, "btcpay_api_key", "test-key")
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", "/nonexistent/ca.pem")
    monkeypatch.setattr(btcpay, "tls_context", lambda: ssl.create_default_context())
    monkeypatch.setattr(btcpay, "_transport", httpx.MockTransport(fake.handler))
    pos_bitcoin.reset_reachability()
    return fake


async def _product(client: AsyncClient, headers: dict, name: str, price="50.00") -> dict:
    r = await client.post("/api/v1/pos/products", headers=headers,
                          json={"name": name, "price": str(price)})
    assert r.status_code == 201, r.text
    return r.json()


async def _sell_btc(client: AsyncClient, headers: dict, name: str, price="50.00") -> dict:
    product = await _product(client, headers, name, price)
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _payment(client: AsyncClient, headers: dict, sale_id: int) -> dict:
    r = await client.get(f"/api/v1/pos/sales/{sale_id}/payment", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _journal(client: AsyncClient, headers: dict) -> dict:
    r = await client.get("/api/v1/pos/journal", headers=headers)
    assert r.status_code == 200
    return r.json()


def _bitcoin_total(journal: dict) -> Decimal:
    return sum((Decimal(g["total"]) for g in journal["by_payment_method"] if g["key"] == "bitcoin"),
               Decimal("0"))


async def _age_last_check(session_factory, sale_id: int) -> None:
    """The endpoint refreshes at most every 1.5 s; tests do not wait for that."""
    async with session_factory() as s:
        p = (await s.exec(select(SalePayment).where(SalePayment.sale_id == sale_id))).one()
        p.last_checked_at = datetime.utcnow() - timedelta(seconds=10)
        s.add(p)
        await s.commit()


# ── The client, against the v2.4.4 shapes ───────────────────────────────────

@pytest.mark.asyncio
async def test_create_invoice_returns_the_unified_qr(btcpay_fake):
    snap = await btcpay.create_invoice(amount=Decimal("50.00"), currency="ZAR",
                                       order_id="RCP_F20260930-001", metadata={"saleId": 1})
    created = btcpay_fake.created[-1]
    assert created["metadata"] == {"orderId": "RCP_F20260930-001", "saleId": 1}
    assert created["checkout"]["paymentMethods"] == list(ALL_METHODS)
    assert created["checkout"]["expirationMinutes"] == 15
    # BIP21 from BTCPay's own on-chain link, plus the Lightning invoice.
    assert snap.payment_uri == (
        f"bitcoin:bc1q{snap.id.lower()}?amount={snap.prompt('BTC-CHAIN').amount}"
        f"&lightning=lnbc{snap.id.lower()}xyz"
    )
    assert snap.amount_sats == int(snap.amount_btc * 100_000_000)
    assert snap.expires_at is not None and snap.expires_at > datetime.utcnow()


@pytest.mark.asyncio
async def test_lazy_payment_methods_are_activated(btcpay_fake):
    """A store with "lazy payment methods" derives nothing until asked; activate
    is a VIEW-permission call in v2.4.4, so the till's key can do it."""
    btcpay_fake.lazy = True
    snap = await btcpay.create_invoice(amount=Decimal("21.00"), currency="ZAR",
                                       order_id="X", metadata={})
    activated = [p for m, p in btcpay_fake.calls if p.endswith("/activate")]
    assert len(activated) == 2
    assert snap.bolt11 and snap.onchain_address and snap.payment_uri.startswith("bitcoin:")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure, expected", [
    (httpx.ConnectTimeout("slow"), btcpay.BTCPayUnreachable),
    (httpx.ConnectError("refused"), btcpay.BTCPayUnreachable),
    (500, btcpay.BTCPayUnreachable),
    (401, btcpay.BTCPayRejected),
    (403, btcpay.BTCPayRejected),
    (422, btcpay.BTCPayRejected),
])
async def test_btcpay_failures_map_to_what_the_seller_can_do(btcpay_fake, failure, expected):
    btcpay_fake.fail = failure
    with pytest.raises(expected):
        await btcpay.create_invoice(amount=Decimal("5"), currency="ZAR", order_id="X", metadata={})


@pytest.mark.asyncio
async def test_not_configured_never_dials(monkeypatch):
    # conftest blanked the settings; the refusing transport would raise
    # AssertionError if anything got as far as the network.
    with pytest.raises(btcpay.BTCPayNotConfigured):
        await btcpay.get_invoice("INV1")


def test_tls_context_refuses_a_missing_or_broken_ca(monkeypatch, tmp_path):
    """There is no verify=False: no usable CA means no BTCPay, not an unverified one."""
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", str(tmp_path / "missing.pem"))
    with pytest.raises(btcpay.BTCPayNotConfigured, match="not found"):
        btcpay.tls_context()
    broken = tmp_path / "broken.pem"
    broken.write_text("not a certificate\n")
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", str(broken))
    with pytest.raises(btcpay.BTCPayNotConfigured, match="not a readable certificate"):
        btcpay.tls_context()


def test_tls_context_accepts_a_real_certificate(monkeypatch, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test Local Root CA")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "startos-root-ca.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setattr(config.settings, "btcpay_ca_bundle", str(pem))
    ctx = btcpay.tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


@pytest.mark.parametrize("permissions, ok, excess, missing", [
    ([f"btcpay.store.cancreateinvoice:{STORE}", f"btcpay.store.canviewinvoices:{STORE}"], True, [], []),
    # Unscoped would read EVERY store on the box — excess, not "has it".
    (["btcpay.store.cancreateinvoice", f"btcpay.store.canviewinvoices:{STORE}"],
     False, ["btcpay.store.cancreateinvoice"], ["btcpay.store.cancreateinvoice"]),
    # The right that would let the ERP mark an invoice paid without money.
    ([f"btcpay.store.cancreateinvoice:{STORE}", f"btcpay.store.canviewinvoices:{STORE}",
      f"btcpay.store.canmodifyinvoices:{STORE}"], False, [f"btcpay.store.canmodifyinvoices:{STORE}"], []),
    ([f"btcpay.store.canviewinvoices:{STORE}"], False, [], ["btcpay.store.cancreateinvoice"]),
    ([f"btcpay.store.cancreateinvoice:OTHER", f"btcpay.store.canviewinvoices:{STORE}"],
     False, ["btcpay.store.cancreateinvoice:OTHER"], ["btcpay.store.cancreateinvoice"]),
])
def test_the_key_must_hold_exactly_the_two_rights(permissions, ok, excess, missing):
    check = btcpay.evaluate_permissions(permissions, STORE)
    assert check.ok is ok
    assert list(check.excess) == excess
    assert list(check.missing) == missing


# ── The mapping, row by row (pure) ──────────────────────────────────────────

def _snap(status: str, additional: str = "None", payments: tuple[str, ...] = ()) -> btcpay.InvoiceSnapshot:
    return btcpay.InvoiceSnapshot(
        id="INV", status=status, additional_status=additional, amount=Decimal("50"),
        currency="ZAR", expires_at=None, monitoring_expires_at=None, order_id="R",
        prompts=(btcpay.PaymentPrompt(
            method_id="BTC-CHAIN", activated=True, destination="bc1q", payment_link="bitcoin:bc1q",
            amount=Decimal("0.0001"), due=Decimal("0"),
            payments=tuple(btcpay.PromptPayment(status=s, value=Decimal("0.0001")) for s in payments),
        ),),
    )


def _rows(status=PAYMENT_PENDING, voided=False, cancelled=False) -> tuple[Sale, SalePayment]:
    sale = Sale(id=1, tenant_id=1, receipt_number="R", payment_method="bitcoin",
                payment_status=status, subtotal_amount=Decimal("50"), total_amount=Decimal("50"))
    if voided:
        sale.voided_at = datetime.utcnow()
        sale.void_reason = "given up"
    payment = SalePayment(tenant_id=1, sale_id=1, invoice_id="INV")
    if cancelled:
        payment.cancelled_at = datetime.utcnow()
    return sale, payment


@pytest.mark.parametrize("status, additional, payments, before, voided_before, cancelled, "
                         "transition, after, voided_after, flag", [
    ("New", "None", (), PAYMENT_PENDING, False, False, None, PAYMENT_PENDING, False, None),
    ("New", "PaidPartial", ("Settled",), PAYMENT_PENDING, False, False, None, PAYMENT_PENDING, False, None),
    ("Processing", "None", ("Processing",), PAYMENT_PENDING, False, False, None, PAYMENT_PENDING, False, None),
    ("Settled", "None", ("Settled",), PAYMENT_PENDING, False, False, "settled", PAYMENT_SETTLED, False, None),
    ("Settled", "PaidOver", ("Settled",), PAYMENT_PENDING, False, False, "settled", PAYMENT_SETTLED, False, "overpaid"),
    ("Settled", "Marked", (), PAYMENT_PENDING, False, False, "settled", PAYMENT_SETTLED, False, "marked_in_btcpay"),
    ("Expired", "None", (), PAYMENT_PENDING, False, False, "failed", PAYMENT_FAILED, True, None),
    ("Expired", "PaidPartial", ("Settled",), PAYMENT_PENDING, False, False, "failed", PAYMENT_FAILED, True, "partial_payment"),
    # InvoiceWatcher.cs:118 — paid after expiry stays "Expired" + PaidLate.
    ("Expired", "PaidLate", ("Processing",), PAYMENT_PENDING, False, False, None, PAYMENT_PENDING, False, None),
    ("Expired", "PaidLate", ("Settled",), PAYMENT_PENDING, False, False, "settled", PAYMENT_SETTLED, False, "paid_after_expiry"),
    ("Invalid", "None", (), PAYMENT_PENDING, False, False, "failed", PAYMENT_FAILED, True, None),
    # D2 — the payment wins over the ERP having given up.
    ("Expired", "PaidLate", ("Settled",), PAYMENT_FAILED, True, False, "settled", PAYMENT_SETTLED, False, "paid_after_expiry"),
    ("Settled", "None", ("Settled",), PAYMENT_FAILED, True, True, "settled", PAYMENT_SETTLED, False, "paid_after_cancel"),
    ("Expired", "PaidPartial", ("Settled",), PAYMENT_FAILED, True, True, None, PAYMENT_FAILED, True, "partial_payment"),
    # Monotonic: a stale "New" never un-fails, and settled is final.
    ("New", "None", (), PAYMENT_FAILED, True, False, None, PAYMENT_FAILED, True, None),
    ("Expired", "None", (), PAYMENT_SETTLED, False, False, None, PAYMENT_SETTLED, False, None),
])
def test_apply_snapshot_mapping(status, additional, payments, before, voided_before, cancelled,
                                transition, after, voided_after, flag):
    sale, payment = _rows(before, voided_before, cancelled)
    assert pos_bitcoin.apply_snapshot(sale, payment, _snap(status, additional, payments)) == transition
    assert sale.payment_status == after
    assert (sale.voided_at is not None) is voided_after
    assert payment.flag == flag
    assert payment.remote_status == status
    if after == PAYMENT_SETTLED and before != PAYMENT_SETTLED:
        assert sale.paid_at is not None


def test_expired_void_carries_the_reason():
    sale, payment = _rows()
    pos_bitcoin.apply_snapshot(sale, payment, _snap("Expired"))
    assert sale.void_reason == "Bitcoin invoice expired"
    assert sale.voided_by_user_id is None  # the ERP gave up, not a person


# ── The till, end to end over the API ───────────────────────────────────────

@pytest.mark.asyncio
async def test_bitcoin_is_offered_once_configured_and_reachable(client, fern42_user, btcpay_fake):
    r = await client.get("/api/v1/pos/payment-methods", headers=auth_headers(fern42_user))
    bitcoin = {m["code"]: m for m in r.json()}["bitcoin"]
    assert bitcoin["available"] is True and bitcoin["unavailable_reason"] is None


@pytest.mark.asyncio
async def test_a_key_with_too_many_rights_greys_bitcoin_out(client, fern42_user, btcpay_fake):
    btcpay_fake.permissions.append(f"btcpay.store.canmodifyinvoices:{STORE}")
    r = await client.get("/api/v1/pos/payment-methods", headers=auth_headers(fern42_user))
    bitcoin = {m["code"]: m for m in r.json()}["bitcoin"]
    assert bitcoin["available"] is False
    assert "more rights than the till needs" in bitcoin["unavailable_reason"]


@pytest.mark.asyncio
async def test_unreachable_btcpay_greys_bitcoin_out(client, fern42_user, btcpay_fake):
    btcpay_fake.fail = httpx.ConnectError("down")
    r = await client.get("/api/v1/pos/payment-methods", headers=auth_headers(fern42_user))
    bitcoin = {m["code"]: m for m in r.json()}["bitcoin"]
    assert bitcoin["available"] is False
    assert "Take cash" in bitcoin["unavailable_reason"]


@pytest.mark.asyncio
async def test_unarmed_instance_offers_no_bitcoin(client, fern42_user, btcpay_fake, monkeypatch):
    monkeypatch.setattr(config.settings, "arming_enforce", True)
    state = instance_arming.get_state()
    instance_arming.set_state({**state, "channels": {
        k: v for k, v in state["channels"].items() if k != "btcpay"}})
    r = await client.get("/api/v1/pos/payment-methods", headers=auth_headers(fern42_user))
    bitcoin = {m["code"]: m for m in r.json()}["bitcoin"]
    assert bitcoin["available"] is False
    assert "not armed for BTCPay" in bitcoin["unavailable_reason"]
    assert btcpay_fake.calls == []  # nothing dialled from an unarmed instance


@pytest.mark.asyncio
async def test_bitcoin_sale_opens_an_invoice_named_after_the_receipt(client, fern42_user, btcpay_fake):
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Open Lager")
    assert sale["payment_status"] == "pending"
    assert sale["payment_stage"] == "awaiting_payment"
    created = btcpay_fake.created[-1]
    assert sale["payment_reference"] == created["id"]
    assert created["amount"] == "50.00" and created["currency"] == sale["currency"]
    # Not production: the orderId says so, so a dev invoice in the shared store
    # can never be taken for a till receipt.
    assert created["metadata"]["orderId"] == f"DEVELOPMENT-{sale['receipt_number']}"
    assert created["metadata"]["saleId"] == sale["id"]

    pay = await _payment(client, headers, sale["id"])
    assert pay["stage"] == "awaiting_payment"
    # BTC-GAP: the suite sets no Lightning limit, so this is on-chain alone and
    # the URI carries no `lightning=` — no Lightning invoice was ever asked for.
    assert pay["payment_uri"].startswith("bitcoin:") and "lightning=" not in pay["payment_uri"]
    assert pay["bolt11"] is None
    assert pay["amount_sats"] > 0
    assert 0 < pay["seconds_left"] <= 15 * 60
    assert pay["can_cancel"] is True and pay["can_release"] is False


@pytest.mark.asyncio
async def test_production_order_id_is_the_bare_receipt_number(monkeypatch):
    monkeypatch.setattr(config.settings, "environment", "production")
    assert pos_bitcoin.order_id_for("RCP_F20260930-001") == "RCP_F20260930-001"


@pytest.mark.asyncio
async def test_settled_counts_in_journal_and_csv(client, fern42_user, btcpay_fake, session_factory):
    headers = auth_headers(fern42_user)
    before = _bitcoin_total(await _journal(client, headers))
    sale = await _sell_btc(client, headers, "BTC Settle Lager", "77.00")
    await mark(client, headers, sale["id"])
    # Pending: nothing counts yet, recorded or not.
    journal = await _journal(client, headers)
    assert _bitcoin_total(journal) == before
    assert journal["payment_pending_count"] >= 1

    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "settled" and pay["stage"] == "paid"

    assert _bitcoin_total(await _journal(client, headers)) == before + Decimal("77.00")
    r = await client.get("/api/v1/pos/journal/export", headers=headers)
    row = next(r for r in csv.DictReader(io.StringIO(r.text)) if r["receipt_number"] == sale["receipt_number"])
    assert row["payment_status"] == "settled" and row["voided"] == "no" and row["payment_flag"] == ""


@pytest.mark.asyncio
async def test_expired_invoice_fails_the_sale_and_counts_nowhere(client, fern42_user, btcpay_fake, session_factory):
    headers = auth_headers(fern42_user)
    before = await _journal(client, headers)
    sale = await _sell_btc(client, headers, "BTC Expire Lager", "31.00")
    btcpay_fake.set(sale["payment_reference"], "Expired")
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "failed" and pay["stage"] == "expired"
    assert pay["void_reason"] == "Bitcoin invoice expired"
    after = await _journal(client, headers)
    assert _bitcoin_total(after) == _bitcoin_total(before)
    assert after["payment_failed_count"] == before["payment_failed_count"] + 1
    # A person's void and an expired invoice are counted apart.
    assert after["voided_count"] == before["voided_count"]


@pytest.mark.asyncio
async def test_late_payment_after_expiry_is_not_voided(client, fern42_user, btcpay_fake, session_factory):
    """InvoiceWatcher.cs:118 — money after expiry leaves BTCPay at Expired +
    PaidLate. Read as "Expired → failed" it would void a paid sale."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Late Lager", "12.00")
    btcpay_fake.set(sale["payment_reference"], "Expired", "PaidLate", payments=("Processing",))
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "pending" and pay["stage"] == "confirming"
    assert pay["voided_at"] is None

    btcpay_fake.set(sale["payment_reference"], "Expired", "PaidLate", payments=("Settled",))
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "settled" and pay["flag"] == "paid_after_expiry"


@pytest.mark.asyncio
async def test_payment_after_cancel_wins_and_is_flagged(client, fern42_user, btcpay_fake, session_factory):
    headers = auth_headers(fern42_user)
    before = _bitcoin_total(await _journal(client, headers))
    sale = await _sell_btc(client, headers, "BTC Cancel Lager", "19.00")
    await mark(client, headers, sale["id"])
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/cancel", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "cancelled" and r.json()["voided_at"] is not None
    assert r.json()["void_reason"] == "Bitcoin payment cancelled at the till"

    # The guest paid anyway — the invoice was still payable at BTCPay (D2).
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "settled"
    assert pay["voided_at"] is None and pay["flag"] == "paid_after_cancel"
    assert _bitcoin_total(await _journal(client, headers)) == before + Decimal("19.00")

    listed = (await client.get("/api/v1/pos/sales", headers=headers)).json()
    mine = next(s for s in listed if s["id"] == sale["id"])
    assert mine["payment_flag"] == "paid_after_cancel"


@pytest.mark.asyncio
async def test_cancel_checks_btcpay_first(client, fern42_user, btcpay_fake):
    """The guest may pay in the second the seller reaches for Cancel."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Race Lager")
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["payment_status"] == "settled" and r.json()["voided_at"] is None


@pytest.mark.asyncio
async def test_cancel_is_refused_once_the_payment_is_on_its_way(client, fern42_user, btcpay_fake):
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Seen Lager")
    btcpay_fake.set(sale["payment_reference"], "Processing", payments=("Processing",))
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/cancel", headers=headers)
    assert r.status_code == 409
    assert "on its way" in r.json()["detail"]


@pytest.mark.asyncio
async def test_hand_over_only_after_the_payment_is_seen(client, fern42_user, btcpay_fake, session_factory):
    """D3: the till waits; a person may decide not to — once BTCPay has SEEN it."""
    headers = auth_headers(fern42_user)
    before = _bitcoin_total(await _journal(client, headers))
    sale = await _sell_btc(client, headers, "BTC Wine", "240.00")
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/release", headers=headers)
    assert r.status_code == 409  # nothing seen yet

    btcpay_fake.set(sale["payment_reference"], "Processing", payments=("Processing",))
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["stage"] == "confirming" and pay["can_release"] is True and pay["can_cancel"] is False

    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/release", headers=headers)
    assert r.status_code == 200
    assert r.json()["released_at"] is not None and r.json()["can_release"] is False
    async with session_factory() as s:
        p = (await s.exec(select(SalePayment).where(SalePayment.sale_id == sale["id"]))).one()
        assert p.released_by_user_id == fern42_user.id
    # Handed over is not paid: it counts once BTCPay settles it.
    assert _bitcoin_total(await _journal(client, headers)) == before


@pytest.mark.asyncio
async def test_btcpay_down_at_checkout_voids_and_explains(client, fern42_user, btcpay_fake):
    headers = auth_headers(fern42_user)
    # Reachable when the till loaded, gone when the seller pressed "Take".
    await client.get("/api/v1/pos/payment-methods", headers=headers)
    btcpay_fake.fail, btcpay_fake.fail_on = httpx.ReadTimeout("slow"), "create"
    before = await _journal(client, headers)
    product = await _product(client, headers, "BTC Timeout Lager")
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 502
    assert "did not answer in time" in r.json()["detail"] and "Take cash" in r.json()["detail"]
    listed = (await client.get("/api/v1/pos/sales", headers=headers)).json()
    failed = listed[0]
    assert failed["payment_status"] == "failed" and failed["voided_at"] is not None
    assert failed["payment_stage"] == "not_started"
    after = await _journal(client, headers)
    assert _bitcoin_total(after) == _bitcoin_total(before)
    assert after["payment_failed_count"] == before["payment_failed_count"] + 1


@pytest.mark.asyncio
async def test_a_failed_invoice_stops_the_till_offering_bitcoin(client, fern42_user, btcpay_fake):
    """The second receipt number of 2026-12-17, as a test.

    `list_payment_methods` greys Bitcoin out for one stated reason: so that a
    receipt number is not spent on every attempt while BTCPay is down. It asks
    `reachability()`, which caches a SUCCESS for 30 seconds, and nothing used
    to clear that cache when creating an invoice then ran into the very same
    unreachable server. For up to half a minute after the first failure the
    till kept offering Bitcoin, and the next press burned another number.

    Measured on the production till after a server change: RCP_F20261201-001
    failed with ConnectError, and RCP_F20261201-002 was handed out
    and voided twelve seconds later. Two numbers for one attempt to pay.
    """
    headers = auth_headers(fern42_user)
    first = await client.get("/api/v1/pos/payment-methods", headers=headers)
    assert {m["code"]: m for m in first.json()}["bitcoin"]["available"] is True

    # The whole server goes away, which is what ConnectError means: the key
    # check cannot answer either. Not `fail_on="create"` - that is a server
    # that is up and refuses one route, and it would hide this bug, because
    # the re-check would succeed and Bitcoin would rightly stay on offer.
    btcpay_fake.fail = httpx.ConnectError("refused")
    product = await _product(client, headers, "BTC Second Receipt Lager")
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "payment_method": "bitcoin", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 502

    again = await client.get("/api/v1/pos/payment-methods", headers=headers)
    bitcoin = {m["code"]: m for m in again.json()}["bitcoin"]
    assert bitcoin["available"] is False, (
        "the till still offers Bitcoin right after a failed invoice, so the "
        "next press spends another receipt number"
    )
    assert "Take cash" in bitcoin["unavailable_reason"]


@pytest.mark.asyncio
async def test_btcpay_down_while_polling_changes_nothing(client, fern42_user, btcpay_fake, session_factory):
    """An unreachable BTCPay is never evidence that a payment did or did not happen."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Blip Lager")
    btcpay_fake.fail, btcpay_fake.fail_on = httpx.ConnectError("down"), "get"
    await _age_last_check(session_factory, sale["id"])
    pay = await _payment(client, headers, sale["id"])
    assert pay["payment_status"] == "pending" and pay["stage"] == "awaiting_payment"
    assert "not reachable" in pay["last_error"]


@pytest.mark.asyncio
async def test_void_from_the_day_end_cancels_an_open_payment(client, fern42_user, btcpay_fake):
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Void Lager")
    r = await client.post(f"/api/v1/pos/sales/{sale['id']}/void", headers=headers, json={})
    assert r.status_code == 200
    assert r.json()["payment_status"] == "failed" and r.json()["payment_stage"] == "cancelled"


@pytest.mark.asyncio
async def test_payment_screen_is_tenant_bound(client, fern42_user, admin_user, btcpay_fake):
    """Same rule as every by-id POS route: another active company gets 404."""
    sale = await _sell_btc(client, auth_headers(fern42_user), "BTC Isolated Lager")
    other = auth_headers(admin_user)  # active company Umber
    for method, path in [
        ("GET", f"/api/v1/pos/sales/{sale['id']}/payment"),
        ("POST", f"/api/v1/pos/sales/{sale['id']}/payment/cancel"),
        ("POST", f"/api/v1/pos/sales/{sale['id']}/payment/release"),
    ]:
        r = await client.request(method, path, headers=other)
        assert r.status_code == 404, (path, r.text)


@pytest.mark.asyncio
async def test_cash_sale_has_no_payment_screen(client, fern42_user):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "BTC Cash Lager")
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "lines": [{"product_id": product["id"], "quantity": "1"}]})
    sale = r.json()
    assert sale["payment_stage"] is None and sale["payment_flag"] is None
    r = await client.get(f"/api/v1/pos/sales/{sale['id']}/payment", headers=headers)
    assert r.status_code == 404


# ── The job ─────────────────────────────────────────────────────────────────

async def _status(session_factory, sale_id: int) -> str:
    async with session_factory() as s:
        return (await s.exec(select(Sale.payment_status).where(Sale.id == sale_id))).one()


@pytest.mark.asyncio
async def test_job_settles_and_fails_what_the_till_left_open(client, fern42_user, btcpay_fake, session_factory):
    headers = auth_headers(fern42_user)
    paid = await _sell_btc(client, headers, "BTC Job Paid")
    gone = await _sell_btc(client, headers, "BTC Job Gone")
    btcpay_fake.set(paid["payment_reference"], "Settled", payments=("Settled",))
    btcpay_fake.set(gone["payment_reference"], "Expired")
    result = await pos_bitcoin.run_reconcile_tick()
    assert result["checked"] >= 2
    assert await _status(session_factory, paid["id"]) == PAYMENT_SETTLED
    assert await _status(session_factory, gone["id"]) == PAYMENT_FAILED


@pytest.mark.asyncio
async def test_job_after_a_night_off_settles_a_payment_made_at_closing(
    client, fern42_user, btcpay_fake, session_factory
):
    """The box is off 23:00–08:00. A guest who paid at 22:58 left a pending sale
    and a Settled invoice; the boot run is what settles it at 08:00. Here: the
    row was last checked 'last night' and nothing has touched it since."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Night Lager")
    async with session_factory() as s:
        p = (await s.exec(select(SalePayment).where(SalePayment.sale_id == sale["id"]))).one()
        p.last_checked_at = datetime.utcnow() - timedelta(hours=9)
        s.add(p)
        await s.commit()
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    await pos_bitcoin.run_reconcile_tick()
    assert await _status(session_factory, sale["id"]) == PAYMENT_SETTLED


@pytest.mark.asyncio
async def test_job_keeps_watching_a_cancelled_sale_for_a_late_payment(
    client, fern42_user, btcpay_fake, session_factory
):
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Job Cancel")
    await client.post(f"/api/v1/pos/sales/{sale['id']}/payment/cancel", headers=headers)
    assert await _status(session_factory, sale["id"]) == PAYMENT_FAILED
    btcpay_fake.set(sale["payment_reference"], "Settled", payments=("Settled",))
    await pos_bitcoin.run_reconcile_tick()
    assert await _status(session_factory, sale["id"]) == PAYMENT_SETTLED


@pytest.mark.asyncio
async def test_job_stops_when_btcpay_is_unreachable(client, fern42_user, btcpay_fake):
    headers = auth_headers(fern42_user)
    await _sell_btc(client, headers, "BTC Job Down 1")
    await _sell_btc(client, headers, "BTC Job Down 2")
    btcpay_fake.fail, btcpay_fake.fail_on = httpx.ConnectError("down"), "get"
    gets_before = sum(1 for m, _ in btcpay_fake.calls if m == "GET")
    result = await pos_bitcoin.run_reconcile_tick()
    assert result.get("unreachable") == 1
    # One attempt, then stop — not one per open sale.
    assert sum(1 for m, _ in btcpay_fake.calls if m == "GET") == gets_before + 1


@pytest.mark.asyncio
async def test_job_does_nothing_while_not_configured():
    assert await pos_bitcoin.run_reconcile_tick() == {"skipped": "not configured"}


def test_the_job_is_registered_with_a_boot_run():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from app import main

    scheduler = AsyncIOScheduler()
    main.register_jobs(scheduler)
    job = scheduler.get_job("pos_bitcoin_reconcile")
    assert job is not None
    assert job.next_run_time is not None  # the 08:00 catch-up, not 08:01
    assert instance_arming.JOB_CHANNELS["pos_bitcoin_reconcile"] == ("btcpay",)


# ── POS-BTC-2: the payment ids, and the day-end's way into BTCPay ─────────────

LN_HASH = "a" * 64
TXID_VOUT = "0123abcd" + "b" * 52 + "cdef-0"  # 66 chars, as measured on the server


def test_parser_reads_the_payment_ids_in_both_measured_shapes():
    """Lightning = payment hash (64 hex), on-chain = `<txid>-<vout>` (66 chars):
    measured on the real BTCPay in the POS-BTC-1 round, not from the docs."""
    snap = btcpay.parse_invoice({
        "id": "INV", "status": "Settled", "additionalStatus": "None",
        "amount": "50", "currency": "ZAR",
        "paymentMethods": [
            {"paymentMethodId": "BTC-LN", "activated": True, "destination": "lnbc1",
             "amount": "0.0001", "due": "0",
             "payments": [{"id": LN_HASH, "status": "Settled", "value": "0.0001"}]},
            {"paymentMethodId": "BTC-CHAIN", "activated": True, "destination": "bc1q",
             "amount": "0.0001", "due": "0",
             "payments": [{"id": TXID_VOUT, "status": "Processing", "value": "0.0001"},
                          {"status": "Settled", "value": "0"}]},  # no id: skipped
        ],
    })
    assert snap.payment_records == [
        {"method": "lightning", "id": LN_HASH, "status": "Settled"},
        {"method": "onchain", "id": TXID_VOUT, "status": "Processing"},
    ]


def test_a_stale_snapshot_never_drops_a_payment_id():
    """The till's poll and the job read the same invoice; an older answer can be
    applied after a newer one. Ids stay, statuses follow the newest read."""
    stored = [{"method": "onchain", "id": TXID_VOUT, "status": "Processing"}]
    assert pos_bitcoin.merge_payments(stored, []) == stored
    assert pos_bitcoin.merge_payments(
        stored, [{"method": "onchain", "id": TXID_VOUT, "status": "Settled"}]
    ) == [{"method": "onchain", "id": TXID_VOUT, "status": "Settled"}]
    assert pos_bitcoin.merge_payments(None, []) == []


def test_apply_snapshot_stores_the_ids_and_an_empty_list_when_unpaid():
    sale, payment = _rows()
    pos_bitcoin.apply_snapshot(sale, payment, _snap("New"))
    assert payment.remote_payments == []  # read, nothing paid — not NULL
    pos_bitcoin.apply_snapshot(sale, payment, _snap("Processing", payments=("Processing",)))
    assert payment.remote_payments == []  # _snap's payments carry no id
    snap = btcpay.InvoiceSnapshot(
        id="INV", status="Settled", additional_status="None", amount=Decimal("50"), currency="ZAR",
        expires_at=None, monitoring_expires_at=None, order_id="R",
        prompts=(btcpay.PaymentPrompt(
            method_id="BTC-LN", activated=True, destination="lnbc", payment_link="lightning:lnbc",
            amount=Decimal("0.0001"), due=Decimal("0"),
            payments=(btcpay.PromptPayment(status="Settled", value=Decimal("0.0001"), id=LN_HASH),),
        ),),
    )
    assert pos_bitcoin.apply_snapshot(sale, payment, snap) == "settled"
    assert payment.remote_payments == [{"method": "lightning", "id": LN_HASH, "status": "Settled"}]


def test_invoice_admin_url_is_btcpays_own_page(monkeypatch):
    # UIInvoiceController.UI.cs at v2.4.4: [HttpGet("invoices/{invoiceId}")]
    monkeypatch.setattr(config.settings, "btcpay_url", "https://10.0.0.209:50228/")
    assert btcpay.invoice_admin_url("ABC") == "https://10.0.0.209:50228/invoices/ABC"
    assert btcpay.invoice_admin_url(None) is None
    monkeypatch.setattr(config.settings, "btcpay_url", "")
    assert btcpay.invoice_admin_url("ABC") is None


@pytest.mark.asyncio
async def test_day_end_shows_the_payment_and_links_the_invoice(
    client, fern42_user, btcpay_fake, session_factory
):
    """Frontend → API → DB → API: the ids the job stored come back on the sale
    list the day-end renders, and in the CSV the accountant opens."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Link Lager", "50.00")
    invoice_id = sale["payment_reference"]
    btcpay_fake.set(invoice_id, "Settled", payments=("Settled",))
    await pos_bitcoin.run_reconcile_tick()
    paid_id = btcpay_fake.invoices[invoice_id]["paymentMethods"][-1]["payments"][0]["id"]

    r = await client.get("/api/v1/pos/sales", headers=headers)
    assert r.status_code == 200
    row = next(s for s in r.json() if s["id"] == sale["id"])
    assert row["remote_payments"] == [{"method": "onchain", "id": paid_id, "status": "Settled"}]
    assert row["payment_link"] == f"https://btcpay.test/invoices/{invoice_id}"

    r = await client.get("/api/v1/pos/journal/export", headers=headers)
    csv_row = next(x for x in csv.DictReader(io.StringIO(r.text)) if x["receipt_number"] == sale["receipt_number"])
    assert csv_row["payment_ids"] == f"onchain:{paid_id}"


@pytest.mark.asyncio
async def test_cash_sale_carries_no_bitcoin_link(client, fern42_user):
    headers = auth_headers(fern42_user)
    product = await _product(client, headers, "Cash Link Lager", "20.00")
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "payment_method": "cash", "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    assert r.status_code == 201
    assert r.json()["remote_payments"] == [] and r.json()["payment_link"] is None


@pytest.mark.asyncio
async def test_job_fills_the_ids_of_a_sale_settled_before_they_were_stored(
    client, fern42_user, btcpay_fake, session_factory
):
    """A sale settled under POS-BTC-1 has `remote_payments` NULL. The job reads
    it ONCE — and only once, because the read leaves a list behind. Also proves
    the column stores Python None as SQL NULL (`none_as_null`), without which
    the job's `IS NULL` never matches."""
    headers = auth_headers(fern42_user)
    sale = await _sell_btc(client, headers, "BTC Backfill Lager")
    invoice_id = sale["payment_reference"]
    btcpay_fake.set(invoice_id, "Settled", payments=("Settled",))
    await pos_bitcoin.run_reconcile_tick()
    async with session_factory() as s:  # wind it back to the pre-POS-BTC-2 state
        p = (await s.exec(select(SalePayment).where(SalePayment.sale_id == sale["id"]))).one()
        p.remote_payments = None
        s.add(p)
        await s.commit()

    def reads() -> int:
        return sum(1 for m, path in btcpay_fake.calls if m == "GET" and path.endswith(f"/invoices/{invoice_id}"))

    before = reads()
    await pos_bitcoin.run_reconcile_tick()
    assert reads() == before + 1
    async with session_factory() as s:
        p = (await s.exec(select(SalePayment).where(SalePayment.sale_id == sale["id"]))).one()
        assert [x["status"] for x in p.remote_payments] == ["Settled"]
    assert await _status(session_factory, sale["id"]) == PAYMENT_SETTLED

    await pos_bitcoin.run_reconcile_tick()
    assert reads() == before + 1  # closed for good
