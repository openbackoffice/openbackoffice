"""Vision extraction for incoming invoices (Session 15).

Scope decision (the operator, 2026-07-28): the document is ALREADY in OneDrive — every
supplier invoice goes there the moment it arrives. So this service never sees an
upload from someone's disk and never stores anything: the browser fetches the
file from Graph with its own Microsoft token and hands the bytes straight here,
`external_ref` stays the single pointer to the document. That keeps the Session 3b
decision ("external link only, no PDF upload/storage") intact rather than
overriding it.

Provider-agnostic like mail_ai (D25): an OpenAI-compatible chat-completions call
with image content parts. PPQ + Claude Sonnet today, a local vision model on the
the production box later by setting DOC_AI_BASE_URL/DOC_AI_MODEL — no code change. Vision
gets its OWN three settings rather than borrowing MAIL_AI's, because a local text
model that drafts mail replies cannot read an invoice; they will diverge.

_call_vision is the single HTTP touchpoint — tests monkeypatch exactly there
(same pattern as mail_ai._call_llm and mail_smtp._deliver).
"""
import base64
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi.concurrency import run_in_threadpool

from app.services import ai_client
from app.services.ai_provider import AiProviderConfig
from app.services.money import parse_amount

logger = logging.getLogger(__name__)

# A phone photo of an A4 invoice is routinely 5-8 MB, so the 3 MB avatar limit
# (Session 2.8) would reject exactly the documents this feature exists for.
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024

# Supplier invoices are one page; statements and annexures run longer. Three
# pages covers the real cases (invoice + terms + a schedule) without letting a
# 40-page contract turn into a 40-image prompt. Anything beyond is reported as a
# warning, not silently dropped — a silent cap reads as "everything was read".
MAX_PDF_PAGES = 3

# Rendered at 150 DPI: enough for small print in bank details, still well inside
# the provider's per-image budget.
PDF_RENDER_DPI = 150

# The most pixels one page may render to. See `_guard_page_size` for the
# measurements and for why this is a refusal rather than a downscale. In short:
# 40 Mpx is 18x the largest real document in the artefact tree and just above A0
# at this DPI, while the PDF spec allows a page 80x bigger than that.
MAX_RENDER_PIXELS = 40_000_000

SUPPORTED_IMAGE_TYPES = {
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
    "image/webp": (".webp",),
}


class DocumentScanNotConfigured(RuntimeError):
    """No API key — the feature is switched off, not broken."""


class DocumentScanError(RuntimeError):
    """Provider error, unreadable file, or an unusable payload."""


class DocumentNotRecognized(RuntimeError):
    """The model read the document but it is not an invoice."""


@dataclass
class ScannedLineItem:
    description: str
    amount: Decimal


@dataclass
class ScannedInvoice:
    """Everything the model could read. Every field is optional: a supplier
    invoice with no due date is normal, and a half-filled form still saves the
    user most of the typing."""
    counterparty_name: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    issue_date: date | None = None
    #: The issue date was printed in digits only and could be read either way
    #: round (EXP-1 follow-up, 2026-12-11). The form shows a warning rather
    #: than quietly filling a date in — see `_date_is_swappable`.
    issue_date_ambiguous: bool = False
    due_date: date | None = None
    deposit_amount: Decimal | None = None
    deposit_due_date: date | None = None
    line_items: list[ScannedLineItem] = field(default_factory=list)
    counterparty_bank_name: str | None = None
    counterparty_account_number: str | None = None
    counterparty_branch_code: str | None = None
    counterparty_swift_bic: str | None = None
    counterparty_reference_to_use: str | None = None
    # The supplier as an organisation, for filing it as a CRM contact without
    # retyping a letterhead. Read-only suggestions like everything else here —
    # nothing is created until someone presses a button (D78).
    counterparty_address: str | None = None
    counterparty_vat_number: str | None = None
    #: Company registration number ("YYYY/NNNNNN/NN" in South Africa). Added
    #: 2026-08-02: it is printed on every letterhead next to the VAT number, the
    #: CRM has had a column for it since Session 1, and it was the one field a
    #: newly filed supplier still had to be typed in by hand.
    counterparty_registration_no: str | None = None
    counterparty_email: str | None = None
    counterparty_phone: str | None = None
    confidence: str = "medium"  # high | medium | low
    notes: str | None = None
    warnings: list[str] = field(default_factory=list)


SYSTEM_PROMPT = (
    "You read scanned or photographed supplier invoices and return their fields "
    "as JSON. You are precise and you never invent a value: a field you cannot "
    "read in the image is null, which is always better than a plausible guess "
    "the user would have to notice and correct.\n"
    "Reply with a single JSON object and nothing else — no prose, no markdown "
    "fences.\n"
    "Schema:\n"
    "{\n"
    '  "is_invoice": boolean,          // false for anything that is not a bill '
    "(a photo of a landscape, a contract, a blank page)\n"
    '  "counterparty_name": string|null,  // WHO ISSUED the invoice (the '
    "supplier), never the recipient\n"
    '  "amount": number|null,          // grand total INCLUDING tax, digits only\n'
    '  "currency": string|null,        // ISO code, e.g. "ZAR", "EUR"\n'
    '  "issue_date": string|null,      // YYYY-MM-DD; see DATES below\n'
    '  "issue_date_ambiguous": boolean,  // true ONLY when the issue date is '
    "printed all in digits, both of the first two numbers are 12 or lower, and "
    "nothing anywhere in the image says which of them is the day\n"
    '  "due_date": string|null,        // YYYY-MM-DD; null if not printed — do '
    "not compute it from payment terms\n"
    '  "deposit_amount": number|null,  // only if the invoice asks for part of '
    "the total EARLIER than the due date (a deposit, \"50% on order\", \"payable "
    "on booking\"). Null when the whole amount is simply due on the due date — "
    "this is NOT a second copy of the total.\n"
    '  "deposit_due_date": string|null,  // YYYY-MM-DD, when that deposit is due\n'
    '  "line_items": [{"description": string, "amount": number}],\n'
    '  "counterparty_bank_name": string|null,\n'
    '  "counterparty_account_number": string|null,\n'
    '  "counterparty_branch_code": string|null,\n'
    '  "counterparty_swift_bic": string|null,\n'
    '  "counterparty_reference_to_use": string|null,  // the reference the '
    "supplier asks payers to quote\n"
    "  // The five below describe the SUPPLIER as an organisation, off the "
    "letterhead or the footer. They are for filing the supplier as a contact, "
    "so read only what is printed and never guess.\n"
    '  "counterparty_address": string|null,   // postal address, one line, '
    "comma separated\n"
    '  "counterparty_vat_number": string|null,\n'
    '  "counterparty_registration_no": string|null,  // company registration '
    'number, in South Africa shaped like "YYYY/NNNNNN/NN" (year, six digits, '
    'two digits). This is NOT the VAT '
    "number and not the invoice number.\n"
    '  "counterparty_email": string|null,\n'
    '  "counterparty_phone": string|null,\n'
    '  "confidence": "high"|"medium"|"low",\n'
    '  "notes": string|null            // one short line, only if something '
    "needs a human eye (unreadable total, two candidate dates)\n"
    "}\n"
    "DATES. Read every date printed anywhere in the image before you answer, "
    "the till slip's AND any card slip, stamp or handwritten note beside it. "
    "A date in an unambiguous form DECIDES how the ambiguous ones are read: "
    "year-first (2026/12/01), a spelled month (1 Dec 2026), or a day above 12 "
    "in the same document. Only when nothing in the image settles it, fall "
    "back to day-first, which is the South African convention — so a lone "
    "03/04/2026 is 3 April. Never prefer the convention over a stamp that "
    "contradicts it.\n"
    "Amounts: strip thousands separators; '1 234,56' and '1,234.56' are both "
    "1234.56.\n"
    "If the pages show several invoices, read the FIRST one and say so in notes."
)


# The parser moved to services/money.py when the payment form needed the exact
# same reading (Session 15 follow-up). Alias kept: the tests and the call sites
# below read better with the local name.
_decimal_or_none = parse_amount


def _date_or_none(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _date_is_swappable(value: date | None) -> bool:
    """Could day and month be the other way round and still be a real date?

    Only `day <= 12` qualifies: 2026-12-25 cannot be a 25th month, so a model
    that calls it ambiguous is wrong and its flag is dropped. This is the
    deterministic half of the ambiguity signal — the model says what the
    image shows, arithmetic says what is even possible, and the warning needs
    both. Without it the flag would be one more thing a model can hallucinate
    into a warning on a date nobody should doubt.
    """
    return value is not None and value.day <= 12


def _clean_str(value, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:limit] or None


def rasterize(data: bytes, filename: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Return (images, warnings). Images are (media_type, bytes) ready to inline.

    PDFs are rendered to PNG here because the OpenAI-compatible dialect carries
    images, not documents — sending a PDF through it fails at every provider we
    might swap to. PyMuPDF does the rendering: a pure wheel, so no Dockerfile
    change and nothing to reinstall after an image rebuild (the lesson from the
    pypdf disappearance in S7).
    """
    name = (filename or "").lower()
    warnings: list[str] = []

    for media_type, extensions in SUPPORTED_IMAGE_TYPES.items():
        if name.endswith(tuple(extensions)):
            return [(media_type, data)], warnings

    if not name.endswith(".pdf"):
        raise DocumentScanError(
            "Unsupported file type. Scanning works with PDF, JPEG, PNG and WebP documents."
        )

    import fitz  # PyMuPDF — imported here so the rest of the module loads without it

    try:
        document = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 — any parse failure is the same story to the user
        raise DocumentScanError("This PDF could not be opened; it may be corrupted.") from exc

    with document:
        if document.page_count == 0:
            raise DocumentScanError("This PDF has no pages.")
        if document.needs_pass:
            raise DocumentScanError(
                "This PDF is password protected. Remove the password and try again."
            )
        pages = min(document.page_count, MAX_PDF_PAGES)
        if document.page_count > MAX_PDF_PAGES:
            warnings.append(
                f"Only the first {MAX_PDF_PAGES} of {document.page_count} pages were read."
            )
        images = []
        for i in range(pages):
            page = document.load_page(i)
            _guard_page_size(page, i)
            images.append(
                ("image/png", page.get_pixmap(dpi=PDF_RENDER_DPI).tobytes("png"))
            )
    return images, warnings


def _guard_page_size(page, index: int) -> None:
    """Refuse a page whose PIXMAP would not fit in memory (Session HRT, C.1).

    ⚠️ THE SIZE OF THE FILE SAYS NOTHING ABOUT THE COST OF RENDERING IT.
    `get_pixmap(dpi=150)` allocates width x height x 3 bytes derived from the
    MediaBox declared INSIDE the PDF, and nothing in this function used to look
    at that number before asking for it. A file of a few dozen KB can therefore
    ask for gigabytes, which is not a hypothetical: the 520 that started this
    session was a 75 KB attachment.

    Measured 2026-08-15 at dpi=150, each row actually rendered:

        A4      1240 x 1240 px        5 MB
        20 inch 3000 x 3000 px       27 MB
        40 inch 6000 x 6000 px      108 MB
        60 inch 9000 x 9000 px      243 MB   (process peak RSS 508 MB)
        200 inch (the PDF spec's maximum without UserUnit)
                30000 x 30000 px   2 700 MB per page, 8.1 GB for three

    An allocation that size fails inside the C extension, which takes the single
    uvicorn worker with it: no exception, no log line, no ai_usage_log row, and
    at the edge a Cloudflare 520. Exactly the shape Session RS reasoned its way
    to and could not make visible, because a dead process does not log.

    THE BUDGET ADMITS EVERY REAL DOCUMENT AND IS NOT A GUESS. All 808 PDFs in
    the artefact tree were measured: every one is A4 or Letter, about 2.2 Mpx
    per page. 40 Mpx is 18x that, and it is also just above A0 at this DPI
    (34.8 Mpx), which makes the line explainable to a person: anything up to a
    full architectural sheet is read, beyond that we say so.

    Refusing rather than quietly downscaling, decided with the operator 2026-08-15: a
    page that large is almost certainly a plan or a drawing rather than a bill,
    and for an INVOICE reader a silently reduced image that makes the model
    misread an amount is worse than a refusal. A wrong number looks right.

    Measured against the same rect `get_pixmap` uses, so the guard cannot
    disagree with the allocation it is guarding.
    """
    rect = page.rect
    scale = PDF_RENDER_DPI / 72.0
    pixels = int(rect.width * scale) * int(rect.height * scale)
    if pixels > MAX_RENDER_PIXELS:
        raise DocumentScanError(
            f"Page {index + 1} is too large to read "
            f"({rect.width / 72:.0f} x {rect.height / 72:.0f} inches). "
            "Scanning works up to A0. Crop or export the relevant page and try again."
        )


def _build_messages(images: list[tuple[str, bytes]]) -> list[dict]:
    content: list[dict] = [
        {"type": "text", "text": "Read this invoice and return the JSON object."}
    ]
    for media_type, blob in images:
        encoded = base64.b64encode(blob).decode("ascii")
        content.append(
            {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{encoded}"}}
        )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


async def _call_vision(
    messages: list[dict], config: AiProviderConfig, *, user_id: int | None = None
) -> str:
    """The seam the tests monkeypatch, kept where it has always been.

    The send itself moved into `ai_client` in the extra round after Session 22:
    this and mail drafting were two copies of the same OpenAI-compatible POST,
    and the input guard and the usage log needed one place to live rather than
    two places to be forgotten.

    Vision's own error wording is preserved by translating the shared exception,
    because "document scanning service" is what the user of THIS feature is
    looking at, and a screen that suddenly said "AI provider" would be a worse
    message for a strictly worse reason.
    """
    try:
        result = await ai_client.call_chat(messages, config, user_id=user_id)
    except ai_client.AiNotConfigured as exc:
        raise DocumentScanNotConfigured(str(exc)) from exc
    except ai_client.AiProviderError as exc:
        raise DocumentScanError(f"Document scanning service failed: {exc}") from exc
    return result.content


def _first_json_object(text: str) -> dict | None:
    """The first `{...}` in `text` that is a whole JSON object, or None.

    ⚠️ **Not "from the first brace to the last brace".** That is what this did
    until 2026-12-16, and it is what broke every single scan that day — the operator
    photographed a till slip and got "could not be read as invoice fields" on a
    receipt that had worked the day before. The provider (api.ppq.ai in front of
    anthropic/claude-sonnet-5) answered with a FRAGMENT of the middle of its own
    answer in front of the real object, `finish_reason: "stop"`, one choice,
    the junk inside `content` itself:

        IL HOLDER BLACK","amount":189.00},{"description":"7324 SHOWER …180{"is_invoice":true,…

    The first `{` then sits in the wreckage, the last `}` closes the real
    object, and everything between is not JSON. Measured on the production
    provider with a receipt that had scanned cleanly the day before: 3 answers
    out of 3 arrived this way, so it was not bad luck either.

    `raw_decode` reads ONE value and stops where it ends, so each candidate
    brace can be tried in turn and the junk simply fails. A model that wraps
    its answer in prose still works, which was the original point.

    ⚠️ **"The first object that parses" is NOT enough**, and that is the whole
    reason for `MARKERS`. In all three measured answers the fragment happened to
    be cut mid-value, so nothing in it parsed — but a fragment ends wherever the
    provider cut it, and one cut a few characters later leaves a perfectly valid
    `{"description":"…","amount":189.00}` sitting in front of the real answer.
    Returning that would be worse than today's failure: the form would fill with
    one line item, no total and no supplier, and nothing would look broken. So a
    candidate has to carry at least one field of the answer we asked for; the
    first object that parses is kept only as the fallback, for a shape neither
    the prompt nor this list has seen.

    The provider's bug is the provider's; this is the tolerance the docstring
    below already promised and did not have.
    """
    MARKERS = ("is_invoice", "counterparty_name", "line_items", "confidence", "issue_date")
    decoder = json.JSONDecoder()
    fallback: dict | None = None
    index = text.find("{")
    while index != -1:
        try:
            value, _ = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict):
            if any(key in value for key in MARKERS):
                return value
            if fallback is None:
                fallback = value
        index = text.find("{", index + 1)
    return fallback


def parse_extraction(raw: str, *, allow_non_invoice: bool = False) -> ScannedInvoice:
    """Turn the model's answer into typed fields.

    Tolerant on the way in, strict on the way out: models wrap JSON in prose or
    fences often enough that insisting on a bare object would fail for a reason
    the user can do nothing about. Every VALUE is then converted defensively —
    an unparseable date becomes null rather than a 500, because a form missing
    one field still beats no form at all.

    `allow_non_invoice` is the human override (FB10): when a person has looked at
    a rejected document and says "this quotation/slip is what I pay from", the
    `is_invoice=false` verdict is skipped and the fields the model already read
    (amount, supplier, line items) are returned. The classifier stays strict;
    only a person can waive it, and only on the two interactive routes.
    """
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    data = _first_json_object(text)
    if data is None:
        raise DocumentScanError("The scan result could not be read as invoice fields.")

    if data.get("is_invoice") is False and not allow_non_invoice:
        raise DocumentNotRecognized(
            "This document does not look like an invoice. Check the link, or enter the "
            "details manually. If this quotation or payment slip is what you pay from, "
            "use 'Read as invoice anyway'."
        )

    items: list[ScannedLineItem] = []
    for entry in data.get("line_items") or []:
        if not isinstance(entry, dict):
            continue
        description = _clean_str(entry.get("description"), 500)
        amount = _decimal_or_none(entry.get("amount"))
        # The form requires both, so a half-read row would block saving.
        if description and amount is not None:
            items.append(ScannedLineItem(description=description, amount=amount))

    issue_date = _date_or_none(data.get("issue_date"))
    ambiguous = data.get("issue_date_ambiguous") is True and _date_is_swappable(issue_date)

    confidence = _clean_str(data.get("confidence"), 10) or "medium"
    currency = _clean_str(data.get("currency"), 3)
    total = _decimal_or_none(data.get("amount"))
    deposit = _decimal_or_none(data.get("deposit_amount"))
    # Models like to answer "deposit = the whole invoice" on documents with no
    # deposit at all. That would put the full sum in the diary twice, once as a
    # deposit and once as the invoice, so a deposit that is not SMALLER than the
    # total is not a deposit.
    if deposit is not None and (deposit <= 0 or (total is not None and deposit >= total)):
        deposit = None
    return ScannedInvoice(
        counterparty_name=_clean_str(data.get("counterparty_name")),
        amount=total,
        currency=currency.upper() if currency else None,
        issue_date=issue_date,
        issue_date_ambiguous=ambiguous,
        due_date=_date_or_none(data.get("due_date")),
        deposit_amount=deposit,
        deposit_due_date=_date_or_none(data.get("deposit_due_date")) if deposit else None,
        line_items=items,
        counterparty_bank_name=_clean_str(data.get("counterparty_bank_name")),
        counterparty_account_number=_clean_str(data.get("counterparty_account_number"), 60),
        counterparty_branch_code=_clean_str(data.get("counterparty_branch_code"), 20),
        counterparty_swift_bic=_clean_str(data.get("counterparty_swift_bic"), 20),
        counterparty_reference_to_use=_clean_str(data.get("counterparty_reference_to_use"), 140),
        counterparty_address=_clean_str(data.get("counterparty_address"), 400),
        counterparty_vat_number=_clean_str(data.get("counterparty_vat_number"), 40),
        counterparty_registration_no=_clean_str(data.get("counterparty_registration_no"), 40),
        counterparty_email=_clean_str(data.get("counterparty_email"), 200),
        counterparty_phone=_clean_str(data.get("counterparty_phone"), 40),
        confidence=confidence if confidence in {"high", "medium", "low"} else "medium",
        notes=_clean_str(data.get("notes"), 400),
    )


async def scan_invoice_document(
    data: bytes,
    filename: str,
    config: AiProviderConfig,
    user_id: int | None = None,
    *,
    allow_non_invoice: bool = False,
) -> ScannedInvoice:
    if not config.configured:
        raise DocumentScanNotConfigured(
            "Document scanning is not configured. Choose an endpoint and a vision "
            "model under Settings -> AI."
        )
    if not data:
        raise DocumentScanError("The document is empty.")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise DocumentScanError(
            f"This document is larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB."
        )
    # ⚠️ OFF THE EVENT LOOP (Session RS, C.2). `rasterize` renders up to three
    # pages at 150 dpi through PyMuPDF, and `_build_messages` base64-encodes the
    # result — both are CPU-bound and both ran inline. Production serves this
    # with ONE uvicorn worker (docker-compose.prod.yml has no --workers and no
    # mem_limit), so for the whole render the process answered nothing at all:
    # not this request, not anybody else's, not /health.
    #
    # The fix belongs HERE and not in the routes: `rasterize` has exactly one
    # caller in the repo, but `scan_invoice_document` has four (mail.py twice,
    # incoming_invoices.py, services/document_intake.py). One change covers all
    # of them; four changes would eventually be three.
    images, warnings = await run_in_threadpool(rasterize, data, filename)
    messages = await run_in_threadpool(_build_messages, images)
    result = await _call_vision(messages, config, user_id=user_id)
    scanned = parse_extraction(result, allow_non_invoice=allow_non_invoice)
    scanned.warnings = warnings
    logger.info(
        "Scanned %s (%d page image(s)) via %s — confidence %s",
        filename, len(images), config.model, scanned.confidence,
    )
    return scanned
