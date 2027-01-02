"""The `_Inbox` of a company's accounting folder (RENT-FIN-5b).

Anybody who can reach OneDrive drops a document there. The host mirrors the
folder (deploy/bf2-onedrive-intake.sh), this pass recognises what lies in it, and
the host moves the file to its month (deploy/bf2-accounting-filing.sh). So the
folder is empty when everything is done, and what still lies there is what a
person has to look at.

  recognised            moved to its month, under the name a dropped file gets
  nothing left to file  (a second copy, a pro forma) moved to `_Inbox/_done`
  an archive            its documents are filed as copies, the archive goes to
                        `_done` once every one of them was recognised
  its month still runs  stays and is filed when the month is over
  anything else         stays and is listed under "Needs you" in the ERP

Nothing is deleted and nothing is overwritten. The content is the identity, not
the name: a platform gives every month's archive the same one.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.accounting_filing import (
    ACTION_MOVE,
    KIND_INBOX_DONE,
    STATUS_FILED,
    AccountingFiling,
)
from app.models.document_intake import (
    BASELINE,
    FAILED,
    MAX_ATTEMPTS,
    PENDING,
    PROCESSED,
    PURPOSE_DOCUMENTS,
    UNKNOWN,
    DocumentIntakeFile,
    DocumentIntakeFolder,
    is_box_path,
)
from app.models.rental_document import ORIGIN_INBOX, RentalExpectedDocument
from app.models.tenant import Tenant
from app.services import accounting_filing, rental_doc_intake as intake, rental_doc_reader as reader
from app.services import rental_documents as rd

logger = logging.getLogger(__name__)

#: Where a file goes that has no place of its own. The host does not mirror it.
DONE_FOLDER = "_done"

#: What a sync client or a desktop leaves behind. Never a document.
_LITTER = {"desktop.ini", "thumbs.db"}
_LITTER_SUFFIXES = {".partial", ".tmp"}

#: The mirror runs every ten minutes. A file still seen an hour after it was
#: moved away is there again.
SETTLE = timedelta(hours=1)

NOT_RECOGNISED = "Not recognised."
OTHER_COMPANY = "It names no company, or another than this folder's."


def refusal(path: str, tenant: Optional[Tenant]) -> Optional[str]:
    """Why a path cannot be an inbox, or None. Files are MOVED out of it, so it
    must be a folder of its own: never the accounting folder itself, and never a
    year of it, where everything already is in its place."""
    root = accounting_filing.accounting_root(tenant)
    if root is None:
        return f"Set this company's accounting folder first ({rd.COMPANY_SETTINGS})."
    path = path.rstrip("/")
    inside = path.removeprefix(root + "/")
    if is_box_path(path) or not path.startswith(root + "/"):
        return f"An inbox for documents is a folder of its own inside {root}, e.g. {root}/_Inbox."
    if re.match(r"^\d{4}(/|$)", inside) or "/../" in f"/{inside}/":
        return "An inbox cannot lie inside a year's folder. The files are moved out of it."
    return None


def list_files(directory: Path) -> list[tuple[str, Path]]:
    """(key, path) of everything a person put there, whatever its type."""
    if not directory.is_dir():
        return []
    found = []
    for path in sorted(directory.rglob("*")):
        key = path.relative_to(directory)
        if (not path.is_file() or key.parts[0] == DONE_FOLDER or path.name.startswith((".", "~$"))
                or path.name.lower() in _LITTER or path.suffix.lower() in _LITTER_SUFFIXES):
            continue
        found.append((key.as_posix(), path))
    return found


# ── One pass ───────────────────────────────────────────────────────────────

async def scan(session: AsyncSession, folder: DocumentIntakeFolder, directory: Path, today: date) -> dict:
    """Work through what lies in the inbox. Commits per file."""
    counts = {"filed": 0, "unknown": 0, "failed": 0, "skipped": 0}
    tenant_id, folder_id = folder.tenant_id, folder.id
    tenant = await session.get(Tenant, tenant_id)
    wrong = refusal(folder.remote_path, tenant)
    if wrong is None and accounting_filing.outbox_root() is None:
        wrong = "Filing is not set up on this installation."
    files = dict(list_files(directory))
    rows = {row.file_key: row for row in (await session.exec(
        select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == folder_id))).all()}
    if wrong is None:
        for key, row in rows.items():
            if key not in files:
                await session.delete(row)  # moved on, or taken out by somebody
        await session.commit()
        for key, path in files.items():
            outcome = await _one(session, folder_id, tenant_id, key, path, rows.get(key), today)
            if outcome:
                counts[outcome] += 1
        folder = await session.get(DocumentIntakeFolder, folder_id)
    folder.last_error = wrong
    folder.last_scan_at = datetime.utcnow()
    session.add(folder)
    await session.commit()
    return counts


async def _one(session: AsyncSession, folder_id: int, tenant_id: int, key: str, path: Path,
               row: Optional[DocumentIntakeFile], today: date) -> Optional[str]:
    try:
        data = path.read_bytes()
    except OSError:
        return None  # moved away this instant; the next pass knows
    sha = hashlib.sha256(data).hexdigest()
    if row is not None and row.content_sha256 != sha:
        # Another file under a name that was used before.
        row.content_sha256, row.status, row.attempts = sha, PENDING, 0
        row.error, row.processed_at, row.first_seen_at = None, None, datetime.utcnow()
    if row is None:
        row = DocumentIntakeFile(folder_id=folder_id, tenant_id=tenant_id, file_key=key, file_name=path.name,
                                 content_sha256=sha, status=PENDING)
    if row.status == PROCESSED and await _came_back(session, folder_id, key, row):
        row.status = PENDING
    if row.status in (PROCESSED, BASELINE):
        return None  # on its way out, or a person said leave it
    if row.status == FAILED and row.attempts >= MAX_ATTEMPTS:
        return "skipped"
    row.size_bytes = len(data)
    before = row.status
    session.add(row)
    await session.commit()
    row_id = row.id
    try:
        status, reason = await _work(session, folder_id, tenant_id, row, data, today)
        row.status, row.error = status, reason
        row.processed_at = datetime.utcnow() if status == PROCESSED else None
        session.add(row)
        await session.commit()
    except Exception:
        logger.exception("A document in the inbox of company %s could not be worked through", tenant_id)
        await session.rollback()
        row = await session.get(DocumentIntakeFile, row_id)
        row.status, row.attempts = FAILED, row.attempts + 1
        row.error = "Something went wrong while working through it. Nothing of it was used."
        session.add(row)
        await session.commit()
        return "failed"
    # Asked about once. An unknown file is tried again on every pass, because a
    # payout statement can teach the ERP whose commission invoice lies there.
    return "filed" if status == PROCESSED else "unknown" if status == UNKNOWN and before != UNKNOWN else None


async def _came_back(session: AsyncSession, folder_id: int, key: str, row: DocumentIntakeFile) -> bool:
    """The very same file, dropped again after it was moved away. A move that is
    still queued, or failed and is listed in Finance, is not that."""
    if row.processed_at is None or datetime.utcnow() - row.processed_at < SETTLE:
        return False
    folder = await session.get(DocumentIntakeFolder, folder_id)
    return (await session.exec(
        select(AccountingFiling.id).where(
            AccountingFiling.tenant_id == row.tenant_id, AccountingFiling.action == ACTION_MOVE,
            AccountingFiling.source == f"{folder.remote_path.rstrip('/')}/{key}",
            AccountingFiling.status != STATUS_FILED).limit(1)
    )).first() is None


async def _work(session: AsyncSession, folder_id: int, tenant_id: int, row: DocumentIntakeFile, data: bytes,
                today: date) -> tuple[str, Optional[str]]:
    """What becomes of one file: its status, and a sentence for a person."""
    archive = intake.is_archive(data)
    parts, refused = intake.unpack([(row.file_name, data)])
    left = [f"{_inner(r.name)}: {' '.join(r.attention)}" if archive else " ".join(r.attention) for r in refused]
    folder = await session.get(DocumentIntakeFolder, folder_id)
    tenant = await session.get(Tenant, tenant_id)
    source = f"{folder.remote_path.rstrip('/')}/{row.file_key}"
    passwords = intake.passwords_of(tenant)
    readings = [(name, part, await run_in_threadpool(reader.recognise, part, passwords)) for name, part in parts]
    readings.sort(key=lambda r: intake.reading_order(r[2]))
    moved = waits = False
    for name, part, reading in readings:
        said = f"{_inner(name)}: " if archive else ""
        if reading is None:
            left.append(said + NOT_RECOGNISED)
            continue
        if reading.kind == reader.KIND_LOCKED:
            left.append(f"{said}{reading.reason} Neither this company's account nor its registration number opens it.")
            continue
        company = await intake.company_of(session, reading)
        if company is None or company.id != tenant_id:
            left.append(said + OTHER_COMPANY)
            continue
        result, queued = await intake._take(
            session, _inner(name), part, reading, company, origin=ORIGIN_INBOX, user_id=None, today=today,
            may_see_bank=False, move_from=None if archive else source)
        await session.commit()
        accounting_filing.publish(queued)
        if result.status == intake.UNREADABLE:
            left.append(said + " ".join(result.attention))
        elif reading.kind != reader.KIND_PROFORMA and intake.place_of(reading, name, today) is None:
            waits = True
        moved = moved or any(f.action == ACTION_MOVE for f in queued)
    if left:
        return UNKNOWN, " ".join(left)[:500]
    if waits:
        return PENDING, "Its figures are in. It is filed when its month is over."
    if not moved:
        filing = await to_done(session, tenant, source, row, None)
        await session.commit()
        accounting_filing.publish([filing])
    return PROCESSED, None


def _inner(name: str) -> str:
    """The document's own name; `unpack` puts the archive's before it."""
    return name.rsplit(": ", 1)[-1]


async def to_done(session: AsyncSession, tenant: Tenant, source: str, row: DocumentIntakeFile,
                  user_id: Optional[int]) -> AccountingFiling:
    """Queue the move to `_done`. The row's id makes the name unique, because the
    host never overwrites. Does not commit."""
    folder = await session.get(DocumentIntakeFolder, row.folder_id)
    filing = AccountingFiling(
        tenant_id=tenant.id, kind=KIND_INBOX_DONE, action=ACTION_MOVE, source=source, target="",
        dedupe_key=f"inbox:{row.id}:{datetime.utcnow():%Y%m%d%H%M%S%f}", created_by_user_id=user_id)
    session.add(filing)
    await session.flush()
    name = PurePosixPath(accounting_filing.safe_filename(row.file_name))
    filing.target = f"{folder.remote_path.rstrip('/')}/{DONE_FOLDER}/{name.stem}_{filing.id}{name.suffix}"
    session.add(filing)
    return filing


# ── What a person decides ──────────────────────────────────────────────────

async def waiting_for_a_person(session: AsyncSession, tenants: list[int]) -> list[DocumentIntakeFile]:
    return list((await session.exec(
        select(DocumentIntakeFile)
        .join(DocumentIntakeFolder, DocumentIntakeFolder.id == DocumentIntakeFile.folder_id)  # type: ignore[arg-type]
        .where(DocumentIntakeFile.tenant_id.in_(tenants),  # type: ignore[attr-defined]
               DocumentIntakeFolder.purpose == PURPOSE_DOCUMENTS,
               DocumentIntakeFile.status.in_([UNKNOWN, FAILED]))  # type: ignore[attr-defined]
        .order_by(DocumentIntakeFile.id)
    )).all())


async def _source(session: AsyncSession, row: DocumentIntakeFile) -> tuple[Tenant, str, bytes]:
    """Where the file lies, and its bytes as the ERP last saw them."""
    from app.services.document_intake import folder_dir, intake_root

    folder = await session.get(DocumentIntakeFolder, row.folder_id)
    root = intake_root()
    gone = accounting_filing.FilingRefused("The file is no longer in the folder.")
    if root is None or folder is None or row.status not in (UNKNOWN, FAILED):
        raise gone
    try:
        data = (folder_dir(root, folder.id) / row.file_key).read_bytes()
    except OSError:
        raise gone
    if hashlib.sha256(data).hexdigest() != row.content_sha256:
        raise gone
    return await session.get(Tenant, row.tenant_id), f"{folder.remote_path.rstrip('/')}/{row.file_key}", data


async def assign(session: AsyncSession, row: DocumentIntakeFile, doc: RentalExpectedDocument, user_id: int) -> None:
    """A person says which document it is: filed as that one, its row closed."""
    _tenant, source, data = await _source(session, row)
    if intake.is_archive(data):
        raise accounting_filing.FilingRefused("This is an archive. Unpack it into the folder first.")
    row.status, row.error, row.processed_at = PROCESSED, None, datetime.utcnow()
    session.add(row)
    filing = await rd.upload(session, doc, filename=row.file_name, data=data, user_id=user_id, move_from=source)
    accounting_filing.publish([filing])


async def not_for_the_books(session: AsyncSession, row: DocumentIntakeFile, user_id: int) -> None:
    """Out of the way, not deleted."""
    tenant, source, _data = await _source(session, row)
    filing = await to_done(session, tenant, source, row, user_id)
    row.status, row.error, row.processed_at = PROCESSED, None, datetime.utcnow()
    session.add(row)
    await session.commit()
    accounting_filing.publish([filing])
