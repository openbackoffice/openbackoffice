"""The folder watcher: OneDrive drop -> OCR -> draft incoming invoice (Session 25).

a colleague drops a supplier invoice into `…/Accounting/Creditors/Invoices to be paid`
and expects to find it in the ERP. This module is the part between those two
sentences.

**Where the bytes come from (D120).** Not from Graph. A personal Microsoft
account has no app-only Graph token, and the Azure app the picker uses is
registered as an SPA, whose refresh tokens live 24 hours — neither can drive a
background job. What the the production box *does* have is an rclone remote whose token
has been refreshing itself for months, and a proven pattern for handing a host
directory to the backend read-only (the knowledge base since Session 11). So a
host timer mirrors the watched folders into a directory, and this service reads
files. The ERP holds no Microsoft credential at all, which also means it cannot
damage anything in OneDrive: it only ever reads.

Rclone stays on the host and remains the single owner of its config on purpose.
Running it inside the container would mean two processes refreshing the same
OAuth token — and the other one is the nightly backup chain.

**How the two sides agree on what to mirror.** The admin edits folders in the
ERP (the operator 2026-07-30: the accountants are restructuring the accounting tree,
so the path has to be changeable without a deploy). The backend writes them into
a control file in the shared directory; the host script reads it. One-way, no
API call, no token — the same handshake shape as the KB export mount.

**The first pass imports what is there — and stops if there is too much.**
This was the other way round until the operator read it back (2026-07-30): the folder
is called `Invoices to be paid` and it is a WORK QUEUE, emptied by moving paid
documents out. Everything in it is by definition an open invoice, so recording
the contents as "already there" ignored precisely the invoices somebody was
waiting for.

The danger the old rule guarded against is real, though — point the path at
`Paid by tenant A_the bank` (124 files) and a silent bulk import follows. So
the guard moved from "is this the first pass" to "HOW MANY are there", which is
the question that actually tells a to-pay folder from an archive. Above
FIRST_SCAN_CONFIRM_LIMIT the folder holds and asks; the admin then imports them
all or marks them as already there.

**Nothing is ever silently dropped.** An unreadable field still produces a draft,
flagged `needs_review`; a document the model says is not an invoice produces no
draft but a visible `not_an_invoice` row; a provider outage produces a `failed`
row that retries. The one thing that never happens is a file disappearing
without a trace, because that is indistinguishable from never having arrived.

`_scan_document` is the single OCR touchpoint — tests monkeypatch exactly there,
the same way mail_ai._call_llm and mail_smtp._deliver are patched.
"""
import asyncio
import hashlib
import json
import logging
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.config import settings
from app.models.company import Company
from app.models.document_intake import (
    BASELINE,
    FAILED,
    MAX_ATTEMPTS,
    NOT_AN_INVOICE,
    PENDING,
    PROCESSED,
    PURPOSE_DOCUMENTS,
    DocumentIntakeFile,
    DocumentIntakeFolder,
    is_box_path,
)
from app.models.incoming_invoice import IncomingInvoice
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.tenant import Tenant
from app.services import accounting_filing
from app.services.ai_provider import resolve_doc_ai
from app.services.document_scanner import (
    DocumentNotRecognized,
    DocumentScanError,
    DocumentScanNotConfigured,
    MAX_DOCUMENT_BYTES,
    ScannedInvoice,
    scan_invoice_document,
)
from app.services.name_matching import NAME_MATCH_THRESHOLD, name_similarity
from app.services.payments import settle_draft_as_paid

logger = logging.getLogger(__name__)

#: The file the host mirror script reads. Lives in the shared directory so the
#: two sides need nothing else in common.
CONTROL_FILE = "watch-config.json"

#: What the scanner can actually read (see document_scanner.rasterize). Anything
#: else in the folder — a spreadsheet, a .msg, a stray note — is left alone
#: rather than sent to a vision model that will reject it three times.
SUPPORTED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}

#: rclone writes to a temp name and renames on completion, so a visible file is
#: normally whole. These are the exceptions worth skipping anyway.
IGNORED_SUFFIXES = {".partial", ".tmp"}

#: Auto-linking a supplier to a CRM contact only at near-certainty. The scan
#: endpoint suggests from 0.6 (D78) because a human is looking at it; here
#: nobody is, and a wrong link on a document about money is worse than an empty
#: field somebody fills in one click.
AUTO_LINK_THRESHOLD = 0.95

#: How many documents a folder may hold on its FIRST pass before the watcher
#: stops and asks instead of importing. A "to be paid" queue realistically holds
#: a handful to a couple of dozen; the archive folders next to it hold 31, 53,
#: 124 and 132. The number sits between those two worlds on purpose — it is the
#: difference between "here is this month's work" and "somebody typed the wrong
#: path". Only the first pass is measured: afterwards documents trickle in, and
#: a genuine batch of thirty is a colleague emptying his desk.
FIRST_SCAN_CONFIRM_LIMIT = 25

#: A draft has to have these, the model may fail to read any of them. Inventing
#: a value and flagging it beats refusing to create the draft: the document is
#: what matters, and a form with four fields filled beats no form at all.
PLACEHOLDER_NAME = "Unknown supplier"
ZERO = Decimal("0.00")


class IntakeNotConfigured(RuntimeError):
    """No mirror directory — the feature is switched off, not broken."""


def intake_root() -> Optional[Path]:
    """The shared directory, or None when the feature is not wired up."""
    if not settings.document_intake_path:
        return None
    return Path(settings.document_intake_path)


def folder_dir(root: Path, folder_id: int) -> Path:
    """Mirror directory for one watched folder.

    Keyed by id rather than by the OneDrive path: renaming a folder in the ERP
    must not orphan everything already mirrored, and a path with slashes and
    spaces is not a directory name.
    """
    return root / str(folder_id)


# ── Control file ─────────────────────────────────────────────────

async def write_control_file(session: AsyncSession) -> Optional[Path]:
    """Publish the current folder list for the host mirror script.

    Called after every folder write. Best-effort by design: an unavailable
    mount costs a stale mirror config, and refusing to save the folder would be
    a worse trade (the same call the KB export makes, D101).
    """
    root = intake_root()
    if root is None:
        return None
    folders = (
        await session.exec(select(DocumentIntakeFolder).order_by(DocumentIntakeFolder.id))
    ).all()
    tenants = {t.id: t for t in (await session.exec(select(Tenant))).all()}
    payload = {
        "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "folders": [
            {
                "id": f.id,
                "tenant": tenants[f.tenant_id].name if f.tenant_id in tenants else None,
                "remote_path": f.remote_path,
                "local_dir": str(f.id),
                "purpose": f.purpose,
                "enabled": f.enabled,
            }
            for f in folders
            # A box folder has nothing in OneDrive to mirror (BOT-BELEG-1). Handed
            # to the host it would run `rclone copy box:…` and fail every pass.
            if not is_box_path(f.remote_path)
        ],
    }
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = root / CONTROL_FILE
        # Write-then-rename: the host script may read at any moment, and half a
        # JSON file is a parse error that would stop the mirror.
        temp = target.with_suffix(".json.tmp")
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        temp.replace(target)
        return target
    except OSError:
        logger.warning("Could not write the intake control file", exc_info=True)
        return None


# ── On-demand mirror refresh (FB1) ───────────────────────────────
#
# "Check now" used to read the local mirror and nothing else. That is a
# reasonable thing for it to do and a terrible thing for it to be CALLED: the
# folder a colleague had just filled stayed empty for ten minutes while the button
# kept saying "nothing new", twice. The honest options were to rename the button
# or to make it true. the operator chose true.
#
# The container still cannot run rclone — same wall as D120, and the reason has
# not moved: rclone lives on the host as the single owner of the OAuth token the
# nightly backup also refreshes. So the request crosses the same one-way
# handshake the folder config already uses. A file appears in the shared
# directory; a host timer notices within the minute, mirrors, and answers.
#
# THE NONCE IS THE POINT. Waiting for the request file to VANISH would only
# prove the host had read it, and the interesting moment is when the copying
# has finished. So the host echoes the nonce into a done-file, and the backend
# waits for that exact value — an answer to some earlier request cannot be
# mistaken for an answer to this one.

REFRESH_REQUEST_FILE = "refresh.request"
REFRESH_DONE_FILE = "refresh.done"

#: How long to wait for the host. The timer runs every minute, so anything under
#: ~70s would report a timeout on a perfectly healthy box roughly half the time.
REFRESH_WAIT_SECONDS = 90
REFRESH_POLL_SECONDS = 2


def request_mirror_refresh() -> Optional[str]:
    """Ask the host to mirror now. Returns the nonce, or None if not wired up."""
    root = intake_root()
    if root is None:
        return None
    nonce = uuid.uuid4().hex
    try:
        root.mkdir(parents=True, exist_ok=True)
        # A stale answer from a previous request must not satisfy this one on the
        # first poll. Removing it here rather than trusting the nonce alone keeps
        # the directory from accumulating them.
        (root / REFRESH_DONE_FILE).unlink(missing_ok=True)
        temp = root / (REFRESH_REQUEST_FILE + ".tmp")
        temp.write_text(nonce + "\n", encoding="utf-8")
        temp.replace(root / REFRESH_REQUEST_FILE)
        return nonce
    except OSError:
        logger.warning("Could not request a mirror refresh", exc_info=True)
        return None


async def await_mirror_refresh(nonce: str) -> bool:
    """Wait for the host to finish mirroring. False on timeout — never raises.

    A timeout is not an error worth failing the request over: the local mirror
    is still there and still worth scanning. It only means the answer has to say
    so, instead of implying the folder was checked against OneDrive when it was
    not.
    """
    root = intake_root()
    if root is None:
        return False
    done = root / REFRESH_DONE_FILE
    deadline = time.monotonic() + REFRESH_WAIT_SECONDS
    # Look BEFORE sleeping, always at least once. A fast host can answer inside
    # the first poll interval, and a zero-length wait has to mean "look once and
    # move on" rather than "do not look at all" — which is what a plain
    # while-condition would have made it.
    while True:
        try:
            if done.read_text(encoding="utf-8").strip() == nonce:
                return True
        except OSError:
            pass  # not there yet, or being written this instant
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(REFRESH_POLL_SECONDS)
    logger.info("Mirror refresh did not report back within %ss", REFRESH_WAIT_SECONDS)
    return False


# ── Scanning ─────────────────────────────────────────────────────

def _list_files(directory: Path) -> list[tuple[str, Path]]:
    """(file_key, path) for every readable document below `directory`.

    file_key is the path relative to the folder root, forward-slashed so the
    same file yields the same key whichever platform mirrored it.
    """
    if not directory.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        suffix = path.suffix.lower()
        if suffix in IGNORED_SUFFIXES or suffix not in SUPPORTED_SUFFIXES:
            continue
        found.append((path.relative_to(directory).as_posix(), path))
    return found


def _files_of(folder: DocumentIntakeFolder, directory: Path) -> list[tuple[str, Path]]:
    """What counts as a file depends on what the folder is for: an invoice is
    something the scanner can read, a document can be anything."""
    if folder.purpose == PURPOSE_DOCUMENTS:
        from app.services import rental_doc_inbox

        return rental_doc_inbox.list_files(directory)
    return _list_files(directory)


#: A folder whose mirror directory does not exist at all. Not the same as an
#: empty one, and the difference is the whole point: "nothing arrived" is a fact
#: about OneDrive, "never mirrored" is a fact about the plumbing. Reporting both
#: as "0 drafts created" is how a working feature reads as broken — the operator typed
#: two real OneDrive paths, got "0 drafts created, 0 failed" and reasonably
#: concluded the scanner was broken, when nothing had ever put a file where the
#: backend looks (2026-07-30).
MIRROR_MISSING = "missing"
MIRROR_EMPTY = "empty"
MIRROR_POPULATED = "populated"


def mirror_state(root: Optional[Path], folder: DocumentIntakeFolder) -> tuple[str, int]:
    """(state, file count) for one folder's mirror directory."""
    if root is None:
        return MIRROR_MISSING, 0
    directory = folder_dir(root, folder.id)
    if not directory.is_dir():
        return MIRROR_MISSING, 0
    files = _files_of(folder, directory)
    return (MIRROR_POPULATED if files else MIRROR_EMPTY), len(files)


async def _scan_document(
    data: bytes, filename: str, session: AsyncSession, *, allow_non_invoice: bool = False
) -> ScannedInvoice:
    """Single OCR touchpoint — the Session 15 sink, unchanged and unforked."""
    return await scan_invoice_document(
        data, filename, await resolve_doc_ai(session), allow_non_invoice=allow_non_invoice
    )


async def _auto_link(session: AsyncSession, name: str) -> tuple[Optional[int], Optional[int]]:
    """(company_id, person_id) for a near-exact CRM match, else (None, None)."""
    companies = (await session.exec(select(Company).where(Company.status != "archived"))).all()
    for company in companies:
        if name_similarity(name, company.name) >= AUTO_LINK_THRESHOLD:
            return company.id, None
    persons = (await session.exec(select(Person).where(Person.is_archived == False))).all()  # noqa: E712
    for person in persons:
        full_name = f"{person.first_name} {person.last_name}".strip()
        if name_similarity(name, full_name) >= AUTO_LINK_THRESHOLD:
            return None, person.id
    return None, None


async def _known_contact_name(
    session: AsyncSession,
    name: str,
    person_id: Optional[int],
    company_id: Optional[int],
) -> tuple[bool, str]:
    """(agrees with the letterhead, the contact's display name).

    The mail's CRM link names whoever SENT the message, and that is only the
    supplier when the supplier sent it. A forwarded bill is sent by us: the operator
    forwarded FMC the town's invoice to info@ (2026-10-21) and the draft came back
    linked to the operator, because his own address is a CRM person. So the link
    has to be consistent with the letterhead before it is believed. A person
    counts as agreeing through any company they are related to, since a supplier's
    clerk sends the bill and the letterhead carries the company.

    Agreement uses the suggestion threshold, not the auto-link one: this is not
    discovering a contact from a name, only checking that the name does not
    contradict a link we already have for an independent reason.
    """
    names: list[str] = []
    if company_id is not None:
        company = await session.get(Company, company_id)
        if company is not None:
            names.append(company.name)
    if person_id is not None:
        person = await session.get(Person, person_id)
        if person is not None:
            names.append(f"{person.first_name} {person.last_name}".strip())
            names.extend((await session.exec(
                select(Company.name)
                .join(Relationship, Relationship.company_id == Company.id)
                .where(Relationship.person_id == person_id)
            )).all())
    agrees = any(name_similarity(name, candidate) >= NAME_MATCH_THRESHOLD for candidate in names)
    return agrees, (names[0] if names else "")


async def _find_similar(
    session: AsyncSession, tenant_id: int, name: str, amount: Decimal, issue_date: date
) -> Optional[IncomingInvoice]:
    """An existing invoice that looks like the same bill.

    Warn, never block (D77): a supplier legitimately re-sends a PDF, and only a
    human knows whether this is that or a second month's rent. The check is
    inside the folder's company, so it can never reveal that another company
    holds a document.
    """
    rows = (
        await session.exec(
            select(IncomingInvoice)
            .where(IncomingInvoice.tenant_id == tenant_id)
            .where(IncomingInvoice.amount == amount)
            .where(IncomingInvoice.issue_date == issue_date)
        )
    ).all()
    for row in rows:
        if name_similarity(name, row.counterparty_name) >= AUTO_LINK_THRESHOLD:
            return row
    return None


async def create_draft_from_scan(
    session: AsyncSession,
    *,
    tenant_id: int,
    scanned: ScannedInvoice,
    external_ref: str,
    file_name: str,
    fallback_date: date,
    known_person_id: Optional[int] = None,
    known_company_id: Optional[int] = None,
    extra_reasons: Optional[list[str]] = None,
    document_kind: str = "invoice",
    created_by_user_id: Optional[int] = None,
) -> IncomingInvoice:
    """Turn a reading into a draft, filling the required gaps and saying so.

    Shared by BOTH intake routes since FB5: the folder watcher below, and the
    mail-attachment button (`POST /mail/attachments/{id}/read-as-invoice`).
    Extracted rather than copied because everything that makes a draft
    trustworthy lives here — which gaps get filled with what, which of them
    raise `needs_review`, and the near-certainty threshold on the CRM link. A
    second copy would drift on exactly those rules, and the drift would be
    invisible: both routes would keep producing drafts.

    `known_person_id` / `known_company_id` come from the caller when it already
    knows the counterparty for a better reason than name similarity — the mail
    route passes the CRM contact the message is linked to. It wins over the
    name match, and it is the reason the mail route is more accurate than the
    folder: a file in a folder has no sender. It wins only while the letterhead
    does not contradict it (`_known_contact_name`): a forwarded bill's sender is
    whoever forwarded it.
    """
    reasons: list[str] = list(extra_reasons or [])

    name = scanned.counterparty_name
    if not name:
        # The filename is the best remaining guess and usually carries the
        # supplier — better than a bare placeholder the user has to decode.
        name = Path(file_name).stem.strip() or PLACEHOLDER_NAME
        reasons.append("supplier name could not be read, taken from the file name")

    amount = scanned.amount
    if amount is None:
        amount = ZERO
        reasons.append("total could not be read")

    issue_date = scanned.issue_date
    if issue_date is None:
        issue_date = fallback_date
        reasons.append("invoice date could not be read, using the file date")

    due_date = scanned.due_date or issue_date
    if scanned.due_date is None:
        # Not on its own a reason to flag: plenty of invoices print no due date
        # (the scanner is told not to invent one from payment terms).
        reasons.append("no due date printed, set to the invoice date")

    # NI-2 b2: "foreign" means foreign to the billed company, not to South
    # Africa. An unprinted currency is assumed to be the company's own.
    home_currency = regional.effective_currency(await session.get(Tenant, tenant_id))
    currency = (scanned.currency or home_currency).upper()
    foreign_currency = currency != home_currency
    if foreign_currency:
        reasons.append(f"invoice is in {currency}, not {home_currency}")

    use_known = known_person_id is not None or known_company_id is not None
    sender_set_aside = False
    if use_known and scanned.counterparty_name is not None:
        # Without a reading there is nothing to contradict the sender with, and
        # the sender is then the best answer left.
        use_known, known_name = await _known_contact_name(
            session, scanned.counterparty_name, known_person_id, known_company_id
        )
        if not use_known:
            sender_set_aside = True
            reasons.append(
                f"the mail came from {known_name or 'a CRM contact'}, not from "
                f"{scanned.counterparty_name}, so the sender was not taken as the supplier"
            )
    if use_known:
        company_id, person_id = known_company_id, known_person_id
    else:
        company_id, person_id = await _auto_link(session, name)

    similar = await _find_similar(session, tenant_id, name, amount, issue_date)
    if similar:
        reasons.append(f"looks like incoming invoice #{similar.id}, already recorded")

    # The three fields a draft cannot do without, plus a reading the model itself
    # distrusts, plus a foreign currency, plus a possible double, plus a sender
    # that was set aside with nobody found in its place (the reason only shows
    # on a flagged draft, and "who is this from" is then open). A missing due
    # date alone does not qualify — that is a normal invoice.
    needs_review = (
        scanned.counterparty_name is None
        or scanned.amount is None
        or scanned.issue_date is None
        or scanned.confidence == "low"
        or foreign_currency
        or similar is not None
        or (sender_set_aside and company_id is None and person_id is None)
    )
    if scanned.confidence == "low":
        reasons.append("the scan was low confidence")
    if scanned.notes:
        reasons.append(scanned.notes)
    for warning in scanned.warnings:
        reasons.append(warning)

    invoice = IncomingInvoice(
        tenant_id=tenant_id,
        counterparty_name=name[:200],
        counterparty_company_id=company_id,
        counterparty_person_id=person_id,
        counterparty_bank_name=scanned.counterparty_bank_name,
        counterparty_account_number=scanned.counterparty_account_number,
        counterparty_branch_code=scanned.counterparty_branch_code,
        counterparty_swift_bic=scanned.counterparty_swift_bic,
        counterparty_reference_to_use=scanned.counterparty_reference_to_use,
        # The letterhead (D171, 2026-08-02). This pass used to drop it on the
        # floor: nobody is watching an automatic import, so the only place those
        # fields could have gone was the draft, and they went nowhere. The
        # visible symptom was in the CRM — pressing "add this supplier" on an
        # imported invoice opened an empty form even though the address, VAT
        # number and registration number were printed on the document.
        counterparty_address=scanned.counterparty_address,
        counterparty_vat_number=scanned.counterparty_vat_number,
        counterparty_registration_no=scanned.counterparty_registration_no,
        counterparty_email=scanned.counterparty_email,
        counterparty_phone=scanned.counterparty_phone,
        amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        deposit_amount=scanned.deposit_amount,
        deposit_due_date=scanned.deposit_due_date,
        line_items=[
            {"description": li.description, "amount": str(li.amount)} for li in scanned.line_items
        ],
        # A pointer, never a copy (Session 3b, unchanged): the rclone path of
        # the document in OneDrive, or since FB5 a `mail:<id>/<filename>`
        # pointer at the message it arrived in. The UI tells the three shapes
        # apart by their scheme.
        external_ref=external_ref,
        status="draft",
        # A display label, not a status (FB10). Default "invoice"; the mail-
        # button overrides pass "quotation" / "payment_slip" when a human waives
        # the classifier. The folder watcher never overrides, so it keeps the
        # default and this argument stays untouched there.
        document_kind=document_kind,
        needs_review=needs_review,
        review_reason="; ".join(reasons)[:500] or None,
        # NULL for the folder watcher — no person created that. The interactive
        # routes (mail button) pass the user who pressed it, so their audit trail
        # names a real actor instead of claiming nobody did (FB10 corrected the
        # old blanket NULL, which was already untrue for the mail click).
        created_by_user_id=created_by_user_id,
    )
    session.add(invoice)
    await session.flush()
    return invoice


async def _create_draft(
    session: AsyncSession,
    folder: DocumentIntakeFolder,
    scanned: ScannedInvoice,
    file_key: str,
    file_name: str,
    file_mtime: date,
) -> IncomingInvoice:
    """The folder watcher's call into the shared draft builder above."""
    return await create_draft_from_scan(
        session,
        tenant_id=folder.tenant_id,
        scanned=scanned,
        external_ref=f"{folder.remote_path.rstrip('/')}/{file_key}",
        file_name=file_name,
        fallback_date=file_mtime,
        document_kind="payment_slip" if folder.receipts_paid_by else "invoice",
    )


async def _settle_receipt(
    session: AsyncSession, folder: DocumentIntakeFolder, invoice: IncomingInvoice
) -> bool:
    """Book a cleanly read slip from a receipts folder as paid, then file it.

    The money is already spent (the folder says so, and the operator confirmed the
    photo in the bot), so the only open question is whether the READING can be
    trusted. `needs_review` already answers that for every draft — supplier,
    total and date read, confidence not low, home currency, not a look-alike of
    something recorded — and a doubtful slip stays a draft for a person to
    record. The slip's date is the payment date: it is a till slip, paid at the
    till.
    """
    if not folder.receipts_paid_by or invoice.needs_review or invoice.amount <= ZERO:
        return False
    paid_on = invoice.issue_date
    await settle_draft_as_paid(
        session, invoice, amount=invoice.amount, paid_on=paid_on,
        paid_by=folder.receipts_paid_by, user_id=None,
    )
    await session.commit()
    logger.info(
        "Intake booked receipt %d as paid by %r on %s (tenant %d)",
        invoice.id, folder.receipts_paid_by, paid_on, folder.tenant_id,
    )
    await accounting_filing.after_incoming_payment(session, invoice.id, paid_on, None)
    return True


async def scan_folder(
    session: AsyncSession, folder: DocumentIntakeFolder, *, new_only: bool = False
) -> dict:
    """One pass over one folder. Returns a small summary for the log.

    Commits per file rather than per folder: a provider timeout on file 7 must
    not roll back the six drafts already created.

    `new_only` is the minute job for box folders: it reads what has just
    arrived and leaves retries to the regular pass, so a provider outage spends
    the three attempts over half an hour rather than three minutes.
    """
    summary = {"baseline": 0, "created": 0, "failed": 0, "skipped": 0,
               "not_an_invoice": 0, "awaiting_confirmation": 0, "not_mirrored": 0,
               "filed": 0, "unknown": 0}
    root = intake_root()
    if root is None:
        raise IntakeNotConfigured("No intake directory configured (DOCUMENT_INTAKE_PATH)")

    directory = folder_dir(root, folder.id)
    if not directory.is_dir():
        # Nothing has ever been mirrored here. Say so instead of reporting a
        # successful pass over nothing: an admin who has just entered a path
        # cannot tell those two apart, and the second one looks like a bug in
        # the scanner rather than a missing timer.
        folder.last_scan_at = datetime.utcnow()
        session.add(folder)
        await session.commit()
        summary["not_mirrored"] = 1
        return summary

    files = _files_of(folder, directory)
    known = {
        row.file_key: row
        for row in (
            await session.exec(
                select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == folder.id)
            )
        ).all()
    }

    # ── First contact: import, unless the pile says "wrong folder" ──
    if not folder.initial_scan_done:
        if len(files) > FIRST_SCAN_CONFIRM_LIMIT:
            # Hold, do not import, do not mark done: the admin decides, and the
            # folder keeps saying so on every pass until they do.
            usual = "an inbox" if folder.purpose == PURPOSE_DOCUMENTS else "a to-pay queue"
            folder.last_error = (
                f"{len(files)} documents are in this folder on the first check. "
                f"That is more than {usual} usually holds, so nothing was "
                f"imported yet — confirm below to import them, or mark them as "
                f"already dealt with."
            )
            folder.last_scan_at = datetime.utcnow()
            session.add(folder)
            await session.commit()
            summary["awaiting_confirmation"] = len(files)
            logger.info(
                "Intake folder %s holds %d files on its first check — waiting for confirmation",
                folder.id, len(files),
            )
            return summary
        folder.initial_scan_done = True
        session.add(folder)
        await session.commit()

    if folder.purpose == PURPOSE_DOCUMENTS:
        from app.services import booking_bitcoin, rental_doc_inbox

        return {**summary,
                **await rental_doc_inbox.scan(session, folder, directory, booking_bitcoin.local_today())}

    # ── Steady state: only what has no row yet, plus retryable rows ──
    for file_key, path in files:
        record = known.get(file_key)
        if record is not None and (new_only or record.status not in {PENDING, FAILED}):
            continue
        if record is not None and record.attempts >= MAX_ATTEMPTS:
            summary["skipped"] += 1
            continue

        if record is None:
            record = DocumentIntakeFile(
                folder_id=folder.id,
                tenant_id=folder.tenant_id,
                file_key=file_key,
                file_name=path.name,
                status=PENDING,
            )
            session.add(record)
            # Commit the row BEFORE the slow call: if the process dies mid-scan
            # the file is already known, and the unique constraint means a
            # concurrent pass cannot insert it twice.
            await session.commit()
            await session.refresh(record)

        try:
            data = path.read_bytes()
        except OSError as exc:
            record.status = FAILED
            record.attempts += 1
            record.error = f"Could not read the file: {exc}"[:500]
            session.add(record)
            await session.commit()
            summary["failed"] += 1
            continue

        record.size_bytes = len(data)
        record.content_sha256 = hashlib.sha256(data).hexdigest()
        record.attempts += 1

        if len(data) > MAX_DOCUMENT_BYTES:
            # Not retryable — a 30 MB file will still be 30 MB next pass.
            record.status = FAILED
            record.attempts = MAX_ATTEMPTS
            record.error = f"Larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB"
            session.add(record)
            await session.commit()
            summary["failed"] += 1
            continue

        try:
            if folder.receipts_paid_by:
                # D-FB10a keeps the classifier strict on the unattended path, and
                # it stays strict for the to-pay folders. A receipts folder is
                # different: a person said "this is a receipt" before the file
                # got here (the bot's ✅), and a till slip often prints no "Tax
                # Invoice" heading for the gate to find.
                scanned = await _scan_document(data, path.name, session, allow_non_invoice=True)
            else:
                scanned = await _scan_document(data, path.name, session)
        except DocumentNotRecognized:
            # A real answer, not a failure: stop asking, stay visible.
            #
            # The scanner's own wording ("check the link, or enter the details
            # manually") belongs to the interactive path, where somebody clicked
            # a link. Nobody clicked anything here, so it is replaced with what
            # this actually means: something is in the to-pay folder that is not
            # a bill. The first real run found one — a the bank payment
            # confirmation filed as "FMC_Tax Invoice INA18157_March_FARM001.pdf".
            # The model read the content rather than the name and was right, and
            # the useful thing to tell a human is which folder to look in.
            record.status = NOT_AN_INVOICE
            record.attempts = MAX_ATTEMPTS
            record.error = (
                "Not a supplier invoice — it reads like a payment confirmation, "
                "statement or agreement. No draft was created; the file is still "
                "in the folder."
            )
            record.processed_at = datetime.utcnow()
            session.add(record)
            await session.commit()
            summary["not_an_invoice"] += 1
            continue
        except (DocumentScanError, DocumentScanNotConfigured) as exc:
            record.status = FAILED
            record.error = str(exc)[:500]
            session.add(record)
            await session.commit()
            summary["failed"] += 1
            logger.warning("Intake scan failed for %s: %s", file_key, exc)
            continue
        except Exception as exc:  # noqa: BLE001 — one bad file must not stop the pass
            record.status = FAILED
            record.error = f"Unexpected error: {exc}"[:500]
            session.add(record)
            await session.commit()
            summary["failed"] += 1
            logger.exception("Unexpected error scanning %s", file_key)
            continue

        mtime = date.fromtimestamp(path.stat().st_mtime)
        invoice = await _create_draft(session, folder, scanned, file_key, path.name, mtime)
        record.status = PROCESSED
        record.error = None
        record.incoming_invoice_id = invoice.id
        record.processed_at = datetime.utcnow()
        session.add(record)
        await session.commit()
        summary["created"] += 1
        logger.info(
            "Intake created draft incoming invoice %d from %s (tenant %d)",
            invoice.id, file_key, folder.tenant_id,
        )
        await _settle_receipt(session, folder, invoice)

    folder.last_scan_at = datetime.utcnow()
    folder.last_error = None
    session.add(folder)
    await session.commit()
    return summary


async def scan_all_folders(session: Optional[AsyncSession] = None) -> dict:
    """Every enabled folder. The APScheduler entry point.

    Idles quietly while nothing is configured — registered unconditionally at
    startup for the same reason the mail poll is (Session 18): a folder wired up
    at 10am must not stay dead until the next restart.
    """
    if session is not None:
        return await _scan_all(session)
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as own_session:
        return await _scan_all(own_session)


async def mark_existing_as_handled(session: AsyncSession, folder: DocumentIntakeFolder) -> int:
    """"They are already dealt with" — record the current contents, import none.

    The other half of the first-pass confirmation. Also what someone reaches for
    after pointing a folder at an archive by mistake: it clears the pile without
    creating drafts for documents that were paid years ago.
    """
    root = intake_root()
    if root is None:
        raise IntakeNotConfigured("No intake directory configured (DOCUMENT_INTAKE_PATH)")
    known = {
        row.file_key
        for row in (
            await session.exec(
                select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == folder.id)
            )
        ).all()
    }
    recorded = 0
    for file_key, path in _files_of(folder, folder_dir(root, folder.id)):
        if file_key in known:
            continue
        session.add(
            DocumentIntakeFile(
                folder_id=folder.id,
                tenant_id=folder.tenant_id,
                file_key=file_key,
                file_name=path.name,
                size_bytes=path.stat().st_size,
                # An inbox knows a file by its content, see the model.
                content_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                status=BASELINE,
            )
        )
        recorded += 1
    folder.initial_scan_done = True
    folder.last_error = None
    folder.last_scan_at = datetime.utcnow()
    session.add(folder)
    await session.commit()
    logger.info("Intake folder %s: %d existing file(s) marked as already handled",
                folder.id, recorded)
    return recorded


async def scan_box_folders(session: Optional[AsyncSession] = None) -> dict:
    """The minute job (BOT-BELEG-1): only box folders, only new files.

    A slip the bot just dropped should be booked while the operator still has the
    chat open, not ten minutes later. Box folders need no mirror run, so
    reading them every minute costs a directory listing; the OneDrive folders
    stay on their own interval, which follows the mirror's.
    """
    if session is not None:
        return await _scan_all(session, box_only=True)
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as own_session:
        return await _scan_all(own_session, box_only=True)


async def _scan_all(session: AsyncSession, *, box_only: bool = False) -> dict:
    totals = {"folders": 0, "baseline": 0, "created": 0, "failed": 0, "skipped": 0,
              "not_an_invoice": 0, "awaiting_confirmation": 0, "not_mirrored": 0,
              "filed": 0, "unknown": 0}
    if intake_root() is None:
        return totals
    folders = (
        await session.exec(
            select(DocumentIntakeFolder).where(DocumentIntakeFolder.enabled == True)  # noqa: E712
        )
    ).all()
    if box_only:
        folders = [f for f in folders if is_box_path(f.remote_path)]
    for folder in folders:
        totals["folders"] += 1
        try:
            summary = await scan_folder(session, folder, new_only=box_only)
        except Exception as exc:  # noqa: BLE001 — one folder must not stop the rest
            logger.exception("Intake scan failed for folder %s", folder.id)
            folder.last_error = str(exc)[:500]
            folder.last_scan_at = datetime.utcnow()
            session.add(folder)
            await session.commit()
            continue
        for key, value in summary.items():
            totals[key] = totals.get(key, 0) + value
    return totals


#: Guards against a slow pass overlapping the next tick AND against the manual
#: endpoint interleaving with the scheduled job — two passes over the same
#: folder would both see the same not-yet-committed file. Same reasoning as the
#: mail poller's lock.
scan_lock = asyncio.Lock()
