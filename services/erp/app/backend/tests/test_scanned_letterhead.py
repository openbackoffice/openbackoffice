"""The letterhead the scanner read, and where it ends up (D171, 2026-08-02).

the operator, 2026-08-01: "Beim erfassen einer rechnung über die scan-funktion kann
ich den crm-eintrag anlegen, aber es hat weder die adresse, noch die vat oder
registrierungsnummer abgefüllt, obwohl alle diese infos auf der rechnung waren."

Two separate causes behind one symptom, which is why there are two groups here:

  * The registration number was never READ. It is on every South African
    letterhead next to the VAT number and the CRM has had a column for it since
    Session 1, but it was not in the scanner's schema at all.
  * The rest was read and then DROPPED. It lived in React state on the detail
    page, so a reload lost it — and the automatic intake, which has no page,
    threw it away the instant the draft was written.
"""
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User
from app.services.document_scanner import parse_extraction


# ── The reading ──────────────────────────────────────────────────

def test_scanner_reads_the_registration_number():
    scanned = parse_extraction(
        '{"is_invoice": true, "counterparty_name": "Riverbend Hardware CC", '
        '"amount": 1234.56, "currency": "ZAR", "issue_date": "2026-07-01", '
        '"counterparty_address": "12 Main Rd, Riverbend, 9999", '
        '"counterparty_vat_number": "4000000001", '
        '"counterparty_registration_no": "2021/000000/07", '
        '"counterparty_email": "accounts@riverbendhardware.test", '
        '"counterparty_phone": "+27 21 555 0177"}'
    )
    assert scanned.counterparty_registration_no == "2021/000000/07"
    assert scanned.counterparty_vat_number == "4000000001"
    assert scanned.counterparty_address == "12 Main Rd, Riverbend, 9999"


def test_missing_registration_number_is_none_not_a_guess():
    """A letterhead without one is normal (sole traders have no registration).
    The field has to stay empty rather than borrow the VAT number."""
    scanned = parse_extraction(
        '{"is_invoice": true, "counterparty_name": "A Person Trading", '
        '"amount": 50, "counterparty_vat_number": "4000000001"}'
    )
    assert scanned.counterparty_registration_no is None


# ── The keeping ──────────────────────────────────────────────────

LETTERHEAD = {
    "counterparty_address": "12 Main Rd, Riverbend, 9999",
    "counterparty_vat_number": "4000000001",
    "counterparty_registration_no": "2021/000000/07",
    "counterparty_email": "accounts@riverbendhardware.test",
    "counterparty_phone": "+27 21 555 0177",
}


async def _create_invoice(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "counterparty_name": "Riverbend Hardware CC",
        "amount": "1234.56",
        "currency": "ZAR",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
        **LETTERHEAD,
        **overrides,
    }
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_letterhead_survives_the_round_trip(client: AsyncClient, admin_user: User):
    """The bug in one assertion: before this column set existed, reading the
    invoice back gave you nothing to prefill a contact with."""
    headers = auth_headers(admin_user)
    created = await _create_invoice(client, headers)
    fetched = (await client.get(
        f"/api/v1/incoming-invoices/{created['id']}", headers=headers
    )).json()
    for field, value in LETTERHEAD.items():
        assert fetched[field] == value, field


@pytest.mark.asyncio
async def test_fill_contact_fills_only_the_empty_fields(client: AsyncClient, admin_user: User):
    """Never overwrites: a field somebody typed is a decision, a blank is not."""
    headers = auth_headers(admin_user)
    company = (await client.post(
        "/api/v1/companies",
        headers=headers,
        # An address is already on file and must survive; everything else is blank.
        json={"name": "Riverbend Hardware CC", "primary_address": "The address we already had"},
    )).json()
    invoice = await _create_invoice(
        client, headers, counterparty_company_id=company["id"]
    )

    r = await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "primary_address" in body["skipped"]
    assert set(body["filled"]) == {"vat_number", "registration", "primary_email", "phone"}

    after = (await client.get(f"/api/v1/companies/{company['id']}", headers=headers)).json()
    assert after["primary_address"] == "The address we already had"
    assert after["vat_number"] == "4000000001"
    assert after["registration"] == "2021/000000/07"
    assert after["primary_email"] == "accounts@riverbendhardware.test"


@pytest.mark.asyncio
async def test_fill_contact_is_idempotent(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    company = (await client.post(
        "/api/v1/companies", headers=headers, json={"name": "Twice Filled Supplies"}
    )).json()
    invoice = await _create_invoice(
        client, headers, counterparty_company_id=company["id"]
    )
    first = (await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=headers
    )).json()
    second = (await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=headers
    )).json()
    assert first["filled"]
    assert second["filled"] == []
    assert set(second["skipped"]) == set(first["filled"])


@pytest.mark.asyncio
async def test_fill_contact_on_a_person_skips_the_company_only_fields(
    client: AsyncClient, admin_user: User
):
    """VAT and registration belong to an organisation. Offering them on a person
    would be modelling the document rather than the world."""
    headers = auth_headers(admin_user)
    person = (await client.post(
        "/api/v1/persons",
        headers=headers,
        json={"first_name": "Sole", "last_name": "Trader"},
    )).json()
    invoice = await _create_invoice(client, headers, counterparty_person_id=person["id"])

    r = await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=headers
    )
    assert r.status_code == 200, r.text
    assert set(r.json()["filled"]) == {"address", "primary_email", "phone"}

    after = (await client.get(f"/api/v1/persons/{person['id']}", headers=headers)).json()
    assert after["address"] == LETTERHEAD["counterparty_address"]


@pytest.mark.asyncio
async def test_fill_contact_without_a_link_is_a_409(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    invoice = await _create_invoice(client, headers)
    r = await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=headers
    )
    assert r.status_code == 409, r.text


@pytest.mark.asyncio
async def test_fill_contact_needs_contacts_manage(client: AsyncClient, admin_user: User, tenants):
    """It writes CRM data. A finance-only login must not reach the contact list
    through a finance document — Session 12's aggregation rule, applied to a
    write instead of a read."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    company = (await client.post(
        "/api/v1/companies", headers=headers, json={"name": "Gated Supplies CC"}
    )).json()
    invoice = await _create_invoice(client, headers, counterparty_company_id=company["id"])

    r = await client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "email": "finance.only@example.com",
            "name": "Finance Only",
            "password": "Correct-Horse-42",
            "default_tenant_id": umber.id,
            "tenant_ids": [umber.id],
            "modules": {"finance": "manage"},
        },
    )
    assert r.status_code == 201, r.text
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "finance.only@example.com", "password": "Correct-Horse-42"},
    )
    assert login.status_code == 200, login.text
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}

    r = await client.post(
        f"/api/v1/incoming-invoices/{invoice['id']}/fill-contact", headers=limited
    )
    assert r.status_code == 403, r.text
    # …and the contact really was not touched.
    after = (await client.get(f"/api/v1/companies/{company['id']}", headers=headers)).json()
    assert after["vat_number"] is None


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the TEST's own event loop (conftest pattern) —
    never the session-scoped one, and never `AsyncSessionLocal`, which in a test
    run points at the DEV database."""
    async with session_factory() as s:
        yield s


@pytest.mark.asyncio
async def test_automatic_intake_stores_the_letterhead(db, tenants):
    """The half that had no page to hold it. Exercised through the intake's own
    draft builder rather than the API, because that is where the fields were
    being dropped."""
    from datetime import date

    from app.models.document_intake import DocumentIntakeFolder
    from app.services import document_intake
    from app.services.document_scanner import ScannedInvoice

    umber, _ = tenants
    scanned = ScannedInvoice(
        counterparty_name="Mirrored Supplier CC",
        amount=Decimal("99.00"),
        currency="ZAR",
        issue_date=date(2026, 7, 5),
        due_date=date(2026, 8, 5),
        counterparty_address=LETTERHEAD["counterparty_address"],
        counterparty_vat_number=LETTERHEAD["counterparty_vat_number"],
        counterparty_registration_no=LETTERHEAD["counterparty_registration_no"],
        counterparty_email=LETTERHEAD["counterparty_email"],
        counterparty_phone=LETTERHEAD["counterparty_phone"],
    )
    folder = DocumentIntakeFolder(
        tenant_id=umber.id, remote_path="onedrive:test/letterhead", enabled=False
    )
    db.add(folder)
    await db.flush()
    invoice = await document_intake._create_draft(
        db, folder, scanned, "supplier.pdf", "supplier.pdf", date(2026, 7, 5)
    )
    assert invoice.counterparty_address == LETTERHEAD["counterparty_address"]
    assert invoice.counterparty_vat_number == LETTERHEAD["counterparty_vat_number"]
    assert invoice.counterparty_registration_no == LETTERHEAD["counterparty_registration_no"]
    assert invoice.counterparty_email == LETTERHEAD["counterparty_email"]
    assert invoice.counterparty_phone == LETTERHEAD["counterparty_phone"]
    # Never committed: the point is the mapping, and the folder row would
    # otherwise leak into the shared test database.
    await db.rollback()
