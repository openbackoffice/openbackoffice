"""EXP-1 — Record expense: the slip, the category, the sheet.

What is being pinned down here, in the order it matters:

  1. One POST records a PAID expense, with a payment that names who paid.
  2. A till slip never shows up in the creditors list (the operator’s condition).
  3. The photo goes to `03_Purchase_Receipts_Slips`, and this year's sheet goes
     to `<yyyy>/Expenses_<yyyy>.xlsx` as a REPLACE job.
  4. Companies cannot see or write each other's expenses.

The host half (rclone) is not here — it is `deploy/bf2-accounting-filing.sh`,
and the one thing the ERP can be wrong about is the job it writes.
"""
import io
import json
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.conftest import auth_headers, create_user_with_modules
from app.models.accounting_filing import AccountingFiling
from app.models.expense import DEFAULT_EXPENSE_CATEGORIES, ExpenseCategory
from app.models.incoming_invoice import IncomingInvoice
from app.models.payment import Payment
from app.models.user import User
from app.services import accounting_filing as af
from app.services import expenses as exp

UMBER_ROOT = "onedrive:Company Documents/Umber Works/Accounting"
FERN42_ROOT = "onedrive:Company Documents/Fern42 Pty Ltd/Accounting"

#: In the past, so `spent_on` passes the "not in the future" check whenever the
#: suite runs, and in a named year, so no test depends on today's.
SPENT_ON = "2026-03-05"
YEAR = 2026


@pytest_asyncio.fixture(autouse=True)
async def nothing_left_behind(fixture_session: AsyncSession):
    """Expenses, their payments, their filings and any added category.

    `sync()` re-publishes every queued filing whose job file is gone, so a row
    left here would reappear as a job in a later test's outbox — the same trap
    test_accounting_filing.py documents.
    """
    yield
    for model in (AccountingFiling, Payment, ExpenseCategory):
        for row in (await fixture_session.exec(select(model))).all():
            await fixture_session.delete(row)
    for row in (await fixture_session.exec(
        select(IncomingInvoice).where(IncomingInvoice.document_kind == exp.EXPENSE_KIND)
    )).all():
        await fixture_session.delete(row)
    await fixture_session.commit()


@pytest.fixture
def outbox(monkeypatch, tmp_path) -> Path:
    from app.core import config
    monkeypatch.setattr(config.settings, "accounting_outbox_path", str(tmp_path))
    return tmp_path


@pytest_asyncio.fixture
async def roots(fixture_session: AsyncSession, tenants):
    umber, fern42 = tenants
    for t, root in ((umber, UMBER_ROOT), (fern42, FERN42_ROOT)):
        t.settings = {**(t.settings or {}), af.ACCOUNTING_ROOT_SETTINGS_KEY: root}
        fixture_session.add(t)
    await fixture_session.commit()
    yield
    for t in (umber, fern42):
        t.settings = {
            k: v for k, v in (t.settings or {}).items() if k != af.ACCOUNTING_ROOT_SETTINGS_KEY
        }
        fixture_session.add(t)
    await fixture_session.commit()


def _jobs(outbox: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((outbox / "jobs").glob("*.json"))]


def _result(outbox: Path, filing_id: int, status: str = "filed", error: str | None = None) -> None:
    """Play the box: leave the result file the host script would leave.

    The next read of a filing takes it in (`sync()`), which is how a row gets
    to `filed` without rclone. Same helper as test_accounting_filing.py, and
    needed here since EXP-1c, where what happens AFTER a file has landed is
    the thing under test.
    """
    (outbox / "results").mkdir(exist_ok=True)
    (outbox / "results" / f"{filing_id}.json").write_text(
        json.dumps({"id": filing_id, "status": status, "error": error})
    )


async def _record(
    client: AsyncClient,
    headers: dict,
    *,
    amount: str = "249.90",
    paid_to: str = "Grocers Riverbend",
    category: str | None = "cleaning_supplies",
    paid_with: str = "company_card",
    person: str | None = None,
    spent_on: str = SPENT_ON,
    tenant_id: int | None = None,
    photo: bytes | None = None,
):
    data = {
        "amount": amount,
        "spent_on": spent_on,
        "paid_to": paid_to,
        "paid_with": paid_with,
    }
    if category is not None:
        data["category"] = category
    if person is not None:
        data["paid_by_person"] = person
    if tenant_id is not None:
        data["tenant_id"] = str(tenant_id)
    files = {"file": ("slip.jpg", photo, "image/jpeg")} if photo else None
    return await client.post("/api/v1/expenses", headers=headers, data=data, files=files)


# ── Categories ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_fixed_list_is_there_without_any_rows(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/expenses/categories", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    keys = [c["key"] for c in r.json()]
    assert keys[: len(DEFAULT_EXPENSE_CATEGORIES)] == [k for k, _ in DEFAULT_EXPENSE_CATEGORIES]
    assert all(c["custom"] is False for c in r.json())


@pytest.mark.asyncio
async def test_a_missing_category_can_be_added_and_is_then_selectable(
    client: AsyncClient, admin_user: User
):
    """the operator’s condition on the fixed list: add one when it is genuinely
    missing, and it exists for everybody from then on."""
    headers = auth_headers(admin_user)
    r = await client.post(
        "/api/v1/expenses/categories", headers=headers, json={"label": "Pool chemicals"}
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"key": "pool_chemicals", "label": "Pool chemicals", "custom": True}

    listed = (await client.get("/api/v1/expenses/categories", headers=headers)).json()
    assert ("pool_chemicals", True) in [(c["key"], c["custom"]) for c in listed]

    # And an expense can carry it.
    r = await _record(client, headers, category="pool_chemicals")
    assert r.status_code == 201, r.text
    assert r.json()["expense"]["category_label"] == "Pool chemicals"


@pytest.mark.asyncio
async def test_the_same_category_twice_is_refused(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await client.post("/api/v1/expenses/categories", headers=headers, json={"label": "Pool chemicals"})
    r = await client.post(
        # A different spelling of the same key — "pool chemicals" slugs the same.
        "/api/v1/expenses/categories", headers=headers, json={"label": "pool  chemicals"}
    )
    assert r.status_code == 400
    assert "already" in r.json()["detail"]


@pytest.mark.asyncio
async def test_an_unknown_category_never_reaches_a_row(client: AsyncClient, admin_user: User):
    """The sheet groups by key, so a key it cannot name would open a nameless
    column. Refused at the door instead."""
    r = await _record(client, auth_headers(admin_user), category="whatever_i_typed")
    assert r.status_code == 400
    assert "not an expense category" in r.json()["detail"]


# ── Recording ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_one_post_records_a_paid_expense(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession
):
    headers = auth_headers(admin_user)
    r = await _record(client, headers, amount="R 1 249,90")
    assert r.status_code == 201, r.text
    out = r.json()["expense"]
    assert out["amount"] == "1249.90", "the money parser takes the slip as it reads"
    assert out["spent_on"] == SPENT_ON
    assert out["category_label"] == "Cleaning supplies"
    assert out["paid_with_label"] == "Company card"
    assert out["uncategorised"] is False
    assert out["has_document"] is False

    inv = await fixture_session.get(IncomingInvoice, out["id"])
    assert inv.document_kind == "payment_slip"
    assert inv.status == "approved", "settled in one step, like every slip since BOT-BELEG-1"
    payment = (await fixture_session.exec(
        select(Payment).where(Payment.incoming_invoice_id == inv.id)
    )).first()
    assert payment is not None and payment.amount == Decimal("1249.90")
    assert payment.paid_by == "Company card"


@pytest.mark.asyncio
async def test_a_private_card_has_to_say_whose(client: AsyncClient, admin_user: User):
    """Cash and a private card leave somebody out of pocket. An expense that
    does not say who is one nobody can be paid back for."""
    headers = auth_headers(admin_user)
    r = await _record(client, headers, paid_with="private_card")
    assert r.status_code == 400
    assert "who paid" in r.json()["detail"]

    r = await _record(client, headers, paid_with="private_card", person="Rupert")
    assert r.status_code == 201, r.text
    assert r.json()["expense"]["paid_by_person"] == "Rupert"


@pytest.mark.asyncio
async def test_what_the_payment_row_says_about_an_advanced_expense(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession
):
    r = await _record(client, auth_headers(admin_user), paid_with="cash", person="Sabrina")
    payment = (await fixture_session.exec(
        select(Payment).where(Payment.incoming_invoice_id == r.json()["expense"]["id"])
    )).first()
    assert payment.paid_by == "Cash (Sabrina)"


@pytest.mark.asyncio
async def test_an_expense_cannot_be_dated_in_the_future(client: AsyncClient, admin_user: User):
    tomorrow = date.fromordinal(date.today().toordinal() + 1).isoformat()
    r = await _record(client, auth_headers(admin_user), spent_on=tomorrow)
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_an_expense_without_a_category_is_recorded_and_flagged(
    client: AsyncClient, admin_user: User
):
    """The state the bot's Telegram receipts arrive in: money is spent, nobody
    has said what for yet. It must be recordable, and findable afterwards."""
    headers = auth_headers(admin_user)
    r = await _record(client, headers, category=None)
    assert r.status_code == 201, r.text
    assert r.json()["expense"]["uncategorised"] is True
    assert r.json()["expense"]["category_label"] == "Uncategorised"

    listed = (await client.get(
        f"/api/v1/expenses?year={YEAR}&category=none", headers=headers
    )).json()
    assert [e["id"] for e in listed["expenses"]] == [r.json()["expense"]["id"]]


@pytest.mark.asyncio
async def test_a_recorded_expense_can_be_recategorised(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    created = (await _record(client, headers, category=None)).json()["expense"]
    r = await client.put(
        f"/api/v1/expenses/{created['id']}", headers=headers, json={"category": "guest_supplies"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["category_label"] == "Guest supplies"
    assert r.json()["uncategorised"] is False


@pytest.mark.asyncio
async def test_the_amount_is_not_editable_here(client: AsyncClient, admin_user: User):
    """A paid document's amount is corrected through the payment trail, never by
    retyping it in a list — `extra="forbid"` is what enforces that."""
    headers = auth_headers(admin_user)
    created = (await _record(client, headers)).json()["expense"]
    r = await client.put(
        f"/api/v1/expenses/{created['id']}", headers=headers, json={"amount": "1.00"}
    )
    assert r.status_code == 422


# ── The list and its sums ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_list_sums_by_month_and_by_category(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _record(client, headers, amount="100", category="cleaning_supplies", spent_on="2026-03-05")
    await _record(client, headers, amount="50", category="cleaning_supplies", spent_on="2026-03-20")
    await _record(client, headers, amount="25", category="guest_supplies", spent_on="2026-04-02")

    data = (await client.get(f"/api/v1/expenses?year={YEAR}", headers=headers)).json()
    assert data["total"] == "175.00"
    assert {t["month"]: t["amount"] for t in data["by_month"]} == {3: "150.00", 4: "25.00"}
    assert [(c["label"], c["amount"]) for c in data["by_category"]] == [
        ("Cleaning supplies", "150.00"),
        ("Guest supplies", "25.00"),
    ], "largest first — the screen's question is what we spend most on"

    march = (await client.get(f"/api/v1/expenses?year={YEAR}&month=3", headers=headers)).json()
    assert march["total"] == "150.00"
    december = (await client.get(f"/api/v1/expenses?year={YEAR}&month=12", headers=headers)).json()
    assert december["expenses"] == []


@pytest.mark.asyncio
async def test_advanced_filter_finds_what_somebody_is_owed(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    await _record(client, headers, amount="100", paid_with="company_card")
    await _record(client, headers, amount="60", paid_with="cash", person="Rupert")
    await _record(client, headers, amount="40", paid_with="private_card", person="Tobias")

    data = (await client.get(
        f"/api/v1/expenses?year={YEAR}&paid_with=advanced", headers=headers
    )).json()
    assert data["total"] == "100.00"
    assert {e["paid_by_person"] for e in data["expenses"]} == {"Rupert", "Tobias"}


# ── Out of the creditors list ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_till_slip_is_not_in_the_incoming_list(client: AsyncClient, admin_user: User):
    """the operator, 2026-12-11: "soll nicht unsere in- und outcoming invoices
    dashboard cluttern"."""
    headers = auth_headers(admin_user)
    created = (await _record(client, headers)).json()["expense"]

    plain = (await client.get("/api/v1/incoming-invoices", headers=headers)).json()
    assert created["id"] not in [i["id"] for i in plain]

    with_them = (await client.get(
        "/api/v1/incoming-invoices?include_expenses=true", headers=headers
    )).json()
    assert created["id"] in [i["id"] for i in with_them]


# ── Filing ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_photo_lands_in_the_receipts_folder_and_the_sheet_beside_it(
    client: AsyncClient, admin_user: User, outbox, roots
):
    headers = auth_headers(admin_user)
    r = await _record(client, headers, photo=b"\xff\xd8\xff-not-really-a-jpeg")
    assert r.status_code == 201, r.text
    assert r.json()["filing_note"] is None
    assert r.json()["expense"]["has_document"] is True

    jobs = {j["target"]: j for j in _jobs(outbox)}
    # `slip.jpg` is a name the upload invented, not one a supplier gave, so
    # the filing renames it — otherwise the next slip of the same month lands
    # on this path and is refused (EXP-1a, 2026-12-11). The id in the name is
    # the filing row's, so it is read off the job rather than hard-coded, and
    # the shop comes from "Paid to" (the operator, 2026-12-11).
    receipt = next(j for j in jobs.values() if j["target"].endswith(".jpg"))
    slip = (f"{UMBER_ROOT}/2026/03_March/03_Purchase_Receipts_Slips/"
            f"Grocers_Riverbend_{SPENT_ON}_{receipt['id']}.jpg")
    sheet = f"{UMBER_ROOT}/2026/Expenses_2026.xlsx"
    assert set(jobs) == {slip, sheet}
    assert jobs[slip]["action"] == "copy"
    # The sheet is OURS and is rebuilt from the database, so it is the one file
    # in the whole arrangement that may land on a name already taken.
    assert jobs[sheet]["action"] == "replace"
    body = (outbox / "files" / str(jobs[sheet]["id"]) / jobs[sheet]["source"]).read_bytes()
    assert body.startswith(b"PK"), "a real xlsx, not a placeholder"


@pytest.mark.asyncio
async def test_a_second_expense_replaces_the_same_sheet_row(
    client: AsyncClient, admin_user: User, outbox, roots, fixture_session: AsyncSession
):
    """One filing row per company and year, re-queued — not one per expense.
    Twenty rows for twenty slips would bury the invoices in the filing list."""
    headers = auth_headers(admin_user)
    await _record(client, headers, amount="10")
    await _record(client, headers, amount="20")
    rows = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
    )).all()
    assert len(rows) == 1
    assert rows[0].dedupe_key.endswith(f":{YEAR}")
    assert rows[0].status == "queued"


@pytest.mark.asyncio
async def test_without_an_accounting_folder_the_expense_is_still_recorded(
    client: AsyncClient, admin_user: User, outbox
):
    """`roots` is deliberately absent. A folder nobody configured is a message
    on the screen, not a reason to throw away a photographed slip."""
    r = await _record(client, auth_headers(admin_user), photo=b"\xff\xd8\xff")
    assert r.status_code == 201, r.text
    assert "No accounting folder" in (r.json()["filing_note"] or "")
    assert _jobs(outbox) == []


@pytest.mark.asyncio
async def test_a_sheet_that_blows_up_does_not_take_the_expense_with_it(
    client: AsyncClient, admin_user: User, outbox, roots,
    fixture_session: AsyncSession, monkeypatch,
):
    """The sheet is derived data; what somebody typed at the till is not.

    This is the shape of a real failure, not a thought experiment: while the
    rebuild ran inside the same transaction, any database error in it rolled
    that transaction back and expunged the expense, the payment and the filed
    slip — and `rebuild_sheet` reported it as "the sheet could not be filed".
    The request then died on `refresh()`, because the row it was refreshing had
    never been committed.

    The failure has to be a REAL failed flush, not a raised exception: only a
    flush rolls the transaction back and expunges what it created. A patched
    `build_workbook` that merely raises passes against the broken code too, and
    would have proved nothing. So this one writes a filing row for a company
    that does not exist and lets the database refuse it.
    """
    async def explode(session, **kw):
        session.add(AccountingFiling(
            tenant_id=999_999, kind="expense_sheet", action="replace",
            source="Expenses_2026.xlsx", target="nowhere", dedupe_key="boom",
        ))
        await session.flush()   # foreign key violation, and down goes the lot

    monkeypatch.setattr(af, "file_expense_sheet", explode)

    r = await _record(client, auth_headers(admin_user), amount="77.70")
    assert r.status_code == 201, r.text
    assert r.json()["expense"]["amount"] == "77.70"

    rows = (await fixture_session.exec(
        select(IncomingInvoice).where(IncomingInvoice.document_kind == "payment_slip")
    )).all()
    assert len(rows) == 1, "the expense survived the sheet"
    assert rows[0].status == "approved", "and it is still a paid one"
    assert [j["target"] for j in _jobs(outbox)] == [], "no sheet job, which is the point"


@pytest.mark.asyncio
async def test_deleting_an_expense_rebuilds_the_sheet_without_it(
    client: AsyncClient, admin_user: User, outbox, roots, fixture_session: AsyncSession
):
    headers = auth_headers(admin_user)
    created = (await _record(client, headers, amount="10")).json()["expense"]
    # Paid documents are untouchable; the door back is Correct, as everywhere.
    r = await client.post(f"/api/v1/incoming-invoices/{created['id']}/correct", headers=headers)
    assert r.status_code == 200, r.text
    r = await client.delete(f"/api/v1/incoming-invoices/{created['id']}", headers=headers)
    assert r.status_code == 204, r.text

    sheet = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
    )).first()
    assert sheet is not None and sheet.status == "queued", (
        "the sheet is derived, so a deleted expense has to leave it"
    )


# ── The two companies ────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def fern42_only(request, client: AsyncClient, admin_user: User, tenants) -> dict:
    """A finance user who holds FERN42 AND NOT UMBER.

    `fern42_user` cannot answer an isolation question: it holds both companies
    (conftest grants full access to both and only the ACTIVE company differs),
    so a 200 from it proves nothing and a 403 would be impossible. This is the
    shape the two tests below need — a colleague’s shape.

    One account PER TEST, named after it: users are not torn down between
    tests, and a second `POST /users` with the same address answers 409.
    """
    _, fern42 = tenants
    return await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id,
        f"exp_{request.node.name[:40]}@example.com",
        {"finance": "manage"}, tenant_ids=[fern42.id],
    )


@pytest.mark.asyncio
async def test_the_list_defaults_to_the_company_you_work_in(
    client: AsyncClient, admin_user: User, fern42_user: User, tenants
):
    """Not isolation — the VIEW default. `fern42_user` holds both companies and
    still sees only Fern42 until it asks for `tenant=all`."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    await _record(client, admin, amount="100", tenant_id=umber.id, paid_to="Umber slip")
    await _record(client, admin, amount="200", tenant_id=fern42.id, paid_to="Fern42 slip")

    mine = (await client.get(
        f"/api/v1/expenses?year={YEAR}", headers=auth_headers(fern42_user)
    )).json()
    assert [e["paid_to"] for e in mine["expenses"]] == ["Fern42 slip"]
    assert mine["total"] == "200.00"

    both = (await client.get(
        f"/api/v1/expenses?year={YEAR}&tenant=all", headers=admin
    )).json()
    assert {e["paid_to"] for e in both["expenses"]} == {"Umber slip", "Fern42 slip"}


@pytest.mark.asyncio
async def test_a_company_you_do_not_hold_stays_invisible_even_with_tenant_all(
    client: AsyncClient, admin_user: User, fern42_only: dict, tenants
):
    """`tenant=all` means "ignore the active company", never "every company in
    the database" (CLAUDE.md §4). Both clauses always run."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    await _record(client, admin, amount="100", tenant_id=umber.id, paid_to="Umber slip")
    await _record(client, admin, amount="200", tenant_id=fern42.id, paid_to="Fern42 slip")

    data = (await client.get(f"/api/v1/expenses?year={YEAR}&tenant=all", headers=fern42_only)).json()
    assert [e["paid_to"] for e in data["expenses"]] == ["Fern42 slip"]

    # And naming the company outright is an empty list, not a leak.
    asked = (await client.get(
        f"/api/v1/expenses?year={YEAR}&tenant={umber.id}", headers=fern42_only
    )).json()
    assert asked["expenses"] == []
    assert asked["sheet"]["target"] is None, "nor does its sheet's path show through"


@pytest.mark.asyncio
async def test_recording_for_a_company_you_do_not_hold_is_refused(
    client: AsyncClient, fern42_only: dict, tenants
):
    umber, _ = tenants
    r = await _record(client, fern42_only, tenant_id=umber.id)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_another_companys_expense_cannot_be_recategorised(
    client: AsyncClient, admin_user: User, fern42_only: dict, tenants
):
    umber, _ = tenants
    created = (await _record(
        client, auth_headers(admin_user), tenant_id=umber.id
    )).json()["expense"]
    r = await client.put(
        f"/api/v1/expenses/{created['id']}", headers=fern42_only,
        json={"category": "guest_supplies"},
    )
    # 404, not 403: a by-id route must not confirm that the row exists
    # (`assert_tenant_allowed` — no enumeration oracle). The create route
    # answers 403 instead, because there the company was picked from a list.
    assert r.status_code == 404


# ── The workbook itself ──────────────────────────────────────────────────────

def test_the_sheet_puts_the_fixed_categories_in_their_fixed_order():
    """Two companies' sheets have to read the same, so the row order is the
    code's list and not whatever turned up first."""
    rows = [
        IncomingInvoice(
            id=2, tenant_id=1, counterparty_name="B", amount=Decimal("5"), currency="ZAR",
            issue_date=date(2026, 5, 2), due_date=date(2026, 5, 2),
            document_kind="payment_slip", expense_category="guest_supplies",
        ),
        IncomingInvoice(
            id=1, tenant_id=1, counterparty_name="A", amount=Decimal("7"), currency="ZAR",
            issue_date=date(2026, 1, 9), due_date=date(2026, 1, 9),
            document_kind="payment_slip", expense_category="cleaning_supplies",
        ),
        IncomingInvoice(
            id=3, tenant_id=1, counterparty_name="C", amount=Decimal("3"), currency="ZAR",
            issue_date=date(2026, 1, 9), due_date=date(2026, 1, 9),
            document_kind="payment_slip", expense_category=None,
        ),
    ]
    data = exp.build_workbook(
        company="Umber Works (Pty) Ltd",
        year=2026,
        rows=rows,
        labels={k: v for k, v in DEFAULT_EXPENSE_CATEGORIES},
    )
    assert data.startswith(b"PK")
    assert len(data) > 2000, "two populated sheets, not an empty book"


def test_a_year_without_expenses_still_builds_a_sheet():
    data = exp.build_workbook(company="Fern42 (Pty) Ltd", year=2026, rows=[], labels={})
    assert data.startswith(b"PK")


def _chart_xml(data: bytes) -> Optional[str]:
    """The workbook's one chart, or None when it has none."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        charts = [n for n in book.namelist() if n.startswith("xl/charts/chart")]
        if not charts:
            return None
        assert len(charts) == 1, f"expected one chart, found {charts}"
        return book.read(charts[0]).decode("utf-8")


def test_the_first_sheet_carries_a_pie_of_the_year_by_category():
    """the operator, 2026-12-13: a pie over the whole year, which categories make up
    how much.

    Read out of the workbook, and out of the CHART PART rather than from a
    helper: a chart object nobody inserts into a sheet passes every test about
    building one. What the assertions pin down is the thing that can silently
    go wrong — which cells it points at. A pie is a native Excel chart over
    `A4:A<n>` against `N4:N<n>` of the grid, so it stays true when the numbers
    change; a range off by one row draws a chart that looks fine and is wrong.
    """
    rows = [
        IncomingInvoice(
            id=1, tenant_id=1, counterparty_name="Grocers", amount=Decimal("300"),
            currency="ZAR", issue_date=date(2026, 1, 9), due_date=date(2026, 1, 9),
            document_kind="payment_slip", expense_category="cleaning_supplies",
        ),
        IncomingInvoice(
            id=2, tenant_id=1, counterparty_name="Harvesters", amount=Decimal("100"),
            currency="ZAR", issue_date=date(2026, 5, 2), due_date=date(2026, 5, 2),
            document_kind="payment_slip", expense_category="guest_supplies",
        ),
    ]
    chart = _chart_xml(exp.build_workbook(
        company="Umber Works (Pty) Ltd", year=2026, rows=rows,
        labels={k: v for k, v in DEFAULT_EXPENSE_CATEGORIES},
    ))
    assert chart is not None, "no chart part in the workbook at all"
    assert "<c:pieChart>" in chart, "a chart, but not a pie"

    # Two categories, so the grid holds them on sheet rows 4 and 5 and the
    # Total is on row 6. BOTH ends matter: $A$4 proves the header row is not
    # swallowed as a slice, $A$5 proves the Total row is not either. A pie
    # that includes its own total draws one half as the sum of the other.
    assert "'By month'!$A$4:$A$5" in chart, chart
    assert "'By month'!$N$4:$N$5" in chart, chart
    assert "$N$6" not in chart, "the Total row is in the pie"

    # It is on the first sheet, which is the sheet somebody opens.
    with zipfile.ZipFile(io.BytesIO(exp.build_workbook(
        company="Umber Works (Pty) Ltd", year=2026, rows=rows, labels={},
    ))) as book:
        assert "xl/drawings/drawing1.xml" in book.namelist()
        rels = book.read("xl/worksheets/_rels/sheet1.xml.rels").decode("utf-8")
    assert "drawing" in rels, "the chart is not anchored on the By month sheet"


def test_a_year_with_no_money_in_it_gets_no_pie():
    """An empty pie is not an empty statement, it is a grey box that reads
    like a broken file, and the person who sees it is whoever opens a fresh
    year's sheet first."""
    assert _chart_xml(
        exp.build_workbook(company="Fern42 (Pty) Ltd", year=2027, rows=[], labels={})
    ) is None


def test_a_category_name_becomes_a_key_that_can_live_in_a_url():
    assert exp.slugify_category("Pool chemicals") == "pool_chemicals"
    assert exp.slugify_category("  Guest   supplies!  ") == "guest_supplies"
    assert exp.slugify_category("Wäsche & Seife") == "w_sche_seife"
    with pytest.raises(exp.ExpenseRefused):
        exp.slugify_category("   ")


# ── The ERP and the box have to agree ────────────────────────────────────────

def test_the_host_script_accepts_exactly_the_name_the_erp_generates():
    """`replace` is the one hole in "never overwrite anything in OneDrive", and
    the box is what keeps it narrow: the script matches the target's base name
    against BF2_FILING_REPLACEABLE and refuses anything else.

    Two halves that can drift apart, so they are compared here rather than
    discovered on a Tuesday when every sheet comes back "this file may not be
    replaced". That is not hypothetical — the first run of the script produced
    exactly that message, because `{4}` closed the `${VAR:-default}` expansion
    and the pattern arrived as `^Expenses_[0-9]{4\\.xlsx$}`: a valid regular
    expression that matches nothing.
    """
    import re
    from tests.repo_root import REPO

    script = REPO / "deploy" / "bf2-accounting-filing.sh"
    if not script.is_file():
        pytest.skip("backend-only checkout: deploy/ is not here")
    text = script.read_text(encoding="utf-8")
    # Single-quoted on purpose in the script; a double-quoted default is the
    # broken shape described above, and finding none fails this test too.
    patterns = re.findall(r"REPLACEABLE=(?:'([^']+)')", text)
    assert patterns, "the script no longer carries a literal default pattern"
    allowed = re.compile(patterns[-1])
    assert allowed.match(af.expense_sheet_name(2026))
    assert allowed.match(af.expense_sheet_name(2031))
    # FIN-PL-1: the second sheet the ERP builds itself.
    assert allowed.match(af.profit_loss_sheet_name(2026))
    assert allowed.match(af.rental_sheet_name(2026))
    # And nothing a supplier ever sent us.
    for refused in ("Invoice_B10.pdf", "Expenses_2026.xlsx.pdf", "slip.jpg", "Expenses_26.xlsx",
                    "Profit_and_Loss_2026.pdf", "Profit_2026.xlsx"):
        assert not allowed.match(refused), refused


# ── The sheet says who wrote it, and says not to edit it (EXP-1b) ────────────
#
# Both lines are read by a person in the accountant's OneDrive folder, which is
# the one place in this system where nothing of ours is on screen to explain
# anything. So the assertions are about the WORDS, not about the cells.

def test_the_sheet_title_has_no_dash_in_it():
    """The project's rule for text people read: commas and full stops, never a
    dash. It read "Umber Works (Pty) Ltd — expenses 2026" until 2026-12-11, and
    this is the one string in the codebase that is printed and handed over."""
    title = exp.sheet_title("Umber Works (Pty) Ltd", 2026)
    assert title == "Umber Works (Pty) Ltd expenses 2026"
    for dash in ("—", "–", " - "):
        assert dash not in title, f"{dash!r} is back in the sheet title"


def test_the_stamp_names_the_writer_the_time_and_the_hands_off_rule():
    """the operator, 2026-12-11: "Last updated by OpenBackoffice, Zeitstempel ...
    sonst kollidieren automatische und manuelle Änderungen".

    The second half is the half that matters. The file is rebuilt in full and
    overwritten every time an expense changes, so a correction typed into it is
    gone at the next till slip, and the person who opens it in OneDrive is
    exactly the person who cannot know that.
    """
    line = exp.last_updated_line(datetime(2026, 12, 11, 16, 47))

    assert "OpenBackoffice" in line
    # Spelled out, because the whole round this comes from is two numbers
    # trading places. "11.12." and "12.11." are the same keystrokes.
    assert "11 December 2026" in line
    assert "16:47" in line
    assert "11.12" not in line and "12/11" not in line

    lower = line.lower()
    assert "do not edit by hand" in lower
    assert "overwritten" in lower
    # And it says where to make the correction instead, or the warning is just
    # a prohibition.
    assert "erp" in lower

    for dash in ("—", "–"):
        assert dash not in line


def test_both_sheets_carry_the_title_and_the_stamp():
    """The strings reach the FILE, not merely the helper.

    Read out of the workbook's own bytes rather than asserted on
    `sheet_title()` and `last_updated_line()`, because a helper nobody writes
    into a cell passes every test about the helper. xlsx is a zip: the strings
    live once in sharedStrings.xml and each sheet refers to them by index, so
    finding the same index referenced from both sheets is what proves both.
    """
    data = exp.build_workbook(
        company="Umber Works (Pty) Ltd",
        year=2026,
        rows=[],
        labels={},
        generated_at=datetime(2026, 12, 11, 16, 47),
    )
    title = exp.sheet_title("Umber Works (Pty) Ltd", 2026)
    stamp = exp.last_updated_line(datetime(2026, 12, 11, 16, 47))

    with zipfile.ZipFile(io.BytesIO(data)) as book:
        shared = book.read("xl/sharedStrings.xml").decode("utf-8")
        sheets = {
            name: book.read(name).decode("utf-8")
            for name in book.namelist()
            if name.startswith("xl/worksheets/sheet")
        }

    assert len(sheets) == 2, f"expected two sheets, found {sorted(sheets)}"
    strings = re.findall(r"<si>.*?</si>", shared, re.S)

    def index_of(text: str) -> int:
        escaped = escape(text)
        for i, si in enumerate(strings):
            if escaped in si or text in si:
                return i
        raise AssertionError(f"not written into the workbook at all: {text!r}")

    for text in (title, stamp):
        ref = f"<v>{index_of(text)}</v>"
        carrying = [name for name, xml in sheets.items() if ref in xml]
        assert len(carrying) == 2, (
            f"{text!r} is on {len(carrying)} of 2 sheets ({carrying})"
        )


def test_the_detail_table_still_lines_up_under_the_two_new_rows():
    """The title and the stamp pushed the Expenses sheet's table down by two,
    and five things count from its header row: the header itself, the rows, the
    autofilter, the frozen pane and the SUBTOTAL range. A table whose total
    sums the wrong range is worse than no total, and it would look perfectly
    fine on screen.

    So the formula is read back out of the file and compared with where the
    rows actually are.
    """
    rows = [
        IncomingInvoice(
            id=i, tenant_id=1, counterparty_name=f"Shop {i}", amount=Decimal("10"),
            currency="ZAR", issue_date=date(2026, 2, i), due_date=date(2026, 2, i),
            document_kind="payment_slip", expense_category="cleaning_supplies",
        )
        for i in (1, 2, 3)
    ]
    data = exp.build_workbook(
        company="Fern42 (Pty) Ltd", year=2026, rows=rows, labels={},
        generated_at=datetime(2026, 12, 11, 16, 47),
    )
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        detail = book.read("xl/worksheets/sheet2.xml").decode("utf-8")

    # Three expenses, header on sheet row 3, so the data is rows 4 to 6.
    assert "SUBTOTAL(9,E4:E6)" in detail, detail[detail.find("SUBTOTAL") - 80:][:200]
    # The autofilter starts on the header row, not on the title.
    assert 'ref="A3:I6"' in detail


# ── The way back to a recorded expense (EXP-1b) ──────────────────────────────

@pytest.mark.asyncio
async def test_the_slips_own_page_says_what_it_was_for_and_who_paid(
    client: AsyncClient, admin_user: User
):
    """`/finance/incoming/<id>` is the only page that can correct an expense,
    and until 2026-12-11 it could not say what the expense WAS: the category,
    what it was paid with and who paid were not in the response at all, though
    they are the three facts that decide which column of the year's sheet the
    amount lands in.

    Correcting the three receipts of the operator’s first real round meant reading
    those off the Expenses list and holding them in your head.
    """
    headers = auth_headers(admin_user)
    r = await _record(
        client, headers, category="cleaning_supplies",
        paid_with="private_card", person="Rupert",
    )
    assert r.status_code == 201, r.text
    slip_id = r.json()["expense"]["id"]

    got = (await client.get(f"/api/v1/incoming-invoices/{slip_id}", headers=headers)).json()
    assert got["document_kind"] == "payment_slip"
    assert got["expense_category"] == "cleaning_supplies"
    # A sentence, not a key: no screen should carry a second copy of the map.
    assert got["expense_paid_with_label"] == "Private card"
    assert got["expense_paid_by_person"] == "Rupert"


@pytest.mark.asyncio
async def test_a_supplier_invoice_carries_no_expense_fields(
    client: AsyncClient, admin_user: User, tenants
):
    """The three fields are only ever set on a slip, so an ordinary creditor
    answers null for all three and its page shows none of them. Without this
    the detail page would print "Uncategorised" over every supplier invoice in
    the system."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    r = await client.post(
        "/api/v1/incoming-invoices", headers=headers,
        json={
            "tenant_id": umber.id,
            "counterparty_name": "Gridpower",
            "amount": "1500.00",
            "issue_date": SPENT_ON,
            "due_date": SPENT_ON,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["document_kind"] == "invoice"
    assert body["expense_category"] is None
    assert body["expense_paid_with_label"] is None
    assert body["expense_paid_by_person"] is None


# ── A failed sheet can be retried (EXP-1b) ───────────────────────────────────

@pytest.mark.asyncio
async def test_the_sheets_filing_row_is_named_so_it_can_be_retried(
    client: AsyncClient, admin_user: User, outbox: Path, roots, tenants
):
    """The year's sheet belongs to no document, so it has no detail page and no
    Retry button anywhere — and `GET /expenses` could say it had failed while
    giving the screen no handle to act on.

    Measured on 2026-12-11: the sheet's job sat failed for ninety minutes while
    OneDrive held a lock on the file, and what eventually cleared it was
    somebody recording an unrelated expense.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    assert (await _record(client, headers, tenant_id=umber.id)).status_code == 201

    listed = (await client.get(
        f"/api/v1/expenses?tenant={umber.id}&year={YEAR}", headers=headers
    )).json()
    sheet = listed["sheet"]
    assert sheet["status"] in ("queued", "filed"), sheet
    assert isinstance(sheet["id"], int), "no handle on the sheet's filing row"

    row = await fixture_filing(client, headers, sheet["id"])
    assert row["kind"] == "expense_sheet"
    assert row["action"] == "replace"
    # And that id is what retry takes.
    again = await client.post(
        f"/api/v1/accounting-filings/{sheet['id']}/retry", headers=headers
    )
    assert again.status_code in (200, 409), again.text


async def fixture_filing(client: AsyncClient, headers: dict, filing_id: int) -> dict:
    """The one open-filings row with this id, read through the API."""
    rows = (await client.get("/api/v1/accounting-filings/open", headers=headers)).json()
    match = [r for r in rows if r["id"] == filing_id]
    assert match, f"filing {filing_id} is not in the open list: {rows}"
    return match[0]


@pytest.mark.asyncio
async def test_open_filings_lists_what_is_stuck_failed_first_and_nothing_else(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, tenants
):
    """`GET /accounting-filings/open` is the only route that can name a filing
    without going through its document, which is what the expense sheet needs.

    Filed rows must stay out: the list is a warning in the Finance header, and
    a warning that counts successes is furniture.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    rows = [
        AccountingFiling(
            tenant_id=umber.id, kind="expense_sheet", action="replace",
            source="files/1/Expenses_2026.xlsx",
            target=f"{UMBER_ROOT}/2026/Expenses_2026.xlsx", status="failed",
            error="nameAlreadyExists", dedupe_key="probe-failed",
        ),
        AccountingFiling(
            tenant_id=umber.id, kind="purchase_receipt", action="copy",
            source="files/2/slip.jpg",
            target=f"{UMBER_ROOT}/2026/03_March/slip.jpg", status="queued",
            dedupe_key="probe-queued",
        ),
        AccountingFiling(
            tenant_id=umber.id, kind="purchase_receipt", action="copy",
            source="files/3/done.jpg",
            target=f"{UMBER_ROOT}/2026/03_March/done.jpg", status="filed",
            dedupe_key="probe-filed",
        ),
    ]
    for row in rows:
        fixture_session.add(row)
    await fixture_session.commit()

    listed = (await client.get("/api/v1/accounting-filings/open", headers=headers)).json()
    targets = [r["target"] for r in listed]
    assert "done.jpg" not in " ".join(targets), "a filed row is in the open list"
    mine = [r for r in listed if r["target"].endswith(("Expenses_2026.xlsx", "slip.jpg"))]
    assert len(mine) == 2, listed
    # Failed first: a queued job is probably about to go on its own, a failed
    # one is waiting for a person.
    assert [r["status"] for r in mine] == ["failed", "queued"]
    assert mine[0]["error"] == "nameAlreadyExists"

    summary = (await client.get("/api/v1/accounting-filings/summary", headers=headers)).json()
    assert summary["failed"] >= 1 and summary["queued"] >= 1


@pytest.mark.asyncio
async def test_retrying_the_sheet_builds_it_again_instead_of_asking_for_an_upload(
    client: AsyncClient, admin_user: User, outbox: Path, roots, tenants,
    fixture_session: AsyncSession,
):
    """The sheet is the one filing nobody can hand over again.

    `retry` refuses a copy job whose outbox file is gone with "Upload it
    again." For `Expenses_<yyyy>.xlsx` that names an action that does not
    exist: the file is derived from the database and no screen offers to
    upload one. Measured in the browser on 2026-12-11 — the new Try again
    button answered 409 with exactly that sentence, which is a door that opens
    onto a wall.

    So a retry of the sheet rebuilds it from the rows as they stand.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    assert (await _record(client, headers, tenant_id=umber.id)).status_code == 201

    row = (await fixture_session.exec(
        select(AccountingFiling).where(
            AccountingFiling.dedupe_key == f"expense-sheet:{umber.id}:{YEAR}"
        )
    )).first()
    assert row is not None, "no sheet filing was queued at all"

    # Fail it, and take its file away — the state a stuck sheet reaches once
    # the host script has given up and the outbox has been cleaned.
    row.status = "failed"
    row.error = "nameAlreadyExists: A file with the same name is currently being uploaded"
    fixture_session.add(row)
    await fixture_session.commit()
    for leftover in (outbox / "files" / str(row.id)).glob("*"):
        leftover.unlink()

    again = await client.post(f"/api/v1/accounting-filings/{row.id}/retry", headers=headers)
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["kind"] == "expense_sheet"
    assert body["status"] == "queued"
    # Rebuilt, so there are bytes to send again.
    rebuilt_id = body["id"]
    files = list((outbox / "files" / str(rebuilt_id)).glob("*.xlsx"))
    assert files, f"no sheet written for filing {rebuilt_id}"


@pytest.mark.asyncio
async def test_a_failed_receipt_still_says_upload_it_again(
    client: AsyncClient, admin_user: User, outbox: Path, roots, tenants,
    fixture_session: AsyncSession,
):
    """The sheet is the exception, not the new rule. A photographed slip whose
    bytes are gone genuinely needs a person to hand the file over, and saying
    so is the only honest answer — rebuilding is not a thing that can be done
    to a photograph."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    r = await _record(client, headers, tenant_id=umber.id, photo=b"\xff\xd8\xff\xe0 jpeg bytes")
    assert r.status_code == 201, r.text

    row = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    assert row is not None
    row.status = "failed"
    fixture_session.add(row)
    await fixture_session.commit()
    for leftover in (outbox / "files" / str(row.id)).glob("*"):
        leftover.unlink()

    again = await client.post(f"/api/v1/accounting-filings/{row.id}/retry", headers=headers)
    assert again.status_code == 409, again.text
    assert "Upload it again" in again.json()["detail"]


# ── FIL-DISMISS: a failure somebody has looked at ────────────────────────────
#
# the operator, 2026-12-12, on the first two real failures in production: both read
# "a different file named '<the invoice>.PDF' is already in that folder" (the
# real supplier's number is in the roadmap entry, not in code that ships).
# No retry can cure that — the document was filed by hand and the host
# script refuses to overwrite a document on purpose — so the Finance header
# would have carried the line on every page for good. A warning nobody can
# clear is one people learn to look past, and the next real one goes with it.


@pytest.mark.asyncio
async def test_a_failure_left_as_it_is_stops_counting_as_open(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, tenants
):
    """Out of the count and out of the list, and still on the document's page.

    The row keeps `failed` and keeps its error: hiding a failure is not the
    same as claiming the document went through.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    row = AccountingFiling(
        tenant_id=umber.id, kind="purchase_invoice", action="copy",
        source="files/9/invoice.pdf",
        target=f"{UMBER_ROOT}/2026/12_December/02_Purchase_Invoices_Expenses_Creditors/invoice.pdf",
        status="failed", error="A different file named 'invoice.pdf' is already in that folder.",
        dedupe_key="probe-dismiss-one",
    )
    fixture_session.add(row)
    await fixture_session.commit()
    await fixture_session.refresh(row)

    before = (await client.get("/api/v1/accounting-filings/summary", headers=headers)).json()
    assert before["failed"] >= 1

    done = await client.post(f"/api/v1/accounting-filings/{row.id}/dismiss", headers=headers)
    assert done.status_code == 200, done.text
    assert done.json()["dismissed_at"] is not None
    assert done.json()["status"] == "failed", "the row did fail and that stays true"
    assert done.json()["error"], "the reason stays readable on the document's page"

    after = (await client.get("/api/v1/accounting-filings/summary", headers=headers)).json()
    assert after["failed"] == before["failed"] - 1

    listed = (await client.get("/api/v1/accounting-filings/open", headers=headers)).json()
    assert row.id not in [r["id"] for r in listed]


@pytest.mark.asyncio
async def test_only_a_failure_can_be_left_as_it_is(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, tenants
):
    """A queued job may still go through on its own, so there is nothing to
    decide yet, and a filed one is in nobody's way."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    row = AccountingFiling(
        tenant_id=umber.id, kind="purchase_receipt", action="copy",
        source="files/10/slip.jpg",
        target=f"{UMBER_ROOT}/2026/12_December/03_Purchase_Receipts_Slips/slip.jpg",
        status="queued", dedupe_key="probe-dismiss-queued",
    )
    fixture_session.add(row)
    await fixture_session.commit()
    await fixture_session.refresh(row)

    answer = await client.post(f"/api/v1/accounting-filings/{row.id}/dismiss", headers=headers)
    assert answer.status_code == 409, answer.text
    assert "failed" in answer.json()["detail"]


@pytest.mark.asyncio
async def test_trying_again_brings_a_dismissed_failure_back_into_view(
    client: AsyncClient, admin_user: User, outbox: Path, roots, tenants,
    fixture_session: AsyncSession,
):
    """The trap this test exists for: dismissal survives a re-queue.

    If `dismissed_at` stayed set, the second attempt would fail just as
    silently as the first was loud, and nobody would ever learn that the
    retry achieved nothing.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    row = AccountingFiling(
        tenant_id=umber.id, kind="purchase_invoice", action="copy",
        source="invoice.pdf",
        target=f"{UMBER_ROOT}/2026/12_December/02_Purchase_Invoices_Expenses_Creditors/invoice.pdf",
        status="failed", error="A different file of that name is already in that folder.",
        dedupe_key="probe-dismiss-retry",
    )
    fixture_session.add(row)
    await fixture_session.commit()
    await fixture_session.refresh(row)
    folder = outbox / "files" / str(row.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "invoice.pdf").write_bytes(b"%PDF-1.4 probe")

    await client.post(f"/api/v1/accounting-filings/{row.id}/dismiss", headers=headers)
    hidden = (await client.get("/api/v1/accounting-filings/open", headers=headers)).json()
    assert row.id not in [r["id"] for r in hidden]

    again = await client.post(f"/api/v1/accounting-filings/{row.id}/retry", headers=headers)
    assert again.status_code == 200, again.text
    assert again.json()["dismissed_at"] is None, "a fresh attempt is not pre-dismissed"

    back = (await client.get("/api/v1/accounting-filings/open", headers=headers)).json()
    assert row.id in [r["id"] for r in back], "a re-queued job has to be visible again"


@pytest.mark.asyncio
async def test_a_dismissed_sheet_comes_back_when_the_next_expense_rebuilds_it(
    client: AsyncClient, admin_user: User, outbox: Path, roots, tenants,
    fixture_session: AsyncSession,
):
    """The second re-queue path, and the one that is easy to miss.

    `file_expense_sheet` reuses the row for `expense-sheet:<tenant>:<year>`
    instead of making a new one, so recording any expense puts a dismissed
    sheet back on its way. If the dismissal stuck, the sheet would be queued
    and invisible at the same time.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    row = AccountingFiling(
        tenant_id=umber.id, kind="expense_sheet", action="replace",
        source="Expenses_2026.xlsx",
        target=f"{UMBER_ROOT}/2026/Expenses_2026.xlsx",
        status="failed", error="locked", dedupe_key=f"expense-sheet:{umber.id}:2026",
    )
    fixture_session.add(row)
    await fixture_session.commit()
    await fixture_session.refresh(row)
    await client.post(f"/api/v1/accounting-filings/{row.id}/dismiss", headers=headers)
    # The route wrote through its OWN session. Without this the fixture
    # session keeps serving the row it already has, dismissal and all absent,
    # and the test passes while measuring nothing (it did, under the probe
    # that removed the clearing).
    await fixture_session.refresh(row)
    assert row.dismissed_at is not None, "the row under test was not dismissed at all"

    from app.services import expenses as expense_service

    rebuilt = await expense_service.rebuild_sheet(
        fixture_session, tenant_id=umber.id, year=2026, user_id=admin_user.id
    )
    await fixture_session.commit()
    assert rebuilt is not None and rebuilt.id == row.id, "the sheet row is reused, not replaced"
    assert rebuilt.dismissed_at is None
    assert rebuilt.status == "queued"


# ── A correction pulls the sheet and the file after it (EXP-1c) ──────────────
#
# the operator’s first real round, 2026-12-11: correcting the date or the amount on
# `/finance/incoming/<id>` left the year's sheet showing the old numbers and
# the slip sitting in the old month's folder. Two causes, one per half:
#
#   · `rebuild_sheet` hung on the `/expenses` routes only, and the date and the
#     amount are deliberately NOT editable there — a slip's amount that can be
#     retyped is a sum nobody can rely on. So the one route that can correct
#     them was the one route that did not rebuild.
#   · `dedupe_key` is UNIQUE and the row read `filed`, so no second job was
#     ever created for the new month folder and the file simply stayed put.
#
# The workaround was to switch a category in the Expenses list to something
# else and back, because `PUT /expenses/{id}` does rebuild. The way to make the
# sheet right was to make a second, pointless change.


async def _correct_and_edit(
    client: AsyncClient, headers: dict, expense_id: int, **changes
):
    """The real path: Correct takes the paid slip back to draft, then the edit.

    Not a direct `PUT`: a recorded expense is approved and paid, and every
    write on an incoming invoice is draft-only. Going through Correct is what
    a person does on the page, so it is what the test does.
    """
    r = await client.post(
        f"/api/v1/incoming-invoices/{expense_id}/correct", headers=headers
    )
    assert r.status_code == 200, r.text
    inv = r.json()
    body = {
        "counterparty_name": inv["counterparty_name"],
        "amount": inv["amount"],
        "issue_date": inv["issue_date"],
        "due_date": inv["due_date"],
        "line_items": [],
        **changes,
    }
    return await client.put(
        f"/api/v1/incoming-invoices/{expense_id}", headers=headers, json=body
    )


@pytest.mark.asyncio
async def test_correcting_the_date_of_an_expense_rebuilds_the_year_sheet(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """The sheet is rebuilt WITHOUT ASKING (the operator, 2026-12-13): it is derived
    from these rows and overwritten on every expense anyway, so there is
    nothing in it a person could lose.

    Measured on the BYTES, not on the row's status: a requeued filing that
    carries the old workbook is a sheet that is still wrong, and the status
    would say otherwise.
    """
    headers = auth_headers(admin_user)
    r = await _record(client, headers, amount="100.00", spent_on="2026-03-05")
    assert r.status_code == 201, r.text
    expense_id = r.json()["expense"]["id"]

    sheet = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
    )).first()
    assert sheet is not None, "recording the expense filed no sheet at all"
    before = (outbox / "files" / str(sheet.id) / f"Expenses_{YEAR}.xlsx").read_bytes()

    r = await _correct_and_edit(
        client, headers, expense_id, issue_date="2026-11-20", due_date="2026-11-20",
    )
    assert r.status_code == 200, r.text

    after = (outbox / "files" / str(sheet.id) / f"Expenses_{YEAR}.xlsx").read_bytes()
    assert after != before, "the sheet on disk was not rebuilt after the correction"
    await fixture_session.refresh(sheet)
    assert sheet.status == "queued", "rebuilt but never queued for OneDrive"
    assert any(j["id"] == sheet.id for j in _jobs(outbox)), "no job written for the box"

    # And the new month is what the sheet now says. Read out of the workbook,
    # because "the bytes changed" alone would also be true of a rebuild that
    # merely restamped the "last updated" line.
    with zipfile.ZipFile(io.BytesIO(after)) as book:
        detail = book.read("xl/worksheets/sheet2.xml").decode("utf-8")
        shared = book.read("xl/sharedStrings.xml").decode("utf-8")
    assert "2026-11-20" in detail or "Nov" in shared, "still the old month"


@pytest.mark.asyncio
async def test_correcting_a_date_across_new_year_rebuilds_both_sheets(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """A date correction can cross a year, and then TWO sheets are wrong: the
    amount has to leave one year and appear in the other.

    This is why the route reads the year before the edit. Rebuilding only the
    new year would leave the amount in both, which is the kind of wrong that
    reconciles to nothing and is invisible on screen.

    ⚠️ The first version of this test asserted that a sheet row existed for
    each year, and a probe that rebuilt ONLY the new year passed it. Of course
    it did: the 2026 row was created by recording the expense, so its
    existence says nothing about whether the correction touched it. What is
    measured now is that the OLD year's sheet went out AGAIN — put to `filed`
    first, so going back to `queued` can only have come from the rebuild.
    """
    headers = auth_headers(admin_user)
    r = await _record(client, headers, amount="100.00", spent_on="2026-03-05")
    expense_id = r.json()["expense"]["id"]

    old_sheet = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
    )).first()
    assert old_sheet is not None
    assert old_sheet.dedupe_key.endswith(":2026")
    # Read BEFORE the result: taking in a "filed" clears `files/<id>/`, since
    # the bytes are up and the copy on the box is then only disk.
    before = (outbox / "files" / str(old_sheet.id) / f"Expenses_{YEAR}.xlsx").read_bytes()
    _result(outbox, old_sheet.id, "filed")
    await client.get("/api/v1/accounting-filings/summary", headers=headers)
    await fixture_session.refresh(old_sheet)
    assert old_sheet.status == "filed", "the row under test never reached 'filed'"

    r = await _correct_and_edit(
        client, headers, expense_id, issue_date="2025-12-28", due_date="2025-12-28",
    )
    assert r.status_code == 200, r.text

    rows = {
        row.dedupe_key.rsplit(":", 1)[-1]: row
        for row in (await fixture_session.exec(
            select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
        )).all()
    }
    assert set(rows) == {"2025", "2026"}, f"sheets on file: {sorted(rows)}"

    # 2025 gained the expense.
    assert rows["2025"].status == "queued"
    # And 2026 lost it: the row went out again, and the file on disk changed.
    await fixture_session.refresh(old_sheet)
    assert old_sheet.status == "queued", "the year the expense LEFT was not rebuilt"
    after = (outbox / "files" / str(old_sheet.id) / f"Expenses_{YEAR}.xlsx").read_bytes()
    assert after != before, "the old year's workbook still holds the old numbers"


@pytest.mark.asyncio
async def test_a_corrected_date_says_where_the_slip_should_be_now(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """The document's own page is where a correction happens, so it is where
    the file being in the wrong folder has to be said."""
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05", photo=b"\xff\xd8 slip")
    expense_id = r.json()["expense"]["id"]

    slip = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    assert slip is not None, "the photographed slip was not filed"
    _result(outbox, slip.id, "filed")

    # Nothing to say while the date still matches the folder it went to.
    r = await client.get(
        f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers
    )
    assert r.status_code == 200, r.text
    rows = {f["kind"]: f for f in r.json()["filings"]}
    assert rows["purchase_receipt"]["status"] == "filed"
    assert rows["purchase_receipt"]["should_be_at"] is None

    r = await _correct_and_edit(
        client, headers, expense_id, issue_date="2026-11-20", due_date="2026-11-20",
    )
    assert r.status_code == 200, r.text

    r = await client.get(
        f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers
    )
    row = {f["kind"]: f for f in r.json()["filings"]}["purchase_receipt"]
    assert row["should_be_at"] is not None, "the file is in March and nothing says so"
    assert "/2026/11_November/" in row["should_be_at"], row["should_be_at"]
    # And the NAME carries the corrected date too (the operator, 2026-12-13): the
    # same wrong date wrote the wrong day into the name and put the file in
    # the wrong folder, so one action has to clear both. The first cut of this
    # fixed only the folder and left `…_2026-03-05_…` in `11_November`.
    old_name = row["target"].rsplit("/", 1)[-1]
    new_name = row["should_be_at"].rsplit("/", 1)[-1]
    assert "2026-03-05" in old_name, old_name
    assert "2026-11-20" in new_name, new_name
    assert "2026-03-05" not in new_name, new_name
    # The shop and the filing id are untouched: the id is what keeps the name
    # unique, and the shop is only wrong for a different reason.
    assert new_name.startswith("Grocers_Riverbend_"), new_name
    assert new_name.endswith(f"_{slip.id}.jpg"), new_name


@pytest.mark.asyncio
async def test_moving_the_filed_slip_queues_a_move_out_of_the_old_folder(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """The offered action. One row, not a second: `dedupe_key` is the
    document's identity and is UNIQUE, so the history of where this document
    went belongs on the row that represents it."""
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05", photo=b"\xff\xd8 slip")
    expense_id = r.json()["expense"]["id"]
    slip = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    _result(outbox, slip.id, "filed")
    await client.get(f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers)
    await fixture_session.refresh(slip)
    old_target = slip.target
    assert "/03_March/" in old_target, old_target

    await _correct_and_edit(
        client, headers, expense_id, issue_date="2026-11-20", due_date="2026-11-20",
    )
    r = await client.post(
        f"/api/v1/accounting-filings/{slip.id}/relocate", headers=headers
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["action"] == "move"
    assert out["status"] == "queued"
    assert "/11_November/" in out["target"]
    assert out["should_be_at"] is None, "still offering a move it just queued"

    job = {j["id"]: j for j in _jobs(outbox)}[slip.id]
    assert job["action"] == "move"
    assert job["source"] == old_target, "the box must be told where the file is now"
    assert job["target"] == out["target"]

    # Rows, not row: exactly one filing still represents this slip.
    rows = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_a_slip_in_the_right_folder_cannot_be_moved(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """409 rather than a job that moves a file onto itself, which the box
    would refuse as a name collision and report as a failure a person then has
    to understand."""
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05", photo=b"\xff\xd8 slip")
    expense_id = r.json()["expense"]["id"]
    slip = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    _result(outbox, slip.id, "filed")
    await client.get(f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers)

    r = await client.post(
        f"/api/v1/accounting-filings/{slip.id}/relocate", headers=headers
    )
    assert r.status_code == 409, r.text
    assert "already in the right folder" in r.json()["detail"]


@pytest.mark.asyncio
async def test_only_a_file_that_actually_landed_can_be_moved(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """A queued job is still going to the place its row names, and a failed
    one has a file that never arrived. Neither is in the wrong folder, so
    neither is offered a move, and asking for one is refused.
    """
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05", photo=b"\xff\xd8 slip")
    expense_id = r.json()["expense"]["id"]
    slip = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    await _correct_and_edit(
        client, headers, expense_id, issue_date="2026-11-20", due_date="2026-11-20",
    )

    r = await client.get(
        f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers
    )
    row = {f["kind"]: f for f in r.json()["filings"]}["purchase_receipt"]
    assert row["status"] == "queued"
    assert row["should_be_at"] is None, "offered a move for a file that is not up yet"

    r = await client.post(
        f"/api/v1/accounting-filings/{slip.id}/relocate", headers=headers
    )
    assert r.status_code == 409, r.text
    assert "filed document" in r.json()["detail"]


@pytest.mark.asyncio
async def test_the_year_sheet_is_never_offered_a_move(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """It belongs to no document and to no month: its target is
    `<root>/<yyyy>/Expenses_<yyyy>.xlsx` and is recomputed from scratch on
    every rebuild. Asking where it "should be" has no answer, and an answer
    would offer to move a file that is about to be overwritten anyway.
    """
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05")
    expense_id = r.json()["expense"]["id"]
    sheet = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "expense_sheet")
    )).first()
    _result(outbox, sheet.id, "filed")
    await client.get(f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers)
    await fixture_session.refresh(sheet)

    assert await af.misfiled_target(fixture_session, sheet) is None
    assert await af.expected_target(fixture_session, sheet) is None
    r = await client.post(
        f"/api/v1/accounting-filings/{sheet.id}/relocate", headers=headers
    )
    assert r.status_code == 409, r.text


# ── The name carries the date too (EXP-1c, the operator 2026-12-13) ────────────────

def test_a_generated_name_takes_the_corrected_date():
    """`redated_name` swaps the date in a name THIS system produced."""
    assert af.redated_name(
        "Grocers_Riverbend_2026-03-05_10.jpg", day=date(2026, 11, 20), filing_id=10
    ) == "Grocers_Riverbend_2026-11-20_10.jpg"
    # A proof of payment keeps its marker, the shop keeps its slug, the id
    # keeps the name unique.
    assert af.redated_name(
        "POP_Hansen_Workwear_2026-12-01_39.pdf", day=date(2026, 12, 9), filing_id=39
    ) == "POP_Hansen_Workwear_2026-12-09_39.pdf"
    # Already right: returned untouched, so nothing is "corrected" into the
    # same value and offered as a move.
    assert af.redated_name(
        "Receipt_2026-03-05_10.jpg", day=date(2026, 3, 5), filing_id=10
    ) == "Receipt_2026-03-05_10.jpg"


@pytest.mark.parametrize("name", [
    # A supplier's own name. It carries the invoice number the accountants
    # search by and no date at all, so it is not wrong for this reason.
    "Tax Invoice INA10001.PDF",
    "Grocers_Riverbend.jpg",
    # The shape is right but the id belongs to another row — never touch a
    # name on the strength of a pattern alone.
    "Grocers_Riverbend_2026-03-05_11.jpg",
    # Not a date we would ever write: the whole point of the ISO form is that
    # `111226` reads as two different days.
    "Receipt_111226_10.jpg",
])
def test_a_name_we_did_not_generate_is_never_renamed(name):
    assert af.redated_name(name, day=date(2026, 11, 20), filing_id=10) == name


@pytest.mark.asyncio
async def test_a_day_correction_inside_one_month_still_offers_the_fix(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots
):
    """The folder is right and the NAME is wrong, which the folder-only
    version of this could not see at all: both paths were equal, so
    `should_be_at` stayed null and the wrong date sat in the name forever.
    """
    headers = auth_headers(admin_user)
    r = await _record(client, headers, spent_on="2026-03-05", photo=b"\xff\xd8 slip")
    expense_id = r.json()["expense"]["id"]
    slip = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).first()
    _result(outbox, slip.id, "filed")
    await client.get(f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers)

    # Same month, different day.
    await _correct_and_edit(
        client, headers, expense_id, issue_date="2026-03-21", due_date="2026-03-21",
    )
    r = await client.get(
        f"/api/v1/accounting-filings/incoming/{expense_id}", headers=headers
    )
    row = {f["kind"]: f for f in r.json()["filings"]}["purchase_receipt"]
    assert row["should_be_at"] is not None, "a wrong date in the name went unnoticed"
    assert "/03_March/" in row["should_be_at"], "the month was right and must stay"
    assert row["should_be_at"].rsplit("/", 1)[-1].count("2026-03-21") == 1

    r = await client.post(
        f"/api/v1/accounting-filings/{slip.id}/relocate", headers=headers
    )
    assert r.status_code == 200, r.text
    job = {j["id"]: j for j in _jobs(outbox)}[slip.id]
    assert job["action"] == "move"
    assert "2026-03-05" in job["source"], job["source"]
    assert "2026-03-21" in job["target"], job["target"]
    # rclone moveto does the move and the rename in one call, so this is still
    # one job and not a move followed by a rename that could half-fail.
    assert job["source"].rsplit("/", 1)[0] == job["target"].rsplit("/", 1)[0]
