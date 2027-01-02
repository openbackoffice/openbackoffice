"""RENT-FIN-5, part B: the `_Inbox` of the accounting folder, and the year's sheet
of rental payments. All names, numbers and amounts are invented, the year is 2033."""
import io
import json
import os
import subprocess
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import openpyxl
import pytest
from sqlmodel import select

from app.core import config
from app.models.accounting_filing import AccountingFiling
from app.models.document_intake import DocumentIntakeFile, DocumentIntakeFolder
from app.models.rental_document import RentalDocumentRead
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation
from app.models.tenant import Tenant
from app.models.user_permission import UserTenantPermission
from app.services import accounting_filing as af, booking_bitcoin, document_intake, rental_doc_inbox as inbox
from app.services import rental_doc_intake as intake, rental_payments_sheet as sheet
from tests import rental_doc_samples as doc
from tests.conftest import create_user_with_modules
from tests.repo_root import REPO
from tests.test_rent_fin_2 import ROOT, db, filing_on  # noqa: F401
from tests.test_rent_fin_5 import (  # noqa: F401
    FIVE, MARCH, MORE, TODAY, _bank, _number, _stay, _zip, admin_headers, admin_headers_for, world)

PATH = f"{ROOT}/_Inbox"


class Inbox:
    """One company's folder, and the host that mirrors it and moves files."""

    def __init__(self, w, folder: DocumentIntakeFolder, mirror, outbox):
        self.w, self.id, self.dir, self.outbox = w, folder.id, mirror / str(folder.id), outbox
        self.dir.mkdir()

    def put(self, name: str, data: bytes) -> None:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def scan(self, today: date = TODAY) -> dict:
        folder = await self.w.db.get(DocumentIntakeFolder, self.id)
        return await inbox.scan(self.w.db, folder, self.dir, today)

    async def host(self) -> list[tuple[str, str]]:
        """Carry the jobs out: (source, target) of every move."""
        moved = []
        mine = {str(f.id) for f in await self.w.all(AccountingFiling)}
        for path in sorted((self.outbox / "jobs").glob("*.json"), key=lambda p: int(p.stem)):
            if path.stem not in mine:
                continue     # `sync` also publishes what other tests left queued
            job = json.loads(path.read_text())
            if job["action"] == "move":
                moved.append((job["source"], job["target"]))
                (self.dir / job["source"].removeprefix(f"{PATH}/")).unlink()
            (self.outbox / "results").mkdir(exist_ok=True)
            (self.outbox / "results" / path.name).write_text(
                json.dumps({"id": job["id"], "status": "filed", "revision": job["revision"]}))
            path.unlink()
        await af.sync(self.w.db)
        return moved

    async def rows(self) -> dict[str, tuple[str, str | None]]:
        return {r.file_key: (r.status, r.error) for r in (await self.w.db.exec(
            select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == self.id)
            .execution_options(populate_existing=True))).all()}


@pytest.fixture
def inbox_of(tmp_path, monkeypatch, filing_on):  # noqa: F811
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setattr(config.settings, "document_intake_path", str(mirror))

    async def make(w) -> Inbox:
        folder = DocumentIntakeFolder(tenant_id=w.co.id, remote_path=PATH, purpose="documents", enabled=True,
                                      initial_scan_done=True)
        w.db.add(folder)
        await w.db.commit()
        return Inbox(w, folder, mirror, tmp_path / "outbox")
    return make


async def _payout(w, arrive=date(2033, 3, 5), paid=date(2033, 3, 10), amounts=FIVE, month=MARCH) -> bytes:
    return doc.payout(w.listing, month, [_stay(await w.booking(arrive, 3, str(amounts[0])), paid, amounts)])


# ── One file ─────────────────────────────────────────────────────


async def test_a_recognised_file_is_moved_to_its_month(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    row = await w.expected("bk_payout", f"bk_payout:2033-03:{w.unit.id}", date(2033, 3, 31), property_id=w.unit.id)
    data = await _payout(w)
    box.put("from the office/scan 1.pdf", data)
    assert (await box.scan())["filed"] == 1
    assert (await box.scan())["filed"] == 0   # on its way, not read twice
    [filing] = await w.all(AccountingFiling)
    place = f"{ROOT}/2033/03_March/01_Sales_Invoices_Debtors/BK_Payout_2033-03_{w.listing}.pdf"
    assert (filing.action, filing.source, filing.target) == ("move", f"{PATH}/from the office/scan 1.pdf", place)
    assert [(p.amount_net, p.origin) for p in await w.all(RentalPayment)] == [(D("5004.05"), "document")]
    [read] = await w.all(RentalDocumentRead)
    await w.db.refresh(row)
    assert (read.origin, row.status) == ("inbox", "filed")
    assert await box.host() == [(f"{PATH}/from the office/scan 1.pdf", place)]
    await box.scan()
    assert await box.rows() == {}


async def test_a_second_copy_and_a_pro_forma_go_to_done(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    data = await _payout(w)
    await w.drop(data)
    b = await w.booking(date(2033, 3, 8), 2, "3620.00", channel="direct", collection="we_collect")
    box.put("again.pdf", data)
    box.put("pro forma.pdf", doc.proforma("Erin Example", b.check_in, b.check_out, D("3620.00"), account=w.account))
    await box.scan()
    moved = {s: t for s, t in await box.host()}
    for name in ("again", "pro forma"):
        target = moved[f"{PATH}/{name}.pdf"]
        assert target.startswith(f"{PATH}/_done/{name}_") and target.endswith(".pdf")
    assert len(await w.all(RentalPayment)) == 1


async def test_a_running_month_waits_and_is_filed_when_it_is_over(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("payout.pdf", await _payout(w))
    await box.scan(date(2033, 3, 20))
    assert (await box.rows())["payout.pdf"][0] == "pending" and not await w.all(AccountingFiling)
    assert len(await w.all(RentalPayment)) == 1   # its figures are used at once
    assert await inbox.waiting_for_a_person(w.db, [w.co.id]) == []
    await box.scan(date(2033, 4, 1))
    assert [f.action for f in await w.all(AccountingFiling)] == ["move"]


async def test_the_same_name_with_other_content_is_another_file(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("invoices.zip", _zip({"a.pdf": await _payout(w)}))
    await box.scan()
    april = await _payout(w, date(2033, 4, 2), date(2033, 4, 6), MORE, date(2033, 4, 1))
    box.put("invoices.zip", _zip({"a.pdf": april}))
    await box.scan(date(2033, 5, 2))
    assert sorted(p.paid_on for p in await w.all(RentalPayment)) == [date(2033, 3, 10), date(2033, 4, 6)]


async def test_the_same_file_put_back_later_is_not_forgotten(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    data = await _payout(w)
    box.put("payout.pdf", data)
    await box.scan()
    await box.host()
    box.put("payout.pdf", data)     # before the mirror was ever seen without it
    await box.scan()
    assert len(await w.all(AccountingFiling)) == 1
    [row] = (await w.db.exec(select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == box.id))).all()
    row.processed_at = datetime.utcnow() - timedelta(hours=2)
    await w.db.commit()
    await box.scan()
    assert [t for _, t in await box.host()][0].startswith(f"{PATH}/_done/payout_")


# ── Archives ─────────────────────────────────────────────────────


async def test_an_archives_documents_are_filed_and_it_goes_to_done(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("all.zip", _zip({"x/one.pdf": await _payout(w),
                             "two.pdf": doc.card_invoice(_number(6), date(2033, 3, 31), [], customer=w.co.display_name)}))
    w.co.display_name = f"Some {_number(6)} Co"
    await w.db.commit()
    box.put("all.zip", _zip({"x/one.pdf": await _payout(w, date(2033, 3, 12), date(2033, 3, 17), MORE)}))
    assert (await box.scan())["filed"] == 1
    filings = await w.all(AccountingFiling)
    assert [(f.action, f.kind) for f in filings] == [("copy", "sales_invoice"), ("move", "inbox_done")]
    assert filings[1].target == f"{PATH}/_done/all_{filings[1].id}.zip"


async def test_an_archive_with_an_unknown_file_stays_and_files_nothing_twice(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("all.zip", _zip({"one.pdf": await _payout(w), "two.pdf": doc.pdf("A menu"), "three.docx": b"x"}))
    assert (await box.scan())["unknown"] == 1
    assert (await box.scan())["unknown"] == 0     # tried again, said once
    status, reason = (await box.rows())["all.zip"]
    assert status == "unknown" and "two.pdf: Not recognised." in reason and "three.docx: Only PDF" in reason
    assert [f.action for f in await w.all(AccountingFiling)] == ["copy"]
    assert len(await w.all(RentalPayment)) == 1


# ── What stays ───────────────────────────────────────────────────


async def test_another_companys_document_stays_and_is_booked_nowhere(world, inbox_of):
    w, other = await world(), await world()
    box = await inbox_of(w)
    box.put("theirs.pdf", await _payout(other))
    await box.scan()
    assert await box.rows() == {"theirs.pdf": ("unknown", inbox.OTHER_COMPANY)}
    for company in (w, other):
        assert not await company.all(RentalPayment) and not await company.all(AccountingFiling)
        assert not await company.all(RentalDocumentRead)


async def test_an_unknown_file_is_tried_again_once_it_can_be_known(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("commission.pdf", doc.commission(w.listing, _number(10), date(2033, 4, 3), MARCH, date(2033, 3, 31),
                                             D("6120.50"), [D("842.30"), D("128.53"), D("145.62")]))
    await box.scan()
    assert (await box.rows())["commission.pdf"] == ("unknown", inbox.OTHER_COMPANY)
    await w.drop(await _payout(w))      # teaches the listing's number
    await box.scan()
    assert (await box.rows())["commission.pdf"][0] == "processed"


async def test_one_broken_file_does_not_stop_the_others_and_is_not_tried_forever(world, inbox_of, monkeypatch):
    w = await world()
    box = await inbox_of(w)
    good = await _payout(w)
    box.put("a.pdf", b"%PDF broken")
    box.put("b.pdf", good)
    real = intake.reader.recognise
    monkeypatch.setattr(intake.reader, "recognise",
                        lambda data, passwords=(): 1 / 0 if data.endswith(b"broken") else real(data, passwords))
    assert (await box.scan())["failed"] == 1
    assert {k: v[0] for k, v in (await box.rows()).items()} == {"a.pdf": "failed", "b.pdf": "processed"}
    assert [r.file_name for r in await inbox.waiting_for_a_person(w.db, [w.co.id])] == ["a.pdf"]
    for _ in range(2):
        await box.scan()
    assert (await box.scan())["skipped"] == 1


async def test_litter_and_what_is_done_are_not_documents(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("inbox")
    for name in ("~$list.xlsx", ".hidden", "desktop.ini", "Thumbs.db", "a.pdf.partial", "_done/old.pdf", "b/_done/new.pdf"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    assert [k for k, _ in inbox.list_files(tmp_path)] == ["b/_done/new.pdf"]


async def test_without_an_accounting_folder_nothing_moves(world, inbox_of):
    w = await world()
    box = await inbox_of(w)
    box.put("a.pdf", await _payout(w))
    co = await w.db.get(Tenant, w.co.id)
    co.settings = {k: v for k, v in co.settings.items() if k != "accounting_root"}
    w.db.add(co)
    await w.db.commit()
    await box.scan()
    assert "accounting folder" in (await w.db.get(DocumentIntakeFolder, box.id)).last_error
    assert not await w.all(RentalPayment)


# ── A person decides ─────────────────────────────────────────────


async def _todo(client, headers) -> list[dict]:
    items = (await client.get("/api/v1/rental-payments/todo", headers=headers)).json()
    return [i for i in items if i["kind"] == "inbox_file"]


async def test_what_is_it_files_it_as_that_document(world, inbox_of, client, admin_headers_for, filing_on):  # noqa: F811
    w, other = await world(), await world()
    box, headers = await inbox_of(w), await admin_headers_for(w.co.id)
    row = await w.expected("airbnb_report", "airbnb_report:2033-03", date(2033, 3, 31))
    box.put("odd.pdf", doc.pdf("Something the reader has never seen"))
    box.put("all.zip", _zip({"two.pdf": doc.pdf("A menu")}))
    await box.scan()
    todo = {i["label"]: i for i in await _todo(client, headers)}
    assert set(todo) == {"odd.pdf", "all.zip"} and todo["odd.pdf"]["text"].startswith("Not recognised.")
    url = "/api/v1/rental-documents/inbox/{}"
    stranger = await admin_headers_for(other.co.id)
    assert await _todo(client, stranger) == []
    r = await client.post(url.format(todo["odd.pdf"]["inbox_file_id"]), json={}, headers=stranger)
    assert r.status_code == 404
    r = await client.post(url.format(todo["all.zip"]["inbox_file_id"]), json={"document_id": row.id}, headers=headers)
    assert r.status_code == 409 and "archive" in r.json()["detail"]
    theirs = await other.expected("airbnb_report", "airbnb_report:2033-03", date(2033, 3, 31))
    r = await client.post(url.format(todo["odd.pdf"]["inbox_file_id"]), json={"document_id": theirs.id}, headers=headers)
    assert r.status_code == 404
    r = await client.post(url.format(todo["odd.pdf"]["inbox_file_id"]), json={"document_id": row.id}, headers=headers)
    assert r.status_code == 204, r.text
    await w.db.refresh(row)
    assert row.status == "filed"
    r = await client.post(url.format(todo["all.zip"]["inbox_file_id"]), json={}, headers=headers)
    assert r.status_code == 204 and await _todo(client, headers) == []
    moved = dict(await box.host())
    assert moved[f"{PATH}/odd.pdf"].startswith(f"{ROOT}/2033/03_March/01_Sales_Invoices_Debtors/")
    assert moved[f"{PATH}/all.zip"].startswith(f"{PATH}/_done/all_")


async def test_who_has_both_companies_cannot_mix_them(world, inbox_of, client, admin_headers):
    w, other = await world(), await world()
    box = await inbox_of(w)
    headers = await create_user_with_modules(client, admin_headers, w.co.id, "both@example.com",
                                             {"rentals": "manage"}, [w.co.id, other.co.id])
    box.put("odd.pdf", doc.pdf("Something the reader has never seen"))
    await box.scan()
    [item] = await _todo(client, headers)
    theirs = await other.expected("airbnb_report", "airbnb_report:2033-03", date(2033, 3, 31))
    r = await client.post(f"/api/v1/rental-documents/inbox/{item['inbox_file_id']}",
                          json={"document_id": theirs.id}, headers=headers)
    assert r.status_code == 422 and not await w.all(AccountingFiling)


async def test_a_file_that_left_the_folder_cannot_be_assigned(world, inbox_of, client, admin_headers_for):
    w = await world()
    box, headers = await inbox_of(w), await admin_headers_for(w.co.id)
    box.put("odd.pdf", doc.pdf("Something the reader has never seen"))
    await box.scan()
    [item] = await _todo(client, headers)
    (box.dir / "odd.pdf").unlink()
    r = await client.post(f"/api/v1/rental-documents/inbox/{item['inbox_file_id']}", json={}, headers=headers)
    assert r.status_code == 409 and not await w.all(AccountingFiling)
    await box.scan()
    assert await _todo(client, headers) == []


# ── Setting one up ───────────────────────────────────────────────


@pytest.mark.parametrize("path, ok", [
    (PATH, True), (f"{ROOT}/Inbox/new", True), (ROOT, False), (f"{ROOT}/", False), (f"{ROOT} Two/_Inbox", False),
    (f"{ROOT}/2033/03_March", False), (f"{ROOT}/2033", False), (f"{ROOT}/_Inbox/../2033", False),
    ("remote:Elsewhere/_Inbox", False), ("box:inbox", False),
])
async def test_an_inbox_is_a_folder_of_its_own(world, path, ok):
    w = await world()
    assert (inbox.refusal(path, w.co) is None) is ok


async def test_an_inbox_is_set_up_through_the_folder_settings(world, inbox_of, client, admin_user, admin_headers):
    w = await world()
    w.db.add(UserTenantPermission(user_id=admin_user.id, tenant_id=w.co.id))
    await w.db.commit()
    other = await world()
    body = {"tenant_id": w.co.id, "remote_path": PATH, "enabled": True, "purpose": "documents"}
    url = "/api/v1/document-intake/folders"
    await inbox_of(other)     # the same path for another company is its own folder
    r = await client.post(url, json={**body, "remote_path": ROOT}, headers=admin_headers)
    assert r.status_code == 422
    assert (await client.post(url, json={**body, "purpose": "x"}, headers=admin_headers)).status_code == 422
    r = await client.post(url, json=body, headers=admin_headers)
    assert r.status_code == 201 and r.json()["purpose"] == "documents", r.text
    made = r.json()["id"]
    r = await client.put(f"{url}/{made}", json={"remote_path": f"{ROOT}/2033", "enabled": True}, headers=admin_headers)
    assert r.status_code == 422
    written = json.loads((document_intake.intake_root() / document_intake.CONTROL_FILE).read_text())
    assert {f["id"]: f["purpose"] for f in written["folders"]}[made] == "documents"


async def test_the_regular_pass_reads_an_inbox_as_one(world, inbox_of, monkeypatch):
    """And a pile on the first check still asks before anything is moved."""
    monkeypatch.setattr(booking_bitcoin, "local_today", lambda: TODAY)
    w = await world()
    box = await inbox_of(w)
    folder = await w.db.get(DocumentIntakeFolder, box.id)
    folder.initial_scan_done = False
    await w.db.commit()
    box.put("a.pdf", await _payout(w))
    for n in range(document_intake.FIRST_SCAN_CONFIRM_LIMIT):
        box.put(f"note {n}.txt", b"x%d" % n)
    got = await document_intake.scan_folder(w.db, folder)
    assert got["awaiting_confirmation"] == 26 and not await w.all(AccountingFiling)
    (box.dir / "note 0.txt").unlink()
    got = await document_intake.scan_folder(w.db, folder)
    assert (got["filed"], got["unknown"]) == (1, 24)


# ── The host's half ──────────────────────────────────────────────

MIRROR = REPO / "deploy" / "bf2-onedrive-intake.sh"


@pytest.mark.skipif(not MIRROR.is_file(), reason="backend-only checkout: deploy/ is not here")
def test_the_mirror_follows_an_inbox_and_only_adds_to_a_to_pay_folder(tmp_path):
    (tmp_path / "watch-config.json").write_text(json.dumps({"folders": [
        {"id": 1, "remote_path": "remote:A B/_Inbox", "local_dir": "1", "enabled": True, "purpose": "documents"},
        {"id": 2, "remote_path": "remote:A B/To pay", "local_dir": "2", "enabled": True, "purpose": "invoices"},
        {"id": 3, "remote_path": "remote:Old", "local_dir": "3", "enabled": True},
    ]}))
    rclone = tmp_path / "rclone"
    rclone.write_text('#!/usr/bin/env bash\nprintf "%s|" "$@" >> "$CALLS"\necho >> "$CALLS"\n')
    rclone.chmod(0o755)
    done = subprocess.run(["bash", str(MIRROR)], capture_output=True, text=True, env={
        **os.environ, "BF2_INTAKE_DIR": str(tmp_path), "RCLONE_BIN": str(rclone), "CALLS": str(tmp_path / "calls"),
        "HOME": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    first, second, third = (tmp_path / "calls").read_text().splitlines()
    assert first.startswith(f"sync|remote:A B/_Inbox|{tmp_path}/1|") and "|/_done/**|" in first and "|~$*|" in first
    assert "--include" not in first and "--max-age" not in first
    assert second.startswith(f"copy|remote:A B/To pay|{tmp_path}/2|") and "*.pdf" in second
    assert third.startswith("copy|remote:Old|")


# ── The year's sheet ─────────────────────────────────────────────


def _cells(data: bytes) -> list[tuple]:
    book = openpyxl.load_workbook(io.BytesIO(data))
    return [row for row in book.active.iter_rows(values_only=True) if any(v is not None for v in row)]


async def test_the_sheet_has_one_row_per_movement_the_bank_confirmed(world):
    w, other = await world(), await world()
    await w.drop(await _payout(w))
    paid = [(date(2033, 3, 12), D("5004.05"), "INTERBANK CREDIT TRANSFER", f"NO.7K3MQRTZBWXLCD9F/ID.{w.listing}")]
    await w.drop(_bank(w, paid, start=date(2033, 2, 21), end=date(2033, 3, 20)))
    a = await w.booking(date(2033, 3, 20), 2, "500.00", guest="Ann One", channel="direct", collection="we_collect")
    b = await w.booking(date(2033, 3, 21), 2, "300.00", guest="Ben Two", channel="direct", collection="we_collect")
    both = await w.payment("nb_transfer", date(2033, 3, 25), "800.00", a, state="bank_confirmed", fee=D("30.00"),
                           amount_net=D("770.00"), external_id="TR9")
    w.db.add(RentalPaymentAllocation(tenant_id=w.co.id, payment_id=both.id, booking_id=b.id, amount=D("300.00")))
    await w.payment("eft", date(2033, 3, 26), "99.00")                                        # only announced
    await w.payment("eft", date(2032, 12, 31), "77.00", state="bank_confirmed")                # another year
    await w.payment("paybridge_card", date(2033, 3, 26), "88.00", state="bank_confirmed")      # never on the account
    await other.payment("eft", date(2033, 3, 26), "66.00", state="bank_confirmed")
    table = await sheet.build(w.db, w.co, 2033)
    rows = _cells(sheet.te.to_xlsx(table))
    body = [r for r in rows[1:] if isinstance(r[0], datetime)]
    assert [(r[0].date(), r[1], r[4], r[5], r[6], r[9]) for r in body] == [
        (date(2033, 3, 12), 5004.05, 6120.5, 1116.45, 5004.05, "Erin Example"),
        (date(2033, 3, 25), 770, 800, 30, 770, "Ann One"), (date(2033, 3, 25), None, None, None, None, "Ben Two")]
    assert body[0][12:] == (f"BK_Payout_2033-03_{w.listing}.pdf", "Statement_2033-03-20_No11.pdf")
    assert "overwritten" in rows[-1][0]


async def test_an_old_payment_finds_its_document_by_its_stay(world):
    """It names no reservation, and its payout number need not be the printed one."""
    w = await world()
    a, b = [await w.booking(date(2033, 3, 5), 3, "6120.50") for _ in range(2)]
    for day, stay in ((10, a), (11, b)):
        await w.payment("booking_payout", date(2033, 3, day), "6120.50", stay, state="bank_confirmed")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    for p in await w.all(RentalPayment):
        p.booking_ref = None
        w.db.add(p)
    await w.db.commit()
    table = await sheet.build(w.db, w.co, 2033)
    at = [c.name for c in table.cols].index("Document")
    assert [bool(row[at]) for row in table.rows] == [True, False]


async def test_the_sheet_goes_out_when_it_changed_and_only_then(world, monkeypatch):
    w = await world()
    assert await sheet.rebuild(w.db, tenant=w.co, year=2033) is None      # nothing to say yet
    p = await w.payment("eft", date(2033, 3, 26), "99.00", state="bank_confirmed")
    filing = await sheet.rebuild(w.db, tenant=w.co, year=2033, only_if_changed=True)
    await w.db.commit()
    assert (filing.action, filing.target) == ("replace", f"{ROOT}/2033/Rental_Payments_2033.xlsx")
    assert await sheet.rebuild(w.db, tenant=w.co, year=2033, only_if_changed=True) is None
    p.fee, p.amount_net = D("1.00"), D("98.00")
    await w.db.commit()
    again = await sheet.rebuild(w.db, tenant=w.co, year=2033, only_if_changed=True)
    assert again is not None and again.id == filing.id and again.revision == 1


async def test_trying_a_failed_sheet_again_builds_that_sheet(world, client, admin_headers_for):
    w = await world()
    await w.payment("eft", date(2033, 3, 26), "99.00", state="bank_confirmed")
    filing = await sheet.rebuild(w.db, tenant=w.co, year=2033)
    filing.status, filing.content_digest = "failed", "old"
    await w.db.commit()
    r = await client.post(f"/api/v1/accounting-filings/{filing.id}/retry", headers=await admin_headers_for(w.co.id))
    assert r.status_code == 200 and r.json()["kind"] == "rental_payments_sheet", r.text
    await w.db.refresh(filing)
    assert filing.status == "queued" and filing.content_digest != "old"
    assert filing.source == "Rental_Payments_2033.xlsx"
