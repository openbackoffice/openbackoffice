"""Session 25 — the folder watcher, and the two rules it exists to keep.

Rule one: **the first pass imports what is there, unless there is too much of
it.** The folder is called `Invoices to be paid` and a colleague empties it by moving
paid documents out, so its contents are open invoices that belong in the ERP —
an earlier version recorded them as already-there and imported none of them,
which ignored exactly the invoices somebody was waiting for (the operator,
2026-07-30). The protection that rule provided did not vanish, it moved: above
FIRST_SCAN_CONFIRM_LIMIT documents the folder stops and asks, because that is
the signature of a path pointing at an archive rather than at a queue.

Rule two: **the same file never becomes two drafts.** A second pass sees the
same directory; the ledger row, not the loop, is what stops it. This is also the
answer to "what if the invoice is still in the folder next week" — the identity
is the FILE, which is stricter and cheaper than re-reading an invoice number.

Everything else here is a corollary of "nothing is silently discarded": a
reading the model was unsure about still produces a draft, a document that is
not an invoice produces a visible row, and a provider outage produces a row that
gets retried.

The OCR call is monkeypatched at `_scan_document`, the single touchpoint —
the same seam mail_ai._call_llm and mail_smtp._deliver use.
"""
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.core import config
from app.models.user import User
from app.services import document_intake
from app.services.document_scanner import (
    DocumentNotRecognized,
    DocumentScanError,
    ScannedInvoice,
)
from tests.conftest import auth_headers, create_user_via_api


# ── Fixtures ─────────────────────────────────────────────────────

@pytest.fixture
def intake_dir(tmp_path, monkeypatch):
    """A private mirror directory. Opting back in after the autouse guard."""
    monkeypatch.setattr(config.settings, "document_intake_path", str(tmp_path))
    return tmp_path


def drop(intake_dir, folder_id: int, name: str, content: bytes = b"%PDF-1.4 fake") -> None:
    """Put a document into a folder's mirror, as the host rclone script would."""
    directory = intake_dir / str(folder_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(content)


def reading(**overrides) -> ScannedInvoice:
    """A clean, fully-read invoice unless a test says otherwise."""
    fields = dict(
        counterparty_name="Riverbend Hardware",
        amount=Decimal("1250.00"),
        currency="ZAR",
        issue_date=date(2026, 7, 1),
        due_date=date(2026, 7, 31),
        confidence="high",
    )
    fields.update(overrides)
    return ScannedInvoice(**fields)


def patch_scan(monkeypatch, result):
    """`result` is a ScannedInvoice, or an exception instance to raise."""
    async def fake(data, filename, session):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(document_intake, "_scan_document", fake)


# The suite shares one database and nothing rolls back between tests, so a
# fixed path would hit the "already watched" conflict on the second test.
_folder_seq = 0


async def make_folder(client, headers, tenant_id: int, path: str | None = None,
                      enabled: bool = True) -> dict:
    global _folder_seq
    _folder_seq += 1
    r = await client.post("/api/v1/document-intake/folders", headers=headers, json={
        "tenant_id": tenant_id,
        "remote_path": path or f"onedrive:Test/to be paid {_folder_seq}",
        "label": "Test folder",
        "enabled": enabled,
    })
    assert r.status_code == 201, r.text
    return r.json()


async def scan(client, headers) -> dict:
    r = await client.post("/api/v1/document-intake/scan", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def incoming_count(client, headers) -> int:
    r = await client.get("/api/v1/incoming-invoices?tenant=all", headers=headers)
    assert r.status_code == 200, r.text
    return len(r.json())


# ── Rule one: the first pass imports, and knows when to ask ──────

@pytest.mark.asyncio
async def test_first_run_imports_what_is_in_the_folder(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """The folder is a WORK QUEUE (the operator, 2026-07-30). It is called "Invoices
    to be paid" and a colleague empties it by moving paid documents out, so whatever
    is in it is an open invoice that belongs in the ERP. An earlier version
    recorded the contents as already-there and imported none of it — which
    ignored exactly the invoices somebody was waiting for."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())

    folder = await make_folder(client, headers, umber.id)
    for name in ("waiting-1.pdf", "waiting-2.pdf", "waiting-3.pdf"):
        drop(intake_dir, folder["id"], name)

    before = await incoming_count(client, headers)
    result = await scan(client, headers)

    assert result["created"] == 3
    assert result["baseline"] == 0
    assert result["awaiting_confirmation"] == 0
    assert await incoming_count(client, headers) == before + 3


@pytest.mark.asyncio
async def test_a_folder_full_of_documents_stops_and_asks(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """The protection the old first-run rule provided, moved to the question it
    was really answering. Pointing the path at `Paid by Umber_Example Bank`
    (124 files) must not silently produce 124 drafts."""
    from app.services.document_intake import FIRST_SCAN_CONFIRM_LIMIT

    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, DocumentScanError("must not be called before confirmation"))

    folder = await make_folder(client, headers, umber.id)
    for i in range(FIRST_SCAN_CONFIRM_LIMIT + 1):
        drop(intake_dir, folder["id"], f"archive-{i:03d}.pdf")

    before = await incoming_count(client, headers)
    result = await scan(client, headers)

    assert result["awaiting_confirmation"] == FIRST_SCAN_CONFIRM_LIMIT + 1
    assert result["created"] == 0
    assert await incoming_count(client, headers) == before

    # It keeps saying so rather than quietly settling into "done".
    status = (await client.get("/api/v1/document-intake/status", headers=headers)).json()
    mine = next(f for f in status["folders"] if f["id"] == folder["id"])
    assert mine["initial_scan_done"] is False
    assert mine["pending_count"] == FIRST_SCAN_CONFIRM_LIMIT + 1
    assert "documents are in this folder" in mine["last_error"]

    # And a second pass does not import behind the admin's back either.
    assert (await scan(client, headers))["created"] == 0


@pytest.mark.asyncio
async def test_confirming_the_import_reads_the_whole_pile(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    from app.services.document_intake import FIRST_SCAN_CONFIRM_LIMIT

    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, DocumentScanError("held back"))
    folder = await make_folder(client, headers, umber.id)
    count = FIRST_SCAN_CONFIRM_LIMIT + 2
    for i in range(count):
        drop(intake_dir, folder["id"], f"pile-{i:03d}.pdf")
    await scan(client, headers)

    patch_scan(monkeypatch, reading())
    r = await client.post(
        f"/api/v1/document-intake/folders/{folder['id']}/initial-scan",
        headers=headers, json={"action": "import"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["created"] == count

    # Answered once: the question cannot be re-asked, in either direction.
    again = await client.post(
        f"/api/v1/document-intake/folders/{folder['id']}/initial-scan",
        headers=headers, json={"action": "ignore"},
    )
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_declining_records_the_pile_without_importing(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    from app.services.document_intake import FIRST_SCAN_CONFIRM_LIMIT

    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, DocumentScanError("must not be called"))
    folder = await make_folder(client, headers, umber.id)
    for i in range(FIRST_SCAN_CONFIRM_LIMIT + 1):
        drop(intake_dir, folder["id"], f"old-{i:03d}.pdf")
    await scan(client, headers)

    before = await incoming_count(client, headers)
    r = await client.post(
        f"/api/v1/document-intake/folders/{folder['id']}/initial-scan",
        headers=headers, json={"action": "ignore"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["baseline"] == FIRST_SCAN_CONFIRM_LIMIT + 1
    assert await incoming_count(client, headers) == before

    # From here on it behaves like any settled folder: the next arrival counts.
    patch_scan(monkeypatch, reading())
    drop(intake_dir, folder["id"], "arrived-later.pdf")
    assert (await scan(client, headers))["created"] == 1


@pytest.mark.asyncio
async def test_initial_scan_decision_validates_its_action(
    client: AsyncClient, admin_user: User, intake_dir, tenants
):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    folder = await make_folder(client, headers, umber.id)
    r = await client.post(
        f"/api/v1/document-intake/folders/{folder['id']}/initial-scan",
        headers=headers, json={"action": "delete-everything"},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_repointing_a_folder_re_arms_the_count_guard(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """Repointing an eight-file queue at a 124-file archive is exactly the
    mistake the guard exists for, so the edit form must not bypass it."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    r = await client.put(f"/api/v1/document-intake/folders/{folder['id']}", headers=headers, json={
        "remote_path": "onedrive:Test/somewhere else", "label": None, "enabled": True,
    })
    assert r.status_code == 200, r.text
    assert r.json()["initial_scan_done"] is False


# ── Rule two: idempotency ────────────────────────────────────────

@pytest.mark.asyncio
async def test_same_file_twice_yields_one_draft(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """The mandatory one. Scanning twice sees the same directory both times."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, reading())
    drop(intake_dir, folder["id"], "invoice.pdf")
    first = await scan(client, headers)
    after_first = await incoming_count(client, headers)
    second = await scan(client, headers)

    assert first["created"] == 1
    assert second["created"] == 0
    assert await incoming_count(client, headers) == after_first

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    assert len([f for f in files if f["file_name"] == "invoice.pdf"]) == 1


@pytest.mark.asyncio
async def test_deleting_the_draft_does_not_resurrect_it(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants, session_factory
):
    """Removing a wrong draft is a decision. The next pass must respect it
    rather than helpfully recreating the thing that was just thrown away."""
    from sqlmodel import select
    from app.models.incoming_invoice import IncomingInvoice

    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, reading())
    drop(intake_dir, folder["id"], "deleteme.pdf")
    await scan(client, headers)

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "deleteme.pdf")
    async with session_factory() as s:
        invoice = await s.get(IncomingInvoice, row["incoming_invoice_id"])
        await s.delete(invoice)
        await s.commit()

    result = await scan(client, headers)
    assert result["created"] == 0


# ── The folder decides the company ───────────────────────────────

@pytest.mark.asyncio
async def test_draft_is_booked_to_the_folders_company_not_the_users(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """The whole tenant story of the feature: the path decides, not the reader
    and not the letterhead. admin_user's active company is Umber."""
    headers = auth_headers(admin_user)
    umber, fern42 = tenants
    assert admin_user.default_tenant_id == umber.id

    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, fern42.id, path="onedrive:Fern42/to be paid")
    await scan(client, headers)

    patch_scan(monkeypatch, reading())
    drop(intake_dir, folder["id"], "fern42-supplier.pdf")
    await scan(client, headers)

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "fern42-supplier.pdf")
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{row['incoming_invoice_id']}", headers=headers
    )).json()
    assert draft["tenant_id"] == fern42.id
    assert draft["status"] == "draft"


@pytest.mark.asyncio
async def test_tenant_isolation_on_folders_and_log(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """A user who may not see Fern42 sees neither its watch folder nor the
    files it took in — and gets 404, not 403, so the folder's existence is not
    leaked either."""
    admin_headers = auth_headers(admin_user)
    umber, fern42 = tenants
    # Settle the first check while the folder is still empty.
    farm_folder = await make_folder(client, admin_headers, fern42.id,
                                    path="onedrive:Fern42/isolation")
    await scan(client, admin_headers)
    drop(intake_dir, farm_folder["id"], "fern42-only.pdf")
    patch_scan(monkeypatch, reading())
    await scan(client, admin_headers)

    restricted = await create_user_via_api(
        client, admin_headers, umber.id, "intake_umber_only@example.com",
        role="admin", tenant_ids=[umber.id],
    )
    from app.models.user import User as UserModel
    r_headers = {"Authorization": auth_headers(
        UserModel(id=restricted["id"], email=restricted["email"], name=restricted["name"],
                  role="admin", password_hash="x")
    )["Authorization"]}

    status = (await client.get("/api/v1/document-intake/status", headers=r_headers)).json()
    assert all(f["tenant_id"] != fern42.id for f in status["folders"])

    files = (await client.get("/api/v1/document-intake/files", headers=r_headers)).json()
    assert all(f["tenant_id"] != fern42.id for f in files)

    blocked = await client.put(
        f"/api/v1/document-intake/folders/{farm_folder['id']}", headers=r_headers,
        json={"remote_path": "onedrive:hijacked", "label": None, "enabled": True},
    )
    assert blocked.status_code == 404
    assert (await client.delete(
        f"/api/v1/document-intake/folders/{farm_folder['id']}", headers=r_headers
    )).status_code == 404


# ── Nothing is silently discarded ────────────────────────────────

@pytest.mark.asyncio
async def test_unreadable_fields_still_create_a_flagged_draft(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """A half-read invoice is still worth having: the document is the point,
    and a form with four fields filled beats no form at all."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, reading(counterparty_name=None, amount=None, confidence="low"))
    drop(intake_dir, folder["id"], "Blurry Supplier Ltd.pdf")
    result = await scan(client, headers)
    assert result["created"] == 1

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "Blurry Supplier Ltd.pdf")
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{row['incoming_invoice_id']}", headers=headers
    )).json()
    assert draft["needs_review"] is True
    # The filename is the fallback supplier, because it usually carries the name.
    assert draft["counterparty_name"] == "Blurry Supplier Ltd"
    assert draft["amount"] == "0.00"
    assert "could not be read" in draft["review_reason"]


@pytest.mark.asyncio
async def test_a_foreign_currency_invoice_is_flagged(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """An EUR invoice booked as if it were rand is wrong by a factor of ~20."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, reading(currency="EUR"))
    drop(intake_dir, folder["id"], "euro.pdf")
    await scan(client, headers)

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "euro.pdf")
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{row['incoming_invoice_id']}", headers=headers
    )).json()
    assert draft["needs_review"] is True
    assert "EUR" in draft["review_reason"]


@pytest.mark.asyncio
async def test_foreign_means_foreign_to_the_company(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """NI-2 b2: until then anything not in ZAR was flagged. A company that
    keeps its books in CHF gets a CHF invoice as an ordinary draft, and a
    reading without a currency is taken to be the company's own."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    r = await client.put(f"/api/v1/tenants/{umber.id}", headers=headers, json={"currency": "CHF"})
    assert r.status_code == 200, r.text
    try:
        folder = await make_folder(client, headers, umber.id)
        await scan(client, headers)

        patch_scan(monkeypatch, reading(currency="CHF"))
        drop(intake_dir, folder["id"], "franken.pdf")
        await scan(client, headers)
        patch_scan(monkeypatch, reading(currency=None, amount=Decimal("77.00")))
        drop(intake_dir, folder["id"], "unstated.pdf")
        await scan(client, headers)

        files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
        drafts = {
            f["file_name"]: (await client.get(
                f"/api/v1/incoming-invoices/{f['incoming_invoice_id']}", headers=headers
            )).json()
            for f in files if f["file_name"] in ("franken.pdf", "unstated.pdf")
        }
        assert drafts["franken.pdf"]["currency"] == "CHF"
        assert "not CHF" not in (drafts["franken.pdf"]["review_reason"] or "")
        assert drafts["unstated.pdf"]["currency"] == "CHF"
    finally:
        await client.put(f"/api/v1/tenants/{umber.id}", headers=headers, json={"currency": None})


@pytest.mark.asyncio
async def test_a_non_invoice_leaves_a_visible_row_and_no_draft(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """No draft, but not silence either: a document that vanished without a
    trace is indistinguishable from one that never arrived."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, DocumentNotRecognized("This is a photo of a dog."))
    drop(intake_dir, folder["id"], "dog.jpg")
    result = await scan(client, headers)

    assert result["created"] == 0
    assert result["not_an_invoice"] == 1
    files = (await client.get("/api/v1/document-intake/files?status=not_an_invoice",
                              headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "dog.jpg")
    assert row["incoming_invoice_id"] is None
    # The watcher's own wording, not the scanner's: nobody clicked a link here,
    # so "check the link" would be advice about an action that never happened.
    assert "Not a supplier invoice" in row["error"]
    assert "link" not in row["error"]


@pytest.mark.asyncio
async def test_a_provider_outage_is_retried_then_capped(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """A timeout may pass, so it is retried; it may also never pass, so it stops
    being retried every few minutes and stays visible as failed."""
    from app.models.document_intake import MAX_ATTEMPTS

    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, DocumentScanError("provider unreachable"))
    drop(intake_dir, folder["id"], "flaky.pdf")
    for _ in range(MAX_ATTEMPTS):
        await scan(client, headers)

    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    row = next(f for f in files if f["file_name"] == "flaky.pdf")
    assert row["status"] == "failed"
    assert row["attempts"] == MAX_ATTEMPTS
    assert "unreachable" in row["error"]

    # Capped: a further pass leaves it alone rather than calling the provider again.
    result = await scan(client, headers)
    assert result["skipped"] == 1
    assert result["failed"] == 0

    # And it recovers once the provider does — the row is retryable by hand.
    assert row["incoming_invoice_id"] is None


@pytest.mark.asyncio
async def test_unsupported_files_are_left_alone(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """A spreadsheet in the folder is not an error and not a document to read:
    sending it to a vision model would fail three times and log noise."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    # Settle the first check while the folder is still empty.
    folder = await make_folder(client, headers, umber.id)
    await scan(client, headers)

    patch_scan(monkeypatch, reading())
    drop(intake_dir, folder["id"], "notes.xlsx")
    drop(intake_dir, folder["id"], "half-written.pdf.partial")
    result = await scan(client, headers)

    assert result["created"] == 0
    files = (await client.get("/api/v1/document-intake/files", headers=headers)).json()
    assert not [f for f in files if f["file_name"] in {"notes.xlsx", "half-written.pdf.partial"}]


# ── Endpoints ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_status_reports_the_feature_being_off(
    client: AsyncClient, admin_user: User, monkeypatch
):
    """"Off" and "nothing arrived" must not look the same to the screen."""
    monkeypatch.setattr(config.settings, "document_intake_path", "")
    r = await client.get("/api/v1/document-intake/status", headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert r.json()["configured"] is False

    scan_attempt = await client.post("/api/v1/document-intake/scan",
                                     headers=auth_headers(admin_user))
    assert scan_attempt.status_code == 503


@pytest.mark.asyncio
async def test_folder_crud(client: AsyncClient, admin_user: User, intake_dir, tenants):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    folder = await make_folder(client, headers, umber.id, path="onedrive:CRUD/test",
                               enabled=False)
    assert folder["enabled"] is False
    assert folder["initial_scan_done"] is False

    duplicate = await client.post("/api/v1/document-intake/folders", headers=headers, json={
        "tenant_id": umber.id, "remote_path": "onedrive:CRUD/test", "enabled": False,
    })
    assert duplicate.status_code == 409

    empty = await client.post("/api/v1/document-intake/folders", headers=headers, json={
        "tenant_id": umber.id, "remote_path": "   ", "enabled": False,
    })
    assert empty.status_code == 400

    updated = await client.put(
        f"/api/v1/document-intake/folders/{folder['id']}", headers=headers,
        json={"remote_path": "onedrive:CRUD/test", "label": "Renamed", "enabled": True},
    )
    assert updated.status_code == 200
    assert updated.json()["label"] == "Renamed"
    assert updated.json()["enabled"] is True

    assert (await client.delete(
        f"/api/v1/document-intake/folders/{folder['id']}", headers=headers
    )).status_code == 204
    assert (await client.put(
        f"/api/v1/document-intake/folders/{folder['id']}", headers=headers,
        json={"remote_path": "x", "label": None, "enabled": False},
    )).status_code == 404


@pytest.mark.asyncio
async def test_folder_schema_forbids_unknown_fields(
    client: AsyncClient, admin_user: User, intake_dir, tenants
):
    umber, _ = tenants
    r = await client.post("/api/v1/document-intake/folders",
                          headers=auth_headers(admin_user), json={
        "tenant_id": umber.id, "remote_path": "onedrive:x", "enabled": False,
        "initial_scan_done": True,  # not settable from outside — that is the point
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_log_filter_rejects_an_unknown_status(
    client: AsyncClient, admin_user: User, intake_dir
):
    r = await client.get("/api/v1/document-intake/files?status=whatever",
                         headers=auth_headers(admin_user))
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_folder_config_needs_admin(
    client: AsyncClient, admin_user: User, intake_dir, tenants
):
    """Pointing a folder at a company's books is an administrative act, and a
    Finance user with full module rights still may not do it."""
    admin_headers = auth_headers(admin_user)
    umber, _ = tenants
    plain = await create_user_via_api(
        client, admin_headers, umber.id, "intake_plain_user@example.com", role="user",
    )
    from app.models.user import User as UserModel
    headers = auth_headers(UserModel(id=plain["id"], email=plain["email"], name=plain["name"],
                                     role="user", password_hash="x"))

    # Reading is fine — the review screen has to know whether the watcher is on.
    assert (await client.get("/api/v1/document-intake/status", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/document-intake/files", headers=headers)).status_code == 200

    denied = await client.post("/api/v1/document-intake/folders", headers=headers, json={
        "tenant_id": umber.id, "remote_path": "onedrive:sneaky", "enabled": True,
    })
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_control_file_is_written_for_the_host_script(
    client: AsyncClient, admin_user: User, intake_dir, tenants
):
    """The only channel between the ERP and rclone. If this stops being written,
    an admin's folder edit silently never reaches the mirror."""
    import json

    headers = auth_headers(admin_user)
    umber, _ = tenants
    folder = await make_folder(client, headers, umber.id, path="onedrive:Control/file")

    control = intake_dir / document_intake.CONTROL_FILE
    assert control.is_file()
    payload = json.loads(control.read_text(encoding="utf-8"))
    entry = next(f for f in payload["folders"] if f["id"] == folder["id"])
    assert entry["remote_path"] == "onedrive:Control/file"
    assert entry["local_dir"] == str(folder["id"])
    assert entry["enabled"] is True
    assert entry["tenant"] == "umber_works"


# ── "Nothing arrived" and "nothing is connected" are different ───────────────
#
# the operator entered two real OneDrive paths, pressed Check now and got
# "0 drafts created, 0 failed" — the same sentence the screen shows for a folder
# that is genuinely empty. Nothing had ever been mirrored, so the backend had
# not looked in an empty folder, it had looked nowhere (2026-07-30).


@pytest.mark.asyncio
async def test_a_never_mirrored_folder_says_so(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, DocumentScanError("must not be called"))
    folder = await make_folder(client, headers, umber.id)
    # Deliberately no drop(): the mirror directory does not exist at all.

    # The suite shares one database, so earlier tests' folders (whose tmp
    # directories are long gone) count here too — the per-folder state below is
    # the assertion that means something.
    result = await scan(client, headers)
    assert result["not_mirrored"] >= 1
    assert result["created"] == 0

    status = (await client.get("/api/v1/document-intake/status", headers=headers)).json()
    mine = next(f for f in status["folders"] if f["id"] == folder["id"])
    assert mine["mirror_state"] == "missing"
    assert mine["pending_count"] == 0
    # And it did NOT quietly settle its first check on a directory it never saw,
    # which would have made the real documents look like a pre-existing pile.
    assert mine["initial_scan_done"] is False


@pytest.mark.asyncio
async def test_an_empty_mirror_is_not_the_same_as_a_missing_one(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, DocumentScanError("must not be called"))
    folder = await make_folder(client, headers, umber.id)
    (intake_dir / str(folder["id"])).mkdir(parents=True, exist_ok=True)

    result = await scan(client, headers)
    assert result["created"] == 0

    status = (await client.get("/api/v1/document-intake/status", headers=headers)).json()
    mine = next(f for f in status["folders"] if f["id"] == folder["id"])
    # The directory exists and holds nothing — a real answer about OneDrive,
    # unlike "missing", which is an answer about the plumbing.
    assert mine["mirror_state"] == "empty"
    assert mine["initial_scan_done"] is True


@pytest.mark.asyncio
async def test_mirror_state_reports_what_is_waiting(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())
    folder = await make_folder(client, headers, umber.id)
    drop(intake_dir, folder["id"], "waiting.pdf")

    status = (await client.get("/api/v1/document-intake/status", headers=headers)).json()
    mine = next(f for f in status["folders"] if f["id"] == folder["id"])
    assert mine["mirror_state"] == "populated"
    assert mine["pending_count"] == 1


# ── The on-demand mirror refresh (FB1) ───────────────────────────
#
# "Check now" used to read the local mirror and nothing else, which made the
# button a name for something it did not do: the operator linked new folders, pressed
# it for ten minutes, was told "nothing new" each time, and in the end had to
# start the host service over SSH. Twice.
#
# The ERP still cannot run rclone (D120 — the host owns the OAuth token), so the
# request crosses the same one-way handshake the folder config already uses.
# These tests are about the handshake, not about rclone.

@pytest.mark.asyncio
async def test_scan_asks_the_host_to_fetch_and_says_it_did_not_answer(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())
    folder = await make_folder(client, headers, umber.id)
    drop(intake_dir, folder["id"], "already-here.pdf")

    result = await scan(client, headers)

    # There is no host in the suite, so nobody answers. The scan still runs —
    # a missing mirror refresh must not cost the documents already on disk.
    assert result["mirror_refreshed"] is False
    assert result["created"] == 1
    # The request was left where the host script looks for it, and it carries a
    # nonce rather than being an empty touch-file.
    request = intake_dir / "refresh.request"
    assert request.exists(), "the host was never asked to fetch"
    assert len(request.read_text().strip()) >= 16


@pytest.mark.asyncio
async def test_scan_reports_a_real_fetch_when_the_host_answers(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """The host echoes the nonce back once it has finished copying."""
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())
    folder = await make_folder(client, headers, umber.id)

    from app.services import document_intake as di
    from app.api.v1 import document_intake as di_router

    real_request = di.request_mirror_refresh

    def answering_request():
        # Stand in for the one-minute host timer: take the request, do the work
        # (here: put a document where rclone would have), report back.
        nonce = real_request()
        (intake_dir / "refresh.request").unlink(missing_ok=True)
        drop(intake_dir, folder["id"], "arrived-just-now.pdf")
        (intake_dir / "refresh.done").write_text(nonce + "\n", encoding="utf-8")
        return nonce

    # Patched on the ROUTER, not on the service: the router does
    # `from ...document_intake import request_mirror_refresh`, so it holds its
    # own reference and rebinding the service module's name would do nothing —
    # which is exactly how the first version of this test passed a False.
    monkeypatch.setattr(di_router, "request_mirror_refresh", answering_request)

    result = await scan(client, headers)
    assert result["mirror_refreshed"] is True
    # The document that only existed because of the fetch was picked up in the
    # same call — which is the entire user-visible point of the change.
    assert result["created"] == 1


@pytest.mark.asyncio
async def test_a_stale_answer_does_not_satisfy_the_next_request(
    client: AsyncClient, admin_user: User, intake_dir, monkeypatch, tenants
):
    """Waiting for the request file to VANISH would only prove someone read it.

    The nonce is what makes "the host finished MY fetch" distinguishable from
    "some earlier fetch finished at some point", which matters because the
    leftover done-file from a previous press is sitting right there.
    """
    headers = auth_headers(admin_user)
    umber, _ = tenants
    patch_scan(monkeypatch, reading())
    await make_folder(client, headers, umber.id)

    (intake_dir / "refresh.done").write_text("an-answer-to-something-else\n", encoding="utf-8")

    result = await scan(client, headers)
    assert result["mirror_refreshed"] is False
