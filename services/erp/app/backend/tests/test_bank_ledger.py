"""Tests for the Bank-Ledger: CSV parsing edge cases, import (dry-run + commit),
amount-based auto-match suggestions, match/categorize state changes, multi-payment
CSV export, and tenant isolation.

Match tests run against the fern42 tenant (no VAT) so invoice totals equal the raw
line-item amounts — with distinctive amounts to stay independent from invoices other
test files create in the shared session-scoped test DB.
"""
import itertools
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User

# One issue date per outgoing invoice these tests create: invoice numbers have
# 100 slots per company and date, and one shared date filled them (EX-1).
_ISSUE_DAY = itertools.count(1)
from app.services.bank_csv import parse_bank_csv


# ── CSV parser unit tests (no DB) ─────────────────────────────────

def test_parse_plain_utf8():
    raw = b"Date,Description,Amount,Reference,Balance\n2026-07-01,Diesel Depot,-500.00,INV123,12000.50\n"
    rows = parse_bank_csv(raw)
    assert len(rows) == 1
    r = rows[0]
    assert r.error is None
    assert r.date.isoformat() == "2026-07-01"
    assert r.counterparty == "Diesel Depot"
    assert r.memo == "INV123"
    assert r.amount == Decimal("-500.00")
    assert r.balance_after == Decimal("12000.50")


def test_parse_utf8_bom_is_stripped():
    raw = "﻿Date,Description,Amount\n2026-07-01,Payment,100.00\n".encode("utf-8")
    rows = parse_bank_csv(raw)
    assert len(rows) == 1
    assert rows[0].error is None
    # Without BOM handling the first header would be "﻿date" and date parsing would fail
    assert rows[0].date is not None


def test_parse_latin1_fallback():
    # "Müller" encoded as Latin-1 is invalid UTF-8 → must fall back without raising
    raw = "Date,Description,Amount\n2026-07-01,Müller Transport,-250.00\n".encode("latin-1")
    rows = parse_bank_csv(raw)
    assert len(rows) == 1
    assert rows[0].error is None
    assert rows[0].counterparty == "Müller Transport"


def test_parse_skips_blank_lines():
    raw = b"Date,Description,Amount\n2026-07-01,A,1.00\n,,\n\n2026-07-02,B,2.00\n"
    rows = parse_bank_csv(raw)
    assert len(rows) == 2
    assert [r.counterparty for r in rows] == ["A", "B"]


def test_parse_comma_in_quoted_description():
    raw = b'Date,Description,Amount\n2026-07-01,"Underwood, Pavel - water",-300.00\n'
    rows = parse_bank_csv(raw)
    assert len(rows) == 1
    assert rows[0].error is None
    assert rows[0].counterparty == "Underwood, Pavel - water"


def test_parse_alternative_date_formats_and_currency_symbols():
    raw = b"Date,Description,Amount\n01/07/2026,Rent,R 1 500.00\n"
    rows = parse_bank_csv(raw)
    assert rows[0].error is None
    assert rows[0].date.isoformat() == "2026-07-01"  # dd/mm/yyyy
    assert rows[0].amount == Decimal("1500.00")


def test_parse_thousands_separator():
    raw = b"Date,Description,Amount\n2026-07-01,Big Payment,\"12,345.67\"\n"
    rows = parse_bank_csv(raw)
    assert rows[0].error is None
    assert rows[0].amount == Decimal("12345.67")


def test_parse_marks_malformed_rows_with_error():
    raw = (
        b"Date,Description,Amount\n"
        b"not-a-date,Broken Date,1.00\n"
        b"2026-07-01,Broken Amount,abc\n"
        b"2026-07-01,,5.00\n"
        b"2026-07-01,Fine,10.00\n"
    )
    rows = parse_bank_csv(raw)
    assert len(rows) == 4
    assert rows[0].error == "Could not parse date"
    assert rows[1].error == "Could not parse amount"
    assert rows[2].error == "Missing description"
    assert rows[3].error is None


# ── Import API ────────────────────────────────────────────────────

def _csv_file(content: str):
    return {"file": ("statement.csv", content.encode("utf-8"), "text/csv")}


@pytest.mark.asyncio
async def test_import_requires_auth(client: AsyncClient):
    r = await client.post("/api/v1/bank/import", files=_csv_file("Date,Description,Amount\n"))
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_import_dry_run_previews_without_persisting(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    csv_text = (
        "Date,Description,Amount,Reference,Balance\n"
        "2026-07-01,Preview Row,-42.42,REF1,1000.00\n"
        "bad-date,Broken Row,1.00,,\n"
    )
    r = await client.post(
        "/api/v1/bank/import?dry_run=true",
        headers=headers, files=_csv_file(csv_text), data={"bank_account": "SB Preview"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["valid_count"] == 1
    assert data["error_count"] == 1
    assert data["rows"][0]["counterparty"] == "Preview Row"
    assert data["rows"][1]["error"] == "Could not parse date"

    # dry_run must not create transactions
    txns = (await client.get("/api/v1/bank/transactions", headers=headers)).json()
    assert not any(t["counterparty"] == "Preview Row" for t in txns)


@pytest.mark.asyncio
async def test_import_commit_persists_valid_rows_and_skips_broken(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    csv_text = (
        "Date,Description,Amount\n"
        "2026-07-02,Commit Row A,-11.11\n"
        "2026-07-03,Commit Row B,22.22\n"
        "nope,Broken,1.00\n"
    )
    r = await client.post(
        "/api/v1/bank/import",
        headers=headers, files=_csv_file(csv_text), data={"bank_account": "SB Commit"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["imported"] == 2
    assert data["skipped"] == 1
    assert data["batch_id"]

    txns = (await client.get("/api/v1/bank/transactions", headers=headers)).json()
    ours = [t for t in txns if t["import_batch_id"] == data["batch_id"]]
    assert len(ours) == 2
    assert all(t["status"] == "pending" for t in ours)
    assert all(t["bank_account"] == "SB Commit" for t in ours)


@pytest.mark.asyncio
async def test_import_empty_file_rejected(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.post(
        "/api/v1/bank/import",
        headers=headers, files={"file": ("empty.csv", b"", "text/csv")}, data={"bank_account": "X"},
    )
    assert r.status_code == 400


# ── Auto-match suggestions ────────────────────────────────────────

async def _import_txn(client: AsyncClient, headers: dict, amount: str, description: str) -> dict:
    """Import a single-row CSV and return the created transaction."""
    csv_text = f"Date,Description,Amount\n2026-07-05,{description},{amount}\n"
    r = await client.post(
        "/api/v1/bank/import",
        headers=headers, files=_csv_file(csv_text), data={"bank_account": "SB Match"},
    )
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]
    txns = (await client.get("/api/v1/bank/transactions", headers=headers)).json()
    return next(t for t in txns if t["import_batch_id"] == batch_id)


async def _make_sent_invoice(client: AsyncClient, headers: dict, unit_price: str) -> dict:
    p = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Bank", "last_name": "Match"})
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": p.json()["id"],
        "issue_date": f"2026-06-{next(_ISSUE_DAY):02d}",
        "line_items": [{"description": "Match target", "quantity": 1, "unit_price": unit_price}],
    })
    assert r.status_code == 201, r.text
    inv = r.json()
    sent = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    return sent.json()


@pytest.mark.asyncio
async def test_positive_amount_suggests_matching_open_outgoing_invoice(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    inv = await _make_sent_invoice(client, headers, "1234.56")  # fern42: no VAT, total == 1234.56

    txn = await _import_txn(client, headers, "1234.56", "Incoming payment")
    matches = txn["suggested_matches"]
    assert len(matches) == 1
    assert matches[0]["type"] == "invoice"
    assert matches[0]["id"] == inv["id"]
    assert matches[0]["label"] == inv["invoice_number"]


@pytest.mark.asyncio
async def test_multiple_candidates_all_returned(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    inv1 = await _make_sent_invoice(client, headers, "555.55")
    inv2 = await _make_sent_invoice(client, headers, "555.55")

    txn = await _import_txn(client, headers, "555.55", "Ambiguous payment")
    ids = {m["id"] for m in txn["suggested_matches"]}
    assert {inv1["id"], inv2["id"]} <= ids
    assert len(txn["suggested_matches"]) >= 2


@pytest.mark.asyncio
async def test_negative_amount_suggests_matching_incoming_invoice(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Diesel Supplier XYZ",
        "amount": "777.77",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
    })
    assert r.status_code == 201, r.text
    incoming = r.json()

    txn = await _import_txn(client, headers, "-777.77", "Diesel payment out")
    matches = txn["suggested_matches"]
    assert len(matches) == 1
    assert matches[0]["type"] == "incoming_invoice"
    assert matches[0]["id"] == incoming["id"]
    assert matches[0]["label"] == "Diesel Supplier XYZ"


@pytest.mark.asyncio
async def test_no_amount_match_yields_empty_suggestions(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    txn = await _import_txn(client, headers, "-99.13", "Nothing matches this")
    assert txn["suggested_matches"] == []
    assert txn["status"] == "pending"


# ── Fuzzy-name auto-match (Runde 3, Frage C, 2026-07-14) ──────────

async def _make_sent_invoice_to_company(client: AsyncClient, headers: dict, company_name: str, unit_price: str) -> dict:
    c = await client.post("/api/v1/companies", headers=headers, json={"name": company_name})
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_company_id": c.json()["id"],
        "issue_date": f"2026-06-{next(_ISSUE_DAY):02d}",
        "line_items": [{"description": "Match target", "quantity": 1, "unit_price": unit_price}],
    })
    assert r.status_code == 201, r.text
    sent = await client.post(f"/api/v1/invoices/{r.json()['id']}/send", headers=headers)
    return sent.json()


@pytest.mark.asyncio
async def test_fuzzy_name_matches_outgoing_without_exact_amount(client: AsyncClient, fern42_user: User):
    """A bank credit whose amount does NOT match, but whose counterparty text is
    close to the invoice recipient, is still suggested (matched_on == 'name')."""
    headers = auth_headers(fern42_user)
    inv = await _make_sent_invoice_to_company(client, headers, "Kingfisher Bushcamp (Pty) Ltd", "4242.42")

    # amount off by 2c, extra bank noise in the description
    txn = await _import_txn(client, headers, "4242.40", "KINGFISHER BUSHCAMP 998877 EFT")
    match = next((m for m in txn["suggested_matches"] if m["id"] == inv["id"] and m["type"] == "invoice"), None)
    assert match is not None, txn["suggested_matches"]
    assert match["matched_on"] == "name"
    assert match["name_score"] >= 0.6


@pytest.mark.asyncio
async def test_amount_plus_name_ranked_first(client: AsyncClient, fern42_user: User):
    """Two open invoices share the exact amount; the one whose recipient name also
    matches the bank text ranks first and is tagged 'amount+name'."""
    headers = auth_headers(fern42_user)
    named = await _make_sent_invoice_to_company(client, headers, "Baobab Trading Co", "3131.31")
    other = await _make_sent_invoice(client, headers, "3131.31")  # recipient "Bank Match"

    txn = await _import_txn(client, headers, "3131.31", "BAOBAB TRADING PTY LTD")
    matches = txn["suggested_matches"]
    ids = {m["id"] for m in matches}
    assert {named["id"], other["id"]} <= ids
    # the name+amount hit sorts ahead of the amount-only hit
    assert matches[0]["id"] == named["id"]
    assert matches[0]["matched_on"] == "amount+name"
    other_match = next(m for m in matches if m["id"] == other["id"])
    assert other_match["matched_on"] == "amount"


@pytest.mark.asyncio
async def test_fuzzy_name_matches_incoming(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Marula Diesel Supplies CC",
        "amount": "1919.19",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
    })
    incoming = r.json()

    txn = await _import_txn(client, headers, "-1919.00", "MARULA DIESEL SUPPLIES")  # amount off
    match = next((m for m in txn["suggested_matches"] if m["id"] == incoming["id"] and m["type"] == "incoming_invoice"), None)
    assert match is not None, txn["suggested_matches"]
    assert match["matched_on"] == "name"


# ── Match / categorize state changes ──────────────────────────────

@pytest.mark.asyncio
async def test_match_transaction_to_invoice(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    inv = await _make_sent_invoice(client, headers, "888.88")
    txn = await _import_txn(client, headers, "888.88", "Match me")

    r = await client.patch(
        f"/api/v1/bank/transactions/{txn['id']}/match",
        headers=headers, json={"invoice_id": inv["id"]},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "matched"
    assert data["matched_invoice_id"] == inv["id"]
    assert data["category"] is None
    assert data["suggested_matches"] == []  # only pending txns get suggestions


@pytest.mark.asyncio
async def test_match_requires_exactly_one_target(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    txn = await _import_txn(client, headers, "-1.23", "Bad match body")
    r = await client.patch(
        f"/api/v1/bank/transactions/{txn['id']}/match", headers=headers, json={},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_categorize_transaction(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    txn = await _import_txn(client, headers, "-45.00", "Diesel top-up")

    r = await client.patch(
        f"/api/v1/bank/transactions/{txn['id']}/categorize",
        headers=headers, json={"category": "Diesel"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "categorized"
    assert data["category"] == "Diesel"

    bad = await client.patch(
        f"/api/v1/bank/transactions/{txn['id']}/categorize",
        headers=headers, json={"category": "NotACategory"},
    )
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_categories_endpoint_returns_defaults(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/bank/categories", headers=auth_headers(admin_user))
    assert r.status_code == 200
    cats = r.json()
    assert "Payroll" in cats and "Diesel" in cats and "Other" in cats


# ── Tenant isolation ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_bank_transactions_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    farm_headers = auth_headers(fern42_user)
    umber_headers = auth_headers(admin_user)

    txn = await _import_txn(client, farm_headers, "-64.99", "Fern42 only txn")

    # Not in umber's list
    umber_txns = (await client.get("/api/v1/bank/transactions", headers=umber_headers)).json()
    assert not any(t["id"] == txn["id"] for t in umber_txns)

    # Cross-tenant PATCH → 404 (not 403), same anti-enumeration rule as CRM
    r = await client.patch(
        f"/api/v1/bank/transactions/{txn['id']}/categorize",
        headers=umber_headers, json={"category": "Other"},
    )
    assert r.status_code == 404


# ── Multi-payment CSV export ──────────────────────────────────────

async def _make_incoming(client: AsyncClient, headers: dict, name: str, amount: str, **extra) -> dict:
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": name,
        "amount": amount,
        "issue_date": "2026-07-01",
        "due_date": "2026-07-31",
        **extra,
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_export_blocked_until_approved(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    draft = await _make_incoming(client, headers, "Draft Supplier", "10.00")

    r = await client.post("/api/v1/bank/export-payments", headers=headers,
                          json={"incoming_invoice_ids": [draft["id"]]})
    assert r.status_code == 400
    assert "approved" in r.json()["detail"]


@pytest.mark.asyncio
async def test_export_payments_csv_format(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    inv = await _make_incoming(
        client, headers, "Scope Water, Solutions", "4500.50",
        counterparty_account_number="62012345678",
        counterparty_branch_code="000102",
        counterparty_reference_to_use="UMO-2026-07",
    )
    approved = await client.put(f"/api/v1/incoming-invoices/{inv['id']}/status",
                                headers=headers, json={"status": "approved"})
    assert approved.status_code == 200

    r = await client.post("/api/v1/bank/export-payments", headers=headers,
                          json={"incoming_invoice_ids": [inv["id"]]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]

    body = r.content
    assert body.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel/portal compatibility
    text = body.decode("utf-8-sig")
    lines = [line for line in text.splitlines() if line]
    assert lines[0] == "Beneficiary Name,Account Number,Branch Code,Amount,Reference"
    # Comma inside the beneficiary name must be quoted, not split into extra columns
    assert lines[1] == '"Scope Water, Solutions",62012345678,000102,4500.50,UMO-2026-07'


@pytest.mark.asyncio
async def test_export_rejects_cross_tenant_and_empty(client: AsyncClient, admin_user: User, fern42_user: User):
    farm_headers = auth_headers(fern42_user)
    umber_headers = auth_headers(admin_user)

    inv = await _make_incoming(client, farm_headers, "Isolation Supplier", "20.00")
    await client.put(f"/api/v1/incoming-invoices/{inv['id']}/status",
                     headers=farm_headers, json={"status": "approved"})

    r = await client.post("/api/v1/bank/export-payments", headers=umber_headers,
                          json={"incoming_invoice_ids": [inv["id"]]})
    assert r.status_code == 404

    empty = await client.post("/api/v1/bank/export-payments", headers=farm_headers,
                              json={"incoming_invoice_ids": []})
    assert empty.status_code == 400
