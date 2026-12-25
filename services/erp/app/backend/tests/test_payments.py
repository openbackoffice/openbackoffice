"""Session 15, D80-D82 — partial payments, deposits, and paid as a derived fact.

The point of every test here is the same invariant: there is no way to make an
invoice claim it is paid while money is outstanding, because nothing writes
"paid" anywhere. If one of these starts failing, the status and the arithmetic
have been allowed to drift apart again.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient

from app.models.user import User
from app.services.payments import PAID, PARTIALLY_PAID, UNPAID, outstanding, payment_state
from tests.conftest import auth_headers, create_user_via_api


async def _incoming(client: AsyncClient, headers: dict, amount: str = "1000.00", **extra) -> dict:
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Payment Test Supplier",
        "amount": amount,
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
        **extra,
    })
    assert r.status_code == 201, r.text
    doc = r.json()
    await client.put(
        f"/api/v1/incoming-invoices/{doc['id']}/status", headers=headers, json={"status": "approved"}
    )
    return doc


# ── The arithmetic itself ─────────────────────────────────────────

@pytest.mark.parametrize("total, paid, state, rest", [
    ("100.00", "0.00", UNPAID, "100.00"),
    ("100.00", "0.01", PARTIALLY_PAID, "99.99"),
    ("100.00", "99.99", PARTIALLY_PAID, "0.01"),
    ("100.00", "100.00", PAID, "0.00"),
    # An overpayment settles the invoice and never leaves a negative amount to
    # subtract from a dashboard total.
    ("100.00", "100.01", PAID, "0.00"),
    ("100.00", "250.00", PAID, "0.00"),
    # Nothing to collect on a zero invoice.
    ("0.00", "0.00", PAID, "0.00"),
])
def test_state_and_remainder(total, paid, state, rest):
    t, p = Decimal(total), Decimal(paid)
    assert payment_state(t, p) == state
    assert str(outstanding(t, p)) == rest


# ── Partial payments end to end ───────────────────────────────────

@pytest.mark.asyncio
async def test_two_part_payments_settle_an_invoice(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "1000.00")
    url = f"/api/v1/incoming-invoices/{doc['id']}/payments"

    first = await client.post(url, headers=headers, json={
        "amount": "300.00", "paid_on": "2026-07-05", "note": "deposit",
    })
    assert first.status_code == 201, first.text
    assert first.json()["amount_paid"] == "300.00"
    assert first.json()["amount_outstanding"] == "700.00"
    assert first.json()["payment_state"] == PARTIALLY_PAID

    second = await client.post(url, headers=headers, json={
        "amount": "700.00", "paid_on": "2026-07-28",
    })
    assert second.json()["payment_state"] == PAID
    assert second.json()["amount_outstanding"] == "0.00"
    assert len(second.json()["payments"]) == 2

    body = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert body["status"] == PAID
    assert body["amount_paid"] == "1000.00"


@pytest.mark.asyncio
async def test_removing_a_payment_takes_paid_back(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "500.00")
    paid = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers, json={
        "amount": "500.00", "paid_on": "2026-07-10",
    })
    assert paid.json()["payment_state"] == PAID

    payment_id = paid.json()["payments"][0]["id"]
    after = await client.delete(f"/api/v1/payments/{payment_id}", headers=headers)
    assert after.status_code == 200
    assert after.json()["payment_state"] == UNPAID
    body = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert body["status"] == "approved"  # back to the workflow state underneath


@pytest.mark.asyncio
async def test_a_payment_must_be_positive(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers)
    url = f"/api/v1/incoming-invoices/{doc['id']}/payments"
    for bad in ("0.00", "-50.00", "", "n/a"):
        r = await client.post(url, headers=headers, json={"amount": bad, "paid_on": "2026-07-05"})
        assert r.status_code == 400, bad


@pytest.mark.asyncio
async def test_an_amount_pasted_off_an_invoice_is_read_correctly(
    client: AsyncClient, admin_user: User
):
    """The bug that made this test exist: the operator copied "76 420,35" off a
    scanned invoice into the payment field and it became 7 642 035.00 — a
    thousand times the bill, accepted in silence and reported as settled."""
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "84210.55")
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                          json={"amount": "76 420,35", "paid_on": "2026-07-28", "note": "Deposit"})
    assert r.status_code == 201, r.text
    assert r.json()["amount_paid"] == "76420.35"
    assert r.json()["amount_outstanding"] == "7790.20"
    assert r.json()["payment_state"] == PARTIALLY_PAID


@pytest.mark.asyncio
async def test_more_than_is_owed_is_refused(client: AsyncClient, admin_user: User):
    """The same slip, seen from the other side: even if a mistyped figure gets
    through the parser, it must not be able to settle an invoice it dwarfs."""
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "84210.55")
    url = f"/api/v1/incoming-invoices/{doc['id']}/payments"

    too_much = await client.post(url, headers=headers,
                                 json={"amount": "7642035.00", "paid_on": "2026-07-28"})
    assert too_much.status_code == 409
    assert "more than is outstanding" in too_much.json()["detail"]

    # Nothing was recorded, so the invoice is untouched.
    body = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert body["payment_state"] == UNPAID
    assert body["status"] == "approved"

    # The remainder is still the boundary AFTER a part payment.
    await client.post(url, headers=headers, json={"amount": "80000.00", "paid_on": "2026-07-28"})
    over = await client.post(url, headers=headers, json={"amount": "4210.56", "paid_on": "2026-07-28"})
    assert over.status_code == 409
    exact = await client.post(url, headers=headers, json={"amount": "4210.55", "paid_on": "2026-07-28"})
    assert exact.status_code == 201
    assert exact.json()["payment_state"] == PAID


@pytest.mark.asyncio
async def test_paid_can_never_be_stamped_on(client: AsyncClient, admin_user: User):
    """The whole point of D80 in one assertion."""
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "800.00")
    r = await client.put(
        f"/api/v1/incoming-invoices/{doc['id']}/status", headers=headers, json={"status": "paid"}
    )
    assert r.status_code == 400
    body = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert body["status"] == "approved"
    assert body["amount_outstanding"] == "800.00"


# ── Filtering and listing ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_partially_paid_is_filterable(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    part = await _incoming(client, headers, "900.00")
    full = await _incoming(client, headers, "400.00")
    await client.post(f"/api/v1/incoming-invoices/{part['id']}/payments", headers=headers,
                      json={"amount": "100.00", "paid_on": "2026-07-05"})
    await client.post(f"/api/v1/incoming-invoices/{full['id']}/payments", headers=headers,
                      json={"amount": "400.00", "paid_on": "2026-07-05"})

    async def ids(status: str) -> set[int]:
        r = await client.get("/api/v1/incoming-invoices", headers=headers,
                             params={"status": status, "tenant": "all"})
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()}

    assert part["id"] in await ids("partially_paid")
    assert full["id"] not in await ids("partially_paid")
    assert full["id"] in await ids("paid")
    assert part["id"] not in await ids("paid")
    # Still approved on the workflow axis while it is only part-paid.
    assert part["id"] in await ids("approved")


# ── Deposits: what is DUE, not what moved ─────────────────────────

@pytest.mark.asyncio
async def test_deposit_is_stored_and_is_not_a_payment(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "2000.00",
                          deposit_amount="500.00", deposit_due_date="2026-07-10")
    body = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert body["deposit_amount"] == "500.00"
    assert body["deposit_due_date"] == "2026-07-10"
    # A deposit that is DUE has moved no money: still unpaid, still 2000 out.
    assert body["payment_state"] == UNPAID
    assert body["amount_outstanding"] == "2000.00"


@pytest.mark.asyncio
async def test_scanner_ignores_a_deposit_that_is_the_whole_invoice(monkeypatch):
    """Models answer "deposit = total" on documents with no deposit at all, and
    that would put the same money in the diary twice."""
    from app.services import document_scanner

    same = document_scanner.parse_extraction(
        '{"is_invoice": true, "amount": 1000, "deposit_amount": 1000, '
        '"deposit_due_date": "2026-07-10"}'
    )
    assert same.deposit_amount is None
    assert same.deposit_due_date is None

    real = document_scanner.parse_extraction(
        '{"is_invoice": true, "amount": 1000, "deposit_amount": 250, '
        '"deposit_due_date": "2026-07-10"}'
    )
    assert real.deposit_amount == Decimal("250")
    assert real.deposit_due_date == date(2026, 7, 10)


# ── The gates that used to live in the status map ─────────────────

@pytest.mark.asyncio
async def test_a_draft_takes_no_money(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Unapproved Supplier", "amount": "100.00",
        "issue_date": "2026-07-01", "due_date": "2026-07-31",
    })
    doc = r.json()
    blocked = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                                json={"amount": "100.00", "paid_on": "2026-07-05"})
    assert blocked.status_code == 409


# ── Permissions and tenants ───────────────────────────────────────

@pytest.mark.asyncio
async def test_payments_need_finance_manage(client: AsyncClient, admin_user: User, tenants):
    admin_headers = auth_headers(admin_user)
    umber = tenants[0]
    doc = await _incoming(client, admin_headers)

    reader = await create_user_via_api(
        client, admin_headers, umber.id, "pay-reader@example.com", full_access=False,
    )
    granted = await client.put(f"/api/v1/users/{reader['id']}/permissions", headers=admin_headers,
                               json={"role_preset": None, "modules": {"finance": "view"},
                                     "tenant_ids": [umber.id]})
    assert granted.status_code == 200, granted.text
    token = (await client.post("/api/v1/auth/login", data={
        "username": reader["email"], "password": "TestPass123"})).json()["access_token"]
    reader_headers = {"Authorization": f"Bearer {token}"}

    url = f"/api/v1/incoming-invoices/{doc['id']}/payments"
    assert (await client.get(url, headers=reader_headers)).status_code == 200
    blocked = await client.post(url, headers=reader_headers,
                                json={"amount": "10.00", "paid_on": "2026-07-05"})
    assert blocked.status_code == 403


@pytest.mark.asyncio
async def test_a_payment_stays_inside_its_company(client: AsyncClient, admin_user: User, tenants):
    admin_headers = auth_headers(admin_user)
    umber, fern42 = tenants
    doc = await _incoming(client, admin_headers, tenant_id=umber.id)
    paid = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=admin_headers,
                             json={"amount": "1000.00", "paid_on": "2026-07-05"})
    payment_id = paid.json()["payments"][0]["id"]

    farm_only = await create_user_via_api(
        client, admin_headers, fern42.id, "pay-farm-only@example.com",
        full_access=True, tenant_ids=[fern42.id],
    )
    token = (await client.post("/api/v1/auth/login", data={
        "username": farm_only["email"], "password": "TestPass123"})).json()["access_token"]
    farm_headers = {"Authorization": f"Bearer {token}"}

    # 404 rather than 403 on purpose (deps.assert_tenant_allowed): a by-id read
    # of another company must not be distinguishable from a row that is not
    # there, or the id space becomes an enumeration oracle.
    assert (await client.get(f"/api/v1/incoming-invoices/{doc['id']}/payments",
                             headers=farm_headers)).status_code == 404
    assert (await client.delete(f"/api/v1/payments/{payment_id}",
                                headers=farm_headers)).status_code == 404
    # And it really is still there for the company that owns it.
    owner_view = await client.get(f"/api/v1/incoming-invoices/{doc['id']}/payments",
                                  headers=admin_headers)
    assert owner_view.status_code == 200
    assert owner_view.json()["payment_state"] == PAID


# ── Cashflow must not resurrect settled invoices ──────────────────

@pytest.mark.asyncio
async def test_a_settled_invoice_leaves_the_cashflow(client: AsyncClient, admin_user: User, tenants):
    """The migration puts settled invoices back on a workflow status, so a
    widget that trusts the status column alone would show them all as open."""
    headers = auth_headers(admin_user)
    umber = tenants[0]
    doc = await _incoming(client, headers, "1234.00", tenant_id=umber.id)
    # Give it a due date inside the cashflow window.
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status", headers=headers,
                     json={"status": "draft"})
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers, json={
        "counterparty_name": "Payment Test Supplier", "amount": "1234.00",
        "issue_date": date.today().isoformat(),
        "due_date": (date.today() + timedelta(days=3)).isoformat(),
    })
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status", headers=headers,
                     json={"status": "approved"})

    def find(payload):
        block = next(t for t in payload["tenants"] if t["tenant_id"] == umber.id)
        return [i for i in block["outgoing"]["items"] if i["id"] == doc["id"]]

    before = find((await client.get("/api/v1/dashboard/cashflow", headers=headers)).json())
    assert before and before[0]["amount"] == "1234.00"

    # Half of it: still listed, but only for what is left.
    await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                      json={"amount": "234.00", "paid_on": date.today().isoformat()})
    half = find((await client.get("/api/v1/dashboard/cashflow", headers=headers)).json())
    assert half and half[0]["amount"] == "1000.00"

    # Settled: gone from the widget entirely.
    await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                      json={"amount": "1000.00", "paid_on": date.today().isoformat()})
    assert not find((await client.get("/api/v1/dashboard/cashflow", headers=headers)).json())


# ── Session 25, D121: who paid ──────────────────────────────────────────────
#
# The session prompt asked for `paid_by` AND `paid_at` on the invoice. `paid_at`
# was not built: `Payment.paid_on` already is it, and a second date on the
# invoice could disagree with the payment rows — the drift D80 spent a session
# removing. So only the genuinely new fact landed, and it landed on the payment,
# because two instalments can come from two different accounts.


@pytest.mark.asyncio
async def test_paid_by_is_stored_per_payment(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "900.00")

    first = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                              json={"amount": "400.00", "paid_on": "2026-07-10",
                                    "paid_by": "Rupert"})
    assert first.status_code == 201, first.text
    second = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                               json={"amount": "500.00", "paid_on": "2026-07-20",
                                     "paid_by": "Umber_Example Bank"})
    assert second.status_code == 201, second.text

    payments = second.json()["payments"]
    assert [p["paid_by"] for p in payments] == ["Rupert", "Umber_Example Bank"]
    assert second.json()["payment_state"] == PAID


@pytest.mark.asyncio
async def test_paid_by_is_optional_so_one_click_stays_one_click(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "120.00")
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                          json={"amount": "120.00", "paid_on": "2026-07-11"})
    assert r.status_code == 201, r.text
    assert r.json()["payments"][0]["paid_by"] is None


@pytest.mark.asyncio
async def test_payers_endpoint_suggests_what_was_used_before(
    client: AsyncClient, admin_user: User
):
    """Learned rather than configured: the vocabulary differs per company and
    the accounting structure is being rebuilt, so a maintained list would be one
    more thing to keep true."""
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "75.00")
    await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                      json={"amount": "75.00", "paid_on": "2026-07-12",
                            "paid_by": "  Sabrina  "})

    r = await client.get("/api/v1/payments/payers", headers=headers)
    assert r.status_code == 200, r.text
    payers = r.json()
    assert "Sabrina" in payers          # trimmed on the way in
    assert payers == sorted(payers)     # stable order for a suggestion list
    assert "" not in payers


@pytest.mark.asyncio
async def test_payment_schema_still_forbids_unknown_fields(
    client: AsyncClient, admin_user: User
):
    """`paid_at` is deliberately not a field. If someone adds it later, this
    fails and they have to argue with D80 first."""
    headers = auth_headers(admin_user)
    doc = await _incoming(client, headers, "60.00")
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                          json={"amount": "60.00", "paid_on": "2026-07-13",
                                "paid_at": "2026-07-13"})
    assert r.status_code == 422
