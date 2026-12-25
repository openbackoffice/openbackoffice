"""FB10 Teil 2a — booking a paid supplier invoice against a rental (IMP3), plus
the two schema changes that ride with it: `document_kind` at create time and the
honest attachment count.

The rule under test that is easy to lose in a refactor: whoever introduces a
link writes its delete path with it. There are TWO reachable doors out of a paid
invoice (`correct`, and the delete chain), and both must refuse while a ledger
entry points at the invoice — otherwise the rentals ROI keeps an amount whose
receipt no longer exists.
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from tests.test_properties import make_property
from tests.test_permissions import _make_restricted_user
from app.models.user import User


async def _paid_invoice(client: AsyncClient, headers: dict, amount: str = "500.00") -> dict:
    """A fully paid incoming invoice — the only kind that may be assigned."""
    inv = (await client.post(
        "/api/v1/incoming-invoices",
        headers=headers,
        json={
            "counterparty_name": "Meridian Interiors",
            "amount": amount,
            "issue_date": "2026-08-01",
            "due_date": "2026-08-15",
        },
    )).json()
    r = await client.put(
        f"/api/v1/incoming-invoices/{inv['id']}/status",
        headers=headers,
        json={"status": "approved"},
    )
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/payments",
        headers=headers,
        json={"amount": amount, "paid_on": "2026-08-10"},
    )
    assert r.status_code in (200, 201), r.text
    return (await client.get(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers)).json()


@pytest.mark.asyncio
async def test_assign_paid_invoice_shows_on_both_sides(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="Umber Works Cottage")
    inv = await _paid_invoice(client, headers, "41250.00")
    assert inv["payment_state"] == "paid"
    assert inv["rental_assignment"] is None

    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "investment", "category": "furnishing"},
    )
    assert r.status_code == 200, r.text
    assignment = r.json()["rental_assignment"]
    assert assignment["property_id"] == prop["id"]
    assert assignment["property_name"] == "Umber Works Cottage"
    assert assignment["entry_type"] == "investment"
    assert assignment["category"] == "furnishing"

    # The ledger carries the amount PAID and the date of the last payment, not
    # the invoice's own dates: what the property cost is what left the bank.
    ledger = (await client.get(
        f"/api/v1/properties/{prop['id']}/ledger", headers=headers
    )).json()
    assert len(ledger) == 1
    assert ledger[0]["incoming_invoice_id"] == inv["id"]
    assert ledger[0]["amount"] == "41250.00"
    assert ledger[0]["entry_date"] == "2026-08-10"
    # A deliberate human booking stays editable — is_auto would lock it against
    # the very corrections it may need.
    assert ledger[0]["is_auto"] is False

    # And it reaches the figure the whole feature exists for.
    roi = (await client.get(f"/api/v1/properties/{prop['id']}/roi", headers=headers)).json()
    assert roi["total_investment"] == "41250.00"


@pytest.mark.asyncio
async def test_unpaid_invoice_cannot_be_assigned(client: AsyncClient, admin_user: User):
    """An unpaid bill is an intention; the ledger records money that moved."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = (await client.post(
        "/api/v1/incoming-invoices",
        headers=headers,
        json={
            "counterparty_name": "Not paid yet",
            "amount": "100.00",
            "issue_date": "2026-08-01",
            "due_date": "2026-08-15",
        },
    )).json()
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "expense", "category": "maintenance"},
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_partially_paid_is_not_enough(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = (await client.post(
        "/api/v1/incoming-invoices",
        headers=headers,
        json={
            "counterparty_name": "Half paid",
            "amount": "1000.00",
            "issue_date": "2026-08-01",
            "due_date": "2026-08-15",
        },
    )).json()
    await client.put(
        f"/api/v1/incoming-invoices/{inv['id']}/status", headers=headers,
        json={"status": "approved"},
    )
    await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/payments", headers=headers,
        json={"amount": "400.00", "paid_on": "2026-08-10"},
    )
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "expense", "category": "repair"},
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_one_property_per_invoice(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    first = await make_property(client, headers, name="First")
    second = await make_property(client, headers, name="Second")
    inv = await _paid_invoice(client, headers)
    body = {"entry_type": "expense", "category": "maintenance"}

    ok = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers, json={"property_id": first["id"], **body},
    )
    assert ok.status_code == 200
    again = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers, json={"property_id": second["id"], **body},
    )
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_income_is_refused_and_categories_are_checked(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = await _paid_invoice(client, headers)

    # A supplier bill is not income, even though income is a valid ledger type.
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "income", "category": "direct"},
    )
    assert r.status_code == 422

    # furnishing exists under investment, not under expense.
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "expense", "category": "furnishing"},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_both_delete_doors_refuse_while_assigned(client: AsyncClient, admin_user: User):
    """`correct` and the delete chain must answer the same way — this is the
    test that fails if a later refactor adds the guard to only one of them."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = await _paid_invoice(client, headers)
    await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "investment", "category": "renovation"},
    )

    # Door 1: correct (removes payments, back to draft).
    r = await client.post(f"/api/v1/incoming-invoices/{inv['id']}/correct", headers=headers)
    assert r.status_code == 409
    assert "rental" in r.json()["detail"].lower()

    # Door 2: the click chain — remove the payment, walk back to draft, delete.
    payments = (await client.get(
        f"/api/v1/incoming-invoices/{inv['id']}/payments", headers=headers
    )).json()["payments"]
    for p in payments:
        await client.delete(f"/api/v1/payments/{p['id']}", headers=headers)
    await client.put(
        f"/api/v1/incoming-invoices/{inv['id']}/status", headers=headers,
        json={"status": "draft"},
    )
    r = await client.delete(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers)
    assert r.status_code == 409
    assert "rental" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_removing_the_ledger_entry_frees_the_invoice(client: AsyncClient, admin_user: User):
    """Undo is deleting the ledger entry — no separate un-assign route. That
    frees the partial unique index and brings the button back."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = await _paid_invoice(client, headers)
    assigned = (await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=headers,
        json={"property_id": prop["id"], "entry_type": "expense", "category": "insurance"},
    )).json()
    entry_id = assigned["rental_assignment"]["entry_id"]

    r = await client.delete(f"/api/v1/properties/ledger/{entry_id}", headers=headers)
    assert r.status_code == 204

    after = (await client.get(f"/api/v1/incoming-invoices/{inv['id']}", headers=headers)).json()
    assert after["rental_assignment"] is None
    # And the door out of the invoice is open again.
    r = await client.post(f"/api/v1/incoming-invoices/{inv['id']}/correct", headers=headers)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_assigning_needs_rentals_write_not_just_finance(
    client: AsyncClient, admin_user: User, tenants
):
    """The aggregation-surface rule (Session 12): the entry lands in Rentals, so
    Finance access alone must not be the key to it.

    Rentals is granted at VIEW level on purpose — then the 403 can only come
    from the write level, not from the module being missing altogether."""
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers)
    inv = await _paid_invoice(client, headers)

    umber, _ = tenants
    _, restricted = await _make_restricted_user(
        client, headers, umber.id, "fb10-finance-only@example.com",
        modules={"finance": "manage", "rentals": "view"},
    )

    r = await client.post(
        f"/api/v1/incoming-invoices/{inv['id']}/assign-rental",
        headers=restricted,
        json={"property_id": prop["id"], "entry_type": "expense", "category": "other"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_document_kind_at_create_time_only(client: AsyncClient, admin_user: User):
    """The OneDrive scan path saves through the ordinary create route, so the
    label has to be settable there — and nowhere else."""
    headers = auth_headers(admin_user)
    payload = {
        "counterparty_name": "Quoting Supplier",
        "amount": "100.00",
        "issue_date": "2026-08-01",
        "due_date": "2026-08-15",
    }

    default = (await client.post(
        "/api/v1/incoming-invoices", headers=headers, json=payload
    )).json()
    assert default["document_kind"] == "invoice"

    quote = (await client.post(
        "/api/v1/incoming-invoices", headers=headers,
        json={**payload, "document_kind": "quotation"},
    )).json()
    assert quote["document_kind"] == "quotation"

    # Unknown kinds are rejected rather than stored.
    bad = await client.post(
        "/api/v1/incoming-invoices", headers=headers,
        json={**payload, "document_kind": "receipt"},
    )
    assert bad.status_code == 422

    # And the edit form still may not send it back (extra="forbid").
    resend = await client.put(
        f"/api/v1/incoming-invoices/{quote['id']}", headers=headers,
        json={**payload, "document_kind": "quotation"},
    )
    assert resend.status_code == 422
