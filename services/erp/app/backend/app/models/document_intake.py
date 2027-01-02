"""Automatic supplier-invoice intake from a watched OneDrive folder (Session 25).

Two tables, and the split between them is the whole design:

  `DocumentIntakeFolder` — WHAT to watch. One row per company folder, path
  editable by an admin in the ERP (the operator, 2026-07-30: the accountants are about
  to restructure the accounting tree, so a hardcoded path would be wrong within
  weeks). Disabled by default: the watcher must never start running against a
  folder nobody chose.

  `DocumentIntakeFile` — WHAT WAS SEEN. One row per file ever observed, unique
  per (folder, file_key). This is the idempotency ledger: every pass ingests
  exactly the files that have no row yet, so a document that stays in the
  folder for months is read once and only once. That is also the answer to
  "what if the invoice is still there next time" — the identity is the FILE,
  which is cheaper and stricter than re-reading an invoice number.

Why a table rather than a stored delta token: the mirror is a filesystem
(D120 — the box already holds a working, self-renewing rclone credential, and
a personal Microsoft account cannot give a backend an app-only Graph token at
all). A directory has no delta cursor, so "already handled" has to be recorded
per file. The upside is that the record survives a deleted draft: removing a
wrong draft must not make the watcher re-create it on the next pass.

The status vocabulary is deliberately wider than done/not-done, because
"nie still verwerfen" needs every outcome to have a visible name — see
INTAKE_STATUSES below.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel, UniqueConstraint

#: Seen but deliberately not imported. Written when an admin answers "ignore
#: what is already there" to the confirmation below — no longer the automatic
#: behaviour of a first pass (the operator, 2026-07-30).
BASELINE = "baseline"
#: Seen, not yet read — the row exists before the OCR call so a crash mid-scan
#: cannot lose the fact that we already know about the file.
PENDING = "pending"
#: A draft incoming invoice exists; `incoming_invoice_id` points at it.
PROCESSED = "processed"
#: The model read it and said it is not an invoice. No draft, but a row the
#: review screen shows, because a silently dropped document is indistinguishable
#: from one that was never noticed.
NOT_AN_INVOICE = "not_an_invoice"
#: The scan failed for a reason that may pass (provider down, timeout). Retried
#: on later passes until MAX_ATTEMPTS, then left alone and shown as failed.
FAILED = "failed"

#: Only in a folder for documents (`PURPOSE_DOCUMENTS`): the ERP does not know
#: the file, or cannot use it, so it stays where it is and a person is asked.
UNKNOWN = "unknown"

INTAKE_STATUSES = [BASELINE, PENDING, PROCESSED, NOT_AN_INVOICE, FAILED, UNKNOWN]

#: What a folder is for. `invoices`: every file is a supplier's invoice and
#: becomes a draft. `documents` (RENT-FIN-5): the `_Inbox` beside the year
#: folders, for anything the books need; the ERP recognises a file by what it
#: says and moves it to its month, so the folder is empty when all is done.
PURPOSE_INVOICES = "invoices"
PURPOSE_DOCUMENTS = "documents"
PURPOSES = (PURPOSE_INVOICES, PURPOSE_DOCUMENTS)

#: A folder that lives ON THE BOX rather than in OneDrive (BOT-BELEG-1,
#: 2026-10-29): `box:card-receipts`. the bot drops a photographed slip into its
#: directory after the operator’s ✅, so there is nothing to mirror — the host script
#: never sees these folders, and the scheme is what tells everyone else that the
#: document is a local file, the way `mail:` does on `external_ref`.
BOX_SCHEME = "box:"


def is_box_path(path: Optional[str]) -> bool:
    return (path or "").startswith(BOX_SCHEME)

#: After this many failed reads the file stops being retried every few minutes.
#: It stays visible as `failed` with its last error, so it is a thing to look at
#: rather than a thing that quietly loops forever.
MAX_ATTEMPTS = 3


class DocumentIntakeFolder(SQLModel, table=True):
    __tablename__ = "document_intake_folders"
    __table_args__ = (UniqueConstraint("tenant_id", "remote_path", name="uq_intake_folder_path"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    #: The company every draft from this folder is booked to. This is the whole
    #: tenant story of the feature (D-scope 2026-07-30): the folder decides, not
    #: the document's content. Guessing the company from an OCR'd letterhead
    #: would be a coin flip on exactly the documents that matter.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: rclone-style remote path, e.g.
    #: `onedrive:Project OpenBackoffice/tenant B Pty Ltd/Accounting/Creditors/Invoices to be paid`.
    #: The ERP never talks to OneDrive itself; it writes this into the control
    #: file that the host mirror script reads (deploy/bf2-onedrive-intake.sh).
    remote_path: str
    label: Optional[str] = None
    purpose: str = Field(default=PURPOSE_INVOICES, sa_column_kwargs={"server_default": PURPOSE_INVOICES})

    #: Off until someone switches it on. A newly created folder therefore does
    #: nothing at all, not even baseline, which is what makes it safe to save a
    #: half-typed path.
    enabled: bool = Field(default=False)

    #: Flips once the first pass over this folder has been dealt with. Kept on
    #: the folder rather than inferred from "are there any rows", so emptying
    #: the log cannot silently re-arm a bulk import.
    #:
    #: What the first pass DOES was reversed on 2026-07-30. It used to record
    #: the existing contents and import none of it. But the folder this feature
    #: was built for is called "Invoices to be paid" — a work queue that a colleague
    #: empties by moving paid documents out, so everything in it is by
    #: definition an open invoice that belongs in the ERP. Ignoring the contents
    #: meant ignoring exactly the invoices somebody was waiting for.
    #:
    #: The protection the old rule provided did not disappear, it moved: see
    #: FIRST_SCAN_CONFIRM_LIMIT. It now triggers on HOW MANY documents are
    #: there, not on whether the pass is the first — which is the question that
    #: actually distinguishes a to-pay folder from an archive.
    initial_scan_done: bool = Field(default=False)

    #: Set for a folder of RECEIPTS — money already spent — and names who paid
    #: ("tenant A card"). Its drafts are labelled `payment_slip`, and one that was
    #: read without doubt is booked as fully paid on the slip's own date, so
    #: FIN-FILE-1 files it into `03_Purchase_Receipts_Slips` of that month
    #: (the operator, BOT-BELEG-1: "automatische Ablage im richtigen Jahr/Monat").
    #: A doubtful reading stays a flagged draft. Null: an ordinary to-pay folder.
    receipts_paid_by: Optional[str] = None

    last_scan_at: Optional[datetime] = None
    last_error: Optional[str] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")


class DocumentIntakeFile(SQLModel, table=True):
    __tablename__ = "document_intake_files"
    __table_args__ = (
        # The idempotency guarantee, at the database rather than in the loop:
        # two passes racing on the same file cannot both insert.
        UniqueConstraint("folder_id", "file_key", name="uq_intake_file_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # Declared through sa_column rather than Field(foreign_key=...) because the
    # DELETE RULES are load-bearing here and `foreign_key=` cannot express them.
    # Alembic builds the real database and SQLModel.metadata builds the test
    # one, so a rule stated in only one of them means the suite is testing a
    # different schema than production runs — which is exactly how this was
    # found: a test deleted a draft and hit a constraint that does not exist
    # on the migrated database.
    folder_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("document_intake_folders.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    #: Copied from the folder so the log can be filtered by company without a
    #: join — same reasoning as `payments.tenant_id`.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: In a folder for documents the CONTENT is the identity instead: a platform
    #: calls every month's archive the same. There a row lasts as long as the
    #: file lies in the folder, and a changed `content_sha256` is a new file.
    #:
    #: Path relative to the folder root. The file's identity, mirroring the mail
    #: poller's (account, uid, folder): stable, and it is what a human sees.
    file_key: str
    file_name: str
    size_bytes: Optional[int] = None
    #: Content hash, for telling "the same document again" from "a new document
    #: that happens to reuse a filename". Diagnostic only — `file_key` is the
    #: key, so a re-uploaded identical file is still one row.
    content_sha256: Optional[str] = None

    status: str = Field(default=PENDING, index=True)  # see INTAKE_STATUSES
    attempts: int = Field(default=0)
    error: Optional[str] = None

    #: Set when the pass created a draft. Nullable: baseline rows, non-invoices
    #: and failures have none.
    #:
    #: SET NULL, not CASCADE: deleting a wrong draft is a decision, and the fact
    #: that this file was already handled has to survive it. Cascading would
    #: delete the ledger row too, and the next pass would helpfully recreate the
    #: draft somebody had just thrown away.
    incoming_invoice_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("incoming_invoices.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )

    first_seen_at: datetime = Field(default_factory=datetime.utcnow)
    processed_at: Optional[datetime] = None
