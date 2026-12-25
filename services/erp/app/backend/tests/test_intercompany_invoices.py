"""FIN-1 — an invoice to our other own company becomes a payable over there.

The bug this pins down was visible on the dashboard for weeks: Umber Works held
two invoices against FERN 42 (PTY) LTD, one of them overdue at R 57 500, while
the Fern42 panel said "Nothing outstanding". Both statements came from the same
database. Only one of the two books knew about the debt.
"""
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.conftest import auth_headers
from app.models.company import Company
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.tenant import Tenant
from app.models.user import User
from app.services.intercompany import mirror_ref


@pytest_asyncio.fixture
async def own_companies(fixture_session: AsyncSession, tenants):
    """Give both tenants their CRM company row, the way production has it.

    ⚠️ `tenants` is session-scoped, so this MUST put `crm_company_id` back when
    it is done. Leaving it set would make every later test in the suite treat
    those companies as "our own company" — and the failure would surface in
    whichever test ran next, not here.
    """
    umber, fern42 = tenants
    umber_co = Company(tenant_id=umber.id, name="UMBER WORKS (PTY) LTD")
    fern42_co = Company(tenant_id=fern42.id, name="FERN 42 (PTY) LTD")
    fixture_session.add(umber_co)
    fixture_session.add(fern42_co)
    await fixture_session.commit()
    await fixture_session.refresh(umber_co)
    await fixture_session.refresh(fern42_co)

    umber.crm_company_id = umber_co.id
    fern42.crm_company_id = fern42_co.id
    fixture_session.add(umber)
    fixture_session.add(fern42)
    await fixture_session.commit()

    yield umber_co, fern42_co

    umber.crm_company_id = None
    fern42.crm_company_id = None
    fixture_session.add(umber)
    fixture_session.add(fern42)
    await fixture_session.commit()


async def _mirror(session: AsyncSession, invoice_id: int) -> IncomingInvoice | None:
    """Read the payable straight from the database.

    Deliberately `exec(select(...))` and not `session.get`: the identity map
    would hand back a copy this session loaded earlier and hide exactly the
    change under test.

    ⚠️ And deliberately `populate_existing` rather than `session.expire_all()`.
    The first draft used expire_all, which refreshed the mirror correctly and
    also expired every OTHER object in this session-scoped fixture — including
    `admin_user`. The next test then called `auth_headers(admin_user)`, touching
    `user.id` triggered a lazy reload outside an async context, and TEN tests
    failed while the one that caused it passed. The failure named the victim,
    never the culprit.
    """
    result = await session.exec(
        select(IncomingInvoice)
        .where(IncomingInvoice.external_ref == mirror_ref(invoice_id))
        .execution_options(populate_existing=True)
    )
    return result.first()


async def _invoice_to(client: AsyncClient, headers: dict, company_id: int, unit_price=1000) -> dict:
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_company_id": company_id,
        "issue_date": "2026-07-01",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": unit_price}],
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_draft_creates_no_payable(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """A draft is not a debt.

    Measured on production: eight recurring rent invoices sat in draft, dated
    into 2027. Mirroring those would invent money that nobody owes yet.
    """
    _, fern42_co = own_companies
    inv = await _invoice_to(client, auth_headers(admin_user), fern42_co.id)
    assert inv["status"] == "draft"
    assert await _mirror(fixture_session, inv["id"]) is None


@pytest.mark.asyncio
async def test_sending_creates_an_approved_payable(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """The whole point: send on one side, owe on the other."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)

    r = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert r.status_code == 200, r.text

    mirror = await _mirror(fixture_session, inv["id"])
    assert mirror is not None, "sending an invoice to our own other company must create a payable"
    # `approved` and not `draft`: dashboard.PAYABLE_STATUSES is ("approved",),
    # so a draft mirror would exist and stay invisible on the one screen this
    # was built for.
    assert mirror.status == "approved"
    assert mirror.amount == Decimal(inv["total_amount"])
    assert mirror.counterparty_reference_to_use == inv["invoice_number"]


@pytest.mark.asyncio
async def test_payable_belongs_to_the_receiving_tenant(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies, tenants
):
    """The mirror lands in Fern42's books, not in the issuer's.

    A mirror on the wrong tenant would show the issuer owing itself — and would
    be the kind of cross-tenant mistake this project treats as the most
    expensive class of bug.
    """
    umber, fern42 = tenants
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    mirror = await _mirror(fixture_session, inv["id"])
    assert mirror is not None
    assert mirror.tenant_id == fern42.id
    assert mirror.tenant_id != umber.id
    assert mirror.counterparty_company_id == umber.crm_company_id


@pytest.mark.asyncio
async def test_normal_customer_gets_no_payable(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """An ordinary customer is not one of our companies."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/companies", headers=headers, json={"name": "Telvoice (Pty) Ltd"})
    assert r.status_code in (200, 201), r.text
    customer_id = r.json()["id"]

    inv = await _invoice_to(client, headers, customer_id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert await _mirror(fixture_session, inv["id"]) is None


@pytest.mark.asyncio
async def test_unsend_removes_the_payable(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """Taking the invoice back takes the debt back.

    A payable left standing for an invoice that was withdrawn is a debt that
    does not exist — the more expensive direction of being wrong.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert await _mirror(fixture_session, inv["id"]) is not None

    r = await client.post(f"/api/v1/invoices/{inv['id']}/unsend", headers=headers)
    assert r.status_code == 200, r.text
    assert await _mirror(fixture_session, inv["id"]) is None


@pytest.mark.asyncio
async def test_correction_reaches_the_other_side(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """A corrected amount must not leave the two books disagreeing."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id, unit_price=1000)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.put(f"/api/v1/invoices/{inv['id']}", headers=headers, json={
        "recipient_company_id": fern42_co.id,
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 2000}],
    })
    assert r.status_code == 200, r.text

    mirror = await _mirror(fixture_session, inv["id"])
    assert mirror is not None
    assert mirror.amount == Decimal(r.json()["total_amount"])


@pytest.mark.asyncio
async def test_the_invoice_cannot_be_marked_paid_by_hand(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """Pins WHY the mirror never follows a payment automatically.

    The status endpoint refuses `paid` — it is derived from recorded payments,
    not set. So the mirror cannot mirror it either, and closing the payable
    stays a decision on Fern42's side. One transfer, two entries.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.put(f"/api/v1/invoices/{inv['id']}/status", headers=headers,
                         json={"status": "paid"})
    assert r.status_code == 400
    assert "recorded payments" in r.json()["detail"]

    # The payable stands, untouched, and stays the receiving side's to close.
    mirror = await _mirror(fixture_session, inv["id"])
    assert mirror is not None
    assert mirror.status == "approved"


@pytest.mark.asyncio
async def test_a_hand_marked_payable_is_not_reset(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """⚠️ The rule that makes this safe to run on every save.

    Somebody pays the bill and marks the payable `paid` while the issuing side
    still says `sent`. A sync that reasserted `approved` would silently undo
    that, and the payment would look outstanding again.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    mirror = await _mirror(fixture_session, inv["id"])
    mirror.status = "paid"
    fixture_session.add(mirror)
    await fixture_session.commit()

    # Any later touch on the invoice re-runs the sync.
    await client.put(f"/api/v1/invoices/{inv['id']}", headers=headers, json={
        "recipient_company_id": fern42_co.id,
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 1500}],
    })

    after = await _mirror(fixture_session, inv["id"])
    assert after.status == "paid", "the sync must not undo a human's payment"
    assert after.amount == Decimal("1500.00") * Decimal("1.15")  # amount still follows


@pytest.mark.asyncio
async def test_sync_is_idempotent(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """Repeated saves must not stack up payables."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    for _ in range(3):
        await client.put(f"/api/v1/invoices/{inv['id']}", headers=headers, json={
            "recipient_company_id": fern42_co.id,
            "issue_date": "2026-07-01",
            "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 1000}],
        })

    rows = (await fixture_session.exec(
        select(IncomingInvoice)
        .where(IncomingInvoice.external_ref == mirror_ref(inv["id"]))
        .execution_options(populate_existing=True)
    )).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_a_sent_invoice_cannot_be_deleted_out_from_under_its_payable(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """The accounting trail protects the mirror before the mirror needs it.

    A sent invoice cannot be deleted at all (409), so a payable can never be
    orphaned by a delete. Withdrawing it first is the real route, and that
    already removes the payable — after which the draft is deletable and there
    is nothing left to clean up.

    `remove_mirror` on the delete path is therefore belt AND braces: today it
    can only ever run for a draft, which has no mirror. It stays because the
    rule above is a policy, and a policy can be relaxed.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.delete(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert r.status_code == 409
    assert await _mirror(fixture_session, inv["id"]) is not None

    # The real route: withdraw, which drops the payable, then delete the draft.
    await client.post(f"/api/v1/invoices/{inv['id']}/unsend", headers=headers)
    assert await _mirror(fixture_session, inv["id"]) is None
    r = await client.delete(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert r.status_code == 204, r.text
    assert await _mirror(fixture_session, inv["id"]) is None


@pytest.mark.asyncio
async def test_the_payable_can_actually_be_READ_back(
    client: AsyncClient, admin_user: User, own_companies
):
    """⚠️ The test that would have caught the line-item shape immediately.

    Writing the mirror is one thing; the payables list has to be able to render
    it. `incoming_invoices.line_items` is free-form JSONB on the way in and is
    parsed as `LineItemIn` (description + amount, `extra="forbid"`) on the way
    out — so a wrong shape is accepted silently and explodes on the next read,
    three files away from where it was written.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    # `?tenant=all` is required, and that is the correct behaviour rather than a
    # workaround: Finance is tenant-BOUND with a switchable view, so the default
    # list shows the active company only — and this payable deliberately belongs
    # to the other one. Without the switch it is invisible here, which is also
    # what the operator will see until he switches to Fern42. The dashboard panel is
    # the cross-tenant surface that shows it either way.
    r = await client.get("/api/v1/incoming-invoices?tenant=all", headers=headers)
    assert r.status_code == 200, r.text
    mine = [d for d in r.json() if d.get("counterparty_reference_to_use") == inv["invoice_number"]]
    assert len(mine) == 1, "the mirror must be listable, not just present in the table"
    assert mine[0]["line_items"], "line items must survive the round trip"
    assert set(mine[0]["line_items"][0]) == {"description", "amount"}


@pytest.mark.asyncio
async def test_payable_shows_up_on_the_dashboard(
    client: AsyncClient, admin_user: User, own_companies
):
    """The end-to-end check, on the screen where the gap was noticed.

    Everything above can pass while this fails, because the dashboard filters
    payables by status — which is exactly why the mirror is created `approved`.
    """
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.get("/api/v1/dashboard/outstanding", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    numbers = str(body)
    assert inv["invoice_number"] in numbers or "FARM" in numbers.upper(), (
        "the payable must reach the outstanding panel, not just the database"
    )


# ── FIN-PAY-1: payments are recorded on both sides ──────────────────────────
#
# the operator, 2026-10-23: marking Umber's invoice to Fern42 paid left Fern42's
# payable open. It is one bank transfer seen from two sides.


async def _sent_to_fern42(client, headers, fern42_co, unit_price=1000) -> tuple[dict, int]:
    inv = await _invoice_to(client, headers, fern42_co.id, unit_price=unit_price)
    r = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert r.status_code == 200, r.text
    r = await client.get("/api/v1/incoming-invoices?tenant=all", headers=headers)
    mirror = [d for d in r.json() if d.get("counterparty_reference_to_use") == inv["invoice_number"]]
    assert len(mirror) == 1
    return inv, mirror[0]["id"]


async def _payments(client, headers, kind: str, doc_id: int) -> dict:
    r = await client.get(f"/api/v1/{kind}/{doc_id}/payments", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_paying_the_invoice_settles_the_payable(
    client: AsyncClient, admin_user: User, own_companies
):
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv, payable_id = await _sent_to_fern42(client, headers, fern42_co)

    r = await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers, json={
        "amount": inv["total_amount"], "paid_on": "2026-10-20", "paid_by": "Fern42_Example Bank",
    })
    assert r.status_code == 201, r.text
    assert r.json()["payments"][0]["mirrored"] is True

    other = await _payments(client, headers, "incoming-invoices", payable_id)
    assert other["payment_state"] == "paid", "Fern42 must see the same money"
    copy = other["payments"][0]
    assert copy["paid_on"] == "2026-10-20"
    assert copy["paid_by"] == "Fern42_Example Bank"
    assert copy["mirrored"] is True


@pytest.mark.asyncio
async def test_paying_the_payable_settles_the_invoice(
    client: AsyncClient, admin_user: User, own_companies
):
    """The other direction: Fern42 records that it paid."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv, payable_id = await _sent_to_fern42(client, headers, fern42_co)

    r = await client.post(f"/api/v1/incoming-invoices/{payable_id}/payments", headers=headers,
                          json={"amount": "400", "paid_on": "2026-10-21"})
    assert r.status_code == 201, r.text

    mine = await _payments(client, headers, "invoices", inv["id"])
    assert mine["payment_state"] == "partially_paid"
    assert mine["amount_paid"] == "400.00"


@pytest.mark.asyncio
async def test_removing_either_payment_removes_both(
    client: AsyncClient, admin_user: User, own_companies
):
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv, payable_id = await _sent_to_fern42(client, headers, fern42_co)
    await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers,
                      json={"amount": inv["total_amount"], "paid_on": "2026-10-20"})

    # Remove it from the side where it was NOT entered: the copy.
    copy_id = (await _payments(client, headers, "incoming-invoices", payable_id))["payments"][0]["id"]
    r = await client.delete(f"/api/v1/payments/{copy_id}", headers=headers)
    assert r.status_code == 200, r.text

    assert (await _payments(client, headers, "invoices", inv["id"]))["payments"] == []
    assert (await _payments(client, headers, "incoming-invoices", payable_id))["payments"] == []


@pytest.mark.asyncio
async def test_correcting_the_payable_takes_the_invoice_payment_with_it(
    client: AsyncClient, admin_user: User, own_companies
):
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv, payable_id = await _sent_to_fern42(client, headers, fern42_co)
    await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers,
                      json={"amount": inv["total_amount"], "paid_on": "2026-10-20"})

    r = await client.post(f"/api/v1/incoming-invoices/{payable_id}/correct", headers=headers)
    assert r.status_code == 200, r.text
    assert (await _payments(client, headers, "invoices", inv["id"]))["payment_state"] == "unpaid"


@pytest.mark.asyncio
async def test_a_side_already_paid_by_hand_is_not_overpaid(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, own_companies
):
    """Before FIN-PAY-1 both sides were recorded by hand. A payment entered on
    one side must not push the other past its total."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv, payable_id = await _sent_to_fern42(client, headers, fern42_co)
    # Fern42 recorded its side already — simulate the pre-FIN-PAY-1 state by
    # paying the payable and removing only the invoice's copy at row level.
    await client.post(f"/api/v1/incoming-invoices/{payable_id}/payments", headers=headers,
                      json={"amount": inv["total_amount"], "paid_on": "2026-10-19"})
    from app.models.payment import Payment
    copy = (await fixture_session.exec(
        select(Payment).where(Payment.invoice_id == inv["id"])
    )).one()
    await fixture_session.delete(copy)
    await fixture_session.commit()

    r = await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers,
                          json={"amount": inv["total_amount"], "paid_on": "2026-10-20"})
    assert r.status_code == 201, r.text
    assert r.json()["payments"][0]["mirrored"] is False

    other = await _payments(client, headers, "incoming-invoices", payable_id)
    assert other["amount_paid"] == inv["total_amount"], "the payable must not be paid twice"


@pytest.mark.asyncio
async def test_a_normal_customer_payment_is_not_mirrored(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    customer = Company(tenant_id=umber.id, name="Some Guest Ltd")
    fixture_session.add(customer)
    await fixture_session.commit()
    await fixture_session.refresh(customer)
    customer_id = customer.id
    # ⚠️ The refresh opened a transaction on this session-scoped session, in
    # THIS test's event loop. Left open, the session's close at the very end
    # of the run hits "attached to a different loop" and the error is reported
    # on whichever test ran last.
    await fixture_session.commit()
    inv = await _invoice_to(client, headers, customer_id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers,
                          json={"amount": "1000", "paid_on": "2026-10-20"})
    assert r.status_code == 201, r.text
    assert r.json()["payments"][0]["mirrored"] is False
