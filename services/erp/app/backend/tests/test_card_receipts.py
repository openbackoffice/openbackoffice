"""BOT-BELEG-1 — a card receipt from the bot ends up in `03_Purchase_Receipts_Slips`.

the operator pays in a shop with the Umber card, photographs the slip and sends it to
the bot. After his ✅ the bot drops the photo into a folder ON THE BOX (the operator,
2026-10-29: no extra OneDrive inbox — "es bleibt der 03"). From there it is an
ordinary intake document with two differences, both set on the folder:

  * `box:<name>` as its path: nothing to mirror, the files are already here.
  * `receipts_paid_by`: what lands here is money already spent, so a cleanly
    read slip is booked as a paid payment slip at once, and FIN-FILE-1 files it
    by the slip's own date — the bot cannot know that date, the ERP reads it.

What a doubtful reading does is the other half: it stays a flagged draft and
nothing is booked or filed until a person records it as paid.
"""
import itertools
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import config
from app.models.accounting_filing import AccountingFiling
from app.models.document_intake import DocumentIntakeFile, DocumentIntakeFolder
from app.models.incoming_invoice import IncomingInvoice
from app.models.payment import Payment
from app.models.user import User
from app.services import accounting_filing as af
from app.services import document_intake
from app.services.document_scanner import DocumentScanError, ScannedInvoice
from tests.conftest import auth_headers

UMBER_ROOT = "onedrive:Company Documents/Umber Works/Accounting"
SLIP = "Receipt_2026-10-29_101500.jpg"
PHOTO = b"\xff\xd8\xff\xe0 a phone photo of a till slip"


# ── Fixtures ─────────────────────────────────────────────────────

@pytest_asyncio.fixture(autouse=True)
async def no_filings_left_behind(fixture_session: AsyncSession):
    """Same reason as in test_accounting_filing: sync() re-publishes every
    queued row, so a row left here would turn up in the next test's outbox."""
    yield
    for row in (await fixture_session.exec(select(AccountingFiling))).all():
        await fixture_session.delete(row)
    await fixture_session.commit()


@pytest.fixture
def intake_dir(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "intake"
    path.mkdir()
    monkeypatch.setattr(config.settings, "document_intake_path", str(path))
    return path


@pytest.fixture
def outbox(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "outbox"
    path.mkdir()
    monkeypatch.setattr(config.settings, "accounting_outbox_path", str(path))
    return path


@pytest_asyncio.fixture
async def umber_root(fixture_session: AsyncSession, tenants):
    umber, _ = tenants
    umber.settings = {**(umber.settings or {}), af.ACCOUNTING_ROOT_SETTINGS_KEY: UMBER_ROOT}
    fixture_session.add(umber)
    await fixture_session.commit()
    yield
    umber.settings = {k: v for k, v in (umber.settings or {}).items()
                      if k != af.ACCOUNTING_ROOT_SETTINGS_KEY}
    fixture_session.add(umber)
    await fixture_session.commit()


_seq = 0


@pytest_asyncio.fixture
async def receipts_folder(fixture_session: AsyncSession, tenants):
    """The folder the bot drops into, switched on, and gone after the test so a
    later test's scan does not walk it."""
    global _seq
    _seq += 1
    umber, _ = tenants
    folder = DocumentIntakeFolder(
        tenant_id=umber.id, remote_path=f"box:card-receipts-{_seq}",
        label="Card receipts", enabled=True, receipts_paid_by="Umber card",
    )
    fixture_session.add(folder)
    await fixture_session.commit()
    await fixture_session.refresh(folder)
    yield folder
    for row in (await fixture_session.exec(
        select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == folder.id)
    )).all():
        await fixture_session.delete(row)
    await fixture_session.delete(folder)
    await fixture_session.commit()


def drop(intake_dir: Path, folder_id: int, name: str = SLIP, content: bytes = PHOTO) -> None:
    """What the bot does after ✅."""
    directory = intake_dir / str(folder_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(content)


_amounts = itertools.count(1)
AMOUNT = Decimal("0")


@pytest.fixture(autouse=True)
def unique_amount():
    """The suite shares one database, and the draft builder flags a slip that
    looks like one already recorded (same company, amount, date, supplier). Every
    test therefore buys something at its own price."""
    global AMOUNT
    AMOUNT = Decimal(f"{300 + next(_amounts)}.50")
    return AMOUNT


def slip(**overrides) -> ScannedInvoice:
    """A till slip read cleanly: supplier, total, date, no due date printed."""
    fields = dict(
        counterparty_name="Builders Riverbend",
        amount=AMOUNT,
        currency="ZAR",
        issue_date=date(2026, 10, 28),
        due_date=None,
        confidence="high",
    )
    fields.update(overrides)
    return ScannedInvoice(**fields)


def patch_scan(monkeypatch, result, calls: list | None = None):
    async def fake(data, filename, session, **kwargs):
        if calls is not None:
            calls.append({"filename": filename, **kwargs})
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(document_intake, "_scan_document", fake)


def jobs(outbox: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((outbox / "jobs").glob("*.json"))]


async def draft_for(session: AsyncSession, folder: DocumentIntakeFolder, name: str = SLIP):
    row = (await session.exec(
        select(DocumentIntakeFile)
        .where(DocumentIntakeFile.folder_id == folder.id)
        .where(DocumentIntakeFile.file_key == name)
        .execution_options(populate_existing=True)
    )).one()
    inv = None
    if row.incoming_invoice_id:
        inv = (await session.exec(
            select(IncomingInvoice).where(IncomingInvoice.id == row.incoming_invoice_id)
            .execution_options(populate_existing=True)
        )).one()
    return row, inv


# ── The folder ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_folder_api_carries_who_paid_the_receipts(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession, intake_dir, tenants
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/document-intake/folders", headers=headers, json={
        "tenant_id": umber.id, "remote_path": "box:card-receipts-api",
        "label": "Card receipts", "enabled": True, "receipts_paid_by": "  Umber card ",
    })
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["receipts_paid_by"] == "Umber card"
    assert created["on_box"] is True

    # The on/off switch sends path, label and enabled only; the payer stays.
    r = await client.put(f"/api/v1/document-intake/folders/{created['id']}", headers=headers, json={
        "remote_path": "box:card-receipts-api", "label": "Card receipts", "enabled": False,
    })
    assert r.status_code == 200, r.text
    assert r.json()["receipts_paid_by"] == "Umber card"

    r = await client.put(f"/api/v1/document-intake/folders/{created['id']}", headers=headers, json={
        "remote_path": "box:card-receipts-api", "label": "Card receipts",
        "enabled": False, "receipts_paid_by": "",
    })
    assert r.status_code == 200, r.text
    assert r.json()["receipts_paid_by"] is None, "blank means an ordinary to-pay folder again"

    r = await client.delete(f"/api/v1/document-intake/folders/{created['id']}", headers=headers)
    assert r.status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["box:", "box:../staff", "box:a/b", "box:.hidden"])
async def test_a_box_folder_is_a_plain_name(
    client: AsyncClient, admin_user: User, intake_dir, tenants, bad
):
    umber, _ = tenants
    r = await client.post("/api/v1/document-intake/folders", headers=auth_headers(admin_user), json={
        "tenant_id": umber.id, "remote_path": bad, "enabled": True,
    })
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_a_box_folder_is_not_handed_to_the_mirror(
    fixture_session: AsyncSession, intake_dir, receipts_folder
):
    """The host script would run `rclone copy box:…` and fail every ten minutes."""
    await document_intake.write_control_file(fixture_session)
    config_file = json.loads((intake_dir / document_intake.CONTROL_FILE).read_text())
    paths = [f["remote_path"] for f in config_file["folders"]]
    assert receipts_folder.remote_path not in paths


# ── A clean slip: booked and filed ───────────────────────────────

@pytest.mark.asyncio
async def test_a_clean_slip_is_booked_as_paid_and_filed_into_receipts(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch, tenants
):
    umber, _ = tenants
    calls: list = []
    patch_scan(monkeypatch, slip(), calls)
    drop(intake_dir, receipts_folder.id)

    totals = await document_intake.scan_box_folders(fixture_session)
    assert totals["created"] == 1

    row, inv = await draft_for(fixture_session, receipts_folder)
    assert inv.tenant_id == umber.id, "the folder decides the company"
    assert inv.document_kind == "payment_slip"
    assert inv.status == "approved"
    assert inv.needs_review is False
    payments = (await fixture_session.exec(
        select(Payment).where(Payment.incoming_invoice_id == inv.id)
    )).all()
    assert [(p.amount, p.paid_on, p.paid_by) for p in payments] == [
        (AMOUNT, date(2026, 10, 28), "Umber card")
    ], "one payment for the whole slip, on the slip's date, from the folder's payer"
    assert payments[0].created_by_user_id is None, "nobody typed this row"

    [job] = jobs(outbox)
    assert job["action"] == "copy", "the photo is on the box, there is nothing to move in OneDrive"
    assert job["target"] == f"{UMBER_ROOT}/2026/10_October/03_Purchase_Receipts_Slips/{SLIP}"
    assert (outbox / "files" / str(job["id"]) / job["source"]).read_bytes() == PHOTO, (
        "the original image, not a re-encoded one (the accountants' README, point 9)"
    )

    # The host reports back; the draft now points at where the slip lives.
    (outbox / "jobs" / f"{job['id']}.json").unlink()
    (outbox / "results").mkdir(exist_ok=True)
    (outbox / "results" / f"{job['id']}.json").write_text(
        json.dumps({"id": job["id"], "status": "filed", "error": None})
    )
    await af.sync(fixture_session)
    _, inv = await draft_for(fixture_session, receipts_folder)
    assert inv.external_ref == job["target"]


@pytest.mark.asyncio
async def test_a_slip_of_last_month_goes_into_last_month(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch
):
    """Sent on 2 November, bought on 31 October: the slip's date decides, which is
    exactly why the bot does not file it itself."""
    patch_scan(monkeypatch, slip(issue_date=date(2026, 10, 31)))
    drop(intake_dir, receipts_folder.id, "Receipt_2026-11-02_080000.jpg")
    await document_intake.scan_box_folders(fixture_session)
    [job] = jobs(outbox)
    assert "/2026/10_October/03_Purchase_Receipts_Slips/" in job["target"]


@pytest.mark.asyncio
async def test_a_receipt_folder_reads_slips_the_classifier_would_refuse(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch
):
    """A till slip often prints no "Tax Invoice" heading. the operator confirmed in the
    bot that it is a receipt, so the folder waives the gate (D-FB10a held for the
    unattended to-pay folder, which keeps it)."""
    calls: list = []
    patch_scan(monkeypatch, slip(), calls)
    drop(intake_dir, receipts_folder.id)
    await document_intake.scan_box_folders(fixture_session)
    assert calls and calls[0].get("allow_non_invoice") is True


# ── A doubtful slip: a draft, nothing booked ─────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("doubt", [
    {"amount": None},
    {"issue_date": None},
    {"counterparty_name": None},
    {"confidence": "low"},
    {"currency": "USD"},
])
async def test_a_doubtful_slip_stays_a_flagged_draft(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch, doubt
):
    patch_scan(monkeypatch, slip(**doubt))
    drop(intake_dir, receipts_folder.id)
    await document_intake.scan_box_folders(fixture_session)

    _, inv = await draft_for(fixture_session, receipts_folder)
    assert inv.status == "draft"
    assert inv.needs_review is True
    assert inv.document_kind == "payment_slip", "still labelled what it is"
    assert (await fixture_session.exec(
        select(Payment).where(Payment.incoming_invoice_id == inv.id)
    )).all() == []
    assert jobs(outbox) == [], "nothing is filed for money nobody has confirmed"


@pytest.mark.asyncio
async def test_a_slip_like_one_already_recorded_is_not_booked_twice(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch
):
    """The same slip photographed twice: the second one is a flagged draft."""
    patch_scan(monkeypatch, slip())
    drop(intake_dir, receipts_folder.id, "Receipt_2026-10-29_101500.jpg")
    drop(intake_dir, receipts_folder.id, "Receipt_2026-10-29_101530.jpg")
    await document_intake.scan_box_folders(fixture_session)
    _, second = await draft_for(fixture_session, receipts_folder, "Receipt_2026-10-29_101530.jpg")
    assert second.status == "draft" and second.needs_review is True
    assert len(jobs(outbox)) == 1


@pytest.mark.asyncio
async def test_a_draft_slip_recorded_by_hand_is_filed_from_the_box(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession,
    intake_dir, outbox, umber_root, receipts_folder, monkeypatch
):
    patch_scan(monkeypatch, slip(amount=None))
    drop(intake_dir, receipts_folder.id)
    await document_intake.scan_box_folders(fixture_session)
    _, inv = await draft_for(fixture_session, receipts_folder)

    r = await client.post(f"/api/v1/incoming-invoices/{inv.id}/record-payment",
                          headers=auth_headers(admin_user),
                          json={"amount": str(AMOUNT), "paid_on": "2026-10-28", "paid_by": "Umber card"})
    assert r.status_code == 200, r.text
    settled = r.json()
    assert (Decimal(settled["amount"]), settled["payment_state"]) == (AMOUNT, "paid"), (
        "the amount a person confirms becomes the slip's total, not only its payment"
    )
    [job] = jobs(outbox)
    assert job["target"].endswith(f"/2026/10_October/03_Purchase_Receipts_Slips/{SLIP}")
    assert (outbox / "files" / str(job["id"]) / job["source"]).read_bytes() == PHOTO

    r = await client.get(f"/api/v1/accounting-filings/incoming/{inv.id}", headers=auth_headers(admin_user))
    assert r.json()["document_source"] == "box"


# ── The minute job and the ten-minute job ────────────────────────

@pytest.mark.asyncio
async def test_the_minute_job_reads_only_box_folders(
    fixture_session: AsyncSession, intake_dir, outbox, receipts_folder, tenants, monkeypatch
):
    umber, _ = tenants
    mirrored = DocumentIntakeFolder(tenant_id=umber.id, remote_path="onedrive:Test/receipts-mirror",
                                    enabled=True, initial_scan_done=True)
    fixture_session.add(mirrored)
    await fixture_session.commit()
    await fixture_session.refresh(mirrored)
    try:
        calls: list = []
        patch_scan(monkeypatch, slip(), calls)
        drop(intake_dir, mirrored.id, "invoice.pdf", b"%PDF-1.4")
        drop(intake_dir, receipts_folder.id)
        await document_intake.scan_box_folders(fixture_session)
        assert [c["filename"] for c in calls] == [SLIP]
    finally:
        for row in (await fixture_session.exec(
            select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == mirrored.id)
        )).all():
            await fixture_session.delete(row)
        await fixture_session.delete(mirrored)
        await fixture_session.commit()


@pytest.mark.asyncio
async def test_the_minute_job_leaves_retries_to_the_regular_pass(
    fixture_session: AsyncSession, intake_dir, outbox, umber_root, receipts_folder, monkeypatch
):
    """A provider outage must not burn all three attempts in three minutes; the
    retry spacing stays the regular job's."""
    patch_scan(monkeypatch, DocumentScanError("provider down"))
    drop(intake_dir, receipts_folder.id)
    await document_intake.scan_box_folders(fixture_session)
    await document_intake.scan_box_folders(fixture_session)
    row, _ = await draft_for(fixture_session, receipts_folder)
    assert row.status == "failed" and row.attempts == 1

    patch_scan(monkeypatch, slip())
    await document_intake.scan_all_folders(fixture_session)
    row, inv = await draft_for(fixture_session, receipts_folder)
    assert row.status == "processed" and inv.status == "approved"
