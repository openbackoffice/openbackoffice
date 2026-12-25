"""Vision extraction for onboarding documents (Session 26).

The same shape as `document_scanner`, pointed at a different kind of paper: an SA
ID book or smart card, a passport, a work permit, a bank card. It reuses that
module's `rasterize` (imported, not copied) and its structure — tolerant on the
way in, strict on the way out, degrade rather than fail — and brings its own
system prompt, its own result type and its own plausibility checks.

WHY A SEPARATE SERVICE AND NOT A SECOND PROMPT IN THE OLD ONE
-------------------------------------------------------------
`scan_invoice_document` raises `DocumentNotRecognized` when the model says "this
is not an invoice", because there the user picked the wrong file and should hear
so. Here "not recognised" is a normal outcome of a phone photo in bad light, and
the honest response is a form the person fills in by hand. Two behaviours, two
functions.

THE CHECK DIGIT IS A HINT, NEVER A GATE
---------------------------------------
An SA ID number carries a Luhn check digit and its first six digits are the date
of birth. Both are verified here, and BOTH only produce a note. The person
holding the document knows their own number better than a checksum applied to
what OCR thought it saw; a form that refuses a correct ID because the photo was
blurry is worse than one that says "please double-check this".

Task routing: `ocr`, shared with the invoice scanner (the operator, F3, 2026-08-12).
One budget, one cost bucket, no new registry entry — and therefore no risk of a
new task silently inheriting the mail_ai endpoint through `_env_layer`.
"""
import base64
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date

from fastapi.concurrency import run_in_threadpool

from app.services import ai_client
from app.services.ai_provider import AiProviderConfig
from app.services.document_scanner import rasterize

logger = logging.getLogger(__name__)

#: A phone photo of an ID book. Matches the wizard's own upload cap so the two
#: limits cannot disagree about the same file.
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


class IdentityScanNotConfigured(RuntimeError):
    """No provider — the feature is off, not broken."""


class IdentityScanError(RuntimeError):
    """Provider error, unreadable image, or an unusable answer."""


@dataclass
class ScannedIdentity:
    """Everything the model could read. Every field optional by construction: a
    work permit has no bank name, a bank card has no date of birth, and a half-
    read document still saves most of the typing."""
    is_recognized: bool = False
    document_kind: str | None = None      # sa_id | passport | work_permit | bank_card
    id_number: str | None = None
    surname: str | None = None
    given_names: str | None = None
    date_of_birth: date | None = None
    nationality: str | None = None
    permit_number: str | None = None
    permit_expiry: date | None = None
    bank_name: str | None = None
    account_number: str | None = None
    confidence: str = "medium"
    notes: str | None = None
    #: Plausibility hints added by THIS module, not by the model.
    warnings: list[str] = field(default_factory=list)


SYSTEM_PROMPT = """You read South African identity and banking documents and return JSON.

Return ONLY a JSON object with these keys:
  is_recognized   true if this is an identity document, work permit or bank card
  document_kind   one of "sa_id", "passport", "work_permit", "bank_card", or null
  id_number       the ID or passport number exactly as printed, digits only where it is digits only
  surname         family name as printed
  given_names     all given names as printed, space separated
  date_of_birth   "YYYY-MM-DD" or null
  nationality     as printed, or null
  permit_number   work permit number, or null
  permit_expiry   "YYYY-MM-DD" or null
  bank_name       for a bank card, the issuing bank, or null
  account_number  for a bank card, the long card number, or null
  confidence      "high", "medium" or "low"
  notes           one short sentence if something is unclear, else null

Rules:
- Use null for anything you cannot read. NEVER guess a digit.
- Do not correct or reformat numbers. Return what is printed.
- If the image is not an identity document, work permit or bank card, set
  is_recognized to false and leave every other field null.
"""


def _clean_str(value, limit: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:limit] or None


def _date_or_none(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def luhn_ok(number: str) -> bool:
    """The SA ID check digit. Standard Luhn over all 13 digits."""
    digits = [int(c) for c in number if c.isdigit()]
    if len(digits) != 13:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def birth_date_from_id(number: str) -> date | None:
    """The first six digits of an SA ID are YYMMDD.

    The century is inferred from today: a two-digit year that would land in the
    future belongs to the previous century. Somebody born in 2009 reads as 09,
    and so does 1909 — but nobody born in 1909 is starting a job.
    """
    digits = "".join(c for c in number if c.isdigit())
    if len(digits) != 13:
        return None
    year, month, day = int(digits[0:2]), int(digits[2:4]), int(digits[4:6])
    today = date.today()
    century = today.year - (today.year % 100)
    full_year = century + year
    if full_year > today.year:
        full_year -= 100
    try:
        return date(full_year, month, day)
    except ValueError:
        return None


def check_plausibility(scanned: ScannedIdentity, national_id_kind: str | None) -> list[str]:
    """Hints, never refusals — see the module docstring.

    NI-4: only for the national ID the company's jurisdiction knows
    (`Jurisdiction.national_id_kind`, ZA: "sa_id"). Without one no number is
    judged — a Swiss or German ID run through a South African checksum would
    come back "please double-check" every time."""
    warnings: list[str] = []
    if not scanned.id_number:
        return warnings
    digits = "".join(c for c in scanned.id_number if c.isdigit())
    if national_id_kind == "sa_id" and scanned.document_kind == "sa_id" and len(digits) == 13:
        if not luhn_ok(digits):
            warnings.append(
                "The ID number's check digit does not add up — please compare it with your document."
            )
        derived = birth_date_from_id(digits)
        if derived and scanned.date_of_birth and derived != scanned.date_of_birth:
            warnings.append(
                "The date of birth does not match the ID number — please check both."
            )
        elif derived and not scanned.date_of_birth:
            # A free, exact answer the model did not have to read off a blurry
            # line. Only when the checksum held, so a misread number cannot
            # invent a birthday.
            if luhn_ok(digits):
                scanned.date_of_birth = derived
    return warnings


def _build_messages(images: list[tuple[str, bytes]], kind: str) -> list[dict]:
    hint = {
        "id_copy": "This should be an ID book, ID card or passport.",
        "work_permit": "This should be a work permit.",
        "bank_card": "This should be a bank card.",
    }.get(kind, "")
    content: list[dict] = [
        {"type": "text", "text": f"Read this document and return the JSON object. {hint}".strip()}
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
    """The seam the tests monkeypatch — same role as document_scanner._call_vision.

    Everything HTTP happens inside `ai_client.call_chat`, which is where the
    input cap and the usage log live (ai-routing.md). Calling a provider directly
    from here would dismantle both without anyone noticing.
    """
    try:
        result = await ai_client.call_chat(messages, config, user_id=user_id)
    except ai_client.AiNotConfigured as exc:
        raise IdentityScanNotConfigured(str(exc)) from exc
    except ai_client.AiProviderError as exc:
        raise IdentityScanError(f"Document reading failed: {exc}") from exc
    return result.content


def parse_extraction(raw: str, national_id_kind: str | None) -> ScannedIdentity:
    """Turn the model's answer into typed fields.

    Tolerant in, strict out: models wrap JSON in prose or fences often enough
    that insisting on a bare object would fail for a reason nobody can act on.
    Every VALUE is then converted defensively — an unparseable date becomes null
    rather than an exception, because a form missing one field still beats no
    form at all.
    """
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise IdentityScanError("The scan result could not be read.")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise IdentityScanError("The scan result could not be read.") from exc
    if not isinstance(data, dict):
        raise IdentityScanError("The scan result could not be read.")

    if not data.get("is_recognized"):
        return ScannedIdentity(is_recognized=False, notes=_clean_str(data.get("notes"), 300))

    kind = _clean_str(data.get("document_kind"), 20)
    confidence = _clean_str(data.get("confidence"), 10) or "medium"
    scanned = ScannedIdentity(
        is_recognized=True,
        document_kind=kind if kind in {"sa_id", "passport", "work_permit", "bank_card"} else None,
        id_number=_clean_str(data.get("id_number"), 60),
        surname=_clean_str(data.get("surname")),
        given_names=_clean_str(data.get("given_names")),
        date_of_birth=_date_or_none(data.get("date_of_birth")),
        nationality=_clean_str(data.get("nationality")),
        permit_number=_clean_str(data.get("permit_number"), 60),
        permit_expiry=_date_or_none(data.get("permit_expiry")),
        bank_name=_clean_str(data.get("bank_name")),
        account_number=_clean_str(data.get("account_number"), 60),
        confidence=confidence if confidence in {"high", "medium", "low"} else "medium",
        notes=_clean_str(data.get("notes"), 300),
    )
    scanned.warnings = check_plausibility(scanned, national_id_kind)
    return scanned


async def scan_identity_document(
    data: bytes,
    filename: str,
    kind: str,
    config: AiProviderConfig,
    national_id_kind: str | None,
    user_id: int | None = None,
) -> ScannedIdentity:
    if not config.configured:
        raise IdentityScanNotConfigured("Document reading is not configured.")
    if not data:
        raise IdentityScanError("The photo is empty.")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise IdentityScanError(
            f"This photo is larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB."
        )
    # Off the event loop, exactly like `document_scanner` (Session RS, C.2).
    #
    # ⚠️ The RS prompt assumed `rasterize` had a single caller in the repo. It
    # has two, and THIS is the one that matters more: `scan_identity_document`
    # hangs off `self_onboarding.py`, an UNAUTHENTICATED endpoint (which is why
    # it carries its own per-submission call cap, ai-routing.md §6). Rendering
    # inline there means anyone with the onboarding link can stall the single
    # production uvicorn worker for the duration of a 150 dpi render, without a
    # login. Fixing only the invoice path would have left the open door open.
    images, _ = await run_in_threadpool(rasterize, data, filename)
    messages = await run_in_threadpool(_build_messages, images, kind)
    result = await _call_vision(messages, config, user_id=user_id)
    scanned = parse_extraction(result, national_id_kind)
    # NEVER log the extracted values: this is exactly the PII the personnel file
    # exists to keep in one place (employee.py, POPIA note).
    logger.info(
        "Scanned onboarding document (%s) via %s — recognized=%s confidence=%s",
        kind, config.model, scanned.is_recognized, scanned.confidence,
    )
    return scanned
