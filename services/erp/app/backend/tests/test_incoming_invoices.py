"""Tests for Incoming-Invoices: CRUD, draft-only editing, status transitions,
CRM cross-linking sub-routes, and tenant isolation."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


FULL_PAYLOAD = {
    "counterparty_name": "Full Supplier (Pty) Ltd",
    "counterparty_bank_name": "Example Bank",
    "counterparty_account_number": "10098765432",
    "counterparty_branch_code": "000101",
    "counterparty_swift_bic": "EXAMZAJJ",
    "counterparty_reference_to_use": "FARM-ACC-42",
    "amount": "1999.99",
    "currency": "ZAR",
    "issue_date": "2026-07-01",
    "due_date": "2026-07-31",
    "line_items": [
        {"description": "Water delivery", "amount": "1500.00"},
        {"description": "Callout fee", "amount": "499.99"},
    ],
    "external_ref": "https://onedrive.live.com/original.pdf",
}


async def _create(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "counterparty_name": "Minimal Supplier",
        "amount": "100.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-15",
        **overrides,
    }
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ── CRUD ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/incoming-invoices")).status_code == 401
    assert (await client.post("/api/v1/incoming-invoices", json={})).status_code == 401


@pytest.mark.asyncio
async def test_create_minimal_defaults(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    data = await _create(client, headers)
    assert data["status"] == "draft"
    assert data["currency"] == "ZAR"
    assert data["line_items"] == []
    assert data["external_ref"] is None
    assert data["counterparty_company_id"] is None
    assert data["counterparty_person_id"] is None


@pytest.mark.asyncio
async def test_create_full_and_get(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json=FULL_PAYLOAD)
    assert r.status_code == 201, r.text
    created = r.json()

    fetched = (await client.get(f"/api/v1/incoming-invoices/{created['id']}", headers=headers)).json()
    assert fetched["counterparty_name"] == "Full Supplier (Pty) Ltd"
    assert fetched["counterparty_swift_bic"] == "EXAMZAJJ"
    assert fetched["amount"] == "1999.99"
    assert len(fetched["line_items"]) == 2
    assert fetched["line_items"][0]["description"] == "Water delivery"
    assert fetched["external_ref"] == "https://onedrive.live.com/original.pdf"


@pytest.mark.asyncio
async def test_unknown_field_rejected(client: AsyncClient, admin_user: User):
    """extra='forbid' — a typo'd/unsupported field must 422, not be silently dropped."""
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "X", "amount": "1.00",
        "issue_date": "2026-07-01", "due_date": "2026-07-02",
        "attachment_path": "/tmp/evil.pdf",
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_list_with_status_filter(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    draft = await _create(client, headers, counterparty_name="Filter Draft Co")
    approved = await _create(client, headers, counterparty_name="Filter Approved Co")
    await client.put(f"/api/v1/incoming-invoices/{approved['id']}/status",
                     headers=headers, json={"status": "approved"})

    drafts = (await client.get("/api/v1/incoming-invoices?status=draft", headers=headers)).json()
    ids = {i["id"] for i in drafts}
    assert draft["id"] in ids and approved["id"] not in ids


@pytest.mark.asyncio
async def test_update_draft_only(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    inv = await _create(client, headers, counterparty_name="Editable Co")

    upd = await client.put(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers, json={
        "counterparty_name": "Edited Co",
        "amount": "222.22",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-20",
    })
    assert upd.status_code == 200
    assert upd.json()["counterparty_name"] == "Edited Co"
    assert upd.json()["amount"] == "222.22"

    # approve, then editing must be blocked
    await client.put(f"/api/v1/incoming-invoices/{inv['id']}/status",
                     headers=headers, json={"status": "approved"})
    blocked = await client.put(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers, json={
        "counterparty_name": "Should Fail",
        "amount": "1.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-20",
    })
    assert blocked.status_code == 409


# ── Status transitions ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_status_transitions_happy_path_and_reversals(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    inv = await _create(client, headers, counterparty_name="Transition Co")
    url = f"/api/v1/incoming-invoices/{inv['id']}/status"

    payments_url = f"/api/v1/incoming-invoices/{inv['id']}/payments"

    # Since D80 "paid" is never set, it is summed. The refusal says where to go.
    r = await client.put(url, headers=headers, json={"status": "paid"})
    assert r.status_code == 400
    assert "Record a payment" in r.json()["detail"]

    # The review step the old draft -> paid ban protected is still enforced,
    # now on the payment instead of on the status.
    early = await client.post(payments_url, headers=headers, json={
        "amount": "100.00", "paid_on": "2026-07-10",
    })
    assert early.status_code == 409
    assert "Approve" in early.json()["detail"]

    assert (await client.put(url, headers=headers, json={"status": "approved"})).json()["status"] == "approved"

    # Part of it: still approved on the workflow axis, partially paid on the money axis.
    part = await client.post(payments_url, headers=headers, json={
        "amount": "40.00", "paid_on": "2026-07-12", "note": "deposit",
    })
    assert part.status_code == 201, part.text
    assert part.json()["payment_state"] == "partially_paid"
    assert part.json()["amount_outstanding"] == "60.00"
    body = (await client.get(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers)).json()
    assert body["status"] == "approved"
    assert body["payment_state"] == "partially_paid"

    # The rest settles it, without anybody touching the status column.
    rest = await client.post(payments_url, headers=headers, json={
        "amount": "60.00", "paid_on": "2026-07-20",
    })
    assert rest.json()["payment_state"] == "paid"
    assert (await client.get(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers)).json()["status"] == "paid"

    # Back to draft is blocked while the money stands.
    assert (await client.put(url, headers=headers, json={"status": "draft"})).status_code == 409

    # invalid status value
    bad = await client.put(url, headers=headers, json={"status": "cancelled"})
    assert bad.status_code == 400


# ── CRM cross-linking ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_crm_cross_linking(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    company = (await client.post("/api/v1/companies", headers=headers,
                                 json={"name": "Linked Supplier Ltd"})).json()
    person = (await client.post("/api/v1/persons", headers=headers,
                                json={"first_name": "Pavel", "last_name": "Supplier"})).json()

    inv_c = await _create(client, headers, counterparty_name="Linked Supplier Ltd",
                          counterparty_company_id=company["id"])
    inv_p = await _create(client, headers, counterparty_name="Pavel Supplier",
                          counterparty_person_id=person["id"])

    by_company = (await client.get(f"/api/v1/companies/{company['id']}/incoming-invoices",
                                   headers=headers)).json()
    assert [i["id"] for i in by_company] == [inv_c["id"]]

    by_person = (await client.get(f"/api/v1/persons/{person['id']}/incoming-invoices",
                                  headers=headers)).json()
    assert [i["id"] for i in by_person] == [inv_p["id"]]


@pytest.mark.asyncio
async def test_counterparty_link_cross_tenant_allowed(client: AsyncClient, admin_user: User, fern42_user: User):
    """CRM contacts are cross-tenant (decision 2026-07-10, Optimierungsrunde CRM):
    a Fern42 incoming invoice may link an Umber-badged contact. The invoice itself
    stays tenant-bound. A nonexistent counterparty still 404s."""
    umber_headers = auth_headers(admin_user)
    farm_headers = auth_headers(fern42_user)
    umber_company = (await client.post("/api/v1/companies", headers=umber_headers,
                                       json={"name": "Umber Badged Co"})).json()

    r = await client.post("/api/v1/incoming-invoices", headers=farm_headers, json={
        "counterparty_name": "Umber Badged Co",
        "counterparty_company_id": umber_company["id"],
        "amount": "5.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-02",
    })
    assert r.status_code == 201
    assert r.json()["tenant_id"] == fern42_user.default_tenant_id

    r = await client.post("/api/v1/incoming-invoices", headers=farm_headers, json={
        "counterparty_name": "Ghost Co",
        "counterparty_company_id": 999999,
        "amount": "5.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-02",
    })
    assert r.status_code == 404


# ── Tenant isolation ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_tenant_isolation(client: AsyncClient, admin_user: User, fern42_user: User):
    umber_headers = auth_headers(admin_user)
    farm_headers = auth_headers(fern42_user)

    umber_inv = await _create(client, umber_headers, counterparty_name="Umber Isolated Supplier")

    # Not in fern42's DEFAULT list; ?tenant=all shows it (decision 2026-07-13)
    farm_list = (await client.get("/api/v1/incoming-invoices", headers=farm_headers)).json()
    assert not any(i["id"] == umber_inv["id"] for i in farm_list)
    all_list = (await client.get("/api/v1/incoming-invoices", params={"tenant": "all"},
                                 headers=farm_headers)).json()
    assert any(i["id"] == umber_inv["id"] for i in all_list)

    # By-id access is existence-check only since the Incoming+Bank round
    # (2026-07-13, same semantics as outgoing invoices, E4): GET, PUT and
    # status transitions all work regardless of the caller's active tenant.
    assert (await client.get(f"/api/v1/incoming-invoices/{umber_inv['id']}",
                             headers=farm_headers)).status_code == 200
    upd = await client.put(f"/api/v1/incoming-invoices/{umber_inv['id']}", headers=farm_headers, json={
        "counterparty_name": "Umber Isolated Supplier",
        "amount": "100.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-15",
    })
    assert upd.status_code == 200
    r = await client.put(f"/api/v1/incoming-invoices/{umber_inv['id']}/status",
                         headers=farm_headers, json={"status": "approved"})
    assert r.status_code == 200
    # tenant binding of the document itself is unchanged
    assert r.json()["tenant_id"] == admin_user.default_tenant_id


@pytest.mark.asyncio
async def test_create_with_explicit_tenant(client: AsyncClient, admin_user: User, fern42_user: User):
    """Billed tenant is choosable at create time (mirrors InvoiceCreate, 2026-07-13):
    an Umber user can record a Fern42 incoming invoice. Unknown tenant → 404,
    and tenant_id is not accepted on update (fixed after create)."""
    headers = auth_headers(admin_user)
    inv = await _create(client, headers, counterparty_name="Farm Billed Supplier",
                        tenant_id=fern42_user.default_tenant_id)
    assert inv["tenant_id"] == fern42_user.default_tenant_id

    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "X", "amount": "1.00",
        "issue_date": "2026-07-01", "due_date": "2026-07-02",
        "tenant_id": 999999,
    })
    assert r.status_code == 404

    blocked = await client.put(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers, json={
        "counterparty_name": "Farm Billed Supplier",
        "amount": "100.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-15",
        "tenant_id": admin_user.default_tenant_id,
    })
    assert blocked.status_code == 422  # extra='forbid' on IncomingInvoiceUpdate


@pytest.mark.asyncio
async def test_archived_counterparty_blocked(client: AsyncClient, admin_user: User):
    """Deactivated contacts can't be linked to new incoming invoices (mirrors the
    outgoing archived-recipient rule, 2026-07-13) — reactivate first."""
    headers = auth_headers(admin_user)
    company = (await client.post("/api/v1/companies", headers=headers,
                                 json={"name": "Archived Supplier Ltd"})).json()
    archived = await client.put(f"/api/v1/companies/{company['id']}", headers=headers,
                                json={"status": "archived"})
    assert archived.status_code == 200, archived.text

    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Archived Supplier Ltd",
        "counterparty_company_id": company["id"],
        "amount": "5.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-02",
    })
    assert r.status_code == 409


# ── Session 25: correcting a payment recorded by mistake (D123) ──────────────
#
# the operator, 2026-07-30: "aus Versehen als bezahlt markierte Rechnungen auch
# korrigierbar machen, wie bei den outgoing". The door existed but nobody could
# find it — a fully paid incoming invoice showed no header action at all,
# because "paid" is not a key in the transition map, and the only way back was
# the per-row Remove inside the Payments card.


async def _approved_and_paid(client: AsyncClient, headers: dict, amount: str = "400.00") -> dict:
    doc = await _create(client, headers, amount=amount)
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status",
                     headers=headers, json={"status": "approved"})
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                          json={"amount": amount, "paid_on": "2026-07-20"})
    assert r.status_code == 201, r.text
    return doc


@pytest.mark.asyncio
async def test_correct_removes_the_payment_and_reopens_the_draft(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    doc = await _approved_and_paid(client, headers)

    paid = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert paid["status"] == "paid"
    assert paid["payment_state"] == "paid"

    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/correct", headers=headers)
    assert r.status_code == 200, r.text
    corrected = r.json()
    assert corrected["status"] == "draft"
    assert corrected["payment_state"] == "unpaid"
    assert corrected["amount_paid"] == "0.00"

    # Gone, not reversed: a payment that never happened should leave nothing.
    payments = (await client.get(
        f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers
    )).json()
    assert payments["payments"] == []

    # And it is editable again, which was the whole point.
    edit = await client.put(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers, json={
        "counterparty_name": "Corrected Supplier",
        "amount": "400.00", "issue_date": "2026-07-01", "due_date": "2026-07-15",
    })
    assert edit.status_code == 200, edit.text


@pytest.mark.asyncio
async def test_correct_also_works_on_a_part_payment(client: AsyncClient, admin_user: User):
    """A part payment against the wrong document is the same mistake, so the
    door is not reserved for fully settled invoices."""
    headers = auth_headers(admin_user)
    doc = await _create(client, headers, amount="1000.00")
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status",
                     headers=headers, json={"status": "approved"})
    await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=headers,
                      json={"amount": "250.00", "paid_on": "2026-07-20"})

    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/correct", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["payment_state"] == "unpaid"
    assert r.json()["status"] == "draft"


@pytest.mark.asyncio
async def test_correct_refuses_when_there_is_nothing_to_correct(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    doc = await _create(client, headers)
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/correct", headers=headers)
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_correct_respects_the_company_axis(client: AsyncClient, admin_user: User, tenants):
    """404 rather than 403, like every other by-id read in Finance: a user who
    may not see the company must not learn the invoice exists."""
    from tests.conftest import create_user_via_api
    from app.models.user import User as UserModel

    admin_headers = auth_headers(admin_user)
    umber, fern42 = tenants
    doc = await _create(client, admin_headers, tenant_id=fern42.id, amount="50.00")
    await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status",
                     headers=admin_headers, json={"status": "approved"})
    await client.post(f"/api/v1/incoming-invoices/{doc['id']}/payments", headers=admin_headers,
                      json={"amount": "50.00", "paid_on": "2026-07-20"})

    other = await create_user_via_api(
        client, admin_headers, umber.id, "correct_umber_only@example.com",
        tenant_ids=[umber.id],
    )
    headers = auth_headers(UserModel(id=other["id"], email=other["email"], name=other["name"],
                                     role="user", password_hash="x"))
    r = await client.post(f"/api/v1/incoming-invoices/{doc['id']}/correct", headers=headers)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_needs_review_defaults_off_and_clears_on_edit_and_approve(
    client: AsyncClient, admin_user: User, session_factory
):
    """The flag means "nobody has checked this". Editing and approving are both
    somebody checking it, so neither should need a separate button."""
    from app.models.incoming_invoice import IncomingInvoice

    headers = auth_headers(admin_user)
    doc = await _create(client, headers)
    assert doc["needs_review"] is False

    async with session_factory() as s:
        row = await s.get(IncomingInvoice, doc["id"])
        row.needs_review = True
        row.review_reason = "total could not be read"
        s.add(row)
        await s.commit()

    fetched = (await client.get(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers)).json()
    assert fetched["needs_review"] is True
    assert fetched["review_reason"] == "total could not be read"

    edited = await client.put(f"/api/v1/incoming-invoices/{doc['id']}", headers=headers, json={
        "counterparty_name": "Checked Supplier",
        "amount": "100.00", "issue_date": "2026-07-01", "due_date": "2026-07-15",
    })
    assert edited.status_code == 200
    assert edited.json()["needs_review"] is False
    assert edited.json()["review_reason"] is None

    async with session_factory() as s:
        row = await s.get(IncomingInvoice, doc["id"])
        row.needs_review = True
        s.add(row)
        await s.commit()
    approved = await client.put(f"/api/v1/incoming-invoices/{doc['id']}/status",
                                headers=headers, json={"status": "approved"})
    assert approved.status_code == 200
    assert approved.json()["needs_review"] is False


@pytest.mark.asyncio
async def test_needs_review_filter(client: AsyncClient, admin_user: User, session_factory):
    from app.models.incoming_invoice import IncomingInvoice

    headers = auth_headers(admin_user)
    doc = await _create(client, headers, counterparty_name="Flagged Supplier")
    async with session_factory() as s:
        row = await s.get(IncomingInvoice, doc["id"])
        row.needs_review = True
        s.add(row)
        await s.commit()

    flagged = (await client.get(
        "/api/v1/incoming-invoices?tenant=all&needs_review=true", headers=headers
    )).json()
    assert doc["id"] in [i["id"] for i in flagged]
    assert all(i["needs_review"] for i in flagged)

    clean = (await client.get(
        "/api/v1/incoming-invoices?tenant=all&needs_review=false", headers=headers
    )).json()
    assert doc["id"] not in [i["id"] for i in clean]
