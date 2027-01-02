"""FIN-FILE-1 — sent and paid invoices land in the accountants' OneDrive folders.

The host half (rclone) is not here; it is `deploy/bf2-accounting-filing.sh`.
What these tests pin down is the ERP half: which job is written, with which
target path, when — and that a result file coming back is taken in.
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.conftest import auth_headers, create_user_with_modules
from tests.test_intercompany_invoices import _invoice_to, own_companies  # noqa: F401 (fixture)
from app.models.accounting_filing import AccountingFiling
from app.models.document_intake import DocumentIntakeFolder
from app.models.incoming_invoice import IncomingInvoice
from app.models.payment import Payment
from app.models.user import User
from app.services import accounting_filing as af

UMBER_ROOT = "onedrive:Company Documents/Umber Works/Accounting"
FERN42_ROOT = "onedrive:Company Documents/Fern42 Pty Ltd/Accounting"


@pytest_asyncio.fixture(autouse=True)
async def no_filings_left_behind(fixture_session: AsyncSession):
    """`sync()` re-publishes EVERY queued row whose job file is missing — the
    right thing on the box, where a lost job must not stay lost. In this file
    it means a row queued by one test reappears as a job in the next test's
    outbox. So nothing survives a test."""
    yield
    for row in (await fixture_session.exec(select(AccountingFiling))).all():
        await fixture_session.delete(row)
    await fixture_session.commit()


@pytest.fixture
def outbox(monkeypatch, tmp_path) -> Path:
    from app.core import config
    monkeypatch.setattr(config.settings, "accounting_outbox_path", str(tmp_path))
    return tmp_path


@pytest_asyncio.fixture
async def roots(fixture_session: AsyncSession, tenants):
    """Both companies get their accounting folder — and lose it again.

    `tenants` is session-scoped: a root left behind would switch filing on
    for every later test that happens to set an outbox.
    """
    umber, fern42 = tenants
    for t, root in ((umber, UMBER_ROOT), (fern42, FERN42_ROOT)):
        t.settings = {**(t.settings or {}), af.ACCOUNTING_ROOT_SETTINGS_KEY: root}
        fixture_session.add(t)
    await fixture_session.commit()
    yield
    for t in (umber, fern42):
        t.settings = {k: v for k, v in (t.settings or {}).items() if k != af.ACCOUNTING_ROOT_SETTINGS_KEY}
        fixture_session.add(t)
    await fixture_session.commit()


def _jobs(outbox: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((outbox / "jobs").glob("*.json"))]


def _result(
    outbox: Path, filing_id: int, status: str = "filed", error: str | None = None, revision: int = 0,
) -> None:
    (outbox / "results").mkdir(exist_ok=True)
    (outbox / "results" / f"{filing_id}.json").write_text(
        json.dumps({"id": filing_id, "revision": revision, "status": status, "error": error})
    )


# ── The folder rule ──────────────────────────────────────────────────────────

def test_month_folder_matches_the_accountants_structure():
    assert af.month_folder(date(2026, 10, 28)) == "2026/10_October"
    assert af.month_folder(date(2027, 1, 3)) == "2027/01_January"


def test_target_is_built_from_the_document_date():
    """Issued 28 October, paid in November: October (decision 2026-10-23)."""
    assert af.target_path(UMBER_ROOT, af.KIND_SALES, date(2026, 10, 28), "INV_U2026102811.pdf") == (
        f"{UMBER_ROOT}/2026/10_October/01_Sales_Invoices_Debtors/INV_U2026102811.pdf"
    )


def test_file_names_lose_paths_but_keep_the_supplier_number():
    assert af.safe_filename("../../etc/passwd") == "passwd"
    assert af.safe_filename("C:\\Temp\\B10 TAX:INVOICE.pdf") == "B10 TAX_INVOICE.pdf"


@pytest.mark.parametrize("bad", [
    "C:\\Users\\someone\\OneDrive\\Company Documents\\Umber Works\\Accounting",
    "C:/Users/someone/OneDrive/Accounting",
    "Company Documents/Umber Works/Accounting",
    "onedrive:Project/../../secrets",
    "/srv/../etc",
    "/",
    "onedrive:",
])
def test_a_root_must_be_an_rclone_path(bad):
    with pytest.raises(af.FilingRefused):
        af.normalise_root(bad)


@pytest.mark.parametrize("good, stored", [
    ("onedrive:Company Documents/Acme Ltd/Accounting/", "onedrive:Company Documents/Acme Ltd/Accounting"),
    # the test box-1 ③: a server with an absolute path, and a folder on the box itself.
    # Both were refused until 2026-11-18, which kept every target but a cloud
    # remote out (blueprint E74).
    ("nas:/volume1/accounting", "nas:/volume1/accounting"),
    ("/srv/accounting/", "/srv/accounting"),
])
def test_any_rclone_target_is_a_root(good, stored):
    assert af.normalise_root(good) == stored


@pytest.mark.asyncio
async def test_company_settings_refuse_a_windows_path(client: AsyncClient, admin_user: User, tenants):
    umber, _ = tenants
    r = await client.put(f"/api/v1/tenants/{umber.id}", headers=auth_headers(admin_user), json={
        "accounting_root": "C:\\Users\\someone\\OneDrive\\Company Documents",
    })
    assert r.status_code == 400
    assert "onedrive:" in r.json()["detail"]


# ── Sending ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sending_files_into_debtors(
    client: AsyncClient, admin_user: User, outbox, roots, own_companies
):
    """Any customer. Here the other own company, which also files a second copy."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    r = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert r.status_code == 200, r.text

    jobs = {j["target"]: j for j in _jobs(outbox)}
    debtors = f"{UMBER_ROOT}/2026/07_July/01_Sales_Invoices_Debtors/{inv['invoice_number']}.pdf"
    creditors = f"{FERN42_ROOT}/2026/07_July/02_Purchase_Invoices_Expenses_Creditors/{inv['invoice_number']}.pdf"
    assert set(jobs) == {debtors, creditors}, (
        "an invoice to our own other company lies in BOTH folders, as INV_U2026090101 does by hand"
    )
    job = jobs[debtors]
    assert job["action"] == "copy"
    pdf = outbox / "files" / str(job["id"]) / job["source"]
    assert pdf.read_bytes().startswith(b"%PDF"), "the job must carry the rendered invoice"


@pytest.mark.asyncio
async def test_without_a_root_sending_files_nothing(
    client: AsyncClient, admin_user: User, outbox, own_companies
):
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    r = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert r.status_code == 200, r.text
    assert _jobs(outbox) == []


@pytest.mark.asyncio
async def test_filing_the_same_invoice_twice_is_one_job(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots, own_companies
):
    """Mark as sent, then mail it: the dedupe key is a UNIQUE column, not a loop."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    from app.models.invoice import Invoice
    row = await fixture_session.get(Invoice, inv["id"])
    again = await af.file_sent_invoice(fixture_session, row, b"%PDF-again", None)
    await fixture_session.commit()
    rows = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.invoice_id == inv["id"])
    )).all()
    assert len(rows) == 2 and {r.id for r in again} == {r.id for r in rows}


# ── Results ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_result_is_taken_in_and_a_failure_can_be_retried(
    client: AsyncClient, admin_user: User, outbox, roots, own_companies
):
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    filing_id = min(j["id"] for j in _jobs(outbox))

    # The host ran it and failed; it deletes the job when it writes a result.
    (outbox / "jobs" / f"{filing_id}.json").unlink()
    _result(outbox, filing_id, "failed", "a different file with this name already exists")

    r = await client.get(f"/api/v1/accounting-filings/invoice/{inv['id']}", headers=headers)
    assert r.status_code == 200, r.text
    mine = next(f for f in r.json()["filings"] if f["id"] == filing_id)
    assert mine["status"] == "failed"
    assert "already exists" in mine["error"]
    assert not (outbox / "results" / f"{filing_id}.json").exists(), "a result is read once"

    r = await client.post(f"/api/v1/accounting-filings/{filing_id}/retry", headers=headers)
    assert r.status_code == 200, r.text
    assert (outbox / "jobs" / f"{filing_id}.json").exists(), "retry must publish the job again"

    _result(outbox, filing_id, "filed", revision=1)  # the second attempt
    r = await client.get(f"/api/v1/accounting-filings/invoice/{inv['id']}", headers=headers)
    mine = next(f for f in r.json()["filings"] if f["id"] == filing_id)
    assert mine["status"] == "filed"
    assert not (outbox / "files" / str(filing_id)).exists(), "the copy is cleared once it is up"


# ── Paying an incoming invoice ───────────────────────────────────────────────

@pytest_asyncio.fixture
async def intake_payable(fixture_session: AsyncSession, tenants):
    """A supplier invoice the folder watcher imported from "Invoices to be paid"."""
    umber, _ = tenants
    folder = DocumentIntakeFolder(
        tenant_id=umber.id,
        remote_path="onedrive:Company Documents/Umber Works/Accounting/Creditors/Invoices to be paid (test)",
    )
    fixture_session.add(folder)
    await fixture_session.commit()
    await fixture_session.refresh(folder)
    inv = IncomingInvoice(
        tenant_id=umber.id,
        counterparty_name="Timber Warehouse",
        amount=Decimal("845.50"),
        currency="ZAR",
        issue_date=date(2026, 9, 30),
        due_date=date(2026, 10, 7),
        status="approved",
        external_ref=f"{folder.remote_path}/B10000000000001_TAX_INVOICE.pdf",
    )
    fixture_session.add(inv)
    await fixture_session.commit()
    await fixture_session.refresh(inv)
    inv_id, ref = inv.id, inv.external_ref
    yield inv_id, ref
    await fixture_session.delete(folder)
    await fixture_session.commit()


@pytest.mark.asyncio
async def test_paying_moves_the_document_out_of_the_to_pay_folder(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots, intake_payable
):
    inv_id, ref = intake_payable
    headers = auth_headers(admin_user)

    # A deposit is not the moment it leaves the to-pay list.
    r = await client.post(f"/api/v1/incoming-invoices/{inv_id}/payments", headers=headers,
                          json={"amount": "100", "paid_on": "2026-10-03"})
    assert r.status_code == 201, r.text
    assert _jobs(outbox) == []

    r = await client.post(f"/api/v1/incoming-invoices/{inv_id}/payments", headers=headers,
                          json={"amount": "745.50", "paid_on": "2026-10-05"})
    assert r.status_code == 201, r.text
    [job] = _jobs(outbox)
    assert job["action"] == "move"
    assert job["source"] == ref
    # Issued 30 September → September, although paid in October.
    assert job["target"] == (
        f"{UMBER_ROOT}/2026/09_September/02_Purchase_Invoices_Expenses_Creditors/"
        "B10000000000001_TAX_INVOICE.pdf"
    )

    # Once it has moved, the invoice points at where the document is now.
    (outbox / "jobs" / f"{job['id']}.json").unlink()
    _result(outbox, job["id"])
    r = await client.get(f"/api/v1/accounting-filings/incoming/{inv_id}", headers=headers)
    assert r.json()["filings"][0]["status"] == "filed"
    row = (await fixture_session.exec(
        select(IncomingInvoice).where(IncomingInvoice.id == inv_id)
        .execution_options(populate_existing=True)
    )).one()
    assert row.external_ref == job["target"]


@pytest.mark.asyncio
async def test_a_proof_of_payment_goes_by_the_payment_month(
    client: AsyncClient, admin_user: User, outbox, roots, intake_payable
):
    inv_id, _ = intake_payable
    headers = auth_headers(admin_user)
    r = await client.post(
        f"/api/v1/accounting-filings/incoming/{inv_id}/upload", headers=headers,
        data={"proof_of_payment": "true", "paid_on": "2026-11-02"},
        files={"file": ("POP Builders.pdf", b"%PDF-pop", "application/pdf")},
    )
    assert r.status_code == 201, r.text
    [job] = _jobs(outbox)
    assert job["target"] == f"{UMBER_ROOT}/2026/11_November/05_Proof_of_Payments/POP Builders.pdf"


@pytest.mark.asyncio
async def test_an_upload_without_a_root_says_where_to_set_it(
    client: AsyncClient, admin_user: User, outbox, intake_payable
):
    inv_id, _ = intake_payable
    r = await client.post(
        f"/api/v1/accounting-filings/incoming/{inv_id}/upload", headers=auth_headers(admin_user),
        files={"file": ("x.pdf", b"%PDF", "application/pdf")},
    )
    assert r.status_code == 400
    assert "Administration > Company" in r.json()["detail"]


# ── Tenant isolation ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_another_company_cannot_see_or_feed_the_filings(
    client: AsyncClient, admin_user: User, outbox, roots, intake_payable, tenants
):
    """A Fern42-only finance user and an Umber supplier invoice."""
    _, fern42 = tenants
    inv_id, _ = intake_payable
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id, "filing-fern42-only@example.com",
        modules={"finance": "manage"},
    )
    r = await client.get(f"/api/v1/accounting-filings/incoming/{inv_id}", headers=headers)
    assert r.status_code in (403, 404)
    r = await client.post(
        f"/api/v1/accounting-filings/incoming/{inv_id}/upload", headers=headers,
        files={"file": ("x.pdf", b"%PDF", "application/pdf")},
    )
    assert r.status_code in (403, 404)
    assert _jobs(outbox) == []


# ── Deleting what was filed ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_withdrawing_a_filed_invoice_keeps_the_filing_as_history(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, outbox, roots, own_companies
):
    """Found in the browser run-through, not by the suite: withdrawing a filed
    invoice to our own other company answered 500. Unsend deletes the payable,
    and the Creditors filing still pointed at it.

    The file is in OneDrive either way (nothing here ever deletes there), so
    the filing row stays with its path and loses only the pointer."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    r = await client.post(f"/api/v1/invoices/{inv['id']}/unsend", headers=headers)
    assert r.status_code == 200, r.text
    r = await client.delete(f"/api/v1/invoices/{inv['id']}", headers=headers)
    assert r.status_code == 204, r.text

    rows = (await fixture_session.exec(
        select(AccountingFiling)
        .where(AccountingFiling.target.contains(inv["invoice_number"]))  # type: ignore[attr-defined]
        .execution_options(populate_existing=True)
    )).all()
    assert len(rows) == 2, "both filings survive as history"
    assert all(r.invoice_id is None and r.incoming_invoice_id is None for r in rows)


@pytest.mark.asyncio
async def test_removing_a_payment_with_a_filed_pop_works(
    client: AsyncClient, admin_user: User, outbox, roots, intake_payable
):
    inv_id, _ = intake_payable
    headers = auth_headers(admin_user)
    r = await client.post(f"/api/v1/incoming-invoices/{inv_id}/payments", headers=headers,
                          json={"amount": "100", "paid_on": "2026-10-03"})
    payment_id = r.json()["payments"][0]["id"]
    r = await client.post(
        f"/api/v1/accounting-filings/incoming/{inv_id}/upload", headers=headers,
        data={"proof_of_payment": "true", "paid_on": "2026-10-03", "payment_id": str(payment_id)},
        files={"file": ("pop.pdf", b"%PDF-pop", "application/pdf")},
    )
    assert r.status_code == 201, r.text
    r = await client.delete(f"/api/v1/payments/{payment_id}", headers=headers)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_the_host_user_can_clear_what_the_backend_wrote(
    client: AsyncClient, admin_user: User, outbox, roots, own_companies
):
    """First real filing, 2026-10-23: the backend (root in its container)
    created `jobs/` as root 0755, and the host script (the bot) could not
    remove the finished job — `Permission denied` every minute. Unlinking
    needs write permission on the DIRECTORY."""
    import stat
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    (outbox / "jobs").mkdir()
    (outbox / "jobs").chmod(0o755)  # what an older version left behind
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)

    job = _jobs(outbox)[0]
    for d in (outbox / "jobs", outbox / "files", outbox / "files" / str(job["id"])):
        assert stat.S_IMODE(d.stat().st_mode) == 0o777, f"{d.name} must be writable for the host user"


# ── The name a phone gives every photo (EXP-1 follow-up, 2026-12-11) ─────────

def test_a_suppliers_own_file_name_is_never_touched():
    assert af.filing_filename(
        "B10 Invoice 100022.pdf", kind=af.KIND_PURCHASE, day=date(2026, 12, 9), filing_id=38
    ) == "B10 Invoice 100022.pdf"
    assert af.is_generic_upload_name("B10 Invoice 100022.pdf") is False


@pytest.mark.parametrize("given", [
    "image.jpg", "IMAGE.JPG", "photo.jpeg", "IMG_1234.jpg", "scan.pdf",
    "document (2).pdf", "receipt", "untitled.png",
    "IMG-20261211-WA0001.jpg",            # WhatsApp
    "PXL_20261211_081530123.jpg",         # Pixel
    "Screenshot_2026-12-11-08-15-30.png",
])
def test_a_name_a_camera_invented_is_replaced(given):
    assert af.is_generic_upload_name(given) is True


def test_the_replacement_carries_the_date_and_the_filing_id():
    """Two slips in one month must not land on one path. The id is the unique
    part rather than a clock: two expenses in the same second cannot collide,
    and a retry of the same job still aims at the same file."""
    assert af.filing_filename(
        "image.jpg", kind=af.KIND_RECEIPT, day=date(2026, 12, 9), filing_id=38
    ) == "Receipt_2026-12-09_38.jpg"
    assert af.filing_filename(
        "image.jpg", kind=af.KIND_POP, day=date(2026, 12, 9), filing_id=41
    ) == "Proof_of_Payment_2026-12-09_41.jpg"


def test_the_shop_leads_the_name_when_we_know_it():
    """the operator, 2026-12-11: a folder of `Receipt_<date>_<id>` says who was paid
    only to somebody holding the database."""
    assert af.filing_filename(
        "image.jpg", kind=af.KIND_RECEIPT, day=date(2026, 12, 9), filing_id=38,
        label="Copper Grill Millbrook",
    ) == "Copper_Grill_Millbrook_2026-12-09_38.jpg"
    # The bracketed legal name the reader puts in the field is dropped.
    assert af.filing_filename(
        "image.jpg", kind=af.KIND_RECEIPT, day=date(2026, 12, 1), filing_id=39,
        label="Hansen Workwear (Workwear Barn (Pty) Ltd)",
    ) == "Hansen_Workwear_2026-12-01_39.jpg"
    # A proof of payment keeps its marker: same supplier, same day, and out of
    # its folder it would otherwise not say what it is.
    assert af.filing_filename(
        "image.jpg", kind=af.KIND_POP, day=date(2026, 12, 9), filing_id=41,
        label="Copper Grill Millbrook",
    ) == "POP_Copper_Grill_Millbrook_2026-12-09_41.jpg"
    # A supplier's own file name still wins over everything.
    assert af.filing_filename(
        "B10 Invoice 100022.pdf", kind=af.KIND_PURCHASE, day=date(2026, 12, 9),
        filing_id=40, label="Timber Warehouse",
    ) == "B10 Invoice 100022.pdf"


@pytest.mark.parametrize("given, expected", [
    ("Copper Grill Millbrook", "Copper_Grill_Millbrook"),
    ("Hansen Workwear (Workwear Barn (Pty) Ltd)", "Hansen_Workwear"),
    ("Gadget Corner (GC Millbrook)", "Gadget_Corner"),
    ("Pick n Pay / Clicks & Co.", "Pick_n_Pay_Clicks_Co"),
    ("Café Südstrasse", "Cafe_Sudstrasse"),     # folded, not mangled
    ("(Pty) Ltd", "Ltd"),                       # the bracket goes, the rest stays
    ("   ", None),
    (None, None),
])
def test_what_a_shop_name_becomes_in_a_file_name(given, expected):
    assert af.supplier_slug(given) == expected


def test_a_very_long_shop_name_is_cut_without_a_trailing_underscore():
    slug = af.supplier_slug("Riverbend Water Works and General Supplies Proprietary Limited")
    assert len(slug) <= af.MAX_LABEL_CHARS
    assert not slug.endswith("_")


@pytest.mark.asyncio
async def test_two_phone_photos_in_one_month_do_not_collide(
    client: AsyncClient, admin_user: User, outbox, roots, fixture_session: AsyncSession, tenants
):
    """The measured failure, as a test.

    On 2026-12-11 one filing (Gadget Corner) took
    `…/2026/12_December/03_Purchase_Receipts_Slips/image.jpg` and the next
    (Copper Grill) came back from the host as "A different
    file named 'image.jpg' is already in that folder." Both photos came off
    the same phone, which calls every one of them `image.jpg`.

    The third one is the harder case and not hypothetical either: the SAME
    shop on the SAME day, where the supplier in the name no longer separates
    anything and only the filing id does.
    """
    headers = auth_headers(admin_user)
    shops = [
        ("365.00", "Gadget Corner", "Gadget_Corner"),
        ("690.00", "Copper Grill", "Copper_Grill"),
        ("88.00", "Copper Grill", "Copper_Grill"),
    ]
    for amount, paid_to, _ in shops:
        r = await client.post(
            "/api/v1/expenses", headers=headers,
            data={
                "amount": amount, "spent_on": "2026-12-09", "paid_to": paid_to,
                "paid_with": "company_card", "tenant_id": str(tenants[0].id),
            },
            files={"file": ("image.jpg", b"\xff\xd8\xff-not-really-a-jpeg" + amount.encode(),
                            "image/jpeg")},
        )
        assert r.status_code == 201, r.text
        assert r.json()["filing_note"] is None

    rows = (await fixture_session.exec(
        select(AccountingFiling).where(AccountingFiling.kind == "purchase_receipt")
    )).all()
    targets = sorted(r.target for r in rows)
    assert len(targets) == 3
    assert len(set(targets)) == 3, f"slips aim at the same file: {targets}"
    folder = f"{UMBER_ROOT}/2026/12_December/03_Purchase_Receipts_Slips"
    expected = sorted(
        f"{folder}/{slug}_2026-12-09_{row.id}.jpg"
        for row, (_, _, slug) in zip(sorted(rows, key=lambda r: r.id), shops)
    )
    assert targets == expected
    for row in rows:
        # The bytes in the outbox are under the name the job asks for, or the
        # host finds nothing to upload.
        assert (outbox / "files" / str(row.id) / row.source).is_file()
        assert row.source == row.target.rsplit("/", 1)[-1]


@pytest.mark.asyncio
async def test_retrying_a_collided_slip_picks_a_new_name(
    client: AsyncClient, admin_user: User, outbox, roots, fixture_session: AsyncSession, tenants
):
    """A retry has to rename, or it sends the job that failed, unchanged.

    `publish()` builds the job file from the row's STORED source and target,
    and the new name is produced in `_queue()`, which a retry never reaches.
    A filing on the production box (Copper Grill) is the row this
    is about: it came back "A different file named 'image.jpg' is already in
    that folder", and pressing Retry would have asked for the same path again.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    inv = IncomingInvoice(
        tenant_id=umber.id, counterparty_name="Copper Grill Millbrook",
        amount=Decimal("690.00"), currency="ZAR",
        issue_date=date(2026, 12, 9), due_date=date(2026, 12, 9),
        document_kind="payment_slip", status="approved",
    )
    fixture_session.add(inv)
    await fixture_session.commit()
    await fixture_session.refresh(inv)

    # The row as EXP-1 left it on production: a generic name, already failed.
    filing = AccountingFiling(
        tenant_id=umber.id, kind="purchase_receipt", incoming_invoice_id=inv.id,
        action="copy", source="image.jpg",
        target=f"{UMBER_ROOT}/2026/12_December/03_Purchase_Receipts_Slips/image.jpg",
        status="failed", error="A different file named 'image.jpg' is already in that folder.",
        dedupe_key=f"purchase:incoming:{inv.id}",
    )
    fixture_session.add(filing)
    await fixture_session.commit()
    await fixture_session.refresh(filing)
    folder = outbox / "files" / str(filing.id)
    folder.mkdir(parents=True)
    (folder / "image.jpg").write_bytes(b"\xff\xd8\xff-the-slip")

    r = await client.post(f"/api/v1/accounting-filings/{filing.id}/retry", headers=headers)
    assert r.status_code == 200, r.text

    await fixture_session.refresh(filing)
    assert filing.target.endswith(f"/Copper_Grill_Millbrook_2026-12-09_{filing.id}.jpg"), filing.target
    assert filing.source == f"Copper_Grill_Millbrook_2026-12-09_{filing.id}.jpg"
    assert (folder / filing.source).read_bytes() == b"\xff\xd8\xff-the-slip"
    assert not (folder / "image.jpg").exists(), "the old name would leave two copies"
    job = json.loads((outbox / "jobs" / f"{filing.id}.json").read_text())
    assert job["target"] == filing.target and job["source"] == filing.source


@pytest.mark.asyncio
async def test_a_retry_never_renames_a_suppliers_own_file(
    client: AsyncClient, admin_user: User, outbox, roots, own_companies
):
    """The other half of the rule: `B10…_TAX_INVOICE.pdf` carries the invoice
    number the accountants search by, so a retry leaves it exactly as it is."""
    _, fern42_co = own_companies
    headers = auth_headers(admin_user)
    inv = await _invoice_to(client, headers, fern42_co.id)
    await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    filing_id = min(j["id"] for j in _jobs(outbox))
    before = _jobs(outbox)[0]["target"]

    (outbox / "jobs" / f"{filing_id}.json").unlink()
    _result(outbox, filing_id, "failed", "OneDrive was unreachable")
    await client.get(f"/api/v1/accounting-filings/invoice/{inv['id']}", headers=headers)

    r = await client.post(f"/api/v1/accounting-filings/{filing_id}/retry", headers=headers)
    assert r.status_code == 200, r.text
    assert json.loads((outbox / "jobs" / f"{filing_id}.json").read_text())["target"] == before


@pytest.mark.asyncio
async def test_a_retried_proof_of_payment_is_named_by_the_payment_day(
    client: AsyncClient, admin_user: User, outbox, roots, fixture_session: AsyncSession, tenants
):
    """A POP sits in the month the MONEY moved, not the month of the invoice,
    so its name has to use the payment's date or it disagrees with the folder
    it is in. Both ids are on the row, which is why the order in
    `_document_day` is a rule and not an accident."""
    umber, _ = tenants
    inv = IncomingInvoice(
        tenant_id=umber.id, counterparty_name="Timber Warehouse",
        amount=Decimal("845.50"), currency="ZAR",
        issue_date=date(2026, 9, 30), due_date=date(2026, 10, 7), status="approved",
    )
    fixture_session.add(inv)
    await fixture_session.commit()
    await fixture_session.refresh(inv)
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv.id}/payments", headers=auth_headers(admin_user),
        json={"amount": "845.50", "paid_on": "2026-10-07"},
    )
    assert r.status_code in (200, 201), r.text
    payment_id = (await fixture_session.exec(
        select(Payment).where(Payment.incoming_invoice_id == inv.id)
    )).first().id

    filing = AccountingFiling(
        tenant_id=umber.id, kind="proof_of_payment", incoming_invoice_id=inv.id,
        payment_id=payment_id, action="copy", source="image.jpg",
        target=f"{UMBER_ROOT}/2026/10_October/05_Proof_of_Payments/image.jpg",
        status="failed", error="A different file named 'image.jpg' is already in that folder.",
        dedupe_key=f"pop:incoming:{inv.id}:{payment_id}:image.jpg",
    )
    fixture_session.add(filing)
    await fixture_session.commit()
    await fixture_session.refresh(filing)
    folder = outbox / "files" / str(filing.id)
    folder.mkdir(parents=True)
    (folder / "image.jpg").write_bytes(b"\xff\xd8\xff-the-pop")

    r = await client.post(
        f"/api/v1/accounting-filings/{filing.id}/retry", headers=auth_headers(admin_user)
    )
    assert r.status_code == 200, r.text
    await fixture_session.refresh(filing)
    # 7 October, the payment — not 30 September, the invoice.
    assert filing.target.endswith(f"/POP_Timber_Warehouse_2026-10-07_{filing.id}.jpg"), filing.target


@pytest.mark.parametrize("given", [
    "B10000000000001_TAX_INVOICE.pdf",   # a hardware store, the invoice number is the name
    "IMG Solutions Invoice 4471.pdf",    # a supplier whose name starts like a camera's
    "Invoice 4471.pdf",
    "INV_U2026102811.pdf",
    "imgur-logo.png",
])
def test_a_name_with_something_in_it_is_kept(given):
    assert af.is_generic_upload_name(given) is False
