"""Watched-folder configuration and the intake log (Session 25).

Two audiences, two levels:

  Folder CRUD is **admin**. It decides which OneDrive path feeds drafts into a
  company's books, so it sits with user and tenant management rather than with
  "may edit Finance" — the operator asked for the path to be editable in the ERP
  precisely because the accountants are about to restructure the tree, and that
  is an administrative act, not a bookkeeping one.

  The log is **Finance**, read-only. Whoever reviews the drafts needs to see
  what the watcher did with everything else, or "nothing was silently dropped"
  is a claim nobody can check.

Both go through `tenant_scope`/`assert_tenant_allowed` like the rest of Finance:
a folder belongs to a company, and a user who may not see that company may not
see its folder either.
"""
import logging
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    admin_user,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.document_intake import (
    BOX_SCHEME,
    INTAKE_STATUSES,
    PURPOSE_DOCUMENTS,
    PURPOSE_INVOICES,
    PURPOSES,
    DocumentIntakeFile,
    DocumentIntakeFolder,
    is_box_path,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.services import rental_doc_inbox
from app.services.document_intake import (
    CONTROL_FILE,
    FIRST_SCAN_CONFIRM_LIMIT,
    await_mirror_refresh,
    intake_root,
    mark_existing_as_handled,
    mirror_state,
    request_mirror_refresh,
    scan_all_folders,
    scan_folder,
    scan_lock,
    write_control_file,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/document-intake", tags=["document-intake"])


# ── Schemas ──────────────────────────────────────────────────────

class FolderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    #: rclone-style remote path. Free text on purpose: the ERP never talks to
    #: OneDrive, it only passes this to the host mirror script, and the folder
    #: tree is about to be rebuilt with the accountants.
    remote_path: str
    label: Optional[str] = None
    enabled: bool = False
    #: Set for a folder of receipts that are already paid, e.g. "tenant A card"
    #: (BOT-BELEG-1). Blank or absent: an ordinary to-pay folder.
    receipts_paid_by: Optional[str] = None
    #: invoices | documents (RENT-FIN-5): documents are recognised and MOVED to
    #: their month. Fixed after create, like the company.
    purpose: str = PURPOSE_INVOICES


class FolderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The company is fixed after create, exactly like an invoice's: every draft
    #: already booked from this folder belongs to it, and moving the folder
    #: would silently disown them.
    remote_path: str
    label: Optional[str] = None
    enabled: bool
    receipts_paid_by: Optional[str] = None


class FolderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    remote_path: str
    label: Optional[str]
    enabled: bool
    initial_scan_done: bool
    receipts_paid_by: Optional[str]
    purpose: str
    #: A `box:` folder (BOT-BELEG-1): its files arrive on the server itself,
    #: there is nothing in OneDrive to sync, so "Not synced yet" would be wrong.
    on_box: bool
    last_scan_at: Optional[datetime]
    last_error: Optional[str]
    #: Where the host mirror script should place this folder's files, so the
    #: settings screen can say it out loud instead of leaving it implicit.
    local_dir: Optional[str]
    #: "missing" (nothing has ever been mirrored here), "empty" (mirrored, no
    #: documents waiting) or "populated". The screen must be able to tell the
    #: first from the second, or a missing timer reads as a broken scanner.
    mirror_state: str
    #: Documents sitting in the mirror right now.
    pending_count: int
    created_at: datetime


class IntakeFileOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    folder_id: int
    tenant_id: int
    file_key: str
    file_name: str
    size_bytes: Optional[int]
    status: str
    attempts: int
    error: Optional[str]
    incoming_invoice_id: Optional[int]
    first_seen_at: datetime
    processed_at: Optional[datetime]


class IntakeStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: False when DOCUMENT_INTAKE_PATH is unset — the feature is off, not broken.
    configured: bool
    mirror_path: Optional[str]
    control_file: Optional[str]
    poll_interval_minutes: int
    folders: list[FolderOut]


class ScanResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folders: int
    baseline: int
    created: int
    failed: int
    skipped: int
    not_an_invoice: int
    #: Documents held back because a folder's first check found more than
    #: FIRST_SCAN_CONFIRM_LIMIT of them. Nothing was imported for that folder.
    awaiting_confirmation: int
    #: Folders whose mirror directory does not exist — the host script has never
    #: run for them. Reported separately so "the timer is not set up" cannot
    #: masquerade as "no invoices arrived".
    not_mirrored: int
    #: A folder for documents: recognised and on their way to their month, and
    #: those left for a person.
    filed: int = 0
    unknown: int = 0
    #: Did the host actually fetch from OneDrive before this scan (FB1)?
    #:
    #: False means the local mirror was read but the refresh request went
    #: unanswered — no on-demand timer installed, rclone missing, or the host
    #: still busy. The distinction has to reach the screen: "nothing new" and
    #: "nothing new HERE, and nobody looked over there" are the two sentences
    #: the operator was unable to tell apart, twice.
    mirror_refreshed: bool = False


class InitialScanDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: "import" reads everything currently in the folder; "ignore" records it as
    #: already dealt with and starts from the next document that arrives.
    action: str


# ── Helpers ──────────────────────────────────────────────────────

def _folder_out(f: DocumentIntakeFolder) -> FolderOut:
    root = intake_root()
    state, pending = mirror_state(root, f)
    return FolderOut(
        id=f.id, tenant_id=f.tenant_id, remote_path=f.remote_path, label=f.label,
        enabled=f.enabled, initial_scan_done=f.initial_scan_done,
        receipts_paid_by=f.receipts_paid_by, purpose=f.purpose, on_box=is_box_path(f.remote_path),
        last_scan_at=f.last_scan_at, last_error=f.last_error, created_at=f.created_at,
        local_dir=str(root / str(f.id)) if root else None,
        mirror_state=state, pending_count=pending,
    )


def _file_out(row: DocumentIntakeFile) -> IntakeFileOut:
    return IntakeFileOut(
        id=row.id, folder_id=row.folder_id, tenant_id=row.tenant_id,
        file_key=row.file_key, file_name=row.file_name, size_bytes=row.size_bytes,
        status=row.status, attempts=row.attempts, error=row.error,
        incoming_invoice_id=row.incoming_invoice_id,
        first_seen_at=row.first_seen_at, processed_at=row.processed_at,
    )


_BOX_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$")


def _checked_path(raw: str) -> str:
    """The folder path as saved. OneDrive paths stay free text (the tree is the
    accountants'); a `box:` name becomes a directory name on the server, so it is
    one plain segment — no separator, no dot, nothing to climb out with."""
    path = raw.strip()
    if not path:
        raise HTTPException(400, "A folder path is required")
    if is_box_path(path) and not _BOX_NAME.match(path[len(BOX_SCHEME):]):
        raise HTTPException(
            400, "A folder on the server is 'box:' and a plain name, e.g. 'box:card-receipts'."
        )
    return path


def _check_purpose(purpose: str, path: str, tenant: Optional[Tenant], receipts: Optional[str]) -> None:
    if purpose not in PURPOSES:
        raise HTTPException(422, f"purpose must be one of {', '.join(PURPOSES)}")
    if purpose != PURPOSE_DOCUMENTS:
        return
    reason = rental_doc_inbox.refusal(path, tenant)
    if reason is None and _paid_by(receipts):
        reason = "A folder for documents is not one of paid receipts."
    if reason:
        raise HTTPException(422, reason)


def _paid_by(raw: Optional[str]) -> Optional[str]:
    return (raw or "").strip()[:100] or None


async def _load_folder(
    session: AsyncSession, folder_id: int, perms: Permissions
) -> DocumentIntakeFolder:
    folder = await session.get(DocumentIntakeFolder, folder_id)
    if not folder:
        raise HTTPException(404, "Watch folder not found")
    assert_tenant_allowed(folder.tenant_id, perms)
    return folder


# ── Status + folder configuration (admin) ────────────────────────

@router.get("/status", response_model=IntakeStatusOut)
async def intake_status(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What is wired up. Readable by anyone who may open Finance, because the
    review screen has to be able to say "the watcher is off" rather than show an
    empty list that looks like "no invoices arrived"."""
    from app.core.config import settings as app_settings

    root = intake_root()
    folders = (
        await session.exec(
            select(DocumentIntakeFolder)
            .where(tenant_scope(DocumentIntakeFolder, perms))
            .order_by(DocumentIntakeFolder.id)
        )
    ).all()
    return IntakeStatusOut(
        configured=root is not None,
        mirror_path=str(root) if root else None,
        control_file=str(root / CONTROL_FILE) if root else None,
        poll_interval_minutes=app_settings.document_intake_interval_minutes,
        folders=[_folder_out(f) for f in folders],
    )


@router.post("/folders", response_model=FolderOut, status_code=201)
async def create_folder(
    body: FolderIn,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    tenant = await session.get(Tenant, body.tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    if not perms.may_use_tenant(tenant.id):
        raise HTTPException(403, "You do not have access to this company")
    path = _checked_path(body.remote_path)
    _check_purpose(body.purpose, path, tenant, body.receipts_paid_by)
    existing = (
        await session.exec(
            select(DocumentIntakeFolder)
            .where(DocumentIntakeFolder.tenant_id == tenant.id)
            .where(DocumentIntakeFolder.remote_path == path)
        )
    ).first()
    if existing:
        raise HTTPException(409, "That folder is already watched for this company")

    folder = DocumentIntakeFolder(
        tenant_id=tenant.id,
        remote_path=path,
        label=(body.label or "").strip() or None,
        enabled=body.enabled,
        receipts_paid_by=_paid_by(body.receipts_paid_by),
        purpose=body.purpose,
        created_by_user_id=user.id,
    )
    session.add(folder)
    await session.commit()
    await session.refresh(folder)
    await write_control_file(session)
    return _folder_out(folder)


@router.put("/folders/{folder_id}", response_model=FolderOut)
async def update_folder(
    folder_id: int,
    body: FolderUpdate,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    folder = await _load_folder(session, folder_id, perms)
    path = _checked_path(body.remote_path)
    _check_purpose(folder.purpose, path, await session.get(Tenant, folder.tenant_id), body.receipts_paid_by)
    # Repointing the folder somewhere else means the mirror will hold different
    # files, so the count guard has to apply again — repointing an eight-file
    # queue at a 124-file archive is exactly the mistake it is there to catch.
    if path != folder.remote_path:
        folder.initial_scan_done = False
    folder.remote_path = path
    folder.label = (body.label or "").strip() or None
    folder.enabled = body.enabled
    # Only when sent: the on/off switch PUTs path, label and enabled, and a
    # missing field must not quietly turn a receipts folder into a to-pay one.
    if "receipts_paid_by" in body.model_fields_set:
        folder.receipts_paid_by = _paid_by(body.receipts_paid_by)
    folder.updated_at = datetime.utcnow()
    session.add(folder)
    await session.commit()
    await session.refresh(folder)
    await write_control_file(session)
    return _folder_out(folder)


@router.delete("/folders/{folder_id}", status_code=204)
async def delete_folder(
    folder_id: int,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Stops watching. The drafts already created stay — they are ordinary
    incoming invoices and have nothing further to do with the folder."""
    folder = await _load_folder(session, folder_id, perms)
    rows = (
        await session.exec(
            select(DocumentIntakeFile).where(DocumentIntakeFile.folder_id == folder.id)
        )
    ).all()
    for row in rows:
        await session.delete(row)
    await session.delete(folder)
    await session.commit()
    await write_control_file(session)
    return None


# ── The log (Finance, read-only) ─────────────────────────────────

@router.get("/files", response_model=list[IntakeFileOut])
async def list_intake_files(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    folder_id: Optional[int] = Query(default=None),
    limit: int = Query(default=100, le=500),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Everything the watcher has seen, newest first.

    This is where "never silently discarded" becomes checkable: a document that
    produced no draft is here with the reason, next to the ones that did.
    """
    if status_filter and status_filter not in INTAKE_STATUSES:
        raise HTTPException(400, f"Invalid status. Allowed: {INTAKE_STATUSES}")
    query = select(DocumentIntakeFile).where(tenant_scope(DocumentIntakeFile, perms))
    if status_filter:
        query = query.where(DocumentIntakeFile.status == status_filter)
    if folder_id:
        query = query.where(DocumentIntakeFile.folder_id == folder_id)
    rows = (
        await session.exec(query.order_by(DocumentIntakeFile.id.desc()).limit(limit))
    ).all()
    return [_file_out(row) for row in rows]


@router.post("/folders/{folder_id}/initial-scan", response_model=ScanResultOut)
async def decide_initial_scan(
    folder_id: int,
    body: InitialScanDecision,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Answer the "there are 47 documents in here" question.

    Only reachable while the first check is still open, because after that the
    question is meaningless — and letting someone re-run it later would be a
    button that silently re-imports or silently buries a folder's contents.
    """
    folder = await _load_folder(session, folder_id, perms)
    if intake_root() is None:
        raise HTTPException(
            503, "Document intake is not configured on this server (DOCUMENT_INTAKE_PATH)."
        )
    if folder.initial_scan_done:
        raise HTTPException(409, "This folder's first check is already done.")
    if body.action not in {"import", "ignore"}:
        raise HTTPException(400, "action must be 'import' or 'ignore'")

    empty = ScanResultOut(
        folders=1, baseline=0, created=0, failed=0, skipped=0,
        not_an_invoice=0, awaiting_confirmation=0, not_mirrored=0,
    )
    if body.action == "ignore":
        recorded = await mark_existing_as_handled(session, folder)
        return empty.model_copy(update={"baseline": recorded})

    # Import: clearing the flag is the whole mechanism — every file then has no
    # ledger row and is therefore new, which is exactly what the normal pass
    # already knows how to do.
    folder.initial_scan_done = True
    folder.last_error = None
    session.add(folder)
    await session.commit()
    if scan_lock.locked():
        raise HTTPException(409, "A scan is already running. Try again in a moment.")
    async with scan_lock:
        totals = await scan_folder(session, folder)
    # `mirror_refreshed` is excluded along with `folders`: this endpoint reads
    # the mirror as it stands and never asks the host to fetch, so leaving it at
    # its False default is the true answer. Filling it from `totals` would put
    # an int 0 into a bool field, which Pydantic serialises with a warning and
    # nobody reads.
    return empty.model_copy(
        update={
            k: totals.get(k, 0)
            for k in ScanResultOut.model_fields
            if k not in ("folders", "mirror_refreshed")
        }
    )


@router.post("/scan", response_model=ScanResultOut)
async def trigger_scan(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Fetch from OneDrive, then run a pass — instead of waiting for the timer.

    `current_user`, not `admin_user` (FB5): a colleague pressed "Check folders" on
    the Finance screen and got "admin required". The admin gate belongs to the
    endpoints that POINT folders at company books; this one only runs the pass
    over folders an admin already configured, and the person emptying the
    to-pay queue is exactly who needs it. The router's finance-manage gate
    still applies.

    FB1: this used to read the local mirror only, which made "Check now" a name
    for something it did not do. It now asks the host to run rclone first and
    waits for it to report back; see `request_mirror_refresh` for why the ERP
    cannot simply run rclone itself.

    The wait can time out, and that is a normal outcome rather than a failure —
    the mirror is still scanned, and `mirror_refreshed` says which of the two
    happened. Refuses rather than queues when a scan is already running: two
    passes over the same folder would both see the same file before either had
    committed a row for it.
    """
    if intake_root() is None:
        raise HTTPException(
            503,
            "Document intake is not configured on this server (DOCUMENT_INTAKE_PATH).",
        )
    if scan_lock.locked():
        raise HTTPException(409, "A scan is already running. Try again in a moment.")

    # Outside the lock: the fetch is the host's work, and holding the scan lock
    # through a 90-second wait would make every concurrent caller see a 409 for
    # a scan that has not begun.
    nonce = request_mirror_refresh()
    refreshed = await await_mirror_refresh(nonce) if nonce else False

    if scan_lock.locked():
        raise HTTPException(409, "A scan is already running. Try again in a moment.")
    async with scan_lock:
        totals = await scan_all_folders(session)
    return ScanResultOut(
        **{k: totals.get(k, 0) for k in ScanResultOut.model_fields if k != "mirror_refreshed"},
        mirror_refreshed=refreshed,
    )
