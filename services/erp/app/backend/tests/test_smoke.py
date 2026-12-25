"""The five minutes that say "the system is alive" (Session 23-C).

This is NOT another module test — every module already has one, and between
them they are thorough enough to take ~18 minutes. It is the file you run when
you want to know, before a deploy or after a restore, whether the PATHS THROUGH
the system still work: log in, see the dashboard, file a contact, bill it,
render the PDF, note a task, hire someone, give them leave, sell a beer, print
the receipt.

Two rules keep it useful:

  * ONE FILE, UNDER 30 SECONDS. The moment it needs a decision about which part
    to run, it stops being the thing you reach for. That budget is why there is
    exactly one PDF render per document type — WeasyPrint costs about a second
    each — and why nothing here loops.

  * IT WALKS, IT DOES NOT PROBE. Each test is a sequence a person performs, and
    it asserts on what that person would see. A suite of 200 endpoint probes can
    be entirely green while the journey between any two of them is broken; that
    is exactly the gap the module tests leave and this one covers.

Run it alone:

    docker compose exec backend pytest tests/test_smoke.py -q
"""
import io

import pytest
from httpx import AsyncClient
from pypdf import PdfReader

from tests.conftest import auth_headers
from tests.test_pos import mark
from app.models.user import User


# ── 1. Getting in ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_login_and_identity(client: AsyncClient, admin_user: User):
    """Email + password in, a token and an identity out. Done-definition #1."""
    r = await client.post(
        "/api/v1/auth/login",
        data={"username": admin_user.email, "password": "testpass"},
    )
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    assert r.json()["refresh_token"]

    me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == admin_user.email
    # The two axes of Section 4 arrive with the identity, not from a second
    # call — the frontend gates its whole sidebar on them.
    assert body["default_tenant_id"] is not None
    assert body["modules"], "a user with no module permissions can see nothing"
    assert body["allowed_tenant_ids"], "a user with no company may work nowhere"


@pytest.mark.asyncio
async def test_locked_out_without_a_token(client: AsyncClient):
    """The negative half. Without it the test above proves only that a token is
    ISSUED, not that anything requires one."""
    for path in ("/api/v1/persons", "/api/v1/invoices", "/api/v1/staff/employees",
                 "/api/v1/pos/products", "/api/v1/tasks"):
        assert (await client.get(path)).status_code == 401, path


# ── 2. The dashboard loads ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_dashboard_answers(client: AsyncClient, admin_user: User):
    """Done-definition #3. The widget board is per-user config plus several
    aggregate endpoints; a smoke test only asks whether they answer at all."""
    headers = auth_headers(admin_user)

    config = await client.get("/api/v1/dashboard/config", headers=headers)
    assert config.status_code == 200
    assert isinstance(config.json()["widgets"], list)

    for path in ("/api/v1/dashboard/cashflow", "/api/v1/dashboard/outstanding"):
        assert (await client.get(path, headers=headers)).status_code == 200, path

    # The bell hangs on no module at all (D151) — it has to load even for an
    # account with nothing switched on, so a smoke run must see it answer.
    bell = await client.get("/api/v1/notifications", headers=headers)
    assert bell.status_code == 200
    assert "items" in bell.json() or isinstance(bell.json(), dict)


# ── 3. A contact, and a bill for it ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_contact_to_invoice_to_pdf(client: AsyncClient, admin_user: User):
    """Done-definition #4 and #6, as one walk: the journey the operator does most.

    Deliberately end to end rather than three tests. The interesting failures in
    this chain are BETWEEN the steps — an invoice that cannot resolve its
    recipient renders a PDF with a blank bill-to and no endpoint returns an
    error.
    """
    headers = auth_headers(admin_user)

    person = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Smoke", "last_name": "Testcase",
        "primary_email": "smoke.testcase@example.com",
    })
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]

    found = await client.get("/api/v1/persons?search=Testcase", headers=headers)
    assert found.status_code == 200
    assert any(p["id"] == person_id for p in found.json()), "new contact not searchable"

    invoice = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-08-01",
        "line_items": [{"description": "Smoke test", "quantity": 1, "unit_price": 100}],
    })
    assert invoice.status_code == 201, invoice.text
    inv = invoice.json()
    assert inv["status"] == "draft"
    # The number carries the INVOICE date since D108, not today's — a smoke run
    # in September must still produce an August number for an August invoice.
    assert "20260801" in inv["invoice_number"], inv["invoice_number"]

    pdf = await client.get(f"/api/v1/invoices/{inv['id']}/pdf", headers=headers)
    assert pdf.status_code == 200, pdf.text
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content[:5] == b"%PDF-"
    assert len(pdf.content) > 1000, "a PDF this small rendered nothing"

    # Paid is DERIVED since D80 — recording the payment is what settles it, and
    # no endpoint sets the status. This is the assertion that would catch a
    # regression back to a settable status.
    sent = await client.put(f"/api/v1/invoices/{inv['id']}/status", headers=headers,
                            json={"status": "sent"})
    assert sent.status_code == 200, sent.text
    # Nested under the invoice, and `amount` is a STRING on purpose — D121's
    # parser exists because "76 420,35" pasted off a scan became 7 642 035.00.
    payment = await client.post(f"/api/v1/invoices/{inv['id']}/payments", headers=headers, json={
        "amount": str(inv["total_amount"]), "paid_on": "2026-08-01",
    })
    assert payment.status_code == 201, payment.text
    settled = await client.get(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert settled.json()["status"] == "paid", "payment did not derive a paid invoice"

    # And the contact shows its money back (the CRM ↔ Finance cross-link).
    linked = await client.get(f"/api/v1/persons/{person_id}/invoices", headers=headers)
    assert linked.status_code == 200
    assert any(i["id"] == inv["id"] for i in linked.json())


# ── 4. A task ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_task_appears_and_completes(client: AsyncClient, admin_user: User):
    """Done-definition #8."""
    headers = auth_headers(admin_user)

    created = await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Smoke test task", "visibility": "company", "due_date": "2026-08-05",
    })
    assert created.status_code == 201, created.text
    task_id = created.json()["id"]

    listed = await client.get("/api/v1/tasks", headers=headers)
    assert any(t["id"] == task_id for t in listed.json())

    # In the calendar too — the aggregator is its own code path and has broken
    # independently of the task list before.
    cal = await client.get("/api/v1/calendar?start=2026-08-01&end=2026-08-31", headers=headers)
    assert cal.status_code == 200, cal.text

    # `completed_at`, not a `completed` flag: done is a TIMESTAMP here, the same
    # shape D80 gave `paid` and D135 gave the board's done lane. A boolean would
    # be a second place the truth could live.
    done = await client.put(f"/api/v1/tasks/{task_id}", headers=headers,
                            json={"completed_at": "2026-08-01T09:00:00"})
    assert done.status_code == 200, done.text
    assert done.json()["completed_at"] is not None


# ── 5. An employee, and their leave cycle ───────────────────────────────────

@pytest.mark.asyncio
async def test_employee_and_leave_cycle(client: AsyncClient, admin_user: User):
    """The 4b/4d engine, reached the way a person reaches it.

    The balance is the assertion worth making: it is COMPUTED on demand from the
    cycle that starts at the hire date, so a wrong answer here means the quota
    engine is broken even though every CRUD endpoint answered 200.
    """
    headers = auth_headers(admin_user)

    employee = await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Smoke", "last_name": "Employee",
        "employment_type": "permanent", "hire_date": "2024-03-01",
    })
    assert employee.status_code == 201, employee.text
    emp_id = employee.json()["id"]

    types = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert types.status_code == 200, types.text
    by_code = {t["code"]: t for t in types.json()}
    assert "annual" in by_code, "the BCEA seed produced no annual leave type"

    balance = await client.get(
        f"/api/v1/leave/employees/{emp_id}/balance?as_of=2026-08-01", headers=headers
    )
    assert balance.status_code == 200, balance.text
    annual = next((b for b in balance.json()["items"] if b["code"] == "annual"), None)
    assert annual is not None, "no annual balance computed"
    # 21 working days from day one (D5): the full entitlement, not an accrual.
    assert float(annual["entitled_days"]) >= 21

    # 17–18 August, not the 10th–11th, and the reason is a finding worth keeping:
    # the first draft of this test used 10–11 August and got a debit of ONE day.
    # 9 August is Women's Day, in 2026 it falls on a Sunday, and BCEA §2(1) moves
    # the holiday to Monday the 10th — which the quota engine correctly refuses
    # to count as leave. The engine was right and the test was wrong. Any date
    # near a public holiday makes this assertion measure the calendar instead of
    # the debit.
    request = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp_id, "leave_type_id": by_code["annual"]["id"],
        "start_date": "2026-08-17", "end_date": "2026-08-18",
    })
    assert request.status_code == 201, request.text
    req_id = request.json()["id"]

    # Submit then decide — two steps, not a status field. That is the workflow's
    # own shape: submitting is what runs the peak-season and overlap checks, and
    # approving is what debits the balance. Setting a status directly would skip
    # both and still look green.
    submitted = await client.post(f"/api/v1/leave/requests/{req_id}/submit", headers=headers)
    assert submitted.status_code == 200, submitted.text
    approved = await client.post(f"/api/v1/leave/requests/{req_id}/decide", headers=headers,
                                 json={"decision": "approve"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    after = await client.get(
        f"/api/v1/leave/employees/{emp_id}/balance?as_of=2026-08-01", headers=headers
    )
    annual_after = next(b for b in after.json()["items"] if b["code"] == "annual")
    assert float(annual_after["used_days"]) >= 2, "approval did not debit the balance"


# ── 6. A sale over the counter ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sale_and_receipt(client: AsyncClient, fern42_user: User):
    """Session 16, on Fern42 because the till follows the ACTIVE company (D83).

    The receipt PDF assertion is the page GEOMETRY, not just that bytes came
    back: Session 16-B found that `size: 80mm auto` is invalid CSS, WeasyPrint
    discarded it silently, and every receipt printed A4 until the operator fed one to
    a real roll printer.
    """
    headers = auth_headers(fern42_user)

    product = await client.post("/api/v1/pos/products", headers=headers, json={
        "name": "Smoke Lager", "price": "35.00", "category": "Beverages",
    })
    assert product.status_code == 201, product.text

    sale = await client.post("/api/v1/pos/sales", headers=headers, json={
        "lines": [{"product_id": product.json()["id"], "quantity": "2"}],
    })
    assert sale.status_code == 201, sale.text
    body = sale.json()
    assert body["receipt_number"].startswith("RCP_F"), body["receipt_number"]
    assert float(body["total_amount"]) == 70.0
    # Snapshot, not a live lookup: the line carries what the guest was charged.
    assert float(body["lines"][0]["unit_price"]) == 35.0

    receipt = await client.get(f"/api/v1/pos/sales/{body['id']}/receipt", headers=headers)
    assert receipt.status_code == 200, receipt.text
    assert receipt.content[:5] == b"%PDF-"
    # Measured, not sniffed. 80mm = 226.77pt against A4's 595 — the gap is so
    # large that a loose tolerance still catches the regression, and reading the
    # MediaBox is the only check that would have. Searching the raw bytes for
    # "226" would not: PDF content streams are compressed.
    width = float(PdfReader(io.BytesIO(receipt.content)).pages[0].mediabox.width)
    assert abs(width - 80 / 25.4 * 72) < 5, f"receipt is {width}pt wide, not an 80mm roll"

    # Only a recorded sale is takings (services/sale_books.py), and nothing
    # records one by itself.
    await mark(client, headers, body["id"])

    # Day-end is `/journal` (its params are `from`/`to`, defaulting to today in
    # BUSINESS time since D114 — a sale at 23:30 belongs to the night it was
    # rung up, not to the UTC day after it).
    day_end = await client.get("/api/v1/pos/journal", headers=headers)
    assert day_end.status_code == 200, day_end.text
    counted = day_end.json()
    assert counted["sale_count"] >= 1, "the sale just made is missing from today's day-end"
    assert float(counted["total_gross"]) >= 70.0
    # The parts add up: gross = net + VAT. Fern42 is not VAT-registered, so the
    # VAT here is zero and the identity still has to hold.
    assert float(counted["total_net"]) + float(counted["total_vat"]) == float(counted["total_gross"])
