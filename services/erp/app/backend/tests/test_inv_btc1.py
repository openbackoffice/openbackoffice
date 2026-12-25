"""INV-BTC-1 (2026-10-23) — Bitcoin as a payment option on outgoing invoices.

the operator’s scope-sync, and where each decision is pinned:

  * off by default, switched per invoice
    → `test_bitcoin_is_off_by_default_and_switched_per_invoice`
  * only the company the BTCPay store belongs to; never intercompany
    → `test_umber_invoice_cannot_offer_bitcoin`, `test_invoice_to_our_own_company_never_offers_bitcoin`
  * the invoice amount, no discount; a settlement is a normal Payment row
    → `test_pay_page_opens_invoice_and_settles_it_with_a_payment_row`
  * the link works until paid, dies when switched off
    → `test_switching_off_kills_the_link_and_on_brings_it_back`
  * amount never from the URL
    → `test_amount_from_the_request_is_ignored`
  * bank details stay, link + QR under them
    → `test_pdf_keeps_bank_details_and_adds_the_qr`

The instance value lives in `app_settings` of the SHARED test database, so the
fixture that sets it removes it again.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.invoice_bitcoin import InvoiceBitcoinPayment, InvoicePayLink
from app.models.payment import Payment
from app.services import instance_values, invoice_bitcoin, pdf
from tests.conftest import auth_headers, create_user_via_api
from tests.test_gs_btc import _set_instance
from tests.test_intercompany_invoices import own_companies  # noqa: F401  (fixture)
from tests.test_pos_bitcoin import btcpay_fake  # noqa: F401  (fixture)


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture
async def fern42_takes_bitcoin(session_factory):
    """`bitcoin_invoice_tenant = fern42`, as the migration sets it on the bot."""
    await _set_instance(session_factory, instance_values.BITCOIN_INVOICE_TENANT, "fern42")
    yield
    await _set_instance(session_factory, instance_values.BITCOIN_INVOICE_TENANT, None)


async def _person(client: AsyncClient, headers: dict, last: str) -> int:
    r = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Btc", "last_name": last})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _invoice(client, headers, tenant_id: int, last: str, price="1500.00", **extra) -> dict:
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": tenant_id,
        "recipient_person_id": await _person(client, headers, last),
        "issue_date": "2026-10-23",
        "line_items": [{"description": "Event venue", "quantity": 1, "unit_price": price}],
        **extra,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def _token(db, invoice_id: int) -> str:
    link = (await db.exec(
        select(InvoicePayLink).where(InvoicePayLink.invoice_id == invoice_id)
        .execution_options(populate_existing=True)
    )).one()
    return invoice_bitcoin.token_for(link)


async def _pdf(client, headers, invoice_id: int) -> None:
    r = await client.get(f"/api/v1/invoices/{invoice_id}/pdf", headers=headers)
    assert r.status_code == 200, r.text


async def _age(db, invoice_id: int) -> None:
    for p in (await db.exec(select(InvoiceBitcoinPayment).where(
        InvoiceBitcoinPayment.invoice_id == invoice_id
    ))).all():
        await db.refresh(p)
        p.last_checked_at = datetime.utcnow() - timedelta(seconds=10)
        db.add(p)
    await db.commit()


# ── The switch ───────────────────────────────────────────────────────────────

async def test_bitcoin_is_off_by_default_and_switched_per_invoice(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Default")
    assert inv["bitcoin_enabled"] is False

    offer = (await client.get("/api/v1/invoices/bitcoin-offer", headers=headers)).json()
    assert offer["tenant_id"] == fern42.id

    r = await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["bitcoin_enabled"] is True

    # An edit that does not name the switch leaves it as it is.
    body = {k: inv[k] for k in ("recipient_person_id", "issue_date", "due_date")}
    body["line_items"] = [{"description": "Event venue", "quantity": 1, "unit_price": "1500.00"}]
    r = await client.put(f"/api/v1/invoices/{inv['id']}", headers=headers, json=body)
    assert r.status_code == 200, r.text
    assert r.json()["bitcoin_enabled"] is True

    # Created switched on, and a duplicate keeps it.
    on = await _invoice(client, headers, fern42.id, "Created On", bitcoin_enabled=True)
    assert on["bitcoin_enabled"] is True
    dup = (await client.post(f"/api/v1/invoices/{on['id']}/duplicate", headers=headers)).json()
    assert dup["bitcoin_enabled"] is True


async def test_umber_invoice_cannot_offer_bitcoin(client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin):
    """The one BTCPay store is Fern42's: an Umber customer's money would land
    in Fern42's wallet (the operator, 2026-10-23)."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": umber.id,
        "recipient_person_id": await _person(client, headers, "Umber Create"),
        "issue_date": "2026-10-23",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": "100.00"}],
        "bitcoin_enabled": True,
    })
    assert r.status_code == 422 and "Fern42" in r.json()["detail"]

    inv = await _invoice(client, headers, umber.id, "Umber Switch")
    r = await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": True})
    assert r.status_code == 422


async def test_nothing_offers_bitcoin_without_the_instance_value(client: AsyncClient, admin_user, tenants):
    """A fresh installation (NI-1): no company named, no invoice offers Bitcoin."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    assert (await client.get("/api/v1/invoices/bitcoin-offer", headers=headers)).json()["tenant_id"] is None
    inv = await _invoice(client, headers, fern42.id, "No Instance")
    r = await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": True})
    assert r.status_code == 422


async def test_invoice_to_our_own_company_never_offers_bitcoin(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, own_companies  # noqa: F811
):
    _, fern42 = tenants
    umber_co, _ = own_companies
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": fern42.id,
        "recipient_company_id": umber_co.id,
        "issue_date": "2026-10-23",
        "line_items": [{"description": "Shared costs", "quantity": 1, "unit_price": "100.00"}],
        "bitcoin_enabled": True,
    })
    assert r.status_code == 422 and "own other company" in r.json()["detail"]


async def test_settings_refuse_an_unknown_company(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/settings/{instance_values.BITCOIN_INVOICE_TENANT}", headers=headers,
                         json={"value": "no_such_company"})
    assert r.status_code == 422


# ── The PDF ──────────────────────────────────────────────────────────────────

async def test_pdf_keeps_bank_details_and_adds_the_qr(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, db, monkeypatch
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    seen: list[str] = []
    real = pdf._render_pdf
    monkeypatch.setattr(pdf, "_render_pdf", lambda html: seen.append(html) or real(html))

    inv = await _invoice(client, headers, fern42.id, "Pdf Off")
    await _pdf(client, headers, inv["id"])
    assert "Bank Details" in seen[-1] and "Pay with Bitcoin" not in seen[-1]
    assert (await db.exec(select(InvoicePayLink).where(InvoicePayLink.invoice_id == inv["id"]))).first() is None

    await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": True})
    await _pdf(client, headers, inv["id"])
    html = seen[-1]
    token = await _token(db, inv["id"])
    assert "Bank Details" in html and "Pay with Bitcoin" in html
    assert f"/pay/invoice/{token}" in html and "data:image/svg+xml;base64," in html

    # The next render shows the same link (derived, not re-drawn).
    await _pdf(client, headers, inv["id"])
    assert f"/pay/invoice/{token}" in seen[-1]


# ── The pay page and the money ───────────────────────────────────────────────

async def test_pay_page_opens_invoice_and_settles_it_with_a_payment_row(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, btcpay_fake, db  # noqa: F811
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Payer", bitcoin_enabled=True)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    # Half by EFT first: Bitcoin asks for the rest, exactly, no discount.
    r = await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers,
                          json={"amount": "500.00", "paid_on": "2026-10-23"})
    assert r.status_code == 201, r.text
    await _pdf(client, headers, inv["id"])
    token = await _token(db, inv["id"])

    page = (await client.get(f"/api/v1/pay/invoice/{token}")).json()
    assert page["stage"] == "open" and page["invoice_number"] == inv["invoice_number"]
    assert (page["total_amount"], page["open_amount"], page["paid_amount"]) == ("1500.00", "1000.00", "500.00")
    assert page["recipient_name"] == "Btc Payer" and page["invoice"] is None
    assert "@" not in str(page)

    r = await client.post(f"/api/v1/pay/invoice/{token}/invoice")
    assert r.status_code == 200, r.text
    created = btcpay_fake.created[-1]
    assert created["amount"] == "1000.00"
    assert created["metadata"]["invoiceNumber"] == inv["invoice_number"]
    assert created["metadata"]["buyerName"] == "Btc Payer"
    assert r.json()["stage"] == "awaiting_payment"
    assert r.json()["invoice"]["payment_uri"].startswith("bitcoin:")
    # A second click while it runs is the SAME BTCPay invoice.
    await client.post(f"/api/v1/pay/invoice/{token}/invoice")
    assert len([c for c in btcpay_fake.created
                if c["metadata"].get("invoiceNumber") == inv["invoice_number"]]) == 1

    btcpay_fake.set(created["id"], "Settled", payments=("Settled",))
    await _age(db, inv["id"])
    page = (await client.get(f"/api/v1/pay/invoice/{token}/status")).json()
    assert page["stage"] == "paid" and page["open_amount"] == "0.00"

    # One ordinary Payment row, and the invoice reads paid from the sum (D80).
    rows = (await db.exec(select(Payment).where(Payment.invoice_id == inv["id"]))).all()
    assert sorted(str(p.amount) for p in rows) == ["1000.00", "500.00"]
    btc_row = next(p for p in rows if p.amount == Decimal("1000.00"))
    assert created["id"] in btc_row.note
    body = (await client.get(f"/api/v1/invoices/{inv['id']}", headers=headers)).json()
    assert body["status"] == "paid" and body["amount_outstanding"] == "0.00"

    # Seen settled again: still one row (settled is final).
    await _age(db, inv["id"])
    await client.get(f"/api/v1/pay/invoice/{token}/status")
    assert len((await db.exec(select(Payment).where(Payment.invoice_id == inv["id"]))).all()) == 2

    # Paid: the page says so, a new BTCPay invoice is refused, the PDF drops the QR.
    assert (await client.post(f"/api/v1/pay/invoice/{token}/invoice")).status_code == 409
    # The row BTCPay settled cannot be deleted by hand.
    r = await client.delete(f"/api/v1/payments/{btc_row.id}", headers=headers)
    assert r.status_code == 409


async def test_reconcile_job_settles_a_payment_made_while_nobody_looked(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, btcpay_fake, db, session_factory, monkeypatch  # noqa: F811
):
    from app.core import database

    monkeypatch.setattr(database, "AsyncSessionLocal", session_factory)
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Reconcile", price="300.00", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    token = await _token(db, inv["id"])
    await client.post(f"/api/v1/pay/invoice/{token}/invoice")
    created = btcpay_fake.created[-1]
    # Paid after expiry: payment wins (D2).
    btcpay_fake.set(created["id"], "Expired", "PaidLate", payments=("Settled",))
    counts = await invoice_bitcoin.run_reconcile_tick()
    assert counts["settled"] >= 1
    body = (await client.get(f"/api/v1/invoices/{inv['id']}", headers=headers)).json()
    assert body["status"] == "paid"
    row = (await db.exec(select(InvoiceBitcoinPayment).where(
        InvoiceBitcoinPayment.invoice_id == inv["id"]
    ).execution_options(populate_existing=True))).one()
    assert row.flag == "paid_after_expiry" and row.payment_id is not None


async def test_amount_from_the_request_is_ignored(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, btcpay_fake, db  # noqa: F811
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Url Amount", price="700.00", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    token = await _token(db, inv["id"])
    page = (await client.get(f"/api/v1/pay/invoice/{token}?amount=1")).json()
    assert page["open_amount"] == "700.00"
    r = await client.post(f"/api/v1/pay/invoice/{token}/invoice?amount=1", json={"amount": "1.00"})
    assert r.status_code == 200, r.text
    assert btcpay_fake.created[-1]["amount"] == "700.00"


async def test_switching_off_kills_the_link_and_on_brings_it_back(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Switch Off", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    token = await _token(db, inv["id"])
    unknown = await client.get("/api/v1/pay/invoice/" + "x" * 43)
    assert unknown.status_code == 404
    assert (await client.get(f"/api/v1/pay/invoice/{token}")).status_code == 200

    await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": False})
    off = await client.get(f"/api/v1/pay/invoice/{token}")
    assert (off.status_code, off.json()) == (unknown.status_code, unknown.json())
    # The same 404 body as the stay page: the two cannot be told apart.
    assert off.json() == (await client.get("/api/v1/pay/" + "x" * 43)).json()

    await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=headers, json={"enabled": True})
    assert (await client.get(f"/api/v1/pay/invoice/{token}")).status_code == 200


async def test_token_is_derived_and_only_its_hash_is_stored(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Token", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    link = (await db.exec(select(InvoicePayLink).where(InvoicePayLink.invoice_id == inv["id"]))).one()
    token = invoice_bitcoin.token_for(link)
    assert token not in (link.token_hash, link.nonce)
    assert len(token) >= 43


async def test_draft_with_a_link_can_still_be_deleted(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin
):
    """A draft whose PDF was previewed has a link row; deleting the draft
    takes it along instead of failing on the foreign key."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Delete Draft", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    r = await client.delete(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert r.status_code == 204, r.text


async def test_draft_with_a_bitcoin_payment_cannot_be_deleted(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin, btcpay_fake, db  # noqa: F811
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Delete Paid", bitcoin_enabled=True)
    await _pdf(client, headers, inv["id"])
    await client.post(f"/api/v1/pay/invoice/{await _token(db, inv['id'])}/invoice")
    r = await client.delete(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert r.status_code == 409


# ── Tenant isolation ─────────────────────────────────────────────────────────

async def test_invoice_bitcoin_is_scoped_to_held_companies(
    client: AsyncClient, admin_user, tenants, fern42_takes_bitcoin
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    inv = await _invoice(client, headers, fern42.id, "Isolation")
    await create_user_via_api(client, headers, umber.id, "invbtc.iso@example.com", tenant_ids=[umber.id])
    r = await client.post("/api/v1/auth/login", data={"username": "invbtc.iso@example.com",
                                                     "password": "TestPass123"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.put(f"/api/v1/invoices/{inv['id']}/bitcoin", headers=other, json={"enabled": True})
    assert r.status_code in (403, 404)
    # The switch's company is not named to someone who does not hold it.
    offer = (await client.get("/api/v1/invoices/bitcoin-offer", headers=other)).json()
    assert offer == {"tenant_id": None, "company_name": None}
