"""
Mail API (Session 7 backend, Session 8 UI, Session 18 multi-mailbox).

Tenant model — CROSS-TENANT since S8/D29 (the operator, 2026-07-24, revising the
S7 class-4 binding): "wir alle drei sind gastgeber über tenant B - deshalb
brauchen wir alle die mailfunktion, egal welche default company." All three
users share every configured COMPANY mailbox regardless of their active
company — same pattern as Rentals (module class 5). mails.tenant_id records
which company's MAILBOX a row belongs to (badge, never a view filter); by-ID
access checks existence only. Read/replied/starred live on the mail row
itself, so one user answering marks it answered for everyone (shared-inbox
semantics, explicitly requested).

Session 18 adds the ONE exception (D94, scope-sync 2026-07-29). A user may
register a personal mailbox (name@company) in their profile, and those mails
are private to them. So visibility is no longer "the company axis alone":

    owner_user_id = me            → my personal mailbox, mine alone
    owner_user_id IS NULL         → a shared company mailbox, subject to the
                                    company axis (tenant_scope)

`_visibility(user, perms)` is that clause and every read route applies it —
list, detail, thread, attachment download, unread count, AI context. Getting
this wrong in one place is the whole risk of the session, which is why it is
one function and not a condition repeated six times.

Send/Reply resolve the outbound account:
- reply → the account the mail arrived on (mail.account_key)
- compose → explicit account_key form field, else the single account the user
  may use, else the shared mailbox of their active company

Compose/Reply are multipart forms (not JSON): the compose UI submits
FormData so attachments ride along without a second upload round-trip.

Account administration lives here too (`/mail/accounts`): company mailboxes are
admin-managed (Company Settings → Integrations), personal ones belong to their
owner (Settings → Profile). Passwords go in encrypted and never come back out.
"""
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.config import settings
from app.core.database import get_session
from app.core.permissions import MODULES
from app.models.company import Company
from app.models.incoming_invoice import IncomingInvoice
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.models.mail_contact_link import MailContactLink
from app.models.mail_account import SCOPE_COMPANY, SCOPE_PERSONAL, SCOPES, MailAccountConfig
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.tenant import Tenant
from app.models.user import User
# The CRM matcher and its shape live with the invoice scan route; "read as
# contact" is the same question asked from the mail side, so it reuses them
# rather than growing a second name-matching implementation. Safe direction:
# incoming_invoices does not import mail.
from app.api.v1.incoming_invoices import ScanContactMatchOut, _suggest_contact
from app.services import kb_export, kb_retrieval, mail_ai, mail_crm_link, mail_smtp
from app.services.ai_provider import TASK_EMBEDDING, resolve, resolve_doc_ai, resolve_mail_ai
from app.services.attachment_mime import effective_mime
from app.services.document_intake import create_draft_from_scan
from app.services.document_scanner import (
    DocumentNotRecognized,
    DocumentScanError,
    DocumentScanNotConfigured,
    scan_invoice_document,
)
from app.core.secrets import encrypt_secret
from app.services.knowledge import knowledge_service
from app.services.mail_accounts import (
    MailAccount,
    generate_key,
    get_account,
    get_company_account_for_tenant,
    get_mail_accounts,
    may_use_account,
    visible_accounts,
)
from app.services.mail_imap import poll_all_accounts, test_account_connection
from app.services import instance_arming, instance_values

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mail", tags=["mail"])

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # 20 MB per file — generous for invoices/photos
MAX_ATTACHMENT_TOTAL_BYTES = 25 * 1024 * 1024  # typical mail-server message cap
MAX_ATTACHMENT_COUNT = 10
SNIPPET_LEN = 160

SENT_NOT_RECORDED_DETAIL = (
    "The mail WAS delivered, but recording it locally failed — do not send "
    "again; check the server logs."
)


# ── Schemas ──────────────────────────────────────────────────────

class AttachmentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    filename: str
    mime_type: str
    size_bytes: int
    content_id: Optional[str]


class AttachmentInvoiceOut(BaseModel):
    """What came of reading an attachment as an invoice (FB5).

    `already_existed` rather than a 409: pressing the button twice is a normal
    thing to do, and the useful answer is the draft's id either way — the
    client opens it instead of showing an error about work that is done.
    """
    model_config = ConfigDict(extra="forbid")
    invoice_id: int
    already_existed: bool
    needs_review: bool
    review_reason: Optional[str]


class AttachmentContactOut(BaseModel):
    """Contact details read off an attachment — SUGGESTIONS, nothing saved.

    Mirrors ScanFieldsOut on the invoice side: every field is optional because
    every field is a guess, and the form the user lands on stays fully editable.
    """
    model_config = ConfigDict(extra="forbid")
    name: Optional[str]
    address: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    #: An organisation's numbers. Empty on a document that names a person, and
    #: the contact form drops them there — a person has no VAT number, and
    #: inventing the column would be modelling the document, not the world
    #: (the same call fill_contact_from_invoice makes).
    vat_number: Optional[str]
    registration_no: Optional[str]
    #: Already in the CRM under this name? Then offer that card instead.
    match: Optional[ScanContactMatchOut]


class ContactLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    person_id: Optional[int]
    person_name: Optional[str] = None
    company_id: Optional[int]
    company_name: Optional[str] = None
    match_type: str


class MailListItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    account_key: str
    imap_folder: str
    subject: Optional[str]
    from_addr: str
    from_name: Optional[str]
    to_addrs: list[str]
    snippet: Optional[str]
    thread_id: str
    received_at: datetime
    read_at: Optional[datetime]
    replied_at: Optional[datetime]
    starred: bool
    attachment_count: int


class MailOut(MailListItem):
    cc_addrs: list[str]
    message_id: Optional[str]
    in_reply_to: Optional[str]
    body_html: Optional[str]
    body_text: Optional[str]
    soft_deleted: bool
    sent_by_user_id: Optional[int]
    attachments: list[AttachmentOut] = []
    contact_links: list[ContactLinkOut] = []


class InboxOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[MailListItem]
    total: int
    unread: int


class MailAccountOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_key: str
    address: str
    display_name: str
    tenant_id: Optional[int]
    #: Internal name ("tenant B" / "tenant A") — the UI keys the company
    #: colour off it, exactly like TenantBadge does.
    tenant_name: Optional[str]
    tenant_display_name: Optional[str]
    scope: str
    owner_user_id: Optional[int] = None
    #: "db" (editable in the settings screens) or "env" (Session 7 fallback,
    #: read-only here — it lives in the deployment's environment).
    source: str
    config_id: Optional[int] = None
    can_receive: bool
    can_send: bool
    #: False when the stored password cannot be decrypted (SECRET_KEY rotated).
    credentials_readable: bool = True


class MailAccountDetailOut(MailAccountOut):
    """Everything the settings form needs — never a password. The booleans say
    whether one is stored; the value itself never leaves the backend."""
    imap_host: str
    imap_port: int
    imap_user: str
    imap_password_set: bool
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password_set: bool
    active: bool
    #: MK-3. Where replies to mail from this mailbox go; None/"" writes no
    #: `Reply-To` header at all. On the DETAIL schema only — it is a setting the
    #: admin form edits, and nothing in the switcher or the composer's sender
    #: picker has a use for it.
    reply_to: Optional[str] = None
    #: MK-2 Teil B. Keep this mailbox out of the Mail module's day-to-day
    #: surface — the switcher and the composer's sender picker. It stays a fully
    #: live account everywhere else; see the model for why `active=False` is the
    #: wrong tool and why blank IMAP is not enough on its own.
    hidden_in_mail_module: bool = False


class MailAccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = SCOPE_COMPANY
    tenant_id: int
    address: str
    display_name: str = ""
    #: "" means no `Reply-To` header. See MailAccountDetailOut.
    reply_to: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    active: bool = True
    hidden_in_mail_module: bool = False


class MailAccountPatch(BaseModel):
    """Everything editable. `key`, `scope`, `tenant_id` and `owner_user_id` are
    absent on purpose: the key is stamped onto every mail row and into the IMAP
    high-water mark, so moving a mailbox to another company or another owner
    would silently re-attribute its history. Delete and re-create instead —
    which forces the consequence to be visible."""
    model_config = ConfigDict(extra="forbid")
    address: Optional[str] = None
    display_name: Optional[str] = None
    #: omitted = keep, "" = clear (no header at all), value = replace.
    reply_to: Optional[str] = None
    imap_host: Optional[str] = None
    imap_port: Optional[int] = None
    imap_user: Optional[str] = None
    imap_password: Optional[str] = None   # omitted = keep, "" = clear
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    active: Optional[bool] = None
    hidden_in_mail_module: Optional[bool] = None


class MailAccountTestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    imap_ok: bool
    imap_error: Optional[str] = None
    smtp_ok: bool
    smtp_error: Optional[str] = None


class MailPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read: Optional[bool] = None
    starred: Optional[bool] = None
    soft_deleted: Optional[bool] = None


class LinkContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: Optional[int] = None
    company_id: Optional[int] = None


# ── AI draft schemas (Session 8, D25-D28) ────────────────────────────────

MAX_AI_KB_PATHS = 10
MAX_AI_SNIPPETS = 10
MAX_AI_REFERENCE_MAILS = 5


class AiSnippetIn(BaseModel):
    """Free-text context pasted by the user (D28) — sent inline, no temp file."""
    model_config = ConfigDict(extra="forbid")
    label: str
    text: str
    is_style_sample: bool = False


class AiMailRefIn(BaseModel):
    """Another mail from the inbox as reference context (D28)."""
    model_config = ConfigDict(extra="forbid")
    mail_id: int
    is_style_sample: bool = False


class AiDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kb_paths: list[str] = []
    snippets: list[AiSnippetIn] = []
    reference_mails: list[AiMailRefIn] = []
    instructions: Optional[str] = None
    current_draft: Optional[str] = None  # set = refine mode


class AiDraftOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_text: str
    model: str
    #: Context that did not fit the task's input budget (D143). Empty in the
    #: normal case. Surfaced rather than swallowed: the user chose these
    #: attachments, and a draft that quietly ignored one is worse than a draft
    #: that says which one it ignored.
    dropped_context: list[str] = []
    #: Context kept but shortened to the part relevant to this mail (22-C).
    #: Distinct from `dropped_context`: "read in part" and "not read at all"
    #: warrant different reactions from the person about to press send.
    condensed_context: list[str] = []


# ── Helpers ──────────────────────────────────────────────────────

def _snippet(mail: Mail) -> Optional[str]:
    source = mail.body_text or mail.body_html
    if not source:
        return None
    if source is mail.body_html:
        source = mail_smtp.html_to_text(source)
    flat = " ".join(source.split())
    return flat[:SNIPPET_LEN] or None


def _list_item(mail: Mail) -> MailListItem:
    return MailListItem(
        id=mail.id, tenant_id=mail.tenant_id, account_key=mail.account_key,
        imap_folder=mail.imap_folder, subject=mail.subject,
        from_addr=mail.from_addr, from_name=mail.from_name,
        to_addrs=mail.to_addrs or [], snippet=_snippet(mail),
        thread_id=mail.thread_id, received_at=mail.received_at,
        read_at=mail.read_at, replied_at=mail.replied_at,
        starred=mail.starred, attachment_count=mail.attachment_count,
    )


async def _mail_out(session: AsyncSession, mail: Mail) -> MailOut:
    attachments = (await session.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).all()
    links = (await session.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    link_out: list[ContactLinkOut] = []
    for link in links:
        person_name = company_name = None
        if link.person_id:
            person = await session.get(Person, link.person_id)
            person_name = f"{person.first_name} {person.last_name}".strip() if person else None
        if link.company_id:
            company = await session.get(Company, link.company_id)
            company_name = company.name if company else None
        link_out.append(ContactLinkOut(
            id=link.id, person_id=link.person_id, person_name=person_name,
            company_id=link.company_id, company_name=company_name,
            match_type=link.match_type,
        ))
    base = _list_item(mail)
    return MailOut(
        **base.model_dump(),
        cc_addrs=mail.cc_addrs or [],
        message_id=mail.message_id,
        in_reply_to=mail.in_reply_to,
        body_html=mail.body_html,
        body_text=mail.body_text,
        soft_deleted=mail.soft_deleted,
        sent_by_user_id=mail.sent_by_user_id,
        attachments=[AttachmentOut(
            # effective_mime here too: rows stored before 2026-11-11 still carry
            # the sender's octet-stream label, and the scan buttons key on this.
            id=a.id, filename=a.filename, mime_type=effective_mime(a.mime_type, a.filename),
            size_bytes=a.size_bytes, content_id=a.content_id,
        ) for a in attachments],
        contact_links=link_out,
    )


def _not_in_hidden_mailbox():
    """Keep a machine mailbox's mail out of the shared inbox (NL-WEB-1).

    `hidden_in_mail_module` used to hide the MAILBOX (switcher, sender picker)
    but not its MAIL, because no hidden mailbox was ever polled. Since
    `newsletter@` is read for website sign-ups and bounces, its mail would
    otherwise land in everybody's inbox and badge. The marketing screen lists
    what arrived there, and `GET /mail/{id}` still opens any one of them — this
    narrows the LIST only, not visibility, so a link from that screen works.
    """
    hidden = select(MailAccountConfig.key).where(
        MailAccountConfig.hidden_in_mail_module == True  # noqa: E712
    )
    return Mail.account_key.not_in(hidden)  # type: ignore[attr-defined]


def _visibility(user: User, perms: Permissions):
    """The one clause that decides who sees a mail. Applied by EVERY read path.

    Two mailbox kinds, two rules (D94):
      personal — `owner_user_id` names the owner; nobody else, not even an
                 admin, and deliberately without consulting the company axis
                 (it is the user's own address; narrowing their companies must
                 not lock them out of their own mail).
      shared   — `owner_user_id IS NULL`, so the D29 semantics apply unchanged
                 and the company axis from Session 12 does the gating.

    Written as one expression rather than a repeated condition because the
    failure mode of forgetting it on a single route is another user's private
    mail in the response.
    """
    return (Mail.owner_user_id == user.id) | (
        Mail.owner_user_id.is_(None) & tenant_scope(Mail, perms)  # type: ignore[union-attr]
    )


def _may_see(mail: Mail, user: User, perms: Permissions) -> bool:
    """Row-level twin of `_visibility` for by-ID access."""
    if mail.owner_user_id is not None:
        return mail.owner_user_id == user.id
    return mail.tenant_id in perms.tenant_ids


async def _get_mail(
    session: AsyncSession, mail_id: int, user: User, perms: Permissions
) -> Mail:
    """By-ID access: existence only as far as the ACTIVE tenant goes — the module
    is cross-tenant (D29). Session 12 adds the rights axis (a mailbox of a
    company the caller does not hold reads as "not found"), Session 18 the
    personal-mailbox axis (someone else's private mail reads the same way).
    404, not 403, so neither is an existence oracle."""
    mail = await session.get(Mail, mail_id)
    if mail is None:
        raise HTTPException(404, "Mail not found")
    if not _may_see(mail, user, perms):
        raise HTTPException(404, "Mail not found")
    return mail


#: Shared with the invoice send flow — see mail_smtp.parse_address_list.
_parse_addr_list = mail_smtp.parse_address_list


async def _read_uploads(files: list[UploadFile]) -> list[tuple[str, str, bytes]]:
    if len(files) > MAX_ATTACHMENT_COUNT:
        raise HTTPException(400, f"Too many attachments (max {MAX_ATTACHMENT_COUNT})")
    out: list[tuple[str, str, bytes]] = []
    total = 0
    for f in files:
        data = await f.read()
        if not data:
            continue
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise HTTPException(400, f"Attachment '{f.filename}' exceeds 20 MB")
        total += len(data)
        if total > MAX_ATTACHMENT_TOTAL_BYTES:
            raise HTTPException(400, "Attachments exceed 25 MB in total")
        out.append((f.filename or "attachment", f.content_type or "application/octet-stream", data))
    return out


# ── Routes (static paths BEFORE /mail/{mail_id}) ─────────────────

@router.get("/inbox", response_model=InboxOut)
async def inbox(
    read: Optional[bool] = Query(default=None),
    starred: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None),
    folder: str = Query(default="INBOX"),
    deleted: bool = Query(default=False),
    account_key: Optional[str] = Query(default=None),
    contact_person_id: Optional[int] = Query(default=None),
    contact_company_id: Optional[int] = Query(default=None),
    sort: str = Query(
        default="newest",
        pattern="^(newest|oldest|sender|size)$",
        description="newest (default) | oldest | sender | size (of attachments)",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    # No ACTIVE-tenant filter (D29): the inbox is shared working ground for all
    # three users. tenant_id stays on each row as the mailbox's badge. Which
    # mailboxes a user may read at all is the rights axis (Session 12) plus, for
    # personal mailboxes, ownership (Session 18 / D94) — both in _visibility.
    # `deleted=true` is the trash view (the operator’s hands-on, 2026-07-29). Deleting
    # a mail from a SHARED mailbox hides it for all three users — that follows
    # from read/replied/starred living on the mail row too — but until now there
    # was no way back: nothing listed soft-deleted mail, so one person's tidying
    # silently removed a mail from two other inboxes with no undo. The flag was
    # always reversible; only the view was missing.
    filters = [
        _visibility(user, perms),
        Mail.soft_deleted == deleted,
    ]
    # Trash spans both folders: a deleted mail is looked for by what it was,
    # not by where it sat.
    if not deleted:
        filters.append(Mail.imap_folder == folder)
    if account_key:
        # D97: the mailbox switcher. An unknown or forbidden key is not an
        # error — the visibility clause above already makes it return nothing,
        # so a guessed key is indistinguishable from an empty mailbox.
        filters.append(Mail.account_key == account_key)
    else:
        filters.append(_not_in_hidden_mailbox())
    if read is True:
        filters.append(Mail.read_at.isnot(None))  # type: ignore[union-attr]
    elif read is False:
        filters.append(Mail.read_at.is_(None))  # type: ignore[union-attr]
    if starred is not None:
        filters.append(Mail.starred == starred)
    if search:
        pattern = f"%{search}%"
        # The sender too (BOT-1e eval set): "what did <name> write?" found
        # their mails only when the name stood in the body, e.g. a signature.
        filters.append(
            func.coalesce(Mail.subject, "").ilike(pattern)
            | func.coalesce(Mail.body_text, "").ilike(pattern)
            | func.coalesce(Mail.from_name, "").ilike(pattern)
            | func.coalesce(Mail.from_addr, "").ilike(pattern)
        )
    # Contact filter (S8): mails linked to a CRM person/company — auto and
    # manual links alike (the link table is tenant-safe via the mail row).
    if contact_person_id is not None:
        filters.append(Mail.id.in_(  # type: ignore[union-attr]
            select(MailContactLink.mail_id).where(MailContactLink.person_id == contact_person_id)
        ))
    if contact_company_id is not None:
        # FB4 — a company also sees the mail of the PEOPLE who work there.
        #
        # the operator marked this "important", and the reason is what a company page
        # is for: correspondence with a business almost never carries the
        # company's own address. It comes from Elton, or from whoever handles
        # accounts — so the auto-matcher files it on the PERSON, and the company
        # page, the one place you would look before a call, showed nothing.
        #
        # The link is `relationships`, the same table the People card on that
        # page already lists from, so the mail history and the staff list can
        # never disagree about who belongs to the company.
        #
        # Deliberately NOT time-bounded by `start_date`/`end_date`: a mail from
        # someone who has since left the company is still that company's
        # correspondence, and hiding it the day their affiliation ends would
        # make the history silently rewrite itself.
        related_person_ids = select(Relationship.person_id).where(
            Relationship.company_id == contact_company_id
        )
        filters.append(Mail.id.in_(  # type: ignore[union-attr]
            select(MailContactLink.mail_id).where(
                or_(
                    MailContactLink.company_id == contact_company_id,
                    MailContactLink.person_id.in_(related_person_ids),  # type: ignore[union-attr]
                )
            )
        ))

    total = (await session.exec(
        select(func.count()).select_from(Mail).where(*filters)
    )).one()
    # Unread is the nav badge, so it ignores the list's read/search/contact
    # filters — but NOT visibility or the mailbox switcher. Before Session 18
    # this count had no permission filter at all and reported mail from
    # companies the caller could not open; with private mailboxes in the mix
    # that would have leaked the existence of someone else's mail.
    # Always the live INBOX count, never the trash's: the badge means "waiting
    # for you", and mail in the bin is not.
    unread_filters = [
        _visibility(user, perms),
        Mail.imap_folder == ("INBOX" if deleted else folder),
        Mail.soft_deleted == False,  # noqa: E712
        Mail.read_at.is_(None),  # type: ignore[union-attr]
    ]
    if account_key:
        unread_filters.append(Mail.account_key == account_key)
    else:
        unread_filters.append(_not_in_hidden_mailbox())
    unread = (await session.exec(
        select(func.count()).select_from(Mail).where(*unread_filters)
    )).one()
    # Sorting (22-B feedback round). The default is unchanged, so the inbox and
    # every existing caller behave exactly as before; the other three exist for
    # the channel resource picker, where you are hunting for one specific old
    # mail rather than reading the newest.
    #
    # "size" is the summed size of a mail's ATTACHMENTS, not of the message.
    # There is no size column on `mails`, and adding one would mean a migration
    # plus a backfill nobody can compute for already-ingested mail. It is also
    # the more useful number: when you sort by size you are looking for the one
    # with the big document on it.
    if sort == "oldest":
        order = (Mail.received_at.asc(),)  # type: ignore[union-attr]
    elif sort == "sender":
        order = (func.lower(Mail.from_addr).asc(), Mail.received_at.desc())  # type: ignore[union-attr]
    elif sort == "size":
        attachment_bytes = (
            select(func.coalesce(func.sum(MailAttachment.size_bytes), 0))
            .where(MailAttachment.mail_id == Mail.id)
            .correlate(Mail)
            .scalar_subquery()
        )
        order = (attachment_bytes.desc(), Mail.received_at.desc())  # type: ignore[union-attr]
    else:
        order = (Mail.received_at.desc(),)  # type: ignore[union-attr]

    mails = (await session.exec(
        select(Mail).where(*filters).order_by(*order).limit(limit).offset(offset)
    )).all()
    return InboxOut(items=[_list_item(m) for m in mails], total=total, unread=unread)


@router.post(
    "/poll",
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def poll_now(
    user: User = Depends(current_user),
):
    """Manual sync trigger — same code path as the scheduler. Any user: pulling
    the inbox is read-only against the mail server."""
    results = await poll_all_accounts()
    if not results:
        raise HTTPException(
            400,
            "No mailbox configured — add one in Settings → Company → Integrations "
            "(or your own in Settings → Profile).",
        )
    return {"results": results}


# ── Mailbox administration (Session 18) ──────────────────────────
#
# Company mailboxes are the admin's (Company Settings → Integrations); personal
# ones belong to their owner (Settings → Profile). Both live on this router, so
# both inherit the `mail` module gate from router.py — configuring a mailbox is
# a mail-module action, and the admin check below is an ADDITIONAL hurdle on the
# company scope, never a replacement for it.


def _account_out(
    account: MailAccount, tenant_display_name: Optional[str]
) -> MailAccountOut:
    return MailAccountOut(
        account_key=account.key,
        address=account.address,
        display_name=account.display_name,
        tenant_id=account.tenant_id,
        tenant_name=account.tenant_name or None,
        tenant_display_name=tenant_display_name,
        scope=account.scope,
        owner_user_id=account.owner_user_id,
        source=account.source,
        config_id=account.config_id,
        can_receive=account.imap_configured,
        can_send=account.smtp_configured,
        credentials_readable=account.credentials_readable,
    )


def _account_detail_out(
    config: MailAccountConfig, account: Optional[MailAccount], tenant: Optional[Tenant]
) -> MailAccountDetailOut:
    return MailAccountDetailOut(
        account_key=config.key,
        address=config.address,
        display_name=config.display_name,
        tenant_id=config.tenant_id,
        tenant_name=tenant.name if tenant else None,
        tenant_display_name=tenant.display_name if tenant else None,
        scope=config.scope,
        owner_user_id=config.owner_user_id,
        source="db",
        config_id=config.id,
        can_receive=account.imap_configured if account else False,
        can_send=account.smtp_configured if account else False,
        credentials_readable=account.credentials_readable if account else True,
        imap_host=config.imap_host,
        imap_port=config.imap_port,
        imap_user=config.imap_user,
        imap_password_set=bool(config.imap_password_enc),
        smtp_host=config.smtp_host,
        smtp_port=config.smtp_port,
        smtp_user=config.smtp_user,
        smtp_password_set=bool(config.smtp_password_enc),
        active=config.active,
        reply_to=config.reply_to,
        hidden_in_mail_module=config.hidden_in_mail_module,
    )


async def _get_config(
    session: AsyncSession, config_id: int, user: User, perms: Permissions
) -> MailAccountConfig:
    """Load an editable mailbox the caller is allowed to administer.

    Company mailbox → admin, and only for a company they hold. Personal mailbox
    → its owner, nobody else: an admin manages the SHARED mailboxes, which is
    what the operator asked for ("die credentials kriegt er oder sie vom admin"), not
    other people's private credentials.
    """
    config = await session.get(MailAccountConfig, config_id)
    if config is None:
        raise HTTPException(404, "Mailbox not found")
    if config.scope == SCOPE_PERSONAL:
        if config.owner_user_id != user.id:
            raise HTTPException(404, "Mailbox not found")
    else:
        if user.role != "admin":
            raise HTTPException(403, "Admin required to manage company mailboxes")
        assert_tenant_allowed(config.tenant_id, perms)
    return config


@router.get("/accounts", response_model=list[MailAccountOut])
async def list_mail_accounts(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The mailboxes this user may work with — the source for the switcher and
    the sender picker.

    Company mailboxes are listed regardless of the ACTIVE company (D17
    precedent: existence, not content) so the UI can explain an empty inbox
    instead of just showing one (S8 find: the operator on tenant A saw 'No mails here'
    while tenant B held his test mail). Someone else's personal mailbox is not
    listed at all — its existence is not public.

    ⚠️ SINCE MK-2 TEIL B this list also drops mailboxes flagged
    `hidden_in_mail_module`, and the filter belongs HERE rather than in
    `visible_accounts()` — which the newsletter's own sender picker uses, and
    which would therefore hide the mailbox from the one feature it exists for.

    What that flag actually prevents: this endpoint feeds two lists that never
    ask about IMAP. The mailbox switcher (MailList.tsx) maps every account
    unfiltered, and the composer's sender picker (ReplyEditor.tsx) filters on
    `can_send` — which is precisely what a newsletter mailbox has. Without the
    flag, `someone@example.com` would sit in the composer as a selectable
    From: address, and an ordinary reply sent from it is a mis-click nobody
    notices, on the address the whole mailing list's deliverability rests on.

    The settings screen (`/accounts/manage`) deliberately still shows it — that
    is where the flag is set, and a mailbox you cannot find is a mailbox you
    cannot fix.
    """
    tenants = {t.id: t for t in (await session.exec(select(Tenant))).all()}
    # Read off the account since MK-3-FB2. This used to fetch a second set of
    # config rows purely to learn one boolean, which made the registry's claim
    # to be the only place that knows the mailboxes false for exactly that
    # field — and left two queries that had to agree.
    return [
        _account_out(
            account,
            tenants[account.tenant_id].display_name if account.tenant_id in tenants else None,
        )
        for account in await visible_accounts(session, user, perms)
        if not account.hidden_in_mail_module
    ]


@router.get("/accounts/manage", response_model=list[MailAccountDetailOut])
async def list_manageable_accounts(
    scope: str = Query(default=SCOPE_COMPANY),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The settings screens' list: full configuration minus every password."""
    if scope not in SCOPES:
        raise HTTPException(400, f"Unknown scope '{scope}'")
    stmt = select(MailAccountConfig).where(MailAccountConfig.scope == scope)
    if scope == SCOPE_PERSONAL:
        stmt = stmt.where(MailAccountConfig.owner_user_id == user.id)
    else:
        if user.role != "admin":
            raise HTTPException(403, "Admin required to manage company mailboxes")
        stmt = stmt.where(MailAccountConfig.tenant_id.in_(perms.tenant_ids or {-1}))  # type: ignore[union-attr]
    configs = (await session.exec(stmt.order_by(MailAccountConfig.id))).all()  # type: ignore[arg-type]

    tenants = {t.id: t for t in (await session.exec(select(Tenant))).all()}
    live = {a.key: a for a in await get_mail_accounts(session)}
    out = [
        _account_detail_out(c, live.get(c.key), tenants.get(c.tenant_id))
        for c in configs
    ]

    # Mailboxes still coming from .env are listed too, read-only (the operator’s
    # hands-on, 2026-07-29: "das es nur eine source of truth gibt"). Leaving
    # them out was the actual problem — the tenant B mailbox was working and
    # visible in the inbox while this screen showed nothing, so the screen read
    # as the whole truth when it was half of it. Shown here, the second source
    # is visible and the way to fold it in is obvious: create the same mailbox,
    # the row shadows the environment entry, and the .env keys can go.
    if scope == SCOPE_COMPANY:
        claimed = {c.key for c in configs}
        for account in live.values():
            if account.source != "env" or account.key in claimed:
                continue
            if not perms.may_use_tenant(account.tenant_id):
                continue
            out.append(MailAccountDetailOut(
                **_account_out(
                    account,
                    tenants[account.tenant_id].display_name
                    if account.tenant_id in tenants else None,
                ).model_dump(),
                imap_host=account.imap_host, imap_port=account.imap_port,
                imap_user=account.imap_user, imap_password_set=bool(account.imap_password),
                smtp_host=account.smtp_host, smtp_port=account.smtp_port,
                smtp_user=account.smtp_user, smtp_password_set=bool(account.smtp_password),
                active=True,
                # An env mailbox has no row and therefore no flag. False is the
                # honest answer rather than a default: there is nothing here to
                # tick, because there is nothing here to store it on.
                hidden_in_mail_module=False,
            ))
    return out


@router.post("/accounts", response_model=MailAccountDetailOut, status_code=201)
async def create_mail_account(
    payload: MailAccountIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    if payload.scope not in SCOPES:
        raise HTTPException(400, f"Unknown scope '{payload.scope}'")
    if payload.scope == SCOPE_COMPANY and user.role != "admin":
        raise HTTPException(403, "Admin required to manage company mailboxes")
    # Both scopes need the company right: a personal mailbox is name@company and
    # its mails carry that company's badge.
    assert_tenant_allowed(payload.tenant_id, perms)
    tenant = await session.get(Tenant, payload.tenant_id)
    if tenant is None:
        raise HTTPException(404, "Company not found")
    if "@" not in payload.address:
        raise HTTPException(400, "A mailbox needs a valid address")

    owner_user_id = user.id if payload.scope == SCOPE_PERSONAL else None
    key = await generate_key(
        session, scope=payload.scope, tenant=tenant, owner_user_id=owner_user_id,
    )
    config = MailAccountConfig(
        key=key,
        scope=payload.scope,
        tenant_id=payload.tenant_id,
        owner_user_id=owner_user_id,
        address=payload.address.strip(),
        display_name=payload.display_name.strip() or tenant.display_name,
        reply_to=payload.reply_to.strip(),
        imap_host=payload.imap_host.strip(),
        imap_port=payload.imap_port,
        imap_user=payload.imap_user.strip(),
        imap_password_enc=encrypt_secret(payload.imap_password),
        smtp_host=payload.smtp_host.strip(),
        smtp_port=payload.smtp_port,
        smtp_user=payload.smtp_user.strip(),
        smtp_password_enc=encrypt_secret(payload.smtp_password),
        active=payload.active,
        hidden_in_mail_module=payload.hidden_in_mail_module,
    )
    session.add(config)
    await session.commit()
    await session.refresh(config)
    logger.info(
        "Mailbox '%s' (%s, %s) created by user %s", config.key, config.address,
        config.scope, user.id,
    )
    live = await get_account(session, config.key)
    return _account_detail_out(config, live, tenant)


@router.patch("/accounts/{config_id}", response_model=MailAccountDetailOut)
async def update_mail_account(
    config_id: int,
    payload: MailAccountPatch,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    config = await _get_config(session, config_id, user, perms)
    data = payload.model_dump(exclude_unset=True)
    # Passwords: absent = keep what is stored, "" = clear it, value = replace.
    # Without the exclude_unset distinction every save of the form (which cannot
    # prefill a password it never receives) would silently wipe the credential.
    for field in ("imap_password", "smtp_password"):
        if field in data:
            setattr(config, f"{field}_enc", encrypt_secret(data.pop(field) or ""))
    for field, value in data.items():
        setattr(config, field, value.strip() if isinstance(value, str) else value)
    if "@" not in config.address:
        raise HTTPException(400, "A mailbox needs a valid address")
    config.updated_at = datetime.utcnow()
    session.add(config)
    await session.commit()
    await session.refresh(config)
    tenant = await session.get(Tenant, config.tenant_id)
    live = await get_account(session, config.key)
    return _account_detail_out(config, live, tenant)


@router.delete("/accounts/{config_id}", status_code=204)
async def delete_mail_account(
    config_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Remove a mailbox's configuration. Its MAILS stay — they are business
    correspondence, not configuration, and deleting a mailbox by accident must
    not be the same gesture as deleting its history. They keep their
    account_key, so re-creating the mailbox for the same company re-adopts
    them, and a personal mailbox's mails stay private to their owner either
    way (the owner is on the mail row, not looked up through this table)."""
    config = await _get_config(session, config_id, user, perms)
    await session.delete(config)
    await session.commit()
    logger.info("Mailbox '%s' deleted by user %s", config.key, user.id)


@router.post(
    "/accounts/{config_id}/test", response_model=MailAccountTestOut,
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def test_mail_account(
    config_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Log in to IMAP and SMTP and report each separately.

    Worth its own endpoint: mail credentials fail for reasons the app cannot
    guess (Session 7 lost three attempts to a password the server had simply
    never accepted), and a red line on the settings card is a far shorter loop
    than waiting five minutes for a scheduler log.
    """
    config = await _get_config(session, config_id, user, perms)
    account = await get_account(session, config.key)
    if account is None:
        # Deactivated accounts are not in the registry — test them anyway, that
        # is how you check a fix before switching the mailbox back on.
        from app.services.mail_accounts import _from_config  # local: internal detail
        tenant = await session.get(Tenant, config.tenant_id)
        account = _from_config(config, tenant.name if tenant else "")
    return MailAccountTestOut(**await test_account_connection(account))


@router.get("/threads/{thread_id}", response_model=list[MailOut])
async def thread(
    thread_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """All mails of one conversation, oldest first — both folders (INBOX +
    Sent), so the view interleaves their side and ours."""
    mails = (await session.exec(
        select(Mail).where(
            _visibility(user, perms),
            Mail.thread_id == thread_id,
            Mail.soft_deleted == False,  # noqa: E712
        # id as tie-break: two mails of one conversation can carry the same
        # received_at (same-minute reply, or a Sent copy stamped alongside the
        # original), and without a second key their order is whatever the
        # planner returns. A conversation that reshuffles between reloads is a
        # real bug, not just a flaky test.
        ).order_by(Mail.received_at.asc(), Mail.id.asc())  # type: ignore[union-attr]
    )).all()
    if not mails:
        raise HTTPException(404, "Thread not found")
    return [await _mail_out(session, m) for m in mails]


@router.get("/attachments/{attachment_id}/download")
async def download_attachment(
    attachment_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    att = await session.get(MailAttachment, attachment_id)
    if att is None:
        raise HTTPException(404, "Attachment not found")
    # Authorization runs through the parent mail's tenant binding.
    await _get_mail(session, att.mail_id, user, perms)
    path = Path(settings.mail_attachments_dir) / att.file_path
    if not path.is_file():
        logger.error("Attachment %s missing on disk: %s", att.id, path)
        raise HTTPException(410, "Attachment file missing on disk")
    # mime_type comes from the sender — nosniff keeps browsers from second-
    # guessing it into something executable.
    return FileResponse(
        path, media_type=att.mime_type, filename=att.filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/attachments/{attachment_id}/read-as-invoice",
    response_model=AttachmentInvoiceOut,
    status_code=201,
)
async def read_attachment_as_invoice(
    attachment_id: int,
    read_as: Optional[str] = Query(
        default=None,
        description=(
            "Human override (FB10). Unset: classifier decides. 'invoice': waive "
            "the not-an-invoice verdict and file as a quotation. 'payment_slip': "
            "same waiver, filed as a payment slip to record as paid."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Read a supplier invoice out of a mail attachment into a draft.

    The second intake route (the operator, FB5). The first one goes through a watched
    OneDrive folder, and his case against it is that it is "eigentlich
    redundant, wenn wir invoices direkt an die im system gepflegte
    emailadressen bekommen" — the mail already arrived here, already carries
    the company (the mailbox it landed in) and already knows the sender.

    MANUAL, not automatic (his choice in the scope sync). Every scan costs a
    vision call, and an inbox is full of things that look like documents; a
    person pressing the button is also the person who can see it is a bill.

    Two gates, and the second one is the point: the router already requires the
    Mail module, and this creates a FINANCE row, so it requires finance:manage
    as well. Without it, mail access alone would be a side door into the books
    — the shape SEC-A found on the channel assistant (SEC-A-01), and it is
    cheaper to not build than to find later.

    The company comes from the MAIL, never from the letterhead: the mailbox a
    message landed in is a fact, and reading the company off a scanned document
    would be a coin flip on exactly the documents that matter (the folder
    watcher makes the same call for the same reason, D-scope 2026-07-30).
    """
    if not perms.has("finance", "manage"):
        raise HTTPException(403, "Creating an invoice needs write access to Finance")

    att = await session.get(MailAttachment, attachment_id)
    if att is None:
        raise HTTPException(404, "Attachment not found")
    mail = await _get_mail(session, att.mail_id, user, perms)
    # The mail module is cross-tenant (D29), so a caller can legitimately read a
    # message of a company whose BOOKS they may not touch. Finance is
    # tenant-bound; the draft would land in that company either way.
    assert_tenant_allowed(mail.tenant_id, perms)

    if att.incoming_invoice_id is not None:
        existing = await session.get(IncomingInvoice, att.incoming_invoice_id)
        if existing is not None:
            # Not an error: the honest answer is "it is already there", plus
            # where. Re-reading would mint a second draft of one bill, which is
            # the mistake this whole feature exists to avoid.
            return AttachmentInvoiceOut(
                invoice_id=existing.id,
                already_existed=True,
                needs_review=existing.needs_review,
                review_reason=existing.review_reason,
            )
        # The draft was deleted and the FK went to NULL by itself (ON DELETE SET
        # NULL). Reading it again is exactly the repair someone wants here.

    # The human override (FB10). "invoice" files the waived document as a
    # quotation, "payment_slip" as a slip to be recorded as paid; both waive the
    # classifier. Anything else (incl. the default None) leaves it strict.
    override = read_as in ("invoice", "payment_slip")
    document_kind = {
        "invoice": "quotation",
        "payment_slip": "payment_slip",
    }.get(read_as or "", "invoice")

    path = Path(settings.mail_attachments_dir) / att.file_path
    if not path.is_file():
        logger.error("Attachment %s missing on disk: %s", att.id, path)
        raise HTTPException(410, "Attachment file missing on disk")
    data = await run_in_threadpool(path.read_bytes)

    try:
        scanned = await scan_invoice_document(
            data,
            att.filename,
            await resolve_doc_ai(session),
            user_id=user.id,
            allow_non_invoice=override,
        )
    # ⚠️ EVERY FAILURE PATH LOGS (Session RS, C.1). Until now all three raised
    # in silence, while the OneDrive route did it right for the identical error
    # (`incoming_invoices.py` → logger.warning). On 2026-08-12 a 2-page, 75 KB
    # quotation turned "Read as invoice" into a Cloudflare 520 and left NOTHING
    # anywhere: no ai_usage_log row (the request died before call_chat sent
    # HTTP), no application log, nothing to tell the causes apart. Attachment
    # id, filename and size are here so the next one is decidable.
    except DocumentScanNotConfigured as exc:
        logger.warning(
            "Invoice scan not configured for attachment %s (%s, %d bytes): %s",
            att.id, att.filename, len(data), exc,
        )
        raise HTTPException(503, str(exc))
    except DocumentNotRecognized as exc:
        # INFO, not warning: on the strict path this is the EXPECTED answer for
        # anything that is not a bill, and it is the whole reason the override
        # buttons exist (FB10). At warning level it would train the reader to
        # skim past the two levels that do mean something.
        logger.info(
            "Attachment %s (%s, %d bytes) is not an invoice: %s",
            att.id, att.filename, len(data), exc,
        )
        # Machine-readable code so the frontend can unlock the override buttons
        # without matching on the message text or the bare 422 (FB10). detail is
        # an object here, the one place it is not a string — mirrored from the
        # scan route. Reached only on the strict path; an override never raises
        # this.
        raise HTTPException(
            422, detail={"error_code": "not_an_invoice", "message": str(exc)}
        )
    except DocumentScanError as exc:
        logger.warning(
            "Invoice scan failed for attachment %s (%s, %d bytes): %s",
            att.id, att.filename, len(data), exc,
        )
        raise HTTPException(502, f"The document could not be read: {exc}")

    # Who sent it. A CRM link on the mail is a better answer than name
    # similarity on a letterhead, and it is the advantage this route has over
    # the folder: the sender is known before the document is opened. Only an
    # unambiguous single link is used — two links mean the matcher was unsure,
    # and picking one of them would be inventing certainty. The builder still
    # checks it against the letterhead: on a FORWARDED bill the sender is us.
    links = (await session.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    known_person_id = known_company_id = None
    if len(links) == 1:
        known_person_id = links[0].person_id
        known_company_id = links[0].company_id

    invoice = await create_draft_from_scan(
        session,
        tenant_id=mail.tenant_id,
        scanned=scanned,
        external_ref=f"mail:{mail.id}/{att.filename}",
        file_name=att.filename,
        # The message's own date, not today: a bill forwarded a week later is
        # still that week's bill, and this only fills in when the scan could
        # not read a date at all.
        fallback_date=mail.received_at.date(),
        known_person_id=known_person_id,
        known_company_id=known_company_id,
        extra_reasons=[f"read from a mail attachment ({att.filename})"],
        document_kind=document_kind,
        # A person pressed the button — the audit trail should name them, unlike
        # the folder watcher's NULL (FB10).
        created_by_user_id=user.id,
    )
    att.incoming_invoice_id = invoice.id
    session.add(att)
    await session.commit()
    await session.refresh(invoice)

    logger.info(
        "mail attachment %s read into draft incoming invoice %s (tenant %s) by user %s",
        att.id, invoice.id, mail.tenant_id, user.id,
    )
    return AttachmentInvoiceOut(
        invoice_id=invoice.id,
        already_existed=False,
        needs_review=invoice.needs_review,
        review_reason=invoice.review_reason,
    )


@router.post("/attachments/{attachment_id}/read-as-contact", response_model=AttachmentContactOut)
async def read_attachment_as_contact(
    attachment_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Read the contact details off an attachment so a CRM card can be filled.

    the operator’s addition to FB10 Teil 2, and it is cheap for one reason: the vision
    scanner already returns the whole letterhead. Reading a supplier invoice has
    filled `counterparty_address`, `counterparty_vat_number`,
    `counterparty_registration_no`, `counterparty_email` and
    `counterparty_phone` since D171 — a quotation, an order confirmation or a
    business card carry exactly the same block. Nothing new is extracted here;
    what was missing was a route to the CRM instead of to the books.

    CREATES NOTHING, deliberately, and that is the same rule the OneDrive scan
    route states in its own docstring. The person sees every field on the
    contact form and presses Save — a scan that silently minted contact cards
    would put unreviewed OCR into the address book, and the one thing worse than
    retyping an address is a wrong one nobody checked. Session 26 settled the
    principle for the employee file: a scan fills what is empty and OFFERS what
    conflicts.

    Two gates, like the invoice route next door: the router already requires
    Mail, and this reads a document in order to write CRM data, so it requires
    `contacts:manage` on top — mail access alone must not become a side door
    into the address book. `fill_contact_from_invoice` draws the same line.

    An existing card wins over a new one: if the name matches a contact already
    in the CRM the answer says so, with the id, so the screen can offer to open
    that one instead of minting a duplicate.
    """
    if not perms.has("contacts", "manage"):
        raise HTTPException(403, "Creating a contact needs write access to Contacts")

    att = await session.get(MailAttachment, attachment_id)
    if att is None:
        raise HTTPException(404, "Attachment not found")
    mail = await _get_mail(session, att.mail_id, user, perms)

    path = Path(settings.mail_attachments_dir) / att.file_path
    if not path.is_file():
        logger.error("Attachment %s missing on disk: %s", att.id, path)
        raise HTTPException(410, "Attachment file missing on disk")
    data = await run_in_threadpool(path.read_bytes)

    try:
        scanned = await scan_invoice_document(
            data,
            att.filename,
            await resolve_doc_ai(session),
            user_id=user.id,
            # A letterhead, a business card or a signed quotation is not a bill,
            # and here that is irrelevant: we want the address block, not the
            # amounts. Leaving the classifier strict would reject exactly the
            # documents people want to file a contact from.
            allow_non_invoice=True,
        )
    # Same instrumentation as the invoice route above (Session RS, C.1). It is
    # the same attachment and the same scanner — logging one route and not the
    # other produces exactly half a trail, and which half you get depends on
    # which button the user happened to press.
    except DocumentScanNotConfigured as exc:
        logger.warning(
            "Contact scan not configured for attachment %s (%s, %d bytes): %s",
            att.id, att.filename, len(data), exc,
        )
        raise HTTPException(503, str(exc))
    except DocumentScanError as exc:
        logger.warning(
            "Contact scan failed for attachment %s (%s, %d bytes): %s",
            att.id, att.filename, len(data), exc,
        )
        raise HTTPException(502, f"The document could not be read: {exc}")

    if not (scanned.counterparty_name or scanned.counterparty_email or scanned.counterparty_phone):
        raise HTTPException(
            422,
            detail={
                "error_code": "no_contact_details",
                "message": (
                    "No name, email address or phone number could be read from this "
                    "document."
                ),
            },
        )

    match = await _suggest_contact(session, perms, scanned.counterparty_name)
    logger.info(
        "mail attachment %s read for contact details (mail %s) by user %s, match=%s",
        att.id, mail.id, user.id, match.name if match else None,
    )
    return AttachmentContactOut(
        name=scanned.counterparty_name,
        address=scanned.counterparty_address,
        email=scanned.counterparty_email,
        phone=scanned.counterparty_phone,
        vat_number=scanned.counterparty_vat_number,
        registration_no=scanned.counterparty_registration_no,
        match=match,
    )


@router.post(
    "/send", response_model=MailOut, status_code=201,
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def send_new_mail(
    to: str = Form(...),                    # comma-separated
    subject: str = Form(...),
    body_html: str = Form(...),
    cc: str = Form(default=""),
    account_key: str = Form(default=""),    # phase-2 ready; today one account exists
    files: list[UploadFile] = File(default=[]),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    # D29 account resolution, narrowed to what this user may actually use
    # (Session 18): explicit key > their single usable mailbox > the shared
    # mailbox of their active company. Personal mailboxes never win the
    # fallbacks by accident — they only get picked when named explicitly or
    # when they are the caller's only option.
    usable = await visible_accounts(session, user, perms)
    if account_key:
        account = next((a for a in usable if a.key == account_key), None)
        if account is None:
            # Distinguishable from "not configured": the key may well exist,
            # it is just not this user's to send from.
            raise HTTPException(403, "You do not have access to this mailbox")
    elif len(usable) == 1:
        account = usable[0]
    else:
        account = next(
            (a for a in usable
             if a.tenant_id == user.default_tenant_id and not a.is_personal),
            None,
        )
    if account is None or not account.smtp_configured:
        raise HTTPException(400, "No mail account configured")

    to_addrs = _parse_addr_list(to)
    if not to_addrs:
        raise HTTPException(400, "At least one recipient is required")
    cc_addrs = _parse_addr_list(cc) if cc else []
    attachments = await _read_uploads(files)

    # The Sent row carries the MAILBOX's company as its badge, not the user's.
    tenant_id = account.tenant_id or user.default_tenant_id

    try:
        mail = await mail_smtp.send_mail(
            session, account, user, tenant_id,
            to_addrs=to_addrs, subject=subject, body_html=body_html,
            cc_addrs=cc_addrs, attachments=attachments,
        )
    except HTTPException:
        raise
    except mail_smtp.MailSentButNotRecorded:
        logger.exception("Mail sent via %s but persisting the Sent record failed", account.key)
        raise HTTPException(500, SENT_NOT_RECORDED_DETAIL)
    except Exception as exc:
        logger.exception("Mail send failed via %s", account.key)
        raise HTTPException(502, f"Mail delivery failed: {exc}")
    await session.commit()
    await session.refresh(mail)
    return await _mail_out(session, mail)


@router.get("/{mail_id}", response_model=MailOut)
async def mail_detail(
    mail_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    mail = await _get_mail(session, mail_id, user, perms)
    return await _mail_out(session, mail)


@router.patch("/{mail_id}", response_model=MailOut)
async def patch_mail(
    mail_id: int,
    payload: MailPatch,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    mail = await _get_mail(session, mail_id, user, perms)
    if payload.read is True and mail.read_at is None:
        mail.read_at = datetime.utcnow()
    elif payload.read is False:
        mail.read_at = None
    if payload.starred is not None:
        mail.starred = payload.starred
    if payload.soft_deleted is not None:
        # Local flag only (scope-sync): the IMAP original is never touched.
        mail.soft_deleted = payload.soft_deleted
    session.add(mail)
    await session.commit()
    await session.refresh(mail)
    return await _mail_out(session, mail)


@router.post(
    "/{mail_id}/reply", response_model=MailOut, status_code=201,
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def reply_to_mail(
    mail_id: int,
    body_html: str = Form(...),
    cc: str = Form(default=""),  # Session 8: reply-all sends the remaining recipients here
    account_key: str = Form(default=""),
    files: list[UploadFile] = File(default=[]),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    parent = await _get_mail(session, mail_id, user, perms)
    # The reply defaults to the mailbox the mail arrived on, but the sender may
    # override it (the operator’s hands-on, 2026-07-29): "Mail kommt an info@, aber ich
    # möchte mit the operator@ antworten, oder umgekehrt." This revises the original
    # Session 18 rule that a reply is never a choice — with two mailboxes on one
    # desk, which hat you answer in is a real decision and the app should not
    # make it. The conversation stays intact either way: In-Reply-To and
    # References come from the parent, not from the account.
    if account_key:
        account = next(
            (a for a in await visible_accounts(session, user, perms) if a.key == account_key),
            None,
        )
        if account is None:
            raise HTTPException(403, "You do not have access to this mailbox")
    else:
        account = await get_account(session, parent.account_key)
    if account is None or not account.smtp_configured:
        raise HTTPException(400, "Mail account for this mailbox is not configured for sending")
    if not parent.from_addr:
        raise HTTPException(400, "Original mail has no sender address to reply to")

    subject = mail_smtp.reply_subject(parent.subject)
    cc_addrs = _parse_addr_list(cc) if cc else []
    attachments = await _read_uploads(files)

    # The Sent record belongs to the mailbox it LEFT from, not to the one the
    # original arrived in — otherwise answering from a personal mailbox would
    # file the copy in the shared one, where the whole team would read it.
    tenant_id = account.tenant_id or parent.tenant_id
    if not account.is_personal and not perms.may_use_tenant(tenant_id):
        raise HTTPException(403, "You do not have access to this mailbox")

    try:
        mail = await mail_smtp.send_mail(
            session, account, user, tenant_id,
            to_addrs=[parent.from_addr], subject=subject, body_html=body_html,
            cc_addrs=cc_addrs, reply_to_mail=parent, attachments=attachments,
        )
    except HTTPException:
        raise
    except mail_smtp.MailSentButNotRecorded:
        logger.exception("Reply sent via %s but persisting the Sent record failed", account.key)
        raise HTTPException(500, SENT_NOT_RECORDED_DETAIL)
    except Exception as exc:
        logger.exception("Reply failed via %s for mail %s", account.key, parent.id)
        raise HTTPException(502, f"Mail delivery failed: {exc}")
    await session.commit()
    await session.refresh(mail)
    return await _mail_out(session, mail)


def _mail_plain_body(mail: Mail) -> str:
    if mail.body_text:
        return mail.body_text
    if mail.body_html:
        return mail_smtp.html_to_text(mail.body_html)
    return ""


@router.post("/{mail_id}/ai-draft", response_model=AiDraftOut)
async def ai_draft(
    mail_id: int,
    payload: AiDraftIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Generate (or refine) a reply draft via the configured LLM provider.

    Context sources (D28): KB files (whitelist enforced by the knowledge
    service), pasted free-text snippets, and other mails of the same tenant.
    Style-flagged items switch the prompt to tone imitation (D27).
    """
    ai_config = await resolve_mail_ai(session)
    if not ai_config.configured:
        raise HTTPException(
            400,
            "AI drafting is not configured. Add an API key in Settings -> Integrations.",
        )
    if len(payload.kb_paths) > MAX_AI_KB_PATHS:
        raise HTTPException(400, f"Too many KB files (max {MAX_AI_KB_PATHS})")
    if payload.kb_paths and not perms.has("knowledge", "view"):
        # SEC-B-18 (FB6): `kb_paths` folds whole files into the draft the
        # caller reads back — the most direct KB read in the application, and
        # until FB6 it hung on `mail` alone (measured: an account without
        # `knowledge` got 403 on /kb/* and the file CONTENT here). Module 403
        # before the whitelist 400s below, the same order as the direct route;
        # a draft without kb_paths stays a mail-only affair.
        raise HTTPException(403, f"No access to the {MODULES['knowledge']} module")
    if len(payload.snippets) > MAX_AI_SNIPPETS:
        raise HTTPException(400, f"Too many text snippets (max {MAX_AI_SNIPPETS})")
    if len(payload.reference_mails) > MAX_AI_REFERENCE_MAILS:
        raise HTTPException(400, f"Too many reference mails (max {MAX_AI_REFERENCE_MAILS})")

    mail = await _get_mail(session, mail_id, user, perms)
    account = await get_account(session, mail.account_key)
    brand_name = account.display_name if account else "the company"

    context_items: list[mail_ai.ContextItem] = []
    for path in payload.kb_paths:
        try:
            # Blocking disk read — threadpool like api/v1/kb.py (Knowledge round).
            text = await run_in_threadpool(knowledge_service.read_file, path)
        except ValueError:
            raise HTTPException(400, f"KB path outside the public whitelist: {path}")
        except FileNotFoundError:
            raise HTTPException(400, f"KB file not found: {path}")
        context_items.append(mail_ai.ContextItem(label=f"KB: {path}", text=text))
    for snippet in payload.snippets:
        if not snippet.text.strip():
            continue
        context_items.append(mail_ai.ContextItem(
            label=snippet.label or "Pasted text", text=snippet.text,
            is_style_sample=snippet.is_style_sample,
        ))
    for ref in payload.reference_mails:
        # Same tenant binding as every by-ID access — a foreign mail 404s.
        ref_mail = await _get_mail(session, ref.mail_id, user, perms)
        header = f"From: {ref_mail.from_addr} — Subject: {ref_mail.subject or '(no subject)'}"
        context_items.append(mail_ai.ContextItem(
            label=f"Mail: {ref_mail.subject or ref_mail.from_addr}",
            text=f"{header}\n\n{_mail_plain_body(ref_mail)}",
            is_style_sample=ref.is_style_sample,
        ))

    sender = f"{mail.from_name} <{mail.from_addr}>" if mail.from_name else mail.from_addr

    # Session 22-C: the same chunk-and-rank layer the channel assistant uses.
    # An attached KB file that does not fit used to be dropped whole; now it
    # keeps the part that answers THIS mail. Only wired when embeddings are
    # configured — drafting has to keep working on a box with no local model,
    # in which case the behaviour is exactly what it was.
    embed_config = await resolve(session, TASK_EMBEDDING)
    condenser = None
    if embed_config.configured:
        query = f"{mail.subject or ''}\n{_mail_plain_body(mail)}\n{payload.instructions or ''}"

        async def condenser(text: str, budget_chars: int, label: str):  # noqa: F811
            return await kb_retrieval.condense_to_budget(
                text, query, budget_chars, embed_config, title=label, user_id=user.id
            )

    try:
        draft = await mail_ai.generate_draft(
            brand_name=brand_name,
            original_from=sender,
            original_subject=mail.subject or "(no subject)",
            original_body=_mail_plain_body(mail),
            context_items=context_items,
            config=ai_config,
            instructions=payload.instructions,
            current_draft=payload.current_draft,
            user_id=user.id,
            condenser=condenser,
            business_about=await instance_values.get(session, instance_values.AI_BUSINESS_ABOUT),
        )
    except mail_ai.MailAiNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except mail_ai.MailAiProviderError as exc:
        logger.warning("AI draft failed for mail %s: %s", mail.id, exc)
        raise HTTPException(502, str(exc))
    return AiDraftOut(
        draft_text=draft.text,
        model=ai_config.model,
        dropped_context=list(draft.dropped_context_labels),
        condensed_context=list(draft.condensed_context_labels),
    )


@router.post("/{mail_id}/link-contact", response_model=MailOut)
async def link_contact(
    mail_id: int,
    payload: LinkContactIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    mail = await _get_mail(session, mail_id, user, perms)
    if bool(payload.person_id) == bool(payload.company_id):
        raise HTTPException(400, "Provide exactly one of person_id or company_id")
    if payload.person_id:
        person = await session.get(Person, payload.person_id)
        if person is None or person.is_archived:
            raise HTTPException(404, "Person not found")
    if payload.company_id:
        company = await session.get(Company, payload.company_id)
        if company is None or company.status != "active":
            raise HTTPException(404, "Company not found")
    await mail_crm_link.create_manual_link(
        session, mail, person_id=payload.person_id, company_id=payload.company_id,
    )
    await session.commit()
    # D101: the contact's KB file carries its mail history, so it changes here
    # too. Mails from PERSONAL mailboxes are dropped inside the export (D94).
    if payload.person_id:
        await kb_export.export_contact_safe(session, "person", payload.person_id)
    else:
        await kb_export.export_contact_safe(session, "company", payload.company_id)
    return await _mail_out(session, mail)


@router.delete("/{mail_id}/contact-links/{link_id}", response_model=MailOut)
async def unlink_contact(
    mail_id: int,
    link_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Detach a CRM link (D95). Auto-matching is deliberately generous — the
    domain fallback attaches a whole company off one address — so without this
    every wrong guess was permanent. Removes the link only; the mail and the
    contact are untouched.

    Note the auto-matcher will NOT resurrect it: it runs once at ingest, never
    over existing mail.
    """
    mail = await _get_mail(session, mail_id, user, perms)
    link = await session.get(MailContactLink, link_id)
    if link is None or link.mail_id != mail.id:
        raise HTTPException(404, "Link not found")
    person_id, company_id = link.person_id, link.company_id
    await session.delete(link)
    await session.commit()
    if person_id:
        await kb_export.export_contact_safe(session, "person", person_id)
    elif company_id:
        await kb_export.export_contact_safe(session, "company", company_id)
    return await _mail_out(session, mail)
