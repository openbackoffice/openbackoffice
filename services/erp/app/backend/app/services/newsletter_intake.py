"""Newsletter sign-ups from the guest website, and bounces, read from mail (NL-WEB-1).

The pipeline, no timer of its own (it rides the ten-minute needs-you tick):

    mail poll (5 min) ─▶ mails ─▶ ingest_pending ─┬─ sign-up  ─▶ subscriber on 'magazine' (guest site)
                                                  │             or 'default' + welcome (company site)
                                                  ├─ bounce   ─▶ needs-you case
                                                  └─ other    ─▶ listed, nothing else

WHICH MAILS. A sign-up is a mail from the website's sender (the instance value
`indemnity_sender`, which names the website's From address for every form)
whose subject starts "[…] Newsletter". Any mailbox — the contract says
`newsletter@`, but the first two real ones arrived in `info@` on 2026-10-14
because the form still pointed there, and an address does not stop being a
sign-up for having been delivered to the wrong box. Bounces and "other" are
read ONLY in mailboxes flagged `hidden_in_mail_module`: there a bounce is a
report about our own mailing, while a bounce in `info@` is somebody's ordinary
mail that the team reads in the inbox.

THE MAIL, as W3 builds it (measured on mails 337/338 on the box, 2026-10-14):

  * subject  "[Ecoresort the town] Newsletter – <email>"
  * body     "<p><strong>Newsletter signup</strong> · form version 2026-10-14
             (EN)</p>" and one "<div><strong>Label</strong>: value</div>" per
             field: Name, Email, Language, Consent, Submitted, IP address.
             Labels are English on both language versions.

⚠️ Mails 337/338 carry the TEMPLATE, not the values ("{{ form.value.name|e }}"):
the form was live a few minutes before its Twig variables were. A value that is
still a placeholder counts as absent, and the address is then read from the
subject, where Grav had already filled it in. That is why those two are not
unreadable.

WHAT A SIGN-UP DOES (scope sync 2026-10-14):

  * new address       → subscriber of the mailbox's company, ONLY on the
                        magazine channel (a row on every channel, the others
                        'unsubscribed'), language from the form with source
                        'detected' — the site derives it from the page, it
                        does not ask — consent 'website_signup' at Submitted
  * active subscriber → magazine added, other channels untouched; the language
                        is written only over 'unknown', names only into gaps
  * unsubscribed or   → active again (status_source 'form'), magazine only:
    bounced             a new sign-up is a new consent
  * "(TEST" in name   → nothing (status 'test')
  * no address or no  → 'unreadable', a needs-you case until dismissed
    consent
"""
from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.models.marketing import NewsletterSubscriber, NewsletterSubscription
from app.models.newsletter_intake import NewsletterIntake
from app.services import indemnity, instance_values, newsletter_welcome
from app.services.marketing import (
    DEFAULT_CHANNEL_KEY,
    MAGAZINE_CHANNEL_KEY,
    apply_channel_choice,
    ensure_channels,
    normalize_email,
)

logger = logging.getLogger(__name__)

#: consent_source of a subscriber who came in through this form. Its own value,
#: not 'website_form': that one names the old Brevo form on the company site
#: (three imported rows carry it), and the two must stay distinguishable.
CONSENT_SOURCE = "website_signup"
#: tenant B-WEB-1: consent_source of a sign-up on the COMPANY site (the mail carries
#: a `Site` field). Its own value, the operator 2026-11-09: the two forms have their
#: own wording, and a consent has to say which form it was given on. Neutral by
#: name on purpose (test_instance_neutrality: no installation's name in code);
#: the site itself is kept on the intake row (`newsletter_intake.site`).
SITE_CONSENT_SOURCE = "company_site_signup"

_SIGNUP_SUBJECT = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?Newsletter\b", re.I)
_SUBJECT_EMAIL = re.compile(r"[–—-]\s*([^\s<>]+@[^\s<>]+)\s*$")
_FORM_LINE = re.compile(
    r"Newsletter signup.*?form version\s+(\d{4}-\d{2}-\d{2})\s*(?:\(([A-Za-z]{2})\b[^)]*\))?",
    re.I | re.S,
)
_PLACEHOLDER = re.compile(r"\{\{|\{%")
_EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_LABELS = {
    "name": "name",
    "email": "email",
    "language": "language",
    "consent": "consent",
    "submitted": "submitted",
    "ip address": "ip_address",
    # tenant B-WEB-1: the company site's form adds these two (tenant B-site
    # server/api/newsletter.php). Absent on the guest website's mail.
    "site": "site",
    "language chosen": "language_chosen",
}
_LANGUAGES = ("en", "de")

# ── Bounces ──────────────────────────────────────────────────────

_BOUNCE_SENDERS = ("mailer-daemon", "postmaster", "mail-daemon")
_BOUNCE_SUBJECT = re.compile(
    r"(mail delivery (failed|failure|system)|undeliver|delivery status notification"
    r"|returned mail|delivery (has )?failed|failure notice|could not be delivered"
    r"|nicht zustellbar|unzustellbar)",
    re.I,
)
#: A delivery DELAY report is not a failure: Exim sends one after 24 h and 48 h
#: ("Warning: message … delayed 24 hours", "No action is required on your
#: part"), and the real failure, if it comes, arrives as a mail of its own.
#: Measured on production 2026-10-14 (mails 344/346), the first day the
#: mailbox was read — both had been taken for bounces and would have been two
#: needs-you mails about a mailing still on its way.
_DELAY = re.compile(
    r"\bdelayed\b|has not yet been delivered|no action is required|"
    r"delivery (status notification )?\(delay\)|verz[öo]gert",
    re.I,
)
DELAY_NOTE = "Delay warning, not a failure. A real failure arrives as its own mail."
_FINAL_RECIPIENT =re.compile(r"(?:Final|Original)-Recipient:\s*rfc822;\s*<?([^\s<>;]+@[^\s<>;]+)>?", re.I)
_ANY_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class UnreadableSignup(ValueError):
    """The mail is a sign-up but does not carry what one needs."""


@dataclass
class ParsedSignup:
    email: Optional[str] = None
    name: Optional[str] = None
    language: Optional[str] = None
    consent: bool = False
    submitted_at: Optional[datetime] = None
    form_version: Optional[str] = None
    is_test: bool = False
    #: tenant B-WEB-1. The company site names itself ("Site: <host>"); the guest
    #: website does not. Present → the sign-up is for the company's own list
    #: (channel 'default'), absent → the magazine, exactly as before.
    site: Optional[str] = None
    #: "Language chosen: yes": the person picked the language in a dropdown, so
    #: it is their choice ('manual'), not the site's guess ('detected').
    language_chosen: bool = False

    @property
    def channel_key(self) -> str:
        return DEFAULT_CHANNEL_KEY if self.site else MAGAZINE_CHANNEL_KEY

    @property
    def consent_source(self) -> str:
        return SITE_CONSENT_SOURCE if self.site else CONSENT_SOURCE

    @property
    def language_source(self) -> str:
        return "manual" if self.language_chosen else "detected"


# ── Parsing (pure) ───────────────────────────────────────────────


def is_signup_subject(subject: Optional[str]) -> bool:
    return bool(_SIGNUP_SUBJECT.search(subject or ""))


def _value(fields: dict[str, str], key: str) -> Optional[str]:
    value = (fields.get(key) or "").strip()
    if not value or _PLACEHOLDER.search(value):
        return None
    return value


def parse_signup(subject: str, body_html: str) -> ParsedSignup:
    """Raises UnreadableSignup when there is no address or no consent."""
    fields = indemnity.label_fields(body_html, _LABELS)
    p = ParsedSignup()
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", body_html or ""))
    form = _FORM_LINE.search(text)
    if form:
        p.form_version = form.group(1)

    email = (_value(fields, "email") or "").lower()
    if not _EMAIL.match(email):
        m = _SUBJECT_EMAIL.search(subject or "")
        email = (m.group(1).lower() if m else "").strip(".,;")
    if not _EMAIL.match(email):
        raise UnreadableSignup("No e-mail address in the mail")
    p.email = email

    p.name = _value(fields, "name")
    lang = (_value(fields, "language") or "").lower()
    # Only the FIELD can be a choice; the page language below is a fallback,
    # i.e. a guess, even when the mail says "Language chosen: yes".
    from_field = lang in _LANGUAGES
    if lang not in _LANGUAGES and form and form.group(2):
        lang = form.group(2).lower()
    p.language = lang if lang in _LANGUAGES else None
    consent = _value(fields, "consent")
    p.consent = (consent or "").lower() in ("yes", "ja", "1", "true", "on")
    if not p.consent:
        raise UnreadableSignup("The mail does not say the person agreed")
    p.submitted_at = indemnity.parse_submitted(_value(fields, "submitted"))
    p.is_test = indemnity.is_test_name(p.name)
    site = _value(fields, "site")
    p.site = site.lower()[:120] if site else None
    p.language_chosen = from_field and (
        (_value(fields, "language_chosen") or "").lower() in ("yes", "1", "true")
    )
    return p


def is_bounce(mail: Mail) -> bool:
    local = (mail.from_addr or "").split("@", 1)[0].lower()
    return local in _BOUNCE_SENDERS or bool(_BOUNCE_SUBJECT.search(mail.subject or ""))


def is_delay_warning(subject: Optional[str], body: str) -> bool:
    """A daemon mail that says "still trying", not "gave up"."""
    if _DELAY.search(subject or ""):
        return True
    return bool(_DELAY.search(body or "")) and "permanent error" not in (body or "").lower()


def bounce_candidates(body: str, own: set[str]) -> list[str]:
    """Addresses the report names, most specific first: the DSN's
    Final-Recipient, then every other address in the text. Our own mailboxes
    and the daemons are never the failed recipient."""
    seen: list[str] = []
    for addr in _FINAL_RECIPIENT.findall(body) + _ANY_EMAIL.findall(body):
        addr = addr.strip(".,;").lower()
        if addr in own or addr.split("@", 1)[0] in _BOUNCE_SENDERS or addr in seen:
            continue
        seen.append(addr)
    return seen


# ── Applying a sign-up ───────────────────────────────────────────


async def _apply_signup(
    session: AsyncSession, row: NewsletterIntake, p: ParsedSignup, submitted: datetime
) -> None:
    """Apply one readable sign-up. The channel follows the form (tenant B-WEB-1):
    the company site's mail carries `Site` and lands on 'default', the guest
    website's does not and lands on 'magazine'. Everything else is one rule."""
    tenant_id = row.tenant_id
    email = normalize_email(p.email or "")
    channels = await ensure_channels(session, tenant_id)
    target = next(c for c in channels if c.key == p.channel_key)
    now = datetime.utcnow()
    first, last = split_name(p.name)

    sub = (await session.exec(
        select(NewsletterSubscriber).where(
            NewsletterSubscriber.tenant_id == tenant_id,
            NewsletterSubscriber.email == email,
        )
    )).first()

    if sub is None:
        sub = NewsletterSubscriber(
            tenant_id=tenant_id,
            email=email,
            first_name=first,
            last_name=last,
            language=p.language or "both",
            language_source=p.language_source if p.language else "unknown",
            status="active",
            consent_source=p.consent_source,
            consent_at=submitted,
        )
        session.add(sub)
        await session.flush()
        await apply_channel_choice(sub, {target.id}, channels, session)
        row.outcome = "created"
    else:
        changed = False
        if first and not sub.first_name:
            sub.first_name, changed = first, True
        if last and not sub.last_name:
            sub.last_name, changed = last, True
        # A guessed language fills only a gap. A CHOSEN one (tenant B-WEB-1,
        # "Language chosen: yes") is the person's own latest word and wins over
        # whatever stood there, a guess, an import or an earlier choice.
        if p.language and (
            sub.language_source == "unknown"
            or (p.language_chosen and (
                sub.language != p.language or sub.language_source != "manual"
            ))
        ):
            sub.language, sub.language_source, changed = p.language, p.language_source, True
        if sub.status != "active":
            sub.status, sub.status_source, sub.status_at = "active", "form", now
            sub.consent_source, sub.consent_at = p.consent_source, submitted
            await apply_channel_choice(sub, {target.id}, channels, session)
            row.outcome = "reactivated"
        else:
            on = {
                r.channel_id for r in (await session.exec(
                    select(NewsletterSubscription).where(
                        NewsletterSubscription.subscriber_id == sub.id
                    )
                )).all() if r.status == "subscribed"
            }
            if target.id in on:
                row.outcome = "updated" if changed else "unchanged"
            else:
                await apply_channel_choice(sub, on | {target.id}, channels, session)
                row.outcome = "subscribed"
        # Only a real change moves `updated_at`: "unchanged" restamping it
        # (measured on 337/338, 2026-10-14) would date an edit nobody made.
        if row.outcome != "unchanged":
            sub.updated_at = now
            session.add(sub)
    row.subscriber_id = sub.id
    row.status = "done"
    # tenant B-WEB-1: the welcome mail, queued in THIS transaction (see
    # newsletter_welcome). Only the company site's sign-ups get one.
    if p.site and row.outcome in newsletter_welcome.WELCOMED_OUTCOMES:
        await newsletter_welcome.queue(session, sub)


def split_name(name: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """"Anna de Wet" → ("Anna", "de Wet"), the guest_crm rule; empties are None."""
    if not name:
        return None, None
    parts = name.strip().split(" ", 1)
    first = parts[0] or None
    last = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    return first, last


# ── Ingest ───────────────────────────────────────────────────────

_lock = asyncio.Lock()


async def _hidden_accounts(session: AsyncSession) -> tuple[list[str], set[str]]:
    rows = (await session.exec(select(MailAccountConfig))).all()
    own = {a.address.lower() for a in rows if a.address}
    return [a.key for a in rows if a.hidden_in_mail_module], own


async def _new_mails(session: AsyncSession, sender: str, hidden: list[str]) -> list[Mail]:
    clauses = []
    if sender:
        clauses.append(func.lower(Mail.from_addr) == sender)
    if hidden:
        clauses.append(Mail.account_key.in_(hidden))  # type: ignore[attr-defined]
    if not clauses:
        return []
    seen = select(NewsletterIntake.mail_id).where(NewsletterIntake.mail_id != None)  # noqa: E711
    rows = (await session.exec(
        select(Mail).where(
            or_(*clauses),
            Mail.id.not_in(seen),  # type: ignore[union-attr]
            Mail.imap_folder == "INBOX",
        ).order_by(Mail.received_at, Mail.id)
    )).all()
    out = []
    for m in rows:
        from_website = bool(sender) and (m.from_addr or "").lower() == sender
        if from_website and is_signup_subject(m.subject):
            out.append(m)
        elif m.account_key in hidden and not from_website:
            out.append(m)
    return out


def _body_text(mail: Mail) -> str:
    if mail.body_text:
        return mail.body_text
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", mail.body_html or ""))


async def ingest_mail(
    session: AsyncSession, mail: Mail, *, sender: str, own: set[str]
) -> NewsletterIntake:
    """One mail → one row. Adds to the session; caller commits."""
    row = NewsletterIntake(tenant_id=mail.tenant_id, mail_id=mail.id, kind="other", status="open")
    from_website = bool(sender) and (mail.from_addr or "").lower() == sender
    if from_website and is_signup_subject(mail.subject):
        row.kind = "signup"
        try:
            p = parse_signup(mail.subject or "", mail.body_html or mail.body_text or "")
        except UnreadableSignup as exc:
            row.status, row.error = "unreadable", str(exc)
            m = _SUBJECT_EMAIL.search(mail.subject or "")
            row.email = m.group(1).lower() if m else None
            session.add(row)
            await session.flush()
            return row
        row.email, row.name, row.language = p.email, p.name, p.language
        row.site = p.site
        row.submitted_at = p.submitted_at or mail.received_at
        if p.is_test:
            row.status = "test"
        else:
            await _apply_signup(session, row, p, row.submitted_at)
    elif is_bounce(mail):
        row.kind = "bounce"
        candidates = bounce_candidates(_body_text(mail), own)
        sub = None
        if candidates:
            sub = (await session.exec(
                select(NewsletterSubscriber).where(
                    NewsletterSubscriber.tenant_id == mail.tenant_id,
                    NewsletterSubscriber.email.in_(candidates),  # type: ignore[attr-defined]
                )
            )).first()
        row.email = sub.email if sub else (candidates[0] if candidates else None)
        row.subscriber_id = sub.id if sub else None
        row.submitted_at = mail.received_at
        if is_delay_warning(mail.subject, _body_text(mail)):
            # Recorded, never a case: listed under Recent with the reason.
            row.status, row.error = "dismissed", DELAY_NOTE
            row.dismissed_at = datetime.utcnow()
    else:
        row.submitted_at = mail.received_at
    session.add(row)
    await session.flush()
    return row


async def ingest_pending(session: AsyncSession) -> dict:
    """Read every newsletter mail not read yet. Idempotent; commits."""
    report = {"signup": 0, "bounce": 0, "other": 0, "unreadable": 0}
    async with _lock:
        sender = (await instance_values.get(session, instance_values.INDEMNITY_SENDER)).lower()
        hidden, own = await _hidden_accounts(session)
        for mail in await _new_mails(session, sender, hidden):
            try:
                row = await ingest_mail(session, mail, sender=sender, own=own)
                kind, status = row.kind, row.status
                await session.commit()
                report[kind] += 1
                if status == "unreadable":
                    report["unreadable"] += 1
            except IntegrityError:
                # A concurrent pass read the same mail first (unique mail_id).
                await session.rollback()
            except Exception:
                logger.exception("Newsletter intake: could not read mail %s", mail.id)
                await session.rollback()
    return report


async def open_bounces(session: AsyncSession) -> list[tuple[NewsletterIntake, Optional[NewsletterSubscriber]]]:
    """Bounces still owed a human: not dismissed, and the subscriber they name
    (if any) is still active. Setting that subscriber to 'bounced' or
    'unsubscribed' settles the case without anybody closing it."""
    rows = (await session.exec(
        select(NewsletterIntake, NewsletterSubscriber)
        .join(
            NewsletterSubscriber,
            NewsletterSubscriber.id == NewsletterIntake.subscriber_id,  # type: ignore[arg-type]
            isouter=True,
        )
        .where(NewsletterIntake.kind == "bounce", NewsletterIntake.status == "open")
        .order_by(NewsletterIntake.id)
    )).all()
    return [(r, s) for r, s in rows if s is None or s.status == "active"]


async def open_unreadable(session: AsyncSession) -> list[NewsletterIntake]:
    return list((await session.exec(
        select(NewsletterIntake)
        .where(NewsletterIntake.kind == "signup", NewsletterIntake.status == "unreadable")
        .order_by(NewsletterIntake.id)
    )).all())
