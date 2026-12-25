"""Session 15 — scanning an incoming invoice that already lives in OneDrive.

The vision provider is never called for real: `_call_vision` is the single HTTP
touchpoint in the service, so every test here monkeypatches exactly that (same
seam as mail_ai._call_llm and mail_smtp._deliver). What is tested is everything
around it — how a model answer becomes form fields, how a bad answer becomes a
readable message instead of a 500, and that the endpoint stays inside the
permission and tenant rules the rest of Finance follows.
"""
import io
import json

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.models.user import User
from app.services import document_scanner
from tests.conftest import auth_headers, create_user_via_api


GOOD_ANSWER = {
    "is_invoice": True,
    "counterparty_name": "Riverbend Water Works (Pty) Ltd",
    "amount": 1999.99,
    "currency": "ZAR",
    "issue_date": "2026-07-01",
    "due_date": "2026-07-31",
    "line_items": [
        {"description": "Water delivery", "amount": 1500.00},
        {"description": "Callout fee", "amount": 499.99},
    ],
    "counterparty_bank_name": "Example Bank",
    "counterparty_account_number": "10098765432",
    "counterparty_branch_code": "000101",
    "counterparty_swift_bic": "EXAMZAJJ",
    "counterparty_reference_to_use": "WWW-4471",
    "confidence": "high",
    "notes": None,
}


def _pdf(pages: int = 1) -> bytes:
    import fitz

    document = fitz.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 100), f"INVOICE page {index + 1}")
    data = document.tobytes()
    document.close()
    return data


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    """Without a key the service refuses before doing anything, which is its own
    test below — every other test needs it switched on."""
    monkeypatch.setattr(settings, "doc_ai_api_key", "test-key")


def _answer(monkeypatch, payload, raw: str | None = None):
    # Session 20: `_call_vision` takes the resolved provider config (the key can
    # now come from Settings -> Integrations instead of .env). The stub accepts
    # and ignores it — what it exists to capture is still the messages.
    async def fake_call(messages, config, **kwargs):
        fake_call.messages = messages
        return raw if raw is not None else json.dumps(payload)

    fake_call.messages = None
    monkeypatch.setattr(document_scanner, "_call_vision", fake_call)
    return fake_call


async def _scan(client: AsyncClient, headers: dict, *, data: bytes | None = None,
                filename: str = "invoice.pdf", source_url: str | None = None):
    files = {"file": (filename, io.BytesIO(data if data is not None else _pdf()), "application/pdf")}
    form = {"source_url": source_url} if source_url else {}
    return await client.post("/api/v1/incoming-invoices/scan", headers=headers, files=files, data=form)


# ── Field extraction ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_scan_fills_every_field(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, GOOD_ANSWER)
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    fields = body["fields"]
    assert fields["counterparty_name"] == "Riverbend Water Works (Pty) Ltd"
    assert fields["amount"] == "1999.99"
    assert fields["issue_date"] == "2026-07-01"
    assert fields["due_date"] == "2026-07-31"
    assert fields["counterparty_account_number"] == "10098765432"
    assert fields["counterparty_reference_to_use"] == "WWW-4471"
    assert [li["description"] for li in fields["line_items"]] == ["Water delivery", "Callout fee"]
    assert body["confidence"] == "high"
    # Nothing is created — the user confirms in the form first.
    listed = (await client.get("/api/v1/incoming-invoices", headers=auth_headers(admin_user),
                               params={"tenant": "all"})).json()
    assert not any(i["counterparty_name"] == "Riverbend Water Works (Pty) Ltd" for i in listed)


@pytest.mark.asyncio
async def test_missing_fields_come_back_null_not_invented(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, {"is_invoice": True, "counterparty_name": "Sparse Supplier", "amount": 42})
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 200, r.text
    fields = r.json()["fields"]
    assert fields["counterparty_name"] == "Sparse Supplier"
    assert fields["due_date"] is None
    assert fields["counterparty_bank_name"] is None
    assert fields["line_items"] == []


@pytest.mark.asyncio
async def test_unreadable_values_degrade_instead_of_failing(client: AsyncClient, admin_user: User, monkeypatch):
    """A model that answers "sometime in July" for a date must cost that one
    field, not the whole scan: a form with nine of ten fields still saves work."""
    _answer(monkeypatch, {
        "is_invoice": True,
        "counterparty_name": "Odd Supplier",
        "amount": "1 234,56",
        "issue_date": "sometime in July",
        "line_items": [
            {"description": "Readable row", "amount": 10},
            {"description": "No amount"},
            {"amount": 5},
        ],
        "confidence": "nonsense",
    })
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fields"]["issue_date"] is None
    assert body["fields"]["amount"] == "1234.56"
    # Half-read rows are dropped: the form needs both halves to save.
    assert [li["description"] for li in body["fields"]["line_items"]] == ["Readable row"]
    assert body["confidence"] == "medium"


@pytest.mark.asyncio
async def test_answer_wrapped_in_markdown_is_still_read(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, None, raw=f"Here you go:\n```json\n{json.dumps(GOOD_ANSWER)}\n```\n")
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["counterparty_name"] == "Riverbend Water Works (Pty) Ltd"


@pytest.mark.parametrize("printed, expected", [
    (1999.99, "1999.99"),          # what the prompt asks for
    (42, "42"),
    ("1 234,56", "1234.56"),       # comma decimals, space thousands
    ("1.234,56", "1234.56"),       # European
    ("1,234.56", "1234.56"),       # accounting package
    ("R 1 234.56", "1234.56"),     # currency symbol left in
    ("1.234.567,89", "1234567.89"),
    ("1,234", "1234"),             # three digits after a lone comma is a thousand
    ("1,23", "1.23"),              # two is a decimal
    ("", None),
    ("n/a", None),
    (None, None),
    (True, None),                  # a bool is not an amount, however int-like
])
def test_amount_parsing_covers_how_invoices_actually_print(printed, expected):
    parsed = document_scanner._decimal_or_none(printed)
    assert (str(parsed) if parsed is not None else None) == expected


# ── Failure modes the user can act on ─────────────────────────────

@pytest.mark.asyncio
async def test_not_an_invoice_says_so(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, {"is_invoice": False})
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 422
    # FB10: the detail is a machine-readable object, not a bare string — the
    # frontend unlocks the override on error_code, never on the message text.
    detail = r.json()["detail"]
    assert detail["error_code"] == "not_an_invoice"
    assert "does not look like an invoice" in detail["message"]


@pytest.mark.asyncio
async def test_unparseable_answer_is_not_a_500(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, None, raw="I am afraid I cannot read that.")
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 502
    assert "could not be read" in r.json()["detail"]


@pytest.mark.asyncio
async def test_unsupported_file_type_is_rejected_before_the_provider(
    client: AsyncClient, admin_user: User, monkeypatch
):
    call = _answer(monkeypatch, GOOD_ANSWER)
    r = await _scan(client, auth_headers(admin_user), data=b"MZ\x90\x00", filename="invoice.docx")
    assert r.status_code == 502
    assert "Unsupported file type" in r.json()["detail"]
    assert call.messages is None, "a file we cannot read must not cost a provider call"


@pytest.mark.asyncio
async def test_corrupt_pdf_is_reported_readably(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, GOOD_ANSWER)
    r = await _scan(client, auth_headers(admin_user), data=b"%PDF-1.4 not really", filename="broken.pdf")
    assert r.status_code == 502
    assert "PDF" in r.json()["detail"]


@pytest.mark.asyncio
async def test_without_a_key_the_feature_reports_off_not_broken(
    client: AsyncClient, admin_user: User, monkeypatch
):
    monkeypatch.setattr(settings, "doc_ai_api_key", "")
    monkeypatch.setattr(settings, "mail_ai_api_key", "")
    r = await _scan(client, auth_headers(admin_user))
    assert r.status_code == 503
    assert "not configured" in r.json()["detail"]


# ── PDF handling ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pdf_becomes_one_image_per_page(monkeypatch):
    images, warnings = document_scanner.rasterize(_pdf(pages=2), "invoice.pdf")
    assert len(images) == 2
    assert all(media == "image/png" for media, _ in images)
    assert all(blob.startswith(b"\x89PNG") for _, blob in images)
    assert warnings == []


@pytest.mark.asyncio
async def test_long_pdf_is_capped_and_says_so(client: AsyncClient, admin_user: User, monkeypatch):
    """A silent cap would read as "everything was read" — the user has to know
    the totals on page 7 were never looked at."""
    call = _answer(monkeypatch, GOOD_ANSWER)
    r = await _scan(client, auth_headers(admin_user), data=_pdf(pages=7))
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == ["Only the first 3 of 7 pages were read."]
    images = [part for part in call.messages[1]["content"] if part["type"] == "image_url"]
    assert len(images) == document_scanner.MAX_PDF_PAGES


def _pdf_sized(inches: float, pages: int = 1) -> bytes:
    """A PDF whose MediaBox is `inches` square. Nothing is drawn on it — the
    hazard is the declared geometry, not the content."""
    import fitz

    document = fitz.open()
    for _ in range(pages):
        document.new_page(width=inches * 72, height=inches * 72)
    data = document.tobytes()
    document.close()
    return data


@pytest.mark.asyncio
async def test_an_oversized_page_is_refused_instead_of_allocated(monkeypatch):
    """Session HRT, C.1 — the worker-killer.

    `get_pixmap(dpi=150)` allocates width x height x 3 bytes from the MediaBox
    the PDF declares, so a tiny file can ask for gigabytes: a 200-inch page (the
    spec maximum without UserUnit) is 2.7 GB, and three of them are 8.1 GB. That
    allocation dies inside the C extension and takes the single uvicorn worker
    with it, producing no exception, no log line, and a Cloudflare 520.

    The whole point is that this is asserted WITHOUT rendering: if the guard
    were missing, this test would not fail, it would try to allocate 2.7 GB.
    """
    with pytest.raises(document_scanner.DocumentScanError) as excinfo:
        document_scanner.rasterize(_pdf_sized(200), "site-plan.pdf")
    message = str(excinfo.value)
    assert "too large" in message
    # Names the page and its real size, so the reader knows which one to crop
    # rather than being told "the document could not be read".
    assert "Page 1" in message and "200 x 200 inches" in message

    # The threshold is COMPUTED, not "anything that looks big". 40 Mpx at 150
    # dpi is a 42.2-inch square, so 43 inches must fail too. Without this the
    # test would also pass against a guard that refused every page over A4,
    # which would break the real feature while looking correct here.
    with pytest.raises(document_scanner.DocumentScanError):
        document_scanner.rasterize(_pdf_sized(43), "just-over.pdf")


@pytest.mark.asyncio
async def test_a_normal_document_is_nowhere_near_the_budget(monkeypatch):
    """The counter-test, and the one that matters most.

    A guard that refuses real invoices is worse than no guard: it breaks a
    working feature instead of an imagined one. All 808 PDFs in the artefact
    tree measured about 2.2 Mpx per page, and A0 (the largest sheet anyone
    plausibly sends) is 34.8 Mpx, still under the budget.
    """
    images, warnings = document_scanner.rasterize(_pdf(pages=2), "invoice.pdf")
    assert len(images) == 2 and warnings == []
    # A0 is 33.1 x 46.8 inches; the square 33-inch page below is close enough in
    # area and is the honest edge of "still accepted".
    images, _ = document_scanner.rasterize(_pdf_sized(33), "a0-drawing.pdf")
    assert len(images) == 1

    # And the budget is a real boundary rather than a number nothing reaches:
    # A4 sits three orders of magnitude below it, the refused page above it.
    scale = document_scanner.PDF_RENDER_DPI / 72.0
    a4_pixels = int(8.27 * 72 * scale) * int(11.69 * 72 * scale)
    assert a4_pixels < document_scanner.MAX_RENDER_PIXELS / 15


@pytest.mark.asyncio
async def test_image_upload_is_passed_through_unrasterized(client: AsyncClient, admin_user: User, monkeypatch):
    call = _answer(monkeypatch, GOOD_ANSWER)
    files = {"file": ("photo.jpg", io.BytesIO(b"\xff\xd8\xff\xe0 jpeg bytes"), "image/jpeg")}
    r = await client.post("/api/v1/incoming-invoices/scan", headers=auth_headers(admin_user), files=files)
    assert r.status_code == 200, r.text
    images = [part for part in call.messages[1]["content"] if part["type"] == "image_url"]
    assert len(images) == 1
    assert images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


# ── Duplicate warning (decision 2026-07-28: warn, never block) ─────

@pytest.mark.asyncio
async def test_same_link_warns_but_still_scans(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, GOOD_ANSWER)
    headers = auth_headers(admin_user)
    link = "https://onedrive.live.com/already-filed.pdf"
    existing = (await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Already Filed Supplier",
        "amount": "500.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-15",
        "external_ref": link,
    })).json()

    r = await _scan(client, headers, source_url=link)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duplicate_of"]["id"] == existing["id"]
    assert body["duplicate_of"]["counterparty_name"] == "Already Filed Supplier"
    # Warned, not blocked: the fields still come back.
    assert body["fields"]["counterparty_name"] == "Riverbend Water Works (Pty) Ltd"


@pytest.mark.asyncio
async def test_a_different_link_is_not_a_duplicate(client: AsyncClient, admin_user: User, monkeypatch):
    _answer(monkeypatch, GOOD_ANSWER)
    r = await _scan(client, auth_headers(admin_user), source_url="https://onedrive.live.com/fresh.pdf")
    assert r.status_code == 200, r.text
    assert r.json()["duplicate_of"] is None


@pytest.mark.asyncio
async def test_duplicate_check_respects_company_permissions(
    client: AsyncClient, admin_user: User, tenants, monkeypatch
):
    """The warning names an existing record, so it must not become a way to learn
    that a company the caller cannot see has a document on file."""
    _answer(monkeypatch, GOOD_ANSWER)
    admin_headers = auth_headers(admin_user)
    umber, fern42 = tenants
    link = "https://onedrive.live.com/umber-only.pdf"
    await client.post("/api/v1/incoming-invoices", headers=admin_headers, json={
        "counterparty_name": "Umber Supplier",
        "tenant_id": umber.id,
        "amount": "500.00",
        "issue_date": "2026-07-01",
        "due_date": "2026-07-15",
        "external_ref": link,
    })

    farm_only = await create_user_via_api(
        client, admin_headers, fern42.id, "scan-farm-only@example.com",
        full_access=True, tenant_ids=[fern42.id],
    )
    farm_headers = {"Authorization": (await client.post(
        "/api/v1/auth/login",
        data={"username": farm_only["email"], "password": "TestPass123"},
    )).json()["access_token"]}
    farm_headers["Authorization"] = "Bearer " + farm_headers["Authorization"]

    r = await _scan(client, farm_headers, source_url=link)
    assert r.status_code == 200, r.text
    assert r.json()["duplicate_of"] is None


# ── CRM suggestion (read-only, decision 2026-07-28) ────────────────

@pytest.mark.asyncio
async def test_counterparty_is_matched_against_the_crm(client: AsyncClient, admin_user: User, monkeypatch):
    headers = auth_headers(admin_user)
    company = (await client.post("/api/v1/companies", headers=headers, json={
        "name": "Riverbend Water Works", "tenant_id": 1,
    })).json()
    _answer(monkeypatch, GOOD_ANSWER)  # letterhead says "... (Pty) Ltd"

    r = await _scan(client, headers)
    assert r.status_code == 200, r.text
    match = r.json()["contact_match"]
    assert match is not None
    assert match["company_id"] == company["id"]
    assert match["score"] >= 0.6


@pytest.mark.asyncio
async def test_unknown_supplier_yields_no_match_and_creates_nothing(
    client: AsyncClient, admin_user: User, monkeypatch
):
    headers = auth_headers(admin_user)
    before = len((await client.get("/api/v1/companies", headers=headers)).json())
    _answer(monkeypatch, {**GOOD_ANSWER, "counterparty_name": "Zzz Nonexistent Trading 9981"})

    r = await _scan(client, headers)
    assert r.status_code == 200, r.text
    assert r.json()["contact_match"] is None
    after = len((await client.get("/api/v1/companies", headers=headers)).json())
    assert after == before, "a scan must never create a contact"


@pytest.mark.asyncio
async def test_letterhead_details_come_back_for_filing_the_supplier(
    client: AsyncClient, admin_user: User, monkeypatch
):
    """An unknown supplier is the case where the CRM entry is missing, so the
    scan has to bring enough to make one without retyping the letterhead
    (the operator 2026-07-28). Read-only still: D78 stands, nothing is created."""
    headers = auth_headers(admin_user)
    _answer(monkeypatch, {
        **GOOD_ANSWER,
        "counterparty_name": "Zzz Nonexistent Trading 9981",
        "counterparty_address": "12 Waterfall Road, Riverbend, 9999",
        "counterparty_vat_number": "4000000002",
        "counterparty_email": "accounts@zzz-trading.example",
        "counterparty_phone": "+27 21 555 0123",
    })
    before = len((await client.get("/api/v1/companies", headers=headers)).json())

    fields = (await _scan(client, headers)).json()["fields"]
    assert fields["counterparty_address"] == "12 Waterfall Road, Riverbend, 9999"
    assert fields["counterparty_vat_number"] == "4000000002"
    assert fields["counterparty_email"] == "accounts@zzz-trading.example"
    assert fields["counterparty_phone"] == "+27 21 555 0123"

    after = len((await client.get("/api/v1/companies", headers=headers)).json())
    assert after == before, "reading the letterhead is not the same as filing it"


@pytest.mark.asyncio
async def test_a_letterhead_without_those_details_stays_null(
    client: AsyncClient, admin_user: User, monkeypatch
):
    _answer(monkeypatch, GOOD_ANSWER)  # carries none of the four
    fields = (await _scan(client, auth_headers(admin_user))).json()["fields"]
    assert fields["counterparty_address"] is None
    assert fields["counterparty_vat_number"] is None
    assert fields["counterparty_email"] is None
    assert fields["counterparty_phone"] is None


# ── Permissions ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_scan_requires_auth(client: AsyncClient):
    files = {"file": ("invoice.pdf", io.BytesIO(_pdf()), "application/pdf")}
    r = await client.post("/api/v1/incoming-invoices/scan", files=files)
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_scan_needs_finance_manage_not_just_view(
    client: AsyncClient, admin_user: User, tenants, monkeypatch
):
    """Scanning is the first half of creating a record, so it sits behind the
    same gate as creating one (POST => manage, per the router wiring)."""
    _answer(monkeypatch, GOOD_ANSWER)
    admin_headers = auth_headers(admin_user)
    umber = tenants[0]
    reader = await create_user_via_api(
        client, admin_headers, umber.id, "scan-reader@example.com", full_access=False,
    )
    granted = await client.put(
        f"/api/v1/users/{reader['id']}/permissions", headers=admin_headers, json={
            "role_preset": None,
            "modules": {"finance": "view"},
            "tenant_ids": [umber.id],
        },
    )
    assert granted.status_code == 200, granted.text
    token = (await client.post("/api/v1/auth/login", data={
        "username": reader["email"], "password": "TestPass123",
    })).json()["access_token"]
    reader_headers = {"Authorization": f"Bearer {token}"}

    assert (await client.get("/api/v1/incoming-invoices", headers=reader_headers)).status_code == 200
    r = await _scan(client, reader_headers)
    assert r.status_code == 403


# ── The date the slip prints in digits (EXP-1 follow-up, 2026-12-11) ─────────
#
# Measured on the production box: a Hansen Workwear slip of 1 December 2026
# was read as 12 January 2026. The till prints `Print Date 12/1/2026` in M/D,
# the reader applied the South African D/M convention, and the bank card
# slip in the SAME photo — `2026/12/01 10:12`, the same minute, year first —
# was never used to settle it. The receipt was filed into 01_January and its
# amount landed in the January column of Expenses_2026.xlsx.
#
# The prompt now says a year-first or spelled-out stamp decides. These tests
# pin the half that does not depend on a model: the ambiguity flag only
# survives when the date could actually be the other way round.

def test_an_ambiguous_date_is_flagged_for_the_form():
    scanned = document_scanner.parse_extraction(json.dumps({
        "is_invoice": True,
        "issue_date": "2026-01-12",
        "issue_date_ambiguous": True,
    }))
    assert scanned.issue_date.isoformat() == "2026-01-12"
    assert scanned.issue_date_ambiguous is True


def test_a_date_that_cannot_be_swapped_is_never_called_ambiguous():
    """12/25 has no second reading — there is no 25th month. A model that
    says 'ambiguous' there is wrong, and a warning on a date nobody should
    doubt is a warning people learn to click past."""
    scanned = document_scanner.parse_extraction(json.dumps({
        "is_invoice": True,
        "issue_date": "2026-12-25",
        "issue_date_ambiguous": True,
    }))
    assert scanned.issue_date_ambiguous is False


def test_a_date_nobody_flagged_stays_unflagged():
    scanned = document_scanner.parse_extraction(json.dumps({
        "is_invoice": True, "issue_date": "2026-01-12",
    }))
    assert scanned.issue_date_ambiguous is False


def test_the_reader_is_told_to_let_an_unambiguous_stamp_decide():
    """The rule that would have caught that receipt lives in the prompt, so the
    prompt is where it is pinned. Dropping these sentences is a decision, not
    a tidy-up."""
    prompt = document_scanner.SYSTEM_PROMPT
    assert "2026/12/01" in prompt, "the year-first example"
    assert "Never prefer the convention over a stamp that contradicts it." in prompt


# ── The answer that arrives with a fragment in front of it (2026-12-16) ───────
#
# the operator photographed a hardware store slip and got "could not be read as
# invoice fields"; the same phone and the same kind of slip had worked the day
# before. Measured against the production provider (api.ppq.ai in front of
# anthropic/claude-sonnet-5) with a receipt that HAD scanned cleanly the day
# before: 3 answers out of 3 came back with a fragment of the middle of the
# answer in front of the real object, one choice, `finish_reason: "stop"`, the
# junk inside `content` itself.
#
# The three strings below are those three answers, shortened but not cleaned
# up; shop, amounts and item codes are replaced. "First brace to last brace" picks the brace in
# the wreckage and reads nothing.

_REAL_OBJECT = (
    '{"is_invoice":true,"counterparty_name":"homeline","amount":540.00,'
    '"currency":"ZAR","issue_date":"2026-12-15","line_items":'
    '[{"description":"DISH RACK UTENSIL HOLDER BLACK","amount":165.00}],'
    '"confidence":"medium"}'
)

MEASURED_PREFIXES = [
    'ACK","amount":165.00},{"description":"SHOWER CURTAIN POLYESTER 1800x1800","amount":',
    'HOLDER BLACK (1010)","amount":165.00},{"description":"SHOWER CURTAIN POLYESTER 180',
    'IL HOLDER BLACK","amount":165.00},{"description":"1234 SHOWER CURTAIN POLYESTER 180',
]


@pytest.mark.parametrize("prefix", MEASURED_PREFIXES)
def test_a_fragment_in_front_of_the_answer_is_stepped_over(prefix):
    scanned = document_scanner.parse_extraction(prefix + _REAL_OBJECT)
    assert scanned.counterparty_name == "homeline"
    assert float(scanned.amount) == 540.00
    assert scanned.issue_date.isoformat() == "2026-12-15"


def test_a_whole_line_item_in_front_of_the_answer_is_not_mistaken_for_it():
    """The cut that would have been silently wrong.

    All three measured fragments happened to end mid-value, so nothing in them
    parsed. A fragment ends wherever the provider cut it: one cut a few
    characters later leaves a VALID object in front of the real answer. Taking
    "the first object that parses" would fill the form with one line item, no
    total and no supplier — and nothing on the screen would look broken.
    """
    junk = '{"description":"DISH RACK UTENSIL HOLDER BLACK","amount":165.00},'
    scanned = document_scanner.parse_extraction(junk + _REAL_OBJECT)
    assert scanned.counterparty_name == "homeline"
    assert float(scanned.amount) == 540.00


def test_an_answer_with_nothing_readable_still_says_so():
    with pytest.raises(document_scanner.DocumentScanError):
        document_scanner.parse_extraction('I am sorry, I cannot read this photo.')


def test_a_fenced_answer_still_parses():
    """The tolerance that was already there does not get lost in the rewrite."""
    scanned = document_scanner.parse_extraction(
        "Here you go:\n```json\n" + _REAL_OBJECT + "\n```\nHope that helps."
    )
    assert scanned.counterparty_name == "homeline"
