"""
IMAP poll + RFC-822 parsing + ingest (Session 7).

Split on purpose:
- parse_rfc822 / compute_thread_root are PURE — unit-tested against raw bytes,
  no server, no DB.
- _fetch_new does the blocking imaplib I/O and runs inside a threadpool.
- ingest_message persists one parsed mail (attachments to disk, CRM auto-link)
  and is what tests drive directly with crafted messages.

Backfill decision (scope-sync 2026-07-23): "nur ab jetzt" — the FIRST poll of a
mailbox stores the current UIDNEXT-1 as baseline and ingests NOTHING; every
later poll fetches only UIDs above the stored high-water mark. State lives in
app_settings as JSON ({"uidvalidity": X, "last_uid": Y}) keyed per
account+folder; a changed UIDVALIDITY invalidates all stored UIDs (RFC 3501),
so we re-baseline instead of importing the whole mailbox as "new".

Dedup is belt-and-braces: ingest checks (account, uid, folder) first, and the
DB UNIQUE constraint backs it up against races.
"""
import asyncio
import email
import email.utils
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import update as sa_update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.app_setting import AppSetting
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.services.attachment_mime import effective_mime
from app.services.mail_accounts import MailAccount, get_mail_accounts
from app.services.mail_transport import (
    MailOutboundDisabled,
    announce_blocked,
    imap_connection,
    mail_outbound_allowed,
)

logger = logging.getLogger(__name__)

INBOX = "INBOX"

#: How far back a machine mailbox (`hidden_in_mail_module`) reads on its FIRST
#: contact (NL-WEB-1). Every other mailbox starts "from now". A week covers the
#: gap between a form going live and its mailbox password being entered.
MACHINE_BACKFILL_DAYS = 7

# The verifying TLS context moved to services/mail_transport.py in A1, together
# with the `imaplib.IMAP4_SSL` call it belonged to. Python 3.11 imaplib/smtplib
# do NOT verify certificates by default (ssl._create_stdlib_context) — verified
# empirically in this container — and that finding now lives in one place
# instead of two, next to the outbound guard that has to hold for both.

# One poll at a time per process: scheduler tick, boot-time initial poll and
# the manual /mail/poll endpoint must not interleave (duplicate baseline
# INSERTs, double-fetch of the same UID window).
_poll_lock = asyncio.Lock()


# ── Pure parsing helpers ─────────────────────────────────────────


@dataclass
class ParsedAttachment:
    filename: str
    mime_type: str
    content_id: Optional[str]
    payload: bytes


@dataclass
class ParsedMail:
    message_id: Optional[str]
    in_reply_to: Optional[str]
    references: Optional[str]  # raw header, space-separated ids
    subject: Optional[str]
    from_addr: str
    from_name: Optional[str]
    to_addrs: list[str] = field(default_factory=list)
    cc_addrs: list[str] = field(default_factory=list)
    body_html: Optional[str] = None
    body_text: Optional[str] = None
    received_at: datetime = field(default_factory=datetime.utcnow)
    attachments: list[ParsedAttachment] = field(default_factory=list)


_MSGID_RE = re.compile(r"<([^<>]+)>")


def normalize_message_id(raw: Optional[str]) -> Optional[str]:
    """'<abc@x>' → 'abc@x'. Message-IDs are compared without their brackets.
    Headers may legally carry noise ('In-Reply-To: Your msg <id>') or several
    ids — the FIRST bracketed token wins; plain strip is the fallback."""
    if not raw:
        return None
    match = _MSGID_RE.search(raw)
    if match:
        cleaned = match.group(1).strip()
    else:
        cleaned = raw.strip().strip("<>").strip()
    return cleaned or None


def _to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _safe_content(part: EmailMessage) -> str:
    """Charset-tolerant text extraction: the stdlib decoder first (handles
    quoted-printable/base64 + declared charset), then a replace-errors fallback
    for mails that lie about their encoding."""
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except (LookupError, UnicodeDecodeError):
            return payload.decode("utf-8", errors="replace")


def _addresses(msg: EmailMessage, header: str) -> list[str]:
    """All addresses from a header, RFC-2047-decoded, brackets stripped."""
    raw_values = [str(v) for v in (msg.get_all(header) or [])]
    return [addr for _name, addr in email.utils.getaddresses(raw_values) if addr]


def _attachment_from_part(part: EmailMessage) -> Optional[ParsedAttachment]:
    """Best-effort attachment extraction from one leaf part. Handles the
    message/rfc822 case (forwarded mails): decode=True yields None there, so
    the embedded message is re-serialized instead of silently dropped."""
    ctype = part.get_content_type()
    filename = part.get_filename()
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    if payload is None and ctype == "message/rfc822":
        embedded = part.get_payload()
        if isinstance(embedded, list) and embedded:
            payload = embedded[0].as_bytes()
            if not filename:
                subject = str(embedded[0].get("Subject", "")).strip() or "forwarded"
                filename = f"{sanitize_filename(subject)[:80]}.eml"
    if not payload:
        # None (undecodable) or empty. A zero-byte part is not a document —
        # measured in FB10 Teil 2: PayGate's payment confirmation ships
        # "payfast-by-network.png" with no content at all, and storing it
        # produced an attachment chip whose download hands back nothing.
        return None
    if not filename:
        if ctype == "text/calendar":
            filename = "invite.ics"
        elif part.get_content_maintype() == "image":
            filename = f"inline.{part.get_content_subtype()}"
        else:
            filename = "attachment"
    return ParsedAttachment(
        filename=filename,
        # The sender's label, unless it is a generic one over a document the
        # scanner reads (NightsBridge sends PDFs as octet-stream).
        mime_type=effective_mime(ctype, filename),
        content_id=normalize_message_id(part.get("Content-ID")),
        payload=bytes(payload),
    )


def is_inline_referenced(content_id: Optional[str], body_html: Optional[str]) -> bool:
    """True when the body embeds this part as a `cid:` image.

    Such a part is stored on purpose — drop it and the HTML keeps a dead cid:
    reference — but it is not an attachment in the sense a person means, and
    counting it as one is actively misleading. The measured case (FB10 Teil 2):
    the operator’s reply to a supplier showed exactly one attachment, his Outlook
    signature logo, which read as "the mail module swallowed my PDF". A
    newsletter in the same mailbox contributed thirteen layout GIFs.

    Being REFERENCED is the whole test. Some clients put a Content-ID on every
    part; one the body never uses is a real attachment and keeps its chip.
    """
    return bool(content_id and body_html and f"cid:{content_id}" in body_html)


def parse_rfc822(raw: bytes) -> ParsedMail:
    msg: EmailMessage = email.message_from_bytes(raw, policy=policy.default)

    from_name, from_addr = email.utils.parseaddr(str(msg.get("From", "")))
    references_raw = str(msg.get("References", "")).strip() or None

    received_at = datetime.utcnow()
    date_header = msg.get("Date")
    if date_header:
        try:
            received_at = _to_naive_utc(email.utils.parsedate_to_datetime(str(date_header)))
        except (TypeError, ValueError):
            pass  # unparseable Date → ingest time is the honest fallback
    # The sender controls Date: clamp future-dated mail (spam trick) so it
    # can't pin itself to the top of the received_at-sorted inbox forever.
    now = datetime.utcnow()
    if received_at > now + timedelta(days=1):
        received_at = now

    body_html: Optional[str] = None
    body_text: Optional[str] = None
    try:
        html_part = msg.get_body(preferencelist=("html",))
        if html_part is not None:
            body_html = _safe_content(html_part)
        text_part = msg.get_body(preferencelist=("plain",))
        if text_part is not None:
            body_text = _safe_content(text_part)
    except Exception:  # a body is nice-to-have; a broken MIME tree must not kill ingest
        logger.warning("Body extraction failed for %r", msg.get("Message-ID"), exc_info=True)

    attachments: list[ParsedAttachment] = []
    try:
        captured: set[int] = set()
        for part in msg.iter_attachments():
            att = _attachment_from_part(part)
            if att:
                attachments.append(att)
                captured.add(id(part))
        # iter_attachments only sees non-body candidates of the OUTER multipart.
        # Sweep the whole tree for parts it structurally misses: inline cid:
        # images (multipart/related nested under alternative — otherwise the
        # stored HTML keeps dead cid: references) and calendar invites
        # (text/calendar sibling inside multipart/alternative).
        for part in msg.walk():
            if id(part) in captured or part.is_multipart():
                continue
            is_inline_image = (
                part.get_content_maintype() == "image" and part.get("Content-ID") is not None
            )
            if not (is_inline_image or part.get_content_type() == "text/calendar"):
                continue
            att = _attachment_from_part(part)
            if att:
                attachments.append(att)
                captured.add(id(part))
    except Exception:
        logger.warning("Attachment extraction failed for %r", msg.get("Message-ID"), exc_info=True)

    if body_html is None and body_text is None and not attachments and not msg.is_multipart():
        # Single-part message no standard shape matched: text-ish content
        # becomes the body; anything else (a bare PDF/image mail) becomes an
        # attachment — get_content() would hand back BYTES for those, which
        # must never land in a text column.
        if msg.get_content_maintype() == "text":
            body_text = _safe_content(msg)
        else:
            att = _attachment_from_part(msg)
            if att:
                attachments.append(att)

    return ParsedMail(
        message_id=normalize_message_id(str(msg.get("Message-ID", "")) or None),
        in_reply_to=normalize_message_id(str(msg.get("In-Reply-To", "")) or None),
        references=references_raw,
        subject=str(msg.get("Subject", "")).strip() or None,
        from_addr=from_addr or "",
        from_name=(from_name or None),
        to_addrs=_addresses(msg, "To"),
        cc_addrs=_addresses(msg, "Cc"),
        body_html=body_html,
        body_text=body_text,
        received_at=received_at,
        attachments=attachments,
    )


def compute_thread_root(
    message_id: Optional[str],
    in_reply_to: Optional[str],
    references: Optional[str],
) -> Optional[str]:
    """Deterministic thread root per RFC 5322 semantics: the FIRST id in
    References is the conversation start; a bare In-Reply-To is the next-best
    guess; a fresh mail roots its own thread."""
    if references:
        ids = [normalize_message_id(r) for r in references.split()]
        ids = [i for i in ids if i]
        if ids:
            return ids[0]
    return in_reply_to or message_id


async def resolve_thread_id(session: AsyncSession, parsed: ParsedMail, account_key: str) -> str:
    """Prefer the stored thread of the direct parent (keeps threads consistent
    even when a client sends odd References); fall back to the computed root."""
    if parsed.in_reply_to:
        parent = (await session.exec(
            select(Mail).where(
                Mail.message_id == parsed.in_reply_to,
                Mail.account_key == account_key,
            )
        )).first()
        if parent:
            return parent.thread_id
    root = compute_thread_root(parsed.message_id, parsed.in_reply_to, parsed.references)
    return root or f"no-id-{datetime.utcnow().timestamp()}"


# ── Attachment persistence ───────────────────────────────────────


_FILENAME_SANITIZER = re.compile(r"[^\w.\- ]", flags=re.UNICODE)


def sanitize_filename(name: str) -> str:
    """Basename only, filesystem-hostile characters stripped, length-capped —
    the original name still shows in the UI via MailAttachment.filename."""
    base = Path(name.replace("\\", "/")).name
    cleaned = _FILENAME_SANITIZER.sub("_", base).strip(" .")
    return (cleaned or "attachment")[:120]


def save_attachments_to_disk(mail_id: int, year: int, attachments: list[ParsedAttachment]) -> list[tuple[ParsedAttachment, str, int]]:
    """Write payloads under {root}/{year}/{mail_id}/ and return
    (attachment, relative_path, size) triples. Collisions get an index prefix."""
    results = []
    target_dir = Path(settings.mail_attachments_dir) / str(year) / str(mail_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    for att in attachments:
        base = sanitize_filename(att.filename)
        safe, counter = base, 0
        while safe.lower() in used:  # loop until free — a fixed prefix could itself collide
            counter += 1
            safe = f"{counter}_{base}"
        used.add(safe.lower())
        (target_dir / safe).write_bytes(att.payload)
        rel_path = f"{year}/{mail_id}/{safe}"
        results.append((att, rel_path, len(att.payload)))
    return results


# ── Ingest (DB) ──────────────────────────────────────────────────


async def ingest_message(
    session: AsyncSession,
    account: MailAccount,
    tenant_id: int,
    folder: str,
    uid: Optional[int],
    raw: bytes,
) -> Optional[Mail]:
    """Persist one raw message. Returns the new Mail, or None if this
    (account, uid, folder) is already ingested. Caller commits."""
    if uid is not None:
        existing = (await session.exec(
            select(Mail.id).where(
                Mail.account_key == account.key,
                Mail.uid == uid,
                Mail.imap_folder == folder,
            )
        )).first()
        if existing:
            return None

    parsed = parse_rfc822(raw)
    thread_id = await resolve_thread_id(session, parsed, account.key)

    mail = Mail(
        tenant_id=tenant_id,
        account_key=account.key,
        # D94: stamped from the account at ingest, exactly like tenant_id above.
        # NULL for a shared company mailbox, the owner for a personal one.
        owner_user_id=account.owner_user_id,
        uid=uid,
        imap_folder=folder,
        message_id=parsed.message_id,
        in_reply_to=parsed.in_reply_to,
        references_header=parsed.references,
        thread_id=thread_id,
        subject=parsed.subject,
        from_addr=parsed.from_addr,
        from_name=parsed.from_name,
        to_addrs=parsed.to_addrs,
        cc_addrs=parsed.cc_addrs,
        body_html=parsed.body_html,
        body_text=parsed.body_text,
        received_at=parsed.received_at,
    )
    session.add(mail)
    await session.flush()  # need mail.id for the attachment folder + CRM links

    if parsed.attachments:
        saved = save_attachments_to_disk(mail.id, parsed.received_at.year, parsed.attachments)
        for att, rel_path, size in saved:
            session.add(MailAttachment(
                mail_id=mail.id,
                file_path=rel_path,
                filename=att.filename,
                mime_type=att.mime_type,
                size_bytes=size,
                content_id=att.content_id,
            ))
        # The count drives the paperclip in the list, so it counts what a person
        # would call an attachment — every part is still stored and downloadable.
        mail.attachment_count = sum(
            1 for att, _, _ in saved
            if not is_inline_referenced(att.content_id, parsed.body_html)
        )
        session.add(mail)

    # CRM auto-link runs on every ingested mail (import here avoids a cycle).
    from app.services import mail_blocks, mail_crm_link
    # Blocked sender (MAIL-BLOCK): stored like any other mail, but in Trash. It
    # still arrives here when the rule at the mail host is missing.
    if folder == INBOX and await mail_blocks.is_blocked(session, account.config_id, mail.from_addr):
        mail.soft_deleted = True
        session.add(mail)
    await mail_crm_link.auto_link(session, mail)
    return mail


# ── Poll state (app_settings) ────────────────────────────────────


def _state_key(account_key: str, folder: str) -> str:
    return f"mail_sync:{account_key}:{folder}"


async def _get_state(session: AsyncSession, account_key: str, folder: str) -> Optional[dict]:
    row = await session.get(AppSetting, _state_key(account_key, folder))
    if row and row.value:
        try:
            return json.loads(row.value)
        except json.JSONDecodeError:
            return None
    return None


async def _set_state(
    session: AsyncSession, account_key: str, folder: str, uidvalidity: int, last_uid: int
) -> None:
    key = _state_key(account_key, folder)
    value = json.dumps({"uidvalidity": uidvalidity, "last_uid": last_uid})
    row = await session.get(AppSetting, key)
    if row:
        row.value = value
        row.updated_at = datetime.utcnow()
        session.add(row)
    else:
        session.add(AppSetting(key=key, value=value))


# ── Blocking IMAP I/O (threadpool) ───────────────────────────────


@dataclass
class FetchResult:
    uidvalidity: int
    #: Set on first contact: store it as the high-water mark. Nothing comes with
    #: it, except for a machine mailbox, whose first contact also brings the
    #: last MACHINE_BACKFILL_DAYS in `messages` (NL-WEB-1).
    baseline_uid: Optional[int] = None
    messages: list[tuple[int, bytes]] = field(default_factory=list)


_IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(when: datetime) -> str:
    """RFC 3501 date ("7-Oct-2026"). Not strftime("%b"): that follows the locale."""
    return f"{when.day}-{_IMAP_MONTHS[when.month - 1]}-{when.year}"


def _fetch_new(account: MailAccount, folder: str, state: Optional[dict]) -> FetchResult:
    """Blocking. Fetch all messages with UID above the stored high-water mark.
    First contact (or UIDVALIDITY change) returns a baseline instead."""
    with imap_connection(account.imap_host, account.imap_port, timeout=30) as client:
        client.login(account.imap_user, account.imap_password)
        typ, _ = client.select(f'"{folder}"', readonly=True)
        if typ != "OK":
            # An unchecked failed SELECT would read UIDVALIDITY as 0 below and
            # silently re-baseline — skipping every mail since the last poll.
            raise RuntimeError(f"IMAP SELECT {folder} failed: {typ}")

        uidvalidity_raw = client.response("UIDVALIDITY")[1]
        uidvalidity = int(uidvalidity_raw[0]) if uidvalidity_raw and uidvalidity_raw[0] else 0
        if uidvalidity == 0:
            # RFC 3501 requires UIDVALIDITY on SELECT; treat a missing value as
            # a server fault rather than baselining against a bogus epoch.
            raise RuntimeError("IMAP server reported no UIDVALIDITY on SELECT")

        last_uid = state.get("last_uid") if state else None
        if state is None or state.get("uidvalidity") != uidvalidity or last_uid is None:
            # "Nur ab jetzt": baseline = UIDNEXT-1 (highest already-assigned UID).
            uidnext_raw = client.response("UIDNEXT")[1]
            if uidnext_raw and uidnext_raw[0]:
                baseline = int(uidnext_raw[0]) - 1
            else:  # server didn't volunteer UIDNEXT on SELECT — ask via STATUS
                typ, data = client.status(f'"{folder}"', "(UIDNEXT)")
                match = re.search(rb"UIDNEXT (\d+)", data[0] or b"")
                baseline = int(match.group(1)) - 1 if match else 0
            if state is not None or not account.hidden_in_mail_module:
                return FetchResult(uidvalidity=uidvalidity, baseline_uid=baseline)
            # NL-WEB-1: a MACHINE mailbox (hidden from the Mail module) reads the
            # last MACHINE_BACKFILL_DAYS on its very first contact. "Nur ab jetzt"
            # protects people from a flooded inbox; nobody reads this one, and
            # what arrived before its password was entered is a sign-up that
            # would otherwise be lost (scope sync 2026-10-14). First contact only
            # — a UIDVALIDITY change re-baselines as before, or every rebuild of
            # the mailbox would read the week twice.
            since = imap_date(datetime.utcnow() - timedelta(days=MACHINE_BACKFILL_DAYS))
            typ, data = client.uid("search", None, f"SINCE {since}")
            if typ != "OK":
                raise RuntimeError(f"IMAP SEARCH failed: {typ}")
            uids = sorted(
                int(u) for u in (data[0].split() if data and data[0] else []) if int(u) <= baseline
            )
            messages, stopped = _fetch_uids(client, uids)
            # Stopped on a server error: the high-water mark goes just below
            # the uid that failed, so the next ordinary poll fetches the rest.
            return FetchResult(
                uidvalidity=uidvalidity,
                baseline_uid=baseline if stopped is None else stopped - 1,
                messages=messages,
            )

        typ, data = client.uid("search", None, f"UID {last_uid + 1}:*")
        if typ != "OK":
            raise RuntimeError(f"IMAP SEARCH failed: {typ}")
        # RFC 3501 quirk: 'n:*' matches the highest-UID message even when its
        # UID < n, so an idle mailbox echoes the newest mail forever — filter.
        uids = sorted(int(u) for u in (data[0].split() if data and data[0] else []) if int(u) > last_uid)
        messages, _stopped = _fetch_uids(client, uids)
        return FetchResult(uidvalidity=uidvalidity, messages=messages)


def _fetch_uids(client, uids: list[int]) -> tuple[list[tuple[int, bytes]], Optional[int]]:
    """Blocking. RFC822 of each uid in order, and the uid the batch STOPPED at
    on a server error (None when it got through)."""
    messages: list[tuple[int, bytes]] = []
    for uid in uids:
        typ, msg_data = client.uid("fetch", str(uid), "(RFC822)")
        if typ != "OK":
            # Transient server error (NO/BAD): STOP the batch. The caller
            # advances the high-water mark only over what we return, so
            # this UID is retried next poll — `continue` would advance
            # past it and lose the mail forever.
            logger.warning("IMAP FETCH uid %s returned %s — stopping batch, retrying next poll", uid, typ)
            return messages, uid
        if not msg_data or msg_data[0] is None:
            continue  # OK + empty data: expunged between SEARCH and FETCH — legitimately gone
        for item in msg_data:  # find the literal among the response parts
            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                messages.append((uid, bytes(item[1])))
                break
        else:
            logger.warning("IMAP FETCH uid %s: no RFC822 literal in response — skipping", uid)
    return messages, None


# ── Orchestration ────────────────────────────────────────────────


async def poll_account(account: MailAccount, session: AsyncSession) -> dict:
    """Poll one account's INBOX into the DB. Returns a summary dict."""
    tenant_id = account.tenant_id
    if tenant_id is None:
        raise RuntimeError(
            f"Mail account '{account.key}' maps to unknown tenant '{account.tenant_name}'"
        )
    state = await _get_state(session, account.key, INBOX)
    # Close the read transaction before the (network-slow) fetch — otherwise a
    # pooled connection idles in-transaction for the whole IMAP round-trip.
    await session.commit()
    result = await run_in_threadpool(_fetch_new, account, INBOX, state)

    if result.baseline_uid is not None:
        if state is not None and state.get("uidvalidity") != result.uidvalidity:
            # UIDVALIDITY epoch change (mailbox rebuilt): stored UIDs belong to
            # the old epoch. NULL them out — recycled UIDs would otherwise
            # collide with history in the dedup check and new mail would be
            # silently dropped until UIDs outgrow the old maximum.
            await session.exec(
                sa_update(Mail)
                .where(
                    Mail.account_key == account.key,  # type: ignore[arg-type]
                    Mail.imap_folder == INBOX,  # type: ignore[arg-type]
                    Mail.uid.isnot(None),  # type: ignore[union-attr]
                )
                .values(uid=None)
            )
            logger.warning(
                "Mail %s: UIDVALIDITY changed (%s → %s) — cleared stored UIDs, re-baselining",
                account.key, state.get("uidvalidity"), result.uidvalidity,
            )
        # A machine mailbox's first contact brings its last week along (NL-WEB-1).
        backfilled = await _ingest_batch(session, account, tenant_id, result.messages)
        await _set_state(session, account.key, INBOX, result.uidvalidity, result.baseline_uid)
        await session.commit()
        if backfilled:
            logger.info("Mail %s: baselined %s at uid %s, read %d message(s) of the last %d days "
                        "(machine mailbox)", account.key, INBOX, result.baseline_uid, backfilled,
                        MACHINE_BACKFILL_DAYS)
        else:
            logger.info("Mail %s: baselined %s at uid %s (no backfill by design)",
                        account.key, INBOX, result.baseline_uid)
        return {"account": account.key, "new": backfilled, "baselined": True}

    highest = max([state["last_uid"], *(uid for uid, _ in result.messages)])
    new_count = await _ingest_batch(session, account, tenant_id, result.messages)

    await _set_state(session, account.key, INBOX, result.uidvalidity, highest)
    await session.commit()
    if new_count:
        logger.info("Mail %s: ingested %d new message(s)", account.key, new_count)
    return {"account": account.key, "new": new_count, "baselined": False}


async def _ingest_batch(
    session: AsyncSession, account: MailAccount, tenant_id: int,
    messages: list[tuple[int, bytes]],
) -> int:
    """Ingest fetched messages one commit each; returns how many were new."""
    new_count = 0
    for uid, raw in messages:
        try:
            mail = await ingest_message(session, account, tenant_id, INBOX, uid, raw)
            # Commit per message: a later failure can't roll back earlier
            # mails, and a failed flush can't poison the session for the
            # rest of the batch (PendingRollbackError on every follow-up).
            await session.commit()
            if mail:
                new_count += 1
        except Exception:
            # One broken message must not wedge the poll forever: roll the
            # session back to clean, log it, advance past it, keep going.
            await session.rollback()
            logger.exception("Mail %s: ingest failed for uid %s", account.key, uid)
    return new_count


async def poll_all_accounts() -> list[dict]:
    """Poll every configured account; one account's failure never blocks the
    others. Own session per run — this is called from the scheduler, the
    boot-time initial poll AND the manual endpoint; the lock serializes them.

    Three gates sit in front of the loop since the incident of 2026-09-10, and
    they are three different questions rather than three versions of one:

    1. **May this stack dial out at all?** (A1) Checked here as well as in the
       connection factory, because the factory can only refuse per connection
       and this is the job that would otherwise make two of them every five
       minutes just to be refused.
    2. **Can the credentials be read?** (A4) An unreadable password disables the
       mailbox permanently instead of being rediscovered on every tick.
    3. **Is this account in a backoff window, and is it still allowed to fail?**
       (A3) `mail_health` counts, decides and switches off.
    """
    from app.core.database import AsyncSessionLocal
    from app.services import mail_health

    if not mail_outbound_allowed():
        announce_blocked("the mail poll was skipped")
        return []

    async with _poll_lock:
        # Accounts are database rows since Session 18, so the list is re-read on
        # every run: a mailbox added, corrected or deactivated in the settings
        # screen takes effect at the next poll without a restart.
        async with AsyncSessionLocal() as session:
            accounts = await get_mail_accounts(session)

        results: list[dict] = []
        for account in accounts:
            if not account.credentials_readable:
                # A4. Not "skip and try again in five minutes": the plaintext is
                # gone, the password has to be re-entered, and a mailbox that
                # cannot be read is not a mailbox that is briefly busy.
                async with AsyncSessionLocal() as session:
                    await mail_health.disable_for_unreadable_credentials(
                        session, account.key
                    )
                results.append(
                    {"account": account.key, "error": "credentials unreadable"}
                )
                continue
            if not account.imap_configured:
                continue
            if account.retry_after and account.retry_after > datetime.utcnow():
                logger.debug(
                    "Mail %s: backing off until %s", account.key, account.retry_after
                )
                continue
            try:
                async with AsyncSessionLocal() as session:
                    results.append(await poll_account(account, session))
                async with AsyncSessionLocal() as session:
                    await mail_health.record_success(session, account.key)
            except MailOutboundDisabled:
                # The factory refused between the gate above and the connection.
                # Not this account's fault and not a strike against it.
                results.append({"account": account.key, "error": "outbound disabled"})
            except Exception as exc:
                logger.exception("Mail poll failed for account %s", account.key)
                async with AsyncSessionLocal() as session:
                    kind = await mail_health.record_failure(session, account.key, exc)
                results.append(
                    {"account": account.key, "error": str(exc), "failure": kind}
                )
        return results


# ── Connection test (Session 18) ─────────────────────────────────


def _test_imap_login(account: MailAccount) -> None:
    """Blocking: connect, authenticate, open INBOX read-only. Raises on failure."""
    with imap_connection(account.imap_host, account.imap_port, timeout=20) as client:
        client.login(account.imap_user, account.imap_password)
        typ, _ = client.select('"INBOX"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"IMAP SELECT INBOX failed: {typ}")


async def test_account_connection(account: MailAccount) -> dict:
    """Check both protocols independently and report each on its own.

    Separately on purpose: the two halves fail for different reasons and at
    different hosts, and "mail is broken" is exactly the message that cost
    Session 7 three attempts. Nothing is sent — SMTP is probed with a login,
    not with a test message to somebody's inbox.
    """
    from app.services import mail_smtp

    result = {"imap_ok": False, "imap_error": None, "smtp_ok": False, "smtp_error": None}
    if not account.credentials_readable:
        message = (
            "Stored credentials cannot be decrypted — the application secret "
            "changed. Re-enter the passwords."
        )
        return {"imap_ok": False, "imap_error": message, "smtp_ok": False, "smtp_error": message}

    if not (account.imap_host and account.imap_user and account.imap_password):
        result["imap_error"] = "IMAP host, user or password missing"
    else:
        try:
            await run_in_threadpool(_test_imap_login, account)
            result["imap_ok"] = True
        except Exception as exc:
            logger.info("Mailbox test failed (IMAP) for %s: %s", account.key, exc)
            result["imap_error"] = str(exc)

    if not (account.smtp_host and account.smtp_user and account.smtp_password):
        result["smtp_error"] = "SMTP host, user or password missing"
    else:
        try:
            await run_in_threadpool(mail_smtp.test_smtp_login, account)
            result["smtp_ok"] = True
        except Exception as exc:
            logger.info("Mailbox test failed (SMTP) for %s: %s", account.key, exc)
            result["smtp_error"] = str(exc)
    return result
