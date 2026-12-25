"""
Outbound mail through a configured mail account (Session 7) — distinct from
services/email.py, which stays the system-notification sender (erp@tenant A).

Every send immediately creates a local Mail record in the "Sent" folder
(uid NULL — it never round-trips through the IMAP poll), so the UI shows the
thread completely without waiting for any server sync. Replies carry proper
In-Reply-To + References built from the parent's stored headers, and stamp the
parent's replied_at.

The signature renders per logged-in user (name, job_title, phone — Session 7
added both fields to users) over the account's branding. Styling is minimal on
purpose; Session 12 owns design.

_deliver is the single blocking SMTP touchpoint — tests monkeypatch it and
assert on the built EmailMessage.
"""
import html as html_lib
import logging
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from typing import Optional

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.mail import Mail
from app.models.tenant import Tenant
from app.services import guest_site
from app.services.guest_site import CompanyContact
from app.models.mail_attachment import MailAttachment
from app.models.user import User
from app.services.mail_accounts import MailAccount
from app.services.mail_imap import (
    ParsedAttachment,
    normalize_message_id,
    save_attachments_to_disk,
)
from app.services.mail_transport import smtp_connection

logger = logging.getLogger(__name__)

# The verifying TLS context and the port-465 split moved into
# services/mail_transport.py in A1, together with the `smtplib` call they
# belonged to. `smtplib` itself is no longer imported here: nothing in this
# module raises or catches an SMTP exception, it only lets them travel.


class MailSentButNotRecorded(RuntimeError):
    """SMTP delivery SUCCEEDED but persisting the local Sent record failed.
    Callers must surface this distinctly from a delivery failure — a blind
    retry would email the recipient twice."""


def render_signature(
    user: User, account: MailAccount, contact: "Optional[CompanyContact]" = None
) -> tuple[str, str]:
    """(html, text) signature — user identity over account branding. Optional
    fields degrade silently instead of leaving 'None' artifacts.

    GS-1: with a company standard number configured (`contact`), it comes
    first as "Main line" and the user's own number follows as "Direct" —
    the operator: the standard number on top, the personal numbers under it. Without
    one, the Session 7 layout stays exactly as it was.
    """
    has_main = contact is not None and bool(contact.phone)
    contact_bits = [account.display_name, account.address]
    if user.phone and not has_main:
        contact_bits.append(user.phone)
    contact_line = " · ".join(contact_bits)

    text_lines = ["--", user.name]
    if user.job_title:
        text_lines.append(user.job_title)
    text_lines.append(contact_line)
    if has_main:
        main = f"Main line: {contact.phone_label}"
        if contact.whatsapp_url:
            main += f" · {contact.whatsapp_url}"
        text_lines.append(main)
        if user.phone:
            text_lines.append(f"Direct: {user.phone}")
    text_sig = "\n".join(text_lines)

    # Escape profile fields — they end up in stored body_html (rendered by
    # Session 8) and in the recipient's mail client.
    html_parts = [f"<strong>{html_lib.escape(user.name)}</strong>"]
    if user.job_title:
        html_parts.append(html_lib.escape(user.job_title))
    html_parts.append(
        f'{html_lib.escape(account.display_name)} · '
        f'<a href="mailto:{account.address}">{account.address}</a>'
        + (f" · {html_lib.escape(user.phone)}" if user.phone and not has_main else "")
    )
    if has_main:
        main_html = html_lib.escape(contact.phone_label)
        if contact.whatsapp_url:
            main_html = f'<a href="{contact.whatsapp_url}">{main_html}</a>'
        html_parts.append(f"Main line: {main_html}")
        if user.phone:
            html_parts.append(f"Direct: {html_lib.escape(user.phone)}")
    html_sig = (
        '<div style="margin-top:24px;padding-top:12px;border-top:1px solid #ddd;'
        'color:#555555;font-size:13px;line-height:1.5">'
        + "<br>".join(html_parts)
        + "</div>"
    )
    return html_sig, text_sig


_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_BREAK_RE = re.compile(r"</(p|div|br|li|h[1-6])>|<br\s*/?>", flags=re.IGNORECASE)
# Content that is invisible in a rendered page must not leak into text/snippets
# (real-world HTML mail carries big <style> blocks — they'd BE the snippet).
_INVISIBLE_BLOCK_RE = re.compile(
    r"<(style|script|head|title)[^>]*>.*?</\1\s*>", flags=re.IGNORECASE | re.DOTALL
)


def parse_address_list(raw: str) -> list[str]:
    """"a@b.com, c@d.com" -> ["a@b.com", "c@d.com"], or 400 on anything else.

    Lives here rather than in the mail router because the invoice send flow
    (the operator’s extra round, 2026-07-29) sends through the same SMTP path from
    another module, and two copies of "what counts as an address" is how one of
    them ends up accepting something the other rejects.
    """
    addrs = [a.strip() for a in raw.split(",") if a.strip()]
    for addr in addrs:
        if "@" not in addr or addr.startswith("@") or addr.endswith("@"):
            raise HTTPException(400, f"Invalid email address: {addr}")
    return addrs


def html_to_text(html: str) -> str:
    """Crude but dependable plain-text alternative for the multipart body and
    for inbox snippets — keeps line structure, drops tags. Not a renderer."""
    text = _INVISIBLE_BLOCK_RE.sub(" ", html)
    text = _BLOCK_BREAK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    # Single proper unescape pass (handles &uuml; etc. too) — chained
    # str.replace would double-unescape &amp;lt; into '<'.
    text = html_lib.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_BLOCKQUOTE_TAG_RE = re.compile(r"(<blockquote\b[^>]*>|</blockquote\s*>)", flags=re.IGNORECASE)
# Private-use characters as line markers: they survive tag stripping and
# unescaping, and no real mail body carries them.
_QUOTE_OPEN, _QUOTE_CLOSE = "", ""


def html_to_quoted_text(html: str) -> str:
    """`html_to_text`, with every line inside a blockquote prefixed by one ">"
    per level: the plain-text part of a reply or forward quotes the way mail
    clients have since RFC 1849. A body without a blockquote comes out exactly
    as `html_to_text` makes it, so mail without a quote is unchanged.
    """
    if not _BLOCKQUOTE_TAG_RE.search(html):
        return html_to_text(html)
    marked = _BLOCKQUOTE_TAG_RE.sub(
        lambda m: f"\n{_QUOTE_CLOSE if m.group(0).startswith('</') else _QUOTE_OPEN}\n",
        html,
    )
    depth = 0
    lines: list[str] = []
    for line in html_to_text(marked).split("\n"):
        stripped = line.strip()
        if stripped == _QUOTE_OPEN:
            depth += 1
            continue
        if stripped == _QUOTE_CLOSE:
            depth = max(depth - 1, 0)
            continue
        if depth == 0:
            lines.append(line)
        elif line:
            lines.append(f"{'>' * depth} {line}")
        else:
            lines.append(">" * depth)
    text = "\n".join(lines)
    # Blank lines the markers left behind, quoted or not, collapse as before.
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(?m)^(>+)\n(?:\1\n)+", r"\1\n", text)
    return text.strip()


# Gmail's own quote style. The composer shows a quote with a bar on the left
# (`.rich-text blockquote` in index.css); without a style of its own, a bare
# <blockquote> is an indented block in one client and nothing at all in the
# next. Only blockquotes without a style get one; a sender's own is left alone.
_BLOCKQUOTE_STYLE = "margin:0 0 0 0.8ex;border-left:3px solid #ccc;padding-left:1ex"
_BARE_BLOCKQUOTE_RE = re.compile(r"<blockquote(?![^>]*\bstyle=)([^>]*)>", flags=re.IGNORECASE)


def style_blockquotes(html: str) -> str:
    return _BARE_BLOCKQUOTE_RE.sub(rf'<blockquote\1 style="{_BLOCKQUOTE_STYLE}">', html)


_REPLY_PREFIX_RE = re.compile(r"^\s*re\s*:", flags=re.IGNORECASE)


def reply_subject(subject: Optional[str]) -> str:
    """"Re: " in front of the original's subject, once. "RE:", "re :" and a
    subject that already is a reply keep the subject as it is, so a long
    conversation never grows "Re: Re: Re:"."""
    subject = (subject or "").strip()
    if _REPLY_PREFIX_RE.match(subject):
        return subject
    return f"Re: {subject}".strip()


def _helo_name(account: MailAccount) -> str:
    """What to announce in EHLO — the sender's own domain.

    Left to smtplib, this is `socket.getfqdn()`, which inside a container has no
    dot in it, so smtplib falls back to the address-literal form and greets the
    mail server as `[172.19.0.3]` — a private Docker address. Spam filters score
    that: a host claiming an RFC-1918 literal is either misconfigured or hiding,
    and neither is a good look on a first contact. Found in the headers of a
    mail GMX quarantined (the operator, 2026-07-29), where cp68 had recorded
    `helo=[172.19.0.3]` verbatim.

    Using the mailbox's own domain keeps the greeting consistent with the
    envelope sender and with SPF/DKIM, and it resolves in DNS — which the
    container's name never will.
    """
    domain = account.address.rsplit("@", 1)[-1].strip()
    return domain or "localhost"


def _deliver(account: MailAccount, msg: EmailMessage) -> None:
    """Blocking SMTP handoff — the ONLY place that talks to the server.

    The connection itself comes from `mail_transport.smtp_connection` since A1:
    the port-465 split, the verifying TLS context and the outbound guard all
    live there, so a second sender cannot inherit two of the three.
    """
    with smtp_connection(
        account.smtp_host, account.smtp_port, timeout=30,
        local_hostname=_helo_name(account),
    ) as server:
        server.login(account.smtp_user, account.smtp_password)
        server.send_message(msg)


def test_smtp_login(account: MailAccount) -> None:
    """Blocking: connect and authenticate only — nothing is sent. Raises on
    failure so the caller can report the server's own words (Session 18).

    ⚠️ This goes through the same guard as a real send, and that is deliberate
    rather than an oversight. A "Test connection" click with a stale password is
    a failed login at the provider like any other, and ten of those an hour is
    exactly what got the line blocked on 2026-09-10. On a non-production stack
    the button now reports why it refused instead of dialling out.
    """
    with smtp_connection(
        account.smtp_host, account.smtp_port, timeout=20,
        local_hostname=_helo_name(account),
    ) as server:
        server.login(account.smtp_user, account.smtp_password)


async def send_mail(
    session: AsyncSession,
    account: MailAccount,
    user: Optional[User],
    tenant_id: int,
    to_addrs: list[str],
    subject: str,
    body_html: str,
    cc_addrs: Optional[list[str]] = None,
    reply_to_mail: Optional[Mail] = None,
    attachments: Optional[list[tuple[str, str, bytes]]] = None,  # (filename, mime, payload)
    signature_override: Optional[tuple[str, str]] = None,  # (html, text)
) -> Mail:
    """Send via the account's SMTP and persist the Sent record. Caller commits.
    Raises on SMTP failure — nothing is persisted then (no phantom Sent rows).

    user=None is the system-send path (Session 9 guest automation — a scheduler
    has no logged-in user): it requires signature_override (D33 team signature)
    and leaves sent_by_user_id NULL on the Sent record.
    """
    cc_addrs = cc_addrs or []
    attachments = attachments or []

    if signature_override is not None:
        sig_html, sig_text = signature_override
    elif user is not None:
        tenant = await session.get(Tenant, tenant_id)
        sig_html, sig_text = render_signature(user, account, guest_site.contact_of(tenant))
    else:
        raise ValueError("send_mail without a user requires signature_override")
    full_html = f"{style_blockquotes(body_html)}{sig_html}"
    full_text = f"{html_to_quoted_text(body_html)}\n\n{sig_text}"

    msg = EmailMessage()
    msg["Subject"] = subject
    # formataddr quotes display names that need it (comma, umlauts, …) —
    # an f-string would corrupt the envelope for e.g. 'tenant B, the town'.
    msg["From"] = formataddr((account.display_name, account.address))
    msg["To"] = ", ".join(to_addrs)
    if cc_addrs:
        msg["Cc"] = ", ".join(cc_addrs)
    # MK-3. Set only where the mailbox carries one — an EMPTY `Reply-To` is
    # worse than none, because a client that honours it would reply to nowhere.
    # Today that is `someone@example.com` alone; every other account has
    # NULL here and this line does nothing at all for it.
    #
    # `send_mail` honours it as well as the newsletter's own `build_message`
    # because the value belongs to the MAILBOX, not to what is being sent. One
    # column that meant one thing on the newsletter path and another everywhere
    # else is how two checks with different meanings get built later.
    if account.reply_to:
        msg["Reply-To"] = account.reply_to
    msg["Date"] = format_datetime(datetime.now(timezone.utc))  # RFC 5322 required field
    msgid_domain = account.address.rsplit("@", 1)[1] if "@" in account.address else None
    message_id = make_msgid(domain=msgid_domain)
    msg["Message-ID"] = message_id

    references_header: Optional[str] = None
    if reply_to_mail and reply_to_mail.message_id:
        parent_id = f"<{reply_to_mail.message_id}>"
        msg["In-Reply-To"] = parent_id
        # RFC 5322: child References = parent's References + parent's Message-ID.
        references_header = (
            f"{reply_to_mail.references_header} {parent_id}".strip()
            if reply_to_mail.references_header else parent_id
        )
        msg["References"] = references_header

    msg.set_content(full_text)
    msg.add_alternative(full_html, subtype="html")
    for filename, mime_type, payload in attachments:
        maintype, _, subtype = mime_type.partition("/")
        msg.add_attachment(
            payload, maintype=maintype or "application", subtype=subtype or "octet-stream",
            filename=filename,
        )

    await run_in_threadpool(_deliver, account, msg)

    # Past this point the recipient HAS the mail — any failure below must not
    # look like a delivery failure (a retry would send a duplicate).
    try:
        return await _record_sent(
            session, account, user, tenant_id, to_addrs, cc_addrs, subject,
            full_html, full_text, message_id, references_header, reply_to_mail,
            attachments,
        )
    except Exception as exc:
        raise MailSentButNotRecorded(str(exc)) from exc


async def _record_sent(
    session: AsyncSession,
    account: MailAccount,
    user: Optional[User],
    tenant_id: int,
    to_addrs: list[str],
    cc_addrs: list[str],
    subject: str,
    full_html: str,
    full_text: str,
    message_id: str,
    references_header: Optional[str],
    reply_to_mail: Optional[Mail],
    attachments: list[tuple[str, str, bytes]],
) -> Mail:
    now = datetime.utcnow()
    own_id = normalize_message_id(message_id)
    if reply_to_mail:
        thread_id = reply_to_mail.thread_id
    else:
        thread_id = own_id

    mail = Mail(
        tenant_id=tenant_id,
        account_key=account.key,
        # D94: a Sent record inherits its mailbox's privacy, not its sender's.
        # Mail sent FROM a shared mailbox stays shared even when one person
        # wrote it (that is the shared-inbox promise from D29); mail sent from a
        # personal mailbox stays private.
        owner_user_id=account.owner_user_id,
        uid=None,
        imap_folder="Sent",
        message_id=own_id,
        in_reply_to=reply_to_mail.message_id if reply_to_mail else None,
        references_header=references_header,
        thread_id=thread_id,
        subject=subject,
        from_addr=account.address,
        from_name=account.display_name,
        to_addrs=to_addrs,
        cc_addrs=cc_addrs,
        body_html=full_html,
        body_text=full_text,
        received_at=now,
        read_at=now,  # own mail is never "unread"
        sent_by_user_id=user.id if user else None,  # NULL = system send (automation)
    )
    session.add(mail)
    await session.flush()

    if attachments:
        parsed = [
            ParsedAttachment(filename=fn, mime_type=mt, content_id=None, payload=data)
            for fn, mt, data in attachments
        ]
        saved = save_attachments_to_disk(mail.id, now.year, parsed)
        for att, rel_path, size in saved:
            session.add(MailAttachment(
                mail_id=mail.id, file_path=rel_path, filename=att.filename,
                mime_type=att.mime_type, size_bytes=size, content_id=None,
            ))
        mail.attachment_count = len(saved)
        session.add(mail)

    if reply_to_mail:
        reply_to_mail.replied_at = now
        session.add(reply_to_mail)

    # Link recipients to CRM (exact_to_or_cc) — same matcher as inbound.
    from app.services import mail_crm_link
    await mail_crm_link.auto_link(session, mail)

    logger.info("Mail sent via %s to %s (mail id %s)", account.key, to_addrs, mail.id)
    return mail
