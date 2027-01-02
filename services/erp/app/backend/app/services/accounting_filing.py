"""File invoices into the accountants' OneDrive folders (FIN-FILE-1, 2026-10-23).

the operator: a sent invoice goes to `01_Sales_Invoices_Debtors` of its month, a paid
supplier invoice to `02_Purchase_Invoices_Expenses_Creditors`, and both should
happen without anybody dragging files around.

── Where ────────────────────────────────────────────────────────────────────

    <accounting root>/<yyyy>/<mm>_<Month>/<subfolder>/<file name>

The root is per company (`tenants.settings["accounting_root"]`), an
rclone path like `onedrive:Project OpenBackoffice/tenant A/Accounting`. The
two companies spell their folders differently, so it cannot be derived.

The MONTH is the document's own date (decision 2026-10-23): an invoice issued
on 28 October and paid on 3 November belongs to October. Accounting and VAT
follow the invoice (invoice basis); the bank side of the trail is the
statement and the proof of payment, which go by the month the money moved.
So a proof of payment uses the payment date, everything else the issue date.

── How ──────────────────────────────────────────────────────────────────────

The ERP holds no Microsoft credential (services/document_intake.py explains
why that is a platform limit). The outbox is a directory shared with the host:

    files/<id>/<name>      the bytes, for a copy
    jobs/<id>.json         written AFTER the database commit, so a rolled-back
                           transaction never leaves an instruction behind.
                           Carries the row's revision, and so does its result:
                           a row may be queued again during the upload
    results/<id>.json      written by deploy/bf2-accounting-filing.sh

`sync()` reads results and re-publishes queued jobs whose file went missing.
It runs whenever filings are read, so there is no scheduler to keep alive.

── What it never does ───────────────────────────────────────────────────────

Delete anything in OneDrive, and overwrite anything that came from outside. A
withdrawn invoice keeps its file; a name that is already taken fails the job
with a message instead of replacing what an accountant may already have booked.

That refusal is why `filing_filename` exists: a phone calls every photo
`image.jpg`, so without a name of our own the second photographed slip of a
month is refused rather than filed. A supplier's own name stays untouched.

The ONE exception, added in EXP-1 (2026-12-11): a year sheet
(`<yyyy>/Expenses_<yyyy>.xlsx`, and since FIN-PL-1
`<yyyy>/Profit_and_Loss_<yyyy>.xlsx`) is a file this ERP generates from its own
rows, so it is replaced rather than duplicated. It travels as `action: "replace"`,
and the host script accepts that action only for those file names — see
ACTION_REPLACE in models/accounting_filing.py. Anybody who types into that
workbook loses it at the next expense, which is the price of the sheet always
agreeing with the database.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.accounting_filing import (
    ACTION_COPY,
    ACTION_MOVE,
    ACTION_REPLACE,
    KIND_BANK,
    KIND_EXPENSE_SHEET,
    KIND_POP,
    KIND_PROFIT_LOSS_SHEET,
    KIND_RENTAL_SHEET,
    KIND_PURCHASE,
    KIND_RECEIPT,
    KIND_SALES,
    SHEET_KINDS,
    STATUS_FAILED,
    STATUS_FILED,
    STATUS_QUEUED,
    AccountingFiling,
)
from app.models.document_intake import BOX_SCHEME, DocumentIntakeFolder, is_box_path
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.mail_attachment import MailAttachment
from app.models.payment import Payment
from app.models.tenant import Tenant
from app.services.payments import PAID, paid_for, payment_state

logger = logging.getLogger(__name__)

#: the test box-1 ③: `accounting_onedrive_root` until 2026-11-18 (migration a7f2c9e4b1d6
#: moved it); the folder may be on any rclone target, not only OneDrive.
ACCOUNTING_ROOT_SETTINGS_KEY = "accounting_root"

#: The accountants' structure, as it exists in both companies' folders.
SUBFOLDERS = {
    KIND_SALES: "01_Sales_Invoices_Debtors",
    KIND_PURCHASE: "02_Purchase_Invoices_Expenses_Creditors",
    KIND_RECEIPT: "03_Purchase_Receipts_Slips",
    KIND_BANK: "04_Bank_Statements",
    KIND_POP: "05_Proof_of_Payments",
}

MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

#: Max bytes of an upload. A phone photo of a slip is a few MB; this is a
#: guard against a mistaken video, not a quota.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


class FilingRefused(Exception):
    """Filing cannot happen for a reason a person should read."""


# ── Paths ────────────────────────────────────────────────────────────────────

def accounting_root(tenant: Optional[Tenant]) -> Optional[str]:
    if tenant is None:
        return None
    root = ((tenant.settings or {}).get(ACCOUNTING_ROOT_SETTINGS_KEY) or "").strip()
    return root.rstrip("/") or None


#: A Windows drive (`C:`, `D:/…`): rclone would read it as a remote named "C".
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
#: rclone's `remote:path`, the path relative (`onedrive:Acc`) or absolute
#: (`nas:/volume1/acc`, an SFTP server); the remote's name as rclone allows it.
_RCLONE_REMOTE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_. -]*:.")


def normalise_root(value: Optional[str]) -> Optional[str]:
    """Validate what an admin typed into Company settings.

    Any target rclone can write to, because that is what the host script
    runs (blueprint E74, the test box-1 ③: until then only `remote:relative` passed,
    which refused a server path and a folder on the box itself):

        onedrive:Company Documents/Acme Ltd/Accounting   a cloud remote
        nas:/volume1/accounting                          a server, absolute path
        /srv/accounting                                  a folder on the box

    Refused: a Windows path from the address bar (`C:\\Users\\…\\OneDrive\\…`)
    and a relative path. Saved silently, either would fail every job later,
    far from where it was typed.
    """
    value = (value or "").strip()
    value = value.rstrip("/") or value  # "/" alone stays "/" and is refused below
    if not value:
        return None
    if "\\" in value or _WINDOWS_DRIVE.match(value) or not (
        _RCLONE_REMOTE.match(value) or (value.startswith("/") and len(value) > 1)
    ):
        raise FilingRefused(
            "Use the folder as the server sees it: an rclone target such as "
            "'onedrive:Company Documents/Acme Ltd/Accounting' or "
            "'nas:/volume1/accounting', or a folder on the server such as "
            "'/srv/accounting'."
        )
    if "/../" in f"/{value}/" or "\n" in value:
        raise FilingRefused("That path is not allowed.")
    return value


def month_folder(day: date) -> str:
    return f"{day.year}/{day.month:02d}_{MONTHS[day.month - 1]}"


def safe_filename(name: str) -> str:
    """Keep a supplier's file name readable but harmless.

    Path separators and control characters go; the accountants' README asks to
    keep the supplier's invoice number in the name, so nothing else is renamed.
    """
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f/:*?\"<>|]", "_", name)
    name = name.lstrip(".") or "document"
    return name[:180]


#: A name a camera or a scanner app invents, carrying no information about the
#: document — as opposed to a supplier's own file name, which carries the
#: invoice number the accountants' README asks us to keep.
#:
#: Android's camera hands every photo to a browser upload as `image.jpg`, iOS
#: as `image.jpg` too (`IMG_1234.HEIC` only when a file is picked from the
#: library), and scanner apps use `scan`, `document` or `photo`. The route also
#: falls back to the literal "receipt" when a part arrives with no name at all.
#:
#: Two shapes, because they do not fit one pattern without letting a real name
#: through. The word on its own, with at most a counter (`scan2`,
#: `document (2)`); and a camera's code, which is a prefix followed by nothing
#: but digits and separators (`IMG_1234`, `PXL_20261211_081530`,
#: `IMG-20261211-WA0001` off WhatsApp). The second one stops at the first
#: space, so a supplier called "IMG Solutions Invoice 4471.pdf" keeps its name.
_GENERIC_UPLOAD_NAME = re.compile(
    r"^(?:"
    r"(?:image|photo|foto|picture|pic|scan|scanned|document|doc|receipt|slip|"
    r"file|camera|capture|upload|untitled|unnamed)[-_ ]?\d*(?:\s*\(\d+\))?"
    r"|"
    r"(?:img|dsc|dscn|pxl|vid|mvimg|screenshot)[-_0-9]*(?:wa\d+)?"
    r")$",
    re.IGNORECASE,
)

#: What a generic upload is called once it is in the accountants' folder, per
#: kind. `Receipt_…` is the shape BOT-BELEG-1 already gives the slips that
#: arrive over the chat bot, so a till slip looks the same whichever way it
#: came in.
_GENERIC_PREFIX = {
    KIND_RECEIPT: "Receipt",
    KIND_POP: "Proof_of_Payment",
    KIND_PURCHASE: "Invoice",
    KIND_SALES: "Invoice",
    KIND_BANK: "Statement",
}

#: `.jpg`, `.pdf`, `.heic` — not a second dot-separated word of the name.
_PLAIN_EXTENSION = re.compile(r"^[A-Za-z0-9]{1,5}$")

#: A bracketed aside on a supplier name: "Jonsson Workwear (Workwear Depot
#: (Pty) Ltd)" is what the reader puts in the field, and all of it in a file
#: name helps nobody. Nested, so a plain `\(.*?\)` would stop at the wrong
#: bracket and leave " Ltd)" behind.
_BRACKETED = re.compile(r"\([^()]*(?:\([^()]*\)[^()]*)*\)")

#: How much of a supplier name a file name carries. Long enough for "Incredible
#: Connection", short enough that the path stays readable in OneDrive next to
#: the date and the id.
MAX_LABEL_CHARS = 40


def supplier_slug(name: Optional[str]) -> Optional[str]:
    """"Hussar Grill the town" → "Hussar_Grill_George", or None if nothing is left.

    the operator, 2026-12-11: a folder of `Receipt_2026-12-01_39.jpg` says who was
    paid only to somebody holding the database. The shop belongs in the name.
    Everything outside letters, digits and spaces goes — a file name is read by
    rclone, by OneDrive and by a Windows Explorer, and none of them owes us an
    opinion on an ampersand.

    An accent is folded rather than dropped: "Café Südstrasse" becomes
    `Cafe_Sudstrasse` and not `Caf_S_dstrasse`, which is what deleting the
    letter outright gives and which nobody would recognise as a shop.
    """
    # NFKD splits "ü" into "u" + a combining diaeresis; the mark has to be
    # DELETED, not turned into a separator below, or the fold gives
    # `Su_dstrasse` — which is the mangling it was meant to avoid.
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _BRACKETED.sub(" ", text)
    text = re.sub(r"[^0-9A-Za-z]+", " ", text).strip()
    if not text:
        return None
    return "_".join(text.split())[:MAX_LABEL_CHARS].rstrip("_") or None


def is_generic_upload_name(filename: str) -> bool:
    stem = safe_filename(filename).rsplit(".", 1)[0]
    return bool(_GENERIC_UPLOAD_NAME.match(stem.strip()))


def filing_filename(
    filename: str, *, kind: str, day: date, filing_id: int, label: Optional[str] = None
) -> str:
    """The name the document gets in the accountants' folder.

    A supplier's own name is kept as it is — that is where the invoice number
    sits, and renaming it would cost the accountants the one thing they search
    by. A name the PHONE invented is replaced, because it is not a name: every
    photo Android uploads is `image.jpg`, so the second till slip of a month
    lands on the first one's path and the host script refuses to overwrite it.

    Measured on the production box, 2026-12-11, the three expenses the operator
    photographed that morning: filing 37 (receipt 73, Incredible Connection)
    took `…/2026/12_December/03_Purchase_Receipts_Slips/image.jpg`, filing 38
    (receipt 74, Hussar Grill, R701) failed with "A different file named
    'image.jpg' is already in that folder", and filing 39 (receipt 75) only
    got through because its date put it in a different month folder. Two
    photographed slips in one month is not an edge case; it is Tuesday.

    The unique part is the FILING ROW'S OWN ID, not a timestamp:

      * two expenses recorded in the same second cannot collide, which
        `Receipt_<date>_<hhmmss>` (BOT-BELEG-1, where the slips arrive one
        Telegram message at a time) does not rule out;
      * it is stable, so a retry of the same job aims at the same path — the
        host treats a target that already holds an identical file as done, and
        a clock-derived name would turn every retry into a second copy;
      * it reads back: `Receipt_2026-12-09_38.jpg` in OneDrive is filing 38 in
        the ERP, which is how one looks up what failed.

    `label` is who was paid, and it leads the name when there is one:
    `Jonsson_Workwear_2026-12-01_39.jpg`. the operator asked for it on 2026-12-11 —
    a folder of `Receipt_<date>_<id>` tells nobody which shop a slip is from
    without opening it. Without a label the kind word stands in, so a document
    the ERP has no counterparty for is still named.

    THE DATE IS WRITTEN OUT, AND THAT IS NOT A STYLE CHOICE. `111226` is the
    shape of the bug this session fixes: it reads as 11 December and as 12
    November with equal right, and in a year nobody can tell which was meant.
    `2026-12-01` cannot be misread, and it sorts: a folder listing comes out
    chronological by itself, where `111226` would file 11 December beside 11
    January.

    The date is the DOCUMENT's own date — the same one that picks the month
    folder, not the day somebody typed it in — so the name agrees with where
    the file sits. A November slip entered in December says November.
    """
    name = safe_filename(filename)
    if not is_generic_upload_name(name):
        return name
    extension = name.rsplit(".", 1)[-1] if "." in name else ""
    suffix = f".{extension.lower()}" if _PLAIN_EXTENSION.match(extension) else ""
    slug = supplier_slug(label)
    # A proof of payment keeps its marker even with a supplier: it is the
    # second document of the same supplier and the same day, and a file pulled
    # out of `05_Proof_of_Payments` would otherwise lose what it is.
    if slug and kind == KIND_POP:
        prefix = f"POP_{slug}"
    else:
        prefix = slug or _GENERIC_PREFIX.get(kind, "Document")
    return f"{prefix}_{day.isoformat()}_{filing_id}{suffix}"


#: A file name THIS system produced: `<prefix>_<yyyy-mm-dd>_<filing id><ext>`,
#: the shape `filing_filename()` builds. The id at the end is what makes the
#: match safe to act on — a supplier's own `Tax Invoice INA20366.PDF` cannot
#: look like this by accident, and one that somehow did would still have to
#: carry this very row's id.
_GENERATED_NAME = re.compile(
    r"^(?P<prefix>.+)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<id>\d+)(?P<ext>\.[A-Za-z0-9]{1,5})?$"
)


def redated_name(filename: str, *, day: date, filing_id: int) -> str:
    """The same name with the document's CURRENT date in it (EXP-1c).

    the operator, 2026-12-13: "wenn ein beleg umziehen muss weil er falsch abgelegt
    wurde und aus demselben grund auch einen falschen dateinamen hat, muss
    dies natürlich mit behoben werden."

    He is right, and the argument that had kept the name was weaker than it
    looked: the name was said to be already in the accountants' hands, so
    renaming it would break a reference. But a MOVE breaks the path anyway, so
    the reference is gone either way — renaming costs nothing that moving has
    not already spent. One wrong date caused both symptoms, so one action
    clears both; fixing the folder and leaving `…_2026-03-05_…` sitting in
    `11_November` is half a fix that somebody has to explain later.

    ONLY THE DATE IS SWAPPED, and only in a name this system generated. A
    supplier's own file name is left exactly as it is — it carries the invoice
    number the accountants search by, it has no date in it, and it is
    therefore not wrong for this reason or any other. The prefix (the shop, or
    the kind word) is left alone too: that part can be wrong for a DIFFERENT
    reason, a corrected counterparty, and bundling an unrelated rename into
    this action would change something nobody was told about.
    """
    match = _GENERATED_NAME.match(filename)
    if not match or int(match.group("id")) != filing_id:
        return filename
    if match.group("date") == day.isoformat():
        return filename
    return f"{match.group('prefix')}_{day.isoformat()}_{filing_id}{match.group('ext') or ''}"


def target_path(root: str, kind: str, day: date, filename: str) -> str:
    if kind in SHEET_KINDS:
        # Beside the month folders of its year, not inside one: the sheet
        # covers all twelve, so filing it under December would be a lie about
        # what it contains (EXP-1).
        return f"{root}/{day.year}/{safe_filename(filename)}"
    return f"{root}/{month_folder(day)}/{SUBFOLDERS[kind]}/{safe_filename(filename)}"


def expense_sheet_name(year: int) -> str:
    """The one file name `replace` is allowed to land on. Kept in step with
    `BF2_FILING_REPLACEABLE` in deploy/bf2-accounting-filing.sh — the script
    refuses anything else, so a change here without a change there files
    nothing at all (and says so in the filing's error)."""
    return f"Expenses_{year}.xlsx"


def profit_loss_sheet_name(year: int) -> str:
    """The other name `replace` may land on, under the same agreement."""
    return f"Profit_and_Loss_{year}.xlsx"


def rental_sheet_name(year: int) -> str:
    """And the third (RENT-FIN-5b)."""
    return f"Rental_Payments_{year}.xlsx"


# ── Outbox ───────────────────────────────────────────────────────────────────

def outbox_root() -> Optional[Path]:
    if not settings.accounting_outbox_path:
        return None
    return Path(settings.accounting_outbox_path)


def shared_dir(path: Path) -> Path:
    """Create a directory the HOST user may write into, and return it.

    The backend runs as root in its container; the host script runs as
    `the bot`. A directory the backend creates is therefore root-owned 0755,
    and the host cannot remove the job file it has finished — unlinking needs
    write permission on the directory, not on the file. Found on the first
    real filing (2026-10-23): `rm: cannot remove jobs/1.json: Permission
    denied`, every minute, while the job itself had succeeded.

    0777 on purpose and safe here: the outbox root is `~/bf2/outbox`, 0750
    the bot (deploy/bf2-bind-sources.sh), so nobody else can reach these
    directories in the first place. chmod on every call, not only on create,
    so a directory left root-owned by an older version is repaired by the
    next job.
    """
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o777)
    except OSError:
        logger.warning("accounting filing: could not open %s for the host", path)
    return path


def _write_atomic(path: Path, text: str) -> None:
    shared_dir(path.parent)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _job_path(root: Path, filing_id: int) -> Path:
    return root / "jobs" / f"{filing_id}.json"


def publish(filings: Iterable[Optional[AccountingFiling]]) -> None:
    """Write the job files. Call after the commit that created the rows.

    Never raises: a full disk must not turn a sent invoice into a 500. The row
    stays `queued` and the next `sync()` writes the job again.
    """
    root = outbox_root()
    if root is None:
        return
    for filing in filings:
        if filing is None or filing.status != STATUS_QUEUED:
            continue
        try:
            _write_atomic(_job_path(root, filing.id), json.dumps({
                "id": filing.id,
                "action": filing.action,
                "source": filing.source,
                "target": filing.target,
                "revision": filing.revision,
            }))
        except OSError:
            logger.exception("accounting filing: could not publish job %s", filing.id)


async def _existing(
    session: AsyncSession, dedupe_key: str, *, lock: bool = False
) -> Optional[AccountingFiling]:
    query = select(AccountingFiling).where(AccountingFiling.dedupe_key == dedupe_key)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await session.exec(query)).first()


async def _queue(
    session: AsyncSession,
    *,
    tenant: Tenant,
    kind: str,
    day: date,
    filename: str,
    dedupe_key: str,
    data: Optional[bytes] = None,
    move_from: Optional[str] = None,
    #: Who was paid, for the file name when the upload brought none of its own.
    label: Optional[str] = None,
    invoice_id: Optional[int] = None,
    incoming_invoice_id: Optional[int] = None,
    payment_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> Optional[AccountingFiling]:
    """Create one filing row (and its file, for a copy). Does not commit.

    Returns None when filing is off for this company or this installation —
    the normal state for a company nobody has configured, not an error.
    """
    root = accounting_root(tenant)
    outbox = outbox_root()
    if root is None or outbox is None:
        return None
    existing = await _existing(session, dedupe_key)
    if existing is not None:
        return existing

    filename = safe_filename(filename)
    filing = AccountingFiling(
        tenant_id=tenant.id,
        kind=kind,
        invoice_id=invoice_id,
        incoming_invoice_id=incoming_invoice_id,
        payment_id=payment_id,
        action=ACTION_MOVE if move_from else ACTION_COPY,
        source=move_from or filename,
        target=target_path(root, kind, day, filename),
        dedupe_key=dedupe_key,
        created_by_user_id=user_id,
    )
    session.add(filing)
    await session.flush()
    # The row exists now, so it has the id `filing_filename` needs. A generic
    # phone name is replaced here and nowhere earlier, because the id IS the
    # part that cannot collide. A move keeps its `source` — that path is where
    # the file sits in OneDrive today — and only its target is renamed, which
    # the host does with `rclone moveto`.
    renamed = filing_filename(filename, kind=kind, day=day, filing_id=filing.id, label=label)
    if renamed != filename:
        filename = renamed
        filing.source = move_from or filename
        filing.target = target_path(root, kind, day, filename)
        session.add(filing)
        await session.flush()
    if data is not None:
        shared_dir(outbox / "files")
        path = shared_dir(outbox / "files" / str(filing.id)) / filename
        path.write_bytes(data)
    logger.info("accounting filing %s queued: %s -> %s", filing.id, filing.action, filing.target)
    return filing


# ── What gets filed when ─────────────────────────────────────────────────────

async def file_sent_invoice(
    session: AsyncSession, inv: Invoice, pdf_bytes: bytes, user_id: Optional[int]
) -> list[AccountingFiling]:
    """Debtors at the issuer; for our own other company also creditors there.

    The second copy matches what was done by hand until now: INV_U2026090171
    sits in tenant A's debtors AND tenant B's creditors for September. Its dedupe
    key names the payable, so paying that payable later does not file again.
    """
    from app.services import intercompany  # local: intercompany imports this module

    filings: list[AccountingFiling] = []
    issuer = await session.get(Tenant, inv.tenant_id)
    filename = f"{inv.invoice_number}.pdf"
    own = await _queue(
        session, tenant=issuer, kind=KIND_SALES, day=inv.issue_date, filename=filename,
        dedupe_key=f"sales:invoice:{inv.id}", data=pdf_bytes,
        invoice_id=inv.id, user_id=user_id,
    )
    if own:
        filings.append(own)

    mirror = await intercompany._existing_mirror(session, inv.id)
    if mirror is not None:
        recipient = await session.get(Tenant, mirror.tenant_id)
        other = await _queue(
            session, tenant=recipient, kind=KIND_PURCHASE, day=inv.issue_date,
            filename=filename, dedupe_key=f"purchase:incoming:{mirror.id}", data=pdf_bytes,
            invoice_id=inv.id, incoming_invoice_id=mirror.id, user_id=user_id,
        )
        if other:
            filings.append(other)
    return filings


def _purchase_kind(inv: IncomingInvoice) -> str:
    # A payment slip recorded as an expense in one step (FB10) is the only
    # document of a small purchase — the accountants' "Purchase Receipts /
    # Slips" folder, not the invoices one.
    return KIND_RECEIPT if inv.document_kind == "payment_slip" else KIND_PURCHASE


def _purchase_day(inv: IncomingInvoice, fallback: date) -> date:
    return inv.issue_date or inv.due_date or fallback


async def _intake_remote_path(session: AsyncSession, inv: IncomingInvoice) -> Optional[str]:
    """The OneDrive path of a document the folder watcher imported, or None.

    Only paths inside a configured intake folder qualify: those are the ones
    the ERP put a draft against, and moving anything else is not its business.
    """
    ref = inv.external_ref or ""
    if not ref or ref.startswith(("mail:", "intercompany:", "http://", "https://", BOX_SCHEME)):
        return None
    folders = (await session.exec(
        select(DocumentIntakeFolder.remote_path).where(DocumentIntakeFolder.tenant_id == inv.tenant_id)
    )).all()
    for folder in folders:
        if ref.startswith(folder.rstrip("/") + "/"):
            return ref
    return None


async def _mail_attachment_bytes(session: AsyncSession, inv: IncomingInvoice) -> Optional[tuple[str, bytes]]:
    ref = inv.external_ref or ""
    match = re.match(r"^mail:(\d+)/(.+)$", ref)
    if not match:
        return None
    att = (await session.exec(
        select(MailAttachment)
        .where(MailAttachment.mail_id == int(match.group(1)))
        .where(MailAttachment.filename == match.group(2))
    )).first()
    if att is None:
        return None
    path = Path(settings.mail_attachments_dir) / att.file_path
    try:
        return att.filename, path.read_bytes()
    except OSError:
        logger.warning("accounting filing: attachment %s missing on disk", att.file_path)
        return None


async def _box_file_bytes(session: AsyncSession, inv: IncomingInvoice) -> Optional[tuple[str, bytes]]:
    """(name, bytes) of a document that arrived in a folder on the box.

    BOT-BELEG-1: the bot drops a photographed slip there. OneDrive has never
    seen it, so filing COPIES it — the only upload it gets. Read through the
    folder's id, not the path in the ref, so a ref can never point outside the
    intake directory.
    """
    ref = inv.external_ref or ""
    if not ref.startswith(BOX_SCHEME) or not settings.document_intake_path:
        return None
    folders = (await session.exec(
        select(DocumentIntakeFolder).where(DocumentIntakeFolder.tenant_id == inv.tenant_id)
    )).all()
    for folder in folders:
        prefix = folder.remote_path.rstrip("/") + "/"
        if not ref.startswith(prefix):
            continue
        base = (Path(settings.document_intake_path) / str(folder.id)).resolve()
        path = (base / ref[len(prefix):]).resolve()
        if base not in path.parents:
            logger.warning("accounting filing: %r points outside its folder", ref)
            return None
        try:
            return path.name, path.read_bytes()
        except OSError:
            logger.warning("accounting filing: %s is not on the box", path)
            return None
    return None


async def document_source(session: AsyncSession, inv: IncomingInvoice) -> Optional[str]:
    """'onedrive', 'box', 'mail' or None — does the ERP have the document to file?"""
    if await _intake_remote_path(session, inv):
        return "onedrive"
    if await _box_file_bytes(session, inv):
        return "box"
    if await _mail_attachment_bytes(session, inv):
        return "mail"
    return None


async def file_paid_incoming(
    session: AsyncSession, inv: IncomingInvoice, paid_on: date, user_id: Optional[int]
) -> Optional[AccountingFiling]:
    """Called once an incoming invoice is fully paid.

    Moves the document out of "Invoices to be paid" — a colleague’s work queue,
    which he empties by moving paid documents out — or copies the photo a box
    folder holds (BOT-BELEG-1) or the mail attachment it arrived as. Without
    any of them, nothing happens here and the payment dialog's upload is the
    way in.
    """
    if (inv.external_ref or "").startswith("intercompany:"):
        return None  # filed when the other company sent it
    tenant = await session.get(Tenant, inv.tenant_id)
    kind = _purchase_kind(inv)
    day = _purchase_day(inv, paid_on)
    key = f"purchase:incoming:{inv.id}"

    remote = await _intake_remote_path(session, inv)
    if remote:
        return await _queue(
            session, tenant=tenant, kind=kind, day=day, filename=remote.rsplit("/", 1)[-1],
            dedupe_key=key, move_from=remote, incoming_invoice_id=inv.id, user_id=user_id,
            label=inv.counterparty_name,
        )
    attachment = await _box_file_bytes(session, inv) or await _mail_attachment_bytes(session, inv)
    if attachment:
        name, data = attachment
        return await _queue(
            session, tenant=tenant, kind=kind, day=day, filename=name, dedupe_key=key,
            data=data, incoming_invoice_id=inv.id, user_id=user_id,
            label=inv.counterparty_name,
        )
    return None


async def file_upload(
    session: AsyncSession,
    inv: IncomingInvoice,
    *,
    proof_of_payment: bool,
    filename: str,
    data: bytes,
    paid_on: Optional[date],
    payment_id: Optional[int],
    user_id: Optional[int],
) -> AccountingFiling:
    """A file chosen in the payment dialog: the invoice itself, or a POP."""
    if not data:
        raise FilingRefused("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise FilingRefused("That file is larger than 25 MB.")
    tenant = await session.get(Tenant, inv.tenant_id)
    if accounting_root(tenant) is None:
        raise FilingRefused(
            f"No accounting folder is set for {tenant.display_name if tenant else 'this company'}. "
            "Add it under Administration > Company."
        )
    if outbox_root() is None:
        raise FilingRefused("Filing is not set up on this installation.")

    today = date.today()
    if proof_of_payment:
        kind, day = KIND_POP, paid_on or today
        key = f"pop:incoming:{inv.id}:{payment_id or 'none'}:{safe_filename(filename)}"
    else:
        kind, day = _purchase_kind(inv), _purchase_day(inv, paid_on or today)
        key = f"purchase:incoming:{inv.id}"
        existing = await _existing(session, key)
        if existing is not None and existing.status != STATUS_FAILED:
            raise FilingRefused("This invoice has already been filed.")
        if existing is not None:
            # A failed automatic attempt (say the mail attachment vanished)
            # makes room for the file a person now provides.
            await session.delete(existing)
            await session.flush()
    filing = await _queue(
        session, tenant=tenant, kind=kind, day=day, filename=filename, dedupe_key=key,
        data=data, incoming_invoice_id=inv.id, payment_id=payment_id, user_id=user_id,
        label=inv.counterparty_name,
    )
    assert filing is not None  # root and outbox checked above
    return filing


async def file_expense_sheet(
    session: AsyncSession, *, tenant: Optional[Tenant], year: int, data: bytes, user_id: Optional[int]
) -> Optional[AccountingFiling]:
    """Put this year's expense sheet into the company's accounting folder (EXP-1)."""
    return await _file_sheet(
        session, tenant=tenant, year=year, data=data, user_id=user_id,
        kind=KIND_EXPENSE_SHEET, name=expense_sheet_name(year), key="expense-sheet",
    )


async def file_profit_loss_sheet(
    session: AsyncSession, *, tenant: Optional[Tenant], year: int, data: bytes, digest: str,
    user_id: Optional[int],
) -> Optional[AccountingFiling]:
    """The same for the year's profit and loss (FIN-PL-1)."""
    filing = await _file_sheet(
        session, tenant=tenant, year=year, data=data, user_id=user_id,
        kind=KIND_PROFIT_LOSS_SHEET, name=profit_loss_sheet_name(year), key=PROFIT_LOSS_KEY,
    )
    if filing is not None:
        filing.content_digest = digest
        session.add(filing)
    return filing


async def file_rental_sheet(
    session: AsyncSession, *, tenant: Optional[Tenant], year: int, data: bytes, digest: str,
    user_id: Optional[int],
) -> Optional[AccountingFiling]:
    """The same for the year's rental payments (RENT-FIN-5b)."""
    filing = await _file_sheet(
        session, tenant=tenant, year=year, data=data, user_id=user_id,
        kind=KIND_RENTAL_SHEET, name=rental_sheet_name(year), key=RENTAL_SHEET_KEY,
    )
    if filing is not None:
        filing.content_digest = digest
        session.add(filing)
    return filing


PROFIT_LOSS_KEY = "profit-loss"
RENTAL_SHEET_KEY = "rental-payments"


async def profit_loss_filing(
    session: AsyncSession, tenant_id: int, year: int
) -> Optional[AccountingFiling]:
    return await _existing(session, f"{PROFIT_LOSS_KEY}:{tenant_id}:{year}")


async def rental_sheet_filing(
    session: AsyncSession, tenant_id: int, year: int
) -> Optional[AccountingFiling]:
    return await _existing(session, f"{RENTAL_SHEET_KEY}:{tenant_id}:{year}")


def sheet_year(filing: AccountingFiling) -> Optional[int]:
    """The year a sheet's filing is for, read off its dedupe key.

    The key is `<sheet>:<tenant>:<year>` and it is UNIQUE, so it is the one
    field that cannot have drifted from what the row is about. Parsed rather
    than taken from the file name, because the name is what the host script
    matches its overwrite rule against and has no business being a data source
    as well.
    """
    parts = (filing.dedupe_key or "").split(":")
    if filing.kind in SHEET_KINDS and len(parts) == 3 and parts[2].isdigit():
        return int(parts[2])
    return None


async def _file_sheet(
    session: AsyncSession, *, tenant: Optional[Tenant], year: int, data: bytes,
    user_id: Optional[int], kind: str, name: str, key: str,
) -> Optional[AccountingFiling]:
    """A sheet the ERP builds from its own rows, on its way to the folder.

    ONE row per company and year, re-queued rather than added to. The sheet is
    derived from the database, so its history is the database's history: twenty
    filing rows for twenty expenses would tell nobody anything and would bury
    the invoices in the filing list.

    The bytes are written through a temporary name and renamed into place. The
    host script may be uploading the previous version at this moment, and
    `write_bytes` truncates first — which would hand rclone half a workbook.

    The row is locked until the caller commits. Without that, `sync()` could take
    in the result of the version before while this one is being written: it would
    mark the row as filed and clear away the bytes just put there.
    """
    root = accounting_root(tenant)
    outbox = outbox_root()
    if tenant is None or root is None or outbox is None:
        return None  # filing off for this company or this installation

    key = f"{key}:{tenant.id}:{year}"
    target = target_path(root, kind, date(year, 1, 1), name)
    filing = await _existing(session, key, lock=True)
    if filing is None:
        filing = AccountingFiling(
            tenant_id=tenant.id,
            kind=kind,
            action=ACTION_REPLACE,
            source=name,
            target=target,
            dedupe_key=key,
            created_by_user_id=user_id,
        )
        session.add(filing)
        await session.flush()
    else:
        # The target is recomputed, not kept: an admin may have re-pointed the
        # company's accounting folder since the last expense.
        filing.action = ACTION_REPLACE
        filing.source = name
        filing.target = target
        _requeue(filing)
        session.add(filing)

    shared_dir(outbox / "files")
    folder = shared_dir(outbox / "files" / str(filing.id))
    tmp = folder / f".{name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, folder / name)
    logger.info("accounting filing %s queued: %s -> %s", filing.id, kind, filing.target)
    return filing


# ── Results ──────────────────────────────────────────────────────────────────

async def sync(session: AsyncSession) -> int:
    """Take in what the host has done; re-publish what it never saw.

    Cheap when there is nothing to do (two directory listings), so every read
    of a filing calls it. Commits if anything changed. Returns rows updated.
    """
    root = outbox_root()
    if root is None:
        return 0
    changed = 0
    results = root / "results"
    for path in sorted(results.glob("*.json")) if results.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            revision = int(data.get("revision") or 0)
            filing = await session.get(
                AccountingFiling, int(data["id"]), with_for_update=True, populate_existing=True,
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.warning("accounting filing: unreadable result %s", path.name)
            continue
        if filing is not None and filing.status == STATUS_QUEUED and filing.revision != revision:
            # About a version that has been replaced since. The newer one is
            # still on its way, and its bytes are in the same folder.
            logger.info(
                "accounting filing %s: result for revision %s ignored, now at %s",
                filing.id, revision, filing.revision,
            )
        elif filing is not None and filing.status == STATUS_QUEUED:
            ok = data.get("status") == STATUS_FILED
            filing.status = STATUS_FILED if ok else STATUS_FAILED
            filing.error = None if ok else (str(data.get("error") or "failed"))[:500]
            filing.done_at = datetime.utcnow()
            session.add(filing)
            changed += 1
            if ok and filing.action == ACTION_MOVE and filing.incoming_invoice_id:
                # The document lives somewhere else now. Point at the new
                # place, or "open in OneDrive" leads to a file that is gone.
                inv = await session.get(IncomingInvoice, filing.incoming_invoice_id)
                if inv is not None and inv.external_ref == filing.source:
                    inv.external_ref = filing.target
                    session.add(inv)
            if ok and filing.kind in (KIND_PURCHASE, KIND_RECEIPT) and filing.incoming_invoice_id:
                # A slip from a box folder was copied up, so it is in OneDrive
                # for the first time. Point at it there, the same as a move.
                inv = await session.get(IncomingInvoice, filing.incoming_invoice_id)
                if inv is not None and is_box_path(inv.external_ref):
                    inv.external_ref = filing.target
                    session.add(inv)
            if ok:
                shutil.rmtree(root / "files" / str(filing.id), ignore_errors=True)
        try:
            path.unlink()
        except OSError:
            pass
        # One at a time: the lock ends here, and two of them are never held at
        # once, so this cannot deadlock with a request filing two sheets.
        await session.commit()

    # A queued row without a job file: the publish after its commit failed, or
    # the outbox was wiped. Writing it again is safe — the host treats a target
    # that already holds the same file as done.
    queued = (await session.exec(
        select(AccountingFiling).where(AccountingFiling.status == STATUS_QUEUED)
    )).all()
    publish(f for f in queued if not _job_path(root, f.id).exists())
    return changed


async def _document_facts(
    session: AsyncSession, filing: AccountingFiling
) -> tuple[Optional[date], Optional[str]]:
    """(date, who was paid) for this filing, read back from the row it belongs
    to. Neither is stored on the filing itself — the target path keeps only the
    year and the month, and a file name wants the day and the shop.

    A proof of payment takes its DATE from the payment and not from the
    invoice: its month folder comes from the day the money moved
    (`file_upload`), and a name carrying the invoice's own date would disagree
    with the folder it sits in. The counterparty still comes from the invoice,
    which is the only place that holds one.
    """
    day: Optional[date] = None
    label: Optional[str] = None
    if filing.kind == KIND_POP and filing.payment_id:
        payment = await session.get(Payment, filing.payment_id)
        if payment is not None:
            day = payment.paid_on
    if filing.incoming_invoice_id:
        inv = await session.get(IncomingInvoice, filing.incoming_invoice_id)
        if inv is not None:
            day = day or inv.issue_date or inv.due_date
            label = inv.counterparty_name
    elif filing.invoice_id:
        inv = await session.get(Invoice, filing.invoice_id)
        if inv is not None:
            day = day or inv.issue_date
    return day, label


async def _rename_generic_target(session: AsyncSession, filing: AccountingFiling) -> None:
    """Give a failed job a name of our own before it goes out again.

    `retry()` used to reset the status and republish, and `publish()` builds
    the job file from the row's STORED source and target. So a job that failed
    because `image.jpg` was taken sent the identical job a second time and
    failed identically — the new name is produced in `_queue()`, which a retry
    never reaches.

    That is why this is here and not a one-off repair script: filing 38
    (receipt 74, Hussar Grill, 2026-12-11) is the first case, and the next
    phone photo would have been the second. The file on disk is renamed with
    the job, or the host would look for bytes under a name that is gone.
    """
    current = filing.target.rsplit("/", 1)[-1]
    if not is_generic_upload_name(current):
        return
    day, label = await _document_facts(session, filing)
    if day is None:
        return
    renamed = filing_filename(
        current, kind=filing.kind, day=day, filing_id=filing.id, label=label
    )
    if renamed == current:
        return
    root = outbox_root()
    if filing.action in (ACTION_COPY, ACTION_REPLACE) and root is not None:
        folder = root / "files" / str(filing.id)
        try:
            os.replace(folder / filing.source, folder / renamed)
        except OSError:
            logger.warning("accounting filing %s: could not rename the file on disk", filing.id)
            return
        filing.source = renamed
    filing.target = filing.target.rsplit("/", 1)[0] + "/" + renamed
    logger.info("accounting filing %s: retrying as %s", filing.id, filing.target)


def _requeue(filing: AccountingFiling) -> None:
    """Put a row back on its way, from wherever it ended up.

    The one place that decides what a fresh attempt resets, so that a new
    caller cannot queue a job and forget half of it. The half that is easy to
    forget is the dismissal: a row somebody left as it is must come back into
    view the moment it is tried again, or a second failure stays invisible
    (FIL-DISMISS).

    The revision goes up with it, which is what makes a result of the attempt
    before recognisable as that (`sync`).
    """
    filing.revision += 1
    filing.status = STATUS_QUEUED
    filing.error = None
    filing.done_at = None
    filing.dismissed_at = None
    filing.dismissed_by_user_id = None


async def retry(session: AsyncSession, filing: AccountingFiling) -> AccountingFiling:
    if filing.status != STATUS_FAILED:
        raise FilingRefused("Only a failed filing can be retried.")
    if filing.action in (ACTION_COPY, ACTION_REPLACE):
        root = outbox_root()
        if root is None or not (root / "files" / str(filing.id) / filing.source).exists():
            raise FilingRefused("The file for this job is gone. Upload it again.")
    await _rename_generic_target(session, filing)
    _requeue(filing)
    session.add(filing)
    await session.commit()
    publish([filing])
    return filing


async def expected_target(
    session: AsyncSession, filing: AccountingFiling
) -> Optional[str]:
    """Where this filing's file belongs given the document as it reads NOW.

    The month folder comes from the document's own date, and a date can be
    corrected after the file is already filed (EXP-1c). Nothing recomputed it:
    the target is stored on the row, the row is `filed`, and `dedupe_key` is
    UNIQUE, so no second job was ever created for the new folder. The file
    simply stayed where the old date had put it, and the only sign was that
    the accountant's November folder held a December slip.

    Returns None when there is nothing to compare against: a year sheet
    (whose target is rebuilt from scratch every time anyway), a
    filing whose document has been deleted, or a company with no accounting
    root.

    THE FILE NAME FOLLOWS THE DATE TOO when this system generated the name
    (`redated_name`, EXP-1c, the operator 2026-12-13). The same wrong date put the
    file in the wrong folder AND wrote the wrong day into its name, so one
    action clears both; the first cut of this fixed the folder only and left
    `…_2026-03-05_…` sitting in `11_November`. A supplier's own file name is
    left exactly as it is. Either way the name ends in this row's id, so the
    move cannot land on a name that is already taken.
    """
    if filing.kind in SHEET_KINDS:
        return None
    tenant = await session.get(Tenant, filing.tenant_id)
    root = accounting_root(tenant)
    if root is None:
        return None
    day, _ = await _document_facts(session, filing)
    if day is None:
        return None
    name = redated_name(filing.target.rsplit("/", 1)[-1], day=day, filing_id=filing.id)
    return target_path(root, filing.kind, day, name)


async def misfiled_target(
    session: AsyncSession, filing: AccountingFiling
) -> Optional[str]:
    """Where the file SHOULD be, when that is not where it is. Else None.

    Only for a filing that actually landed: a queued job is still going to the
    place its row says, and a failed one has a file that never arrived, so
    neither is sitting in the wrong folder.
    """
    if filing.status != STATUS_FILED:
        return None
    expected = await expected_target(session, filing)
    return expected if expected and expected != filing.target else None


async def relocate(session: AsyncSession, filing: AccountingFiling) -> AccountingFiling:
    """Move an already filed document into the folder its date now names.

    This is the one place in the system where correcting a row in the ERP
    reaches into the accountants' OneDrive folder and moves something that is
    already there. It is therefore a thing somebody presses, not a thing a
    `PUT` does on the side (the operator, 2026-12-13): the year's sheet is derived
    and may be rewritten without asking, a document is not.

    The row is REUSED rather than a second one added. Its `dedupe_key` is the
    document's identity and is UNIQUE, so a new row is not even possible; and
    the history of where this document went belongs on the one row that
    represents it. The action becomes `move`, the old target becomes the
    source, and from there the existing host machinery does the work,
    including its refusal to land on a name that is already taken.
    """
    if filing.status != STATUS_FILED:
        raise FilingRefused("Only a filed document can be moved.")
    expected = await expected_target(session, filing)
    if expected is None:
        raise FilingRefused("There is no date on this document to file it by.")
    if expected == filing.target:
        raise FilingRefused("This document is already in the right folder.")
    filing.action = ACTION_MOVE
    filing.source = filing.target
    filing.target = expected
    _requeue(filing)
    session.add(filing)
    await session.commit()
    publish([filing])
    logger.info("accounting filing %s: moving %s -> %s", filing.id, filing.source, filing.target)
    return filing


async def dismiss(
    session: AsyncSession, filing: AccountingFiling, *, user_id: Optional[int]
) -> AccountingFiling:
    """Leave a failed filing as it is, and stop counting it as open.

    Only a failure can be left: a job still on its way may yet succeed, and a
    filed one is not in anybody's face to begin with. The row keeps its status
    and its error, so the document's own page still says what happened and who
    decided to let it be.
    """
    if filing.status != STATUS_FAILED:
        raise FilingRefused("Only a failed filing can be left as it is.")
    if filing.dismissed_at is not None:
        return filing
    filing.dismissed_at = datetime.utcnow()
    filing.dismissed_by_user_id = user_id
    session.add(filing)
    await session.commit()
    return filing


async def after_incoming_payment(
    session: AsyncSession, incoming_invoice_id: int, paid_on: date, user_id: Optional[int]
) -> None:
    """Hook for every route that records money against an incoming invoice.

    Files the document once the invoice is FULLY paid — a deposit on a builder's
    quote is not the moment it leaves the to-pay list. Call after the payment's
    own commit; never raises, for the same reason the send hook does not.
    """
    if outbox_root() is None:
        return
    try:
        inv = await session.get(IncomingInvoice, incoming_invoice_id)
        if inv is None:
            return
        paid = await paid_for(session, inv.id, incoming=True)
        if payment_state(inv.amount, paid) != PAID:
            return
        filing = await file_paid_incoming(session, inv, paid_on, user_id)
        if filing is not None:
            await session.commit()
            publish([filing])
    except Exception:
        logger.exception("Incoming invoice %s: queuing the OneDrive filing failed", incoming_invoice_id)
        await session.rollback()


async def detach(
    session: AsyncSession,
    *,
    invoice_id: Optional[int] = None,
    incoming_invoice_id: Optional[int] = None,
    payment_id: Optional[int] = None,
) -> None:
    """A document or payment is about to be deleted; its filings stay.

    What was filed is in the accountants' folder whatever happens to the row
    here — the ERP never deletes in OneDrive — so the filing row is history and
    keeps its target path. It only loses the pointer, which would otherwise
    block the delete outright (found in the FIN-FILE-1 run-through: withdrawing
    a filed invoice to our own other company answered 500, because its payable
    is deleted and a filing still pointed at it). Does not commit.
    """
    for column, value in (
        (AccountingFiling.invoice_id, invoice_id),
        (AccountingFiling.incoming_invoice_id, incoming_invoice_id),
        (AccountingFiling.payment_id, payment_id),
    ):
        if value is None:
            continue
        rows = (await session.exec(select(AccountingFiling).where(column == value))).all()
        for row in rows:
            setattr(row, column.key, None)
            session.add(row)
    await session.flush()
