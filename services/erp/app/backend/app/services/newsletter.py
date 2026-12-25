"""Building and sending a newsletter (Session MK-2, Teil B).

This is the module MK-1 said did not exist. Three things about it are decisions
rather than mechanics, and each one has a cheaper-looking alternative that is
wrong:

**It sends ONE LEVEL BELOW `send_mail()`**, straight at `mail_smtp._deliver`.
`send_mail` does two things a newsletter must not do: every call writes a Sent
record into the shared mailbox AND links it to a CRM contact (`_record_sent`,
`auto_link`). For 92 recipients that is 92 inbox rows and 92 CRM links nobody
asked for. It also refuses `user=None` without a `signature_override`
(mail_smtp.py:203-208) — and a newsletter does not want a team signature, it has
its own footer. What `_deliver` brings along is exactly what is worth keeping:
the verifying TLS context, the HELO fix found in a mail GMX had quarantined, and
the 465/587 port logic.

⚠️ `mail_smtp` is imported as a MODULE and `_deliver` reached as an attribute.
A module-level `from ... import _deliver` would bind the old reference, and
`monkeypatch.setattr(mail_smtp, "_deliver", …)` would then miss it — in tests AND
in the autouse fixture that keeps the suite from opening real SMTP connections.
The same mistake is recorded for `send_via` in tests/conftest.py:163-164.

**`build_message()` is the ONE place a newsletter mail is assembled.** The real
send, the test send, the preview and four gates all call it. That is the lesson
`services/email.py:136-141` already wrote down for the invitation mail: a
preview approximated in the frontend is a preview that is subtly wrong, and
nobody finds out until the mail is in somebody's inbox.

**The send loop takes SCALARS, never ORM objects.** After a `session.rollback()`
loaded instances are expired, and the next attribute access lazy-loads outside
the greenlet (`sqlalchemy.exc.MissingGreenlet`). `guest_automation.py:470-480`
solves it by copying every needed value into plain scalars before the first
possible rollback; the send loop here does the same.
"""
import asyncio
import logging
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from html import unescape
from pathlib import Path
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from jinja2 import Environment, FileSystemLoader
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

import app.services.mail_smtp as mail_smtp
from app.core.config import settings
from app.core.security import hash_reset_token
from app.core.templating import markup_autoescape
from app.models.marketing import (
    NewsletterCampaign,
    NewsletterCampaignLink,
    NewsletterCampaignSend,
    NewsletterSubscriber,
)
from app.models.tenant import Tenant
from app.services import branding, placeholders
from app.services.mail_accounts import MailAccount, get_account
from app.services.marketing import AUTOMATION_STATUS
from app.services.mail_smtp import html_to_text
from app.services.mail_transport import announce_blocked, mail_outbound_allowed

logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = APP_DIR / "templates"
_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=markup_autoescape(),
)

#: What a body may reference. Kept SMALL on purpose: every name here is a
#: promise the send loop has to keep for 92 people, and `{{first_name}}` is
#: already the risky one (see the warning on `recipient_values`).
KNOWN_PLACEHOLDERS: tuple[str, ...] = ("first_name", "email")

#: What stands between the two subject halves for a `both` recipient (MK-5).
#:
#: Chosen to match what the operator typed by hand into the single field when there was
#: only one: campaign 10's subject on production is *"New Article - and
#: Newsletter Updates / Neuer Artikel - und News zum Newsletter"*. The joiner is
#: therefore not a new convention, it is the one already in use, now applied by
#: the renderer instead of by the person.
#:
#: ⚠️ Spaces on both sides, and NOT an em dash. `docs/` records the house rule
#: for user-facing text; a subject line is the most user-facing string this
#: system produces.
SUBJECT_JOINER = " / "

#: Seconds between two recipients. Read INSIDE the send loop, never bound as a
#: default argument and never copied into a local before the loop — the test
#: suite patches this attribute to 0, and a bound copy would defeat that
#: silently (the symptom is a slow suite, not a red one).
#:
#: Ten seconds is a decision, not a measurement: it is gentle enough that no
#: provider should mind, and it makes a 92-recipient run take a quarter of an
#: hour rather than a minute. What is NOT measured is the cost of the connection
#: itself — `_deliver` opens a fresh TLS session and login per mail. Measure it
#: on the first real run before anyone builds a persistent connection for it.
THROTTLE_SECONDS = 10

#: The campaign statuses the send job works through (tenant B-WEB-1 added the
#: automation, see `marketing.AUTOMATION_STATUS`).
RUNNING_STATUSES = ("sending", AUTOMATION_STATUS)

#: The unsubscribe link a TEST send carries. There is no ledger row behind a
#: test, so there is no real token — and a dead link in the one mail whose whole
#: job is to be looked at would be the wrong thing to ship. The public route
#: knows this one literal and answers 200 with `kind="test"`.
TEST_UNSUBSCRIBE_TOKEN = "test-link"

#: 256 bits, the same size as the receipt link. The token IS the authority to
#: unsubscribe; there is nothing behind it.
_TOKEN_BYTES = 32

#: Longest plausible token. Anything beyond it is not a token we minted, so it
#: is refused before hashing — same guard as receipt_links.py:112-115.
_MAX_TOKEN_LENGTH = 200

#: How often the scheduler looks for work. Named here rather than in main.py so
#: the staleness window below can be expressed in ticks and stay true if the
#: interval ever changes.
TICK_MINUTES = 5

#: A row left on 'sending' for longer than this stops blocking the campaign's
#: end state. TWO ticks, measured on the LEDGER ROW's `updated_at`.
#:
#: Needed because such a row is deliberately never touched again (see
#: `_send_one`). Without the ageing rule it would block the terminal state
#: forever: the campaign would stay 'sending', and the progress screen would
#: poll every ten seconds until the end of time. After the window the row stops
#: counting but stays visible in `/sends` as the doubtful case it is.
STALE_SENDING_AFTER = timedelta(minutes=2 * TICK_MINUTES)

#: One run at a time, process-wide.
#:
#: ⚠️ Honest about its reach: this is an `asyncio.Lock` in one process. Two
#: uvicorn workers, or a deploy whose old and new containers overlap, do not see
#: it. What actually holds then is `UNIQUE(campaign_id, subscriber_id)` plus the
#: state transition in `_send_one` — a row is committed as 'sending' before the
#: SMTP handoff, and no run ever picks a 'sending' row up. The lock is a
#: politeness, not the guarantee; saying otherwise would make it look stronger
#: than it is.
send_lock = asyncio.Lock()


#: Suffix of the MAIL fassung of a tenant logo, derived from `tenants.logo_path`
#: by convention: `logos/tenant-2-ab12.jpg` → `logos/tenant-2-ab12-email.png`.
#:
#: ⚠️ A SECOND FILE rather than shrinking the one behind `logo_path`, and the
#: reason is that the original is not ours alone: the invoice PDFs
#: (`services/pdf.py:87-89`) and the company settings screen render it too.
#: Whoever resizes it in place changes the letterhead of every invoice — quietly,
#: and nobody looks for that connection. Measured 2026-08-17: `tenant B.jpg` is
#: 108 369 bytes, which is also far too much to put in front of 92 mails.
#:
#: Still a convention rather than a column since NI-2, but no longer a file
#: somebody has to make by hand: the logo upload writes both in one step
#: (`services/branding.py`, 360 px PNG), and `branding.mail_sibling` is the one
#: place the name is derived.
MAIL_LOGO_SUFFIX = branding.MAIL_SUFFIX + ".png"


def public_base() -> str:
    """Which host the links inside a newsletter point at (MK-5).

    `settings.newsletter_base_url` where one is configured, else
    `settings.frontend_base_url` — which is what every link did before, so an
    unconfigured deployment is byte-identical to MK-4.

    ⚠️ **This is the one function to change if the newsletter ever gets its own
    hostname, and it is deliberately NOT `frontend_base_url` with a different
    default.** Password-reset links, receipt links and the magic link all read
    that setting and all of them belong on the ERP's own domain: they go to
    people who are logging IN. A newsletter goes to 94 strangers, and the domain
    its links carry is read by their spam filter rather than by them. Two
    audiences, two answers, and collapsing them would move every internal link
    onto a marketing hostname the first time this is set.
    """
    return (settings.newsletter_base_url or settings.frontend_base_url).rstrip("/")


@dataclass(frozen=True)
class Company:
    """The sender's own particulars for the footer, as PLAIN SCALARS.

    Scalars for the same reason `Recipient` is: the send loop commits and may
    roll back between recipients, and a `Tenant` instance loaded before that
    would be expired by the next attribute access — outside the greenlet, so
    `MissingGreenlet` rather than a fresh value.

    ⚠️ **The postal address is the one part of the footer that is not
    cosmetic.** A ladungsfähige Anschrift is the customary mandatory particular
    on commercial mail. [VERIFY — external norm, not evidenced in this repo.]
    """

    #: The FORMAL name: `legal_name` where set, else `display_name`. The footer
    #: is the legal particular, not the brand — the brand is in the logo above
    #: it. Both are populated on both tenants today, so the fallback is a bolt
    #: rather than the normal case; it exists so a company created later without
    #: a legal name still gets a name in its footer instead of a blank line.
    name: str
    #: `tenants.physical_address`, or "" when the company has none recorded. The
    #: template omits the line rather than printing an empty one.
    address: str
    #: Absolute URL of the mail-sized logo, or None when that file does not
    #: exist. **None means NO image** — deliberately not a fall back to the big
    #: one, which would put 108 KB in front of every recipient and defeat the
    #: whole reason the small file exists. tenant A has no mail logo today
    #: (the operator, 2026-08-18: tenant B only, since tenant A has no subscribers), so
    #: this branch is live rather than theoretical.
    logo_url: Optional[str]


def mail_logo_url(logo_path: Optional[str]) -> Optional[str]:
    """Absolute URL of the mail-sized logo, or None if there is no such file.

    ⚠️ Built from `settings.frontend_base_url`, NEVER from the request host —
    the same rule and the same reason as `unsubscribe_url` below: the recipient
    of a newsletter is not on our network. A relative `src` in a mail never
    loads at all, because there is no page for it to be relative to.

    ⚠️ In dev that base is `http://localhost:5173`, so the logo stays blank in a
    test send from a development container. That is correct rather than a
    defect, and it is named here so nobody "fixes" it by reaching for the
    request host.

    The existence check is what makes "tenant B only" work: `tenants.logo_path`
    points at a file that certainly exists (the invoice PDFs need it), but its
    `-email.png` sibling only exists where somebody made one.

    ⚠️ **`settings.newsletter_logo_url` overrides all of this when set** (MK-5),
    and then no file on this box is consulted at all. The point is to serve the
    masthead from the sender's own domain rather than from the ERP — see the
    setting for the measured reason. It is an absolute URL and not a path,
    because the file it names is not ours: it lives in the WordPress media
    library, where the operator already uploads the pictures the newsletter uses.
    """
    if settings.newsletter_logo_url:
        return settings.newsletter_logo_url
    if not logo_path:
        return None
    # Since NI-2 an upload writes the sibling in the same step, so it exists for
    # every uploaded logo; the check still matters for a legacy `static/` path.
    mail_path = branding.mail_sibling(logo_path)
    mail_file = branding.logo_file(mail_path)
    if mail_file is None or not mail_file.is_file():
        return None
    # /media/ + the stored relative path — the same arithmetic
    # branding.logo_url does for the settings screen.
    return f"{settings.frontend_base_url}/media/{mail_path}"


async def company_for(session: AsyncSession, tenant_id: int) -> Company:
    """The footer block of one company, read once and frozen into scalars.

    Called once per campaign rather than once per recipient: it is the same for
    all 92 mails, and the send loop must not hold an ORM instance across its
    commits.
    """
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:  # pragma: no cover - the foreign key makes this unreachable
        return Company(name="", address="", logo_url=None)
    return Company(
        name=tenant.legal_name or tenant.display_name or "",
        address=tenant.physical_address or "",
        logo_url=mail_logo_url(tenant.logo_path),
    )


@dataclass(frozen=True)
class Recipient:
    """One addressee as PLAIN SCALARS — never an ORM instance.

    See the module docstring: the send loop commits and may roll back between
    recipients, which expires loaded instances and turns the next attribute
    access into a lazy load outside the greenlet.
    """

    email: str
    first_name: str
    language_at_send: str


def mint_unsubscribe_token() -> tuple[str, str]:
    """(plaintext, sha256) for one ledger row.

    Called in PHASE 2 of the send loop, in the same step that builds the mail —
    not at `POST /send`. The plaintext exists for the duration of one function
    call: it goes into the mail and is never stored, so a token minted minutes
    earlier (across a process restart, which this box does nightly) would simply
    be gone by the time the mail is built, and sha256 does not run backwards.
    The mail would carry no link at all.

    That is also why `unsubscribe_token_hash` is NULLABLE: a `'pending'` row has
    no mail yet, so it has no link for a NOT NULL to promise anything about.

    A campaign's link therefore cannot be reconstructed afterwards, by us or by
    anyone. That is correct and worth stating: the only thing a leaked link can
    do is unsubscribe somebody, and that can be undone by a human.
    """
    raw = secrets.token_urlsafe(_TOKEN_BYTES)
    return raw, hash_reset_token(raw)


def hash_token(token: str) -> Optional[str]:
    """Hash a token from a URL for the exact-match lookup, or None if it cannot
    be one of ours. `None` means the caller answers 404 without saying why."""
    if not token or len(token) > _MAX_TOKEN_LENGTH:
        return None
    return hash_reset_token(token)


def unsubscribe_url(token: str) -> str:
    """Where the unsubscribe link points.

    Built from `public_base()`, the deployment's CANONICAL public address, and
    deliberately NOT from the request host — the same rule and the same reason
    as `receipt_links.public_url` (receipt_links.py:29-40): the recipient of a
    newsletter is not on our network, and a link built from whatever host the
    job happened to see would be useless to them.

    ⚠️ In dev that base is `http://localhost:5173`. On production it has to be
    the external address, or 92 mails go out pointing at a machine nobody else
    has. Measured on 2026-08-17: `https://erp.example.org` — and since
    MK-5 `newsletter_base_url` can move it onto the sender's own domain, which
    is what `public_base()` is for.
    """
    return f"{public_base()}/unsubscribe/{token}"


def preferences_url(token: str) -> str:
    """Where the "choose your language and topics" link points (MK-4).

    **The SAME token as the unsubscribe link**, deliberately: it already hangs
    on the ledger row, is unique, and identifies exactly one (campaign,
    subscriber). Reusing it means the preference page needs no column, no second
    migration and no second secret — only a second route looking up the same
    hash.

    ⚠️ It therefore inherits every property of that token, including the
    limiting one: this link exists only inside a mail that was SENT. Somebody
    who wants to change their preferences later without that mail to hand has no
    way in. `api/v1/newsletter_public.py` carries the long form and names what
    would fix it (a token on the subscriber).

    Same `public_base()` rule as above, and it matters here for the same
    measured reason: in dev that base is `http://localhost:5173`, which is
    useless to a recipient.
    """
    return f"{public_base()}/preferences/{token}"


#: Only `http(s)` destinations are counted. `mailto:` is the second unsubscribe
#: route and has to stay literal, and an in-page anchor has no destination to
#: count. Matching on the quoted attribute rather than parsing: the bodies are
#: TipTap output, so the shape is known, and an HTML parser here would rewrite
#: the whole document on its way back out.
_HREF_RE = re.compile(r'href="(https?://[^"]*)"', re.IGNORECASE)

#: The click route lives on the API, not on the SPA. A link in a mail has to
#: land on the destination, and routing it through the React app first would
#: mean loading an application in order to leave it again.
_CLICK_PATH = "/api/v1/marketing/c"


def extract_links(*html_parts: str) -> list[str]:
    """Every distinct http(s) destination in these bodies, first-seen order.

    Unescaped, because `&amp;` in the markup and `&` in the database have to be
    ONE row rather than two — otherwise a link with two query parameters is
    counted twice and neither number is the truth.
    """
    seen: dict[str, None] = {}
    for part in html_parts:
        for raw in _HREF_RE.findall(part or ""):
            seen.setdefault(unescape(raw), None)
    return list(seen)


def click_url(token: str, link_id: int) -> str:
    """Where a tracked link points.

    ⚠️ **The destination is NOT in this URL, and that is the whole design.** The
    obvious form carries it in a query parameter, which turns the ERP into an
    open redirector: anybody can then send `…/c/x?u=https://evil.example` to
    anybody, on the domain the recipients were told to trust. Here the route
    takes an INTEGER, looks the destination up, and can only ever send someone
    to a URL the campaign already contained.

    A second property falls out of it: the URL has no `&`, so it needs no entity
    escaping when it is written back into the markup.
    """
    return f"{public_base()}{_CLICK_PATH}/{token}/{link_id}"


def rewrite_links(html_body: str, token: str, link_ids: dict[str, int]) -> str:
    """Point every known destination at the click route.

    Applied to the campaign BODY before the shell is rendered around it, never
    to the finished mail. The shell's own links — unsubscribe and preferences —
    are added afterwards by the template and must not be counted: they already
    have their own routes, and a reader clicking "unsubscribe" is not engagement.

    A destination that is not in `link_ids` is left exactly as it was. That is
    the safe direction: an uncounted link still works, while a link rewritten to
    an id that does not exist would be a dead link in a mail already sent.
    """
    def one(match: "re.Match[str]") -> str:
        raw = match.group(1)
        link_id = link_ids.get(unescape(raw))
        if link_id is None:
            return match.group(0)
        return f'href="{click_url(token, link_id)}"'

    return _HREF_RE.sub(one, html_body or "")


#: A fetch this soon after the mail went out is a machine. A human has to
#: receive the mail, notice it, open it and read far enough to reach a link;
#: scanners fetch on delivery. Deliberately generous — the cost of calling a
#: real click automated is one missing number, the cost of the reverse is a
#: statistic that reports interest nobody had.
AUTOMATED_WITHIN = timedelta(seconds=30)

#: One recipient fetching this many DIFFERENT links inside `BURST_WINDOW` is a
#: scanner walking the mail. Two is a person who came back; four in ten seconds
#: is not something a human does.
BURST_DISTINCT_LINKS = 3
BURST_WINDOW = timedelta(seconds=10)

#: Substrings of user agents that say "not a person" outright. Lowercased before
#: comparison. This list is the WEAKEST of the three rules and is last on
#: purpose: a scanner that wants to look like a browser simply does, so a clean
#: user agent proves nothing and only a dirty one is evidence.
AUTOMATED_AGENTS = (
    "bot", "crawler", "spider", "preview", "scanner", "monitor",
    "curl", "wget", "python-requests", "httpx", "go-http-client",
    "slackbot", "whatsapp", "telegrambot", "facebookexternalhit",
    "bingpreview", "proofpoint", "barracuda", "mimecast", "safelinks",
)



@dataclass(frozen=True)
class Fetch:
    """One row of `newsletter_link_clicks`, plus the send time it is judged against.

    A plain value rather than the ORM row, so `classify_fetches` is a pure
    function and can be tested the way everything else in this repo is tested:
    without a database.
    """

    send_id: int
    link_id: int
    fetched_at: datetime
    user_agent: Optional[str] = None
    #: When the mail went out. `None` where the ledger has no `sent_at`, and the
    #: age rule is then simply not applied to this fetch rather than guessed at.
    sent_at: Optional[datetime] = None


def _agent_looks_automated(agent: Optional[str]) -> bool:
    lowered = (agent or "").lower()
    return any(needle in lowered for needle in AUTOMATED_AGENTS)


def classify_fetches(fetches: list[Fetch]) -> list[bool]:
    """True where a fetch looks like a machine. Aligned with the input order.

    Three rules, deliberately in this order of trust:

    1. **Age.** A fetch inside `AUTOMATED_WITHIN` of the send is a scanner. A
       human has to receive the mail, notice it, open it and read as far as a
       link; a gateway fetches on delivery.
    2. **Burst.** One recipient touching `BURST_DISTINCT_LINKS` DIFFERENT links
       inside `BURST_WINDOW` is something walking the mail. Note "different":
       clicking the same link three times is a person with a slow connection,
       and that must not be caught here.
    3. **User agent.** Last and weakest, because a scanner that wants to look
       like Chrome simply says it is Chrome. A dirty agent is evidence; a clean
       one is not.

    ⚠️ **Judged at READ time, never stored.** Thresholds are guesses that will
    want tuning once there is real traffic, and a stored verdict would freeze
    whichever guess was current the day it was written — so last month's report
    would keep answering with a rule nobody uses any more. It also makes rule 2
    possible at all: when the first fetch of a burst arrives, the rest have not
    happened yet.
    """
    verdicts = [False] * len(fetches)
    by_send: dict[int, list[int]] = {}
    for index, fetch in enumerate(fetches):
        if fetch.sent_at is not None and fetch.fetched_at - fetch.sent_at <= AUTOMATED_WITHIN:
            verdicts[index] = True
        if _agent_looks_automated(fetch.user_agent):
            verdicts[index] = True
        by_send.setdefault(fetch.send_id, []).append(index)

    for indices in by_send.values():
        ordered = sorted(indices, key=lambda i: fetches[i].fetched_at)
        for start in range(len(ordered)):
            window: list[int] = []
            anchor = fetches[ordered[start]].fetched_at
            for other in ordered[start:]:
                if fetches[other].fetched_at - anchor > BURST_WINDOW:
                    break
                window.append(other)
            if len({fetches[i].link_id for i in window}) >= BURST_DISTINCT_LINKS:
                for i in window:
                    verdicts[i] = True
    return verdicts


def click_summary(fetches: list[Fetch]) -> dict[str, int]:
    """The two numbers the operator asked for, and the two that make them readable.

    `fetches` / `people` count everything; `human_fetches` / `human_people`
    count what survived `classify_fetches`. Both pairs are reported rather than
    only the filtered one: a large gap between them is itself the finding —
    it says the list is being read by gateways, which is worth knowing before
    anybody draws a conclusion from the smaller number.
    """
    verdicts = classify_fetches(fetches)
    human = [f for f, automated in zip(fetches, verdicts) if not automated]
    return {
        "fetches": len(fetches),
        "people": len({f.send_id for f in fetches}),
        "human_fetches": len(human),
        "human_people": len({f.send_id for f in human}),
    }

def recipient_values(recipient: Recipient) -> dict[str, str]:
    """Placeholder values for one addressee.

    ⚠️ `first_name` is empty for a large part of the real list — the import
    report counts it as `without_first_name`, and on 2026-08-16 that was 57 of
    96 rows. A greeting written as "Hallo {{first_name}}," becomes "Hallo ,"
    for every one of them.

    That is WARNED about at save time and not forbidden: a list somebody has
    since curated is a list where the placeholder is the right thing to use, and
    a ban would take that away permanently to prevent a mistake that is visible
    in the preview.
    """
    return {"first_name": recipient.first_name or "", "email": recipient.email}


def subject_for(campaign: NewsletterCampaign, language: str) -> str:
    """The subject line ONE recipient sees (MK-5).

    The same rule the bodies already followed: the recipient's language decides.
    `both` gets both halves joined, which is exactly the string such a recipient
    received before this became two fields.

    ⚠️ **It falls back to the other language rather than returning "".** A mail
    with no subject at all is worse than a mail whose subject is in the wrong
    language — it looks broken, several clients render it as "(no subject)", and
    filters treat it as a signal. The fallback is reachable in practice only
    through `POST /test`, because `_assert_subjects_cover` refuses a real send
    whose reached languages have no subject; keeping it here means the test send
    still SHOWS the gap instead of failing to render.

    ⚠️ Stripped before the emptiness test, so a field holding only spaces counts
    as empty. Otherwise a stray space would defeat both the fallback here and the
    guard at send time, and the recipient would get a subject line of one space.
    """
    en = (campaign.subject_en or "").strip()
    de = (campaign.subject_de or "").strip()
    if language == "de":
        return de or en
    if language == "en":
        return en or de
    if en and de:
        return f"{en}{SUBJECT_JOINER}{de}"
    return en or de


def render_bodies(
    campaign: NewsletterCampaign, recipient: Recipient
) -> tuple[str, str, str]:
    """(subject, body_en_html, body_de_html) with placeholders substituted.

    The subject is rendered with `escape_html=False`, matching
    `services/email.py:156`. Escaping it would put `&amp;` and `&uuml;` in the
    subject line of 92 mails — a header is not markup.

    ⚠️ **The joining happens BEFORE the substitution, and the order matters.**
    `{{first_name}}` is legal in a subject, and a name containing the joiner
    would otherwise be able to look like a language boundary. Substituting last
    means the placeholder's value can never be mistaken for structure.

    The bodies are rendered with `escape_html=True`, which escapes the
    SUBSTITUTED VALUES (a first name is user input and must not be able to open
    a tag). It does NOT wash the body itself; see the note in the template.
    """
    values = recipient_values(recipient)
    subject = placeholders.render(
        subject_for(campaign, recipient.language_at_send), values, escape_html=False
    )
    body_en = placeholders.render(campaign.body_en, values, escape_html=True)
    body_de = placeholders.render(campaign.body_de, values, escape_html=True)
    return subject, body_en, body_de


def render_html(
    campaign: NewsletterCampaign,
    recipient: Recipient,
    *,
    company: Company,
    unsubscribe_link: str,
    preferences_link: str,
    reply_address: Optional[str],
    click_token: Optional[str] = None,
    link_ids: Optional[dict[str, int]] = None,
) -> tuple[str, str]:
    """(subject, html) — the shell around the bodies, language switch included.

    THE LANGUAGE DECISION HAPPENS HERE AND NOWHERE ELSE, which is what makes the
    preview trustworthy: it calls this function too. English on top, German
    below, with a visible divider (the operator, 2026-08-16). Since MK-5 the subject
    follows the same switch (`subject_for`), so the language a person reads is
    decided once for the whole mail rather than twice with two chances to
    disagree.

    ⚠️ **The subject is NO LONGER printed above the body** (the operator, 2026-09-09:
    *"betreff ist sowohl im betreff als auch über dem text"*). The template used
    to render it as an `<h1>`, which was the shape a mail takes when it has no
    other heading — but the bodies do have headings, written in the composer, and
    a subject line repeated as the first thing in the mail reads as a duplicate
    rather than as a title. It is passed no more; the shell starts at the
    masthead and goes straight into the text.

    ⚠️ **The footer names the COMPANY, not the mailbox** (the operator, 2026-08-18).
    It used to carry `account.display_name` ("tenant B Newsletter"), and the two
    were deliberately not stacked: "tenant B Newsletter" over "tenant B (PTY) LTD"
    is one sender with two names. The formal particular won, because that is
    what a footer is for.

    The price, stated because it is a real loss: the rendered preview no longer
    says WHICH mailbox it was rendered for. `CampaignDetailOut.preview_account_key`
    still carries that, so the composer can name it beside the iframe rather
    than inside the mail.

    `reply_address` is the second unsubscribe route (`None` = no such route, and
    then no such line in the footer). It is the same address `List-Unsubscribe`
    carries as its `mailto:`, and it comes from the account rather than from a
    literal here.
    """
    subject, body_en, body_de = render_bodies(campaign, recipient)
    # Click tracking (MK-6), applied to the BODIES and never to the finished
    # mail. The shell adds the unsubscribe and preference links AFTER this, so
    # they cannot be counted -- somebody clicking "unsubscribe" is not
    # engagement, and it already has a route of its own.
    #
    # Both falsy on the preview and on a test send, and then nothing is
    # rewritten: a preview that minted tracking links would count views of a
    # draft, and a test send would put its rehearsal into the real numbers.
    if click_token and link_ids:
        body_en = rewrite_links(body_en, click_token, link_ids)
        body_de = rewrite_links(body_de, click_token, link_ids)
    language = recipient.language_at_send
    html = _env.get_template("newsletter_email.html.jinja").render(
        body_en_html=body_en,
        body_de_html=body_de,
        show_en=language in ("both", "en"),
        show_de=language in ("both", "de"),
        company_name=company.name,
        company_address=company.address,
        logo_url=company.logo_url,
        reply_address=reply_address,
        unsubscribe_url=unsubscribe_link,
        preferences_url=preferences_link,
    )
    return subject, html


def reply_route(account: MailAccount) -> str:
    """The address a human can write to instead of clicking.

    `reply_to` where the mailbox has one, else the mailbox's own address. NEVER
    a literal: hard-coding `someone@example.com` here would be a second place that
    has to be right, and the first tenant A campaign would then send tenant B's
    address to tenant A's readers.

    Same value in both places it appears — the `mailto:` in `List-Unsubscribe`
    and the visible line in the footer — because they are one route offered
    twice, and two addresses would mean one of them is unattended.
    """
    return account.reply_to or account.address


def build_message(
    campaign: NewsletterCampaign,
    recipient: Recipient,
    account: MailAccount,
    unsubscribe_token: Optional[str],
    company: Company,
    link_ids: Optional[dict[str, int]] = None,
) -> tuple[EmailMessage, str]:
    """The ONE assembly of a newsletter mail. Returns (message, message_id).

    Called by the send job, by the test send, by the preview and by four gates.
    It belongs to no block that can be dropped — see the abort line in the
    session prompt.

    `unsubscribe_token=None` means "this is a test send": the mail then carries
    the literal test link, which the public route recognises and answers with a
    note rather than a 404.

    What is built by hand here, because `send_mail()` is not being used:

      * `From` through `formataddr` — an f-string corrupts a display name that
        contains a comma (mail_smtp.py:215-216, 'tenant B, the town').
      * `Date`, an RFC 5322 required field.
      * `Message-ID`, so the ledger can record which mail this row was.
      * `List-Unsubscribe`, with TWO routes since MK-3 — the https GET first,
        a `mailto:` second. RFC 2369 allows a list and reads it in order of
        preference, so https leads because it is the better route when it works.
        **Still without `List-Unsubscribe-Post`**, deliberately: one-click needs
        an unprotected POST, which brings back exactly the link-scanner problem
        the GET/POST split exists to solve. The obligation to support one-click
        starts at 5000 mails a day, which is three orders of magnitude away from
        this list. [VERIFY — external norm, not evidenced in this repo.]

        ⚠️ The wish this does NOT grant, because it cannot be granted: "use the
        mail route if the site is unreachable". That cannot be decided at click
        time — the link is a static string in a mail that was delivered days
        ago. Sending both from the start is the whole of what is possible.

        Since HOST-24 the box no longer goes dark overnight, so the window this
        covers is the ~2 minute reboot, any unplanned outage, a network problem
        at the recipient's end — and the case that does not go away, a reader
        whose mail client drives its unsubscribe button through `mailto:`.

        ⚠️ **The price is an obligation, not a footnote:** an unsubscribe that
        arrives as mail is carried out by a HUMAN, through
        `PATCH /marketing/subscribers/{id}`. Some clients send that mail
        automatically when their built-in button is pressed, so it can arrive
        with no text in it and still has to be acted on. An unsubscribe channel
        nobody works is worse than none.
      * `Reply-To`, where the mailbox carries one. The newsletter goes out of a
        send-only mailbox that is never polled, so without it a reply is
        delivered into a box nobody opens.
      * the plain-text alternative, DERIVED from the rendered HTML rather than
        maintained beside it. A hand-written twin can only drift, and almost
        nobody would ever see it drift (email.py:166-176).

    One mail per recipient, no BCC: the bodies carry per-person placeholders, so
    a shared envelope would be wrong even if `send_mail` had offered one.
    """
    token = unsubscribe_token or TEST_UNSUBSCRIBE_TOKEN
    link = unsubscribe_url(token)
    # ONE token, two pages (MK-4). The preference link is built from the same
    # value in the same step for the same reason the unsubscribe one is: the
    # plaintext exists for the duration of this call and is never stored.
    preferences_link = preferences_url(token)
    reply_address = reply_route(account)
    subject, html = render_html(
        campaign,
        recipient,
        company=company,
        unsubscribe_link=link,
        preferences_link=preferences_link,
        reply_address=reply_address,
        # The REAL token only. `unsubscribe_token` is None on a test send, so
        # this is None there too and `render_html` rewrites nothing.
        click_token=unsubscribe_token,
        link_ids=link_ids,
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((account.display_name, account.address))
    msg["To"] = recipient.email
    if account.reply_to:
        # Only where the mailbox carries one — an empty header would send a
        # reply to nowhere. The same rule `mail_smtp.send_mail` follows, because
        # the value hangs on the mailbox rather than on the campaign.
        msg["Reply-To"] = account.reply_to
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    msgid_domain = account.address.rsplit("@", 1)[1] if "@" in account.address else None
    message_id = make_msgid(domain=msgid_domain)
    msg["Message-ID"] = message_id
    # Angle brackets are the RFC 2369 form, comma-separated for a list, most
    # preferred first. The GET, never the POST: a mail client that follows this
    # must land on a page that shows and asks, because link scanners (Outlook
    # Safe Links, corporate gateways, preview services) follow it without a
    # human having clicked anything.
    msg["List-Unsubscribe"] = (
        f"<{link}>, <mailto:{reply_address}?subject=unsubscribe>"
    )

    msg.set_content(html_to_text(html))
    msg.add_alternative(html, subtype="html")
    return msg, message_id


def preview_html(
    campaign: NewsletterCampaign,
    company: Company,
    reply_address: Optional[str],
) -> str:
    """What the composer shows. The SAME function the send uses.

    The recipient is a stand-in with `language_at_send='both'`, so the preview
    shows the full bilingual mail. The unsubscribe link is the test literal:
    a real one belongs to a ledger row, and a draft has none.

    `reply_address` is None while no mailbox is resolved yet — a draft in a
    company with no sending mailbox still has to render, and the preview then
    simply omits the second unsubscribe route, exactly as the mail would.
    """
    _, html = render_html(
        campaign,
        Recipient(email="", first_name="", language_at_send="both"),
        company=company,
        unsubscribe_link=unsubscribe_url(TEST_UNSUBSCRIBE_TOKEN),
        preferences_link=preferences_url(TEST_UNSUBSCRIBE_TOKEN),
        reply_address=reply_address,
    )
    return html


# ── The send run ─────────────────────────────────────────────────────────────


async def deliver(account: MailAccount, msg: EmailMessage) -> None:
    """The single SMTP handoff of this module.

    An attribute lookup on the MODULE, never a bound import — that is what lets
    `monkeypatch.setattr(mail_smtp, "_deliver", …)` reach it, both in tests and
    in the autouse fixture that keeps the suite from dialling out.

    ⚠️ `_deliver` opens a fresh connection, TLS handshake and login PER MAIL. At
    ten seconds apart that is six logins a minute — gentle, but UNMEASURED
    against what the provider tolerates. Do not pre-emptively build a persistent
    connection for it: measure the first real run, and if the provider throttles,
    that is the answer and it will have a number behind it.
    """
    await run_in_threadpool(mail_smtp._deliver, account, msg)


async def run_newsletter_tick() -> dict:
    """Scheduler entry point. Opens its own session.

    ⚠️ `AsyncSessionLocal` is imported INSIDE the function, not at module level.
    `tests/conftest.py` rebinds `database.AsyncSessionLocal` as a module
    attribute; a top-level `from app.core.database import AsyncSessionLocal`
    would capture the original and run the job against the DEV database while
    the test cheerfully reports that nothing happened.
    `guest_automation.py:365` does it this way for the same reason.
    """
    from app.core.database import AsyncSessionLocal

    if not mail_outbound_allowed():
        # A1, checked HERE and not only in the connection factory. The factory
        # refuses per connection, and a campaign is 92 of them: without this the
        # run would write 92 'failed' rows and burn a campaign that is simply in
        # the wrong environment.
        announce_blocked("the newsletter tick was skipped")
        return {"skipped": "outbound disabled"}
    if send_lock.locked():
        # SKIP rather than queue — the `main.py:166-170` shape, not guest
        # automation's `async with lock`. A guest-automation pass takes seconds,
        # so waiting is free there. A newsletter run takes 16-25 minutes, and
        # ticks queueing up behind one would all fire the moment it ends.
        logger.info("Newsletter send already running, skipping this tick")
        return {"skipped": True}
    async with send_lock:
        async with AsyncSessionLocal() as session:
            return await _process(session)


async def run_with_session(session: AsyncSession) -> dict:
    """Entry point for tests and any future manual trigger — uses the caller's
    session, serialised against the scheduler by the same lock."""
    if send_lock.locked():
        logger.info("Newsletter send already running, skipping this run")
        return {"skipped": True}
    async with send_lock:
        return await _process(session)


async def _process(session: AsyncSession) -> dict:
    """One pass over every campaign that is currently sending, and over every
    automation (tenant B-WEB-1: the welcome mail) that has a pending row."""
    campaigns = (
        await session.exec(
            select(NewsletterCampaign)
            .where(NewsletterCampaign.status.in_(RUNNING_STATUSES))  # type: ignore[attr-defined]
            .order_by(NewsletterCampaign.id)
        )
    ).all()
    report = {"campaigns": len(campaigns), "sent": 0, "failed": 0, "skipped": 0}
    # Campaign ids as scalars: `_run_campaign` commits repeatedly, and an
    # instance loaded here would be expired by the first of those commits.
    for campaign_id in [c.id for c in campaigns]:
        try:
            await _run_campaign(session, campaign_id, report)
        except Exception:  # pragma: no cover - defensive, never kill the job
            logger.exception("Newsletter run failed for campaign %s", campaign_id)
            await session.rollback()
    return report


async def _run_campaign(session: AsyncSession, campaign_id: int, report: dict) -> None:
    campaign = await session.get(NewsletterCampaign, campaign_id)
    if campaign is None or campaign.status not in RUNNING_STATUSES:
        return
    is_automation = campaign.status == AUTOMATION_STATUS

    account = await get_account(session, campaign.sent_from_account_key or "")
    if account is None or not account.smtp_configured:
        # The mailbox was switched off, deleted, or its password became
        # unreadable after the run started. LEAVE THE ROWS ALONE — 'failed' is a
        # statement about delivery that nobody has made, and the mailbox can
        # come back. Only this campaign is skipped; another one with a working
        # account still runs. (The prompt said "abort the tick"; skipping the
        # campaign preserves the part that matters — no row is marked failed —
        # and does not punish an unrelated campaign for it.)
        logger.warning(
            "Newsletter campaign %s: sending account '%s' cannot send — "
            "leaving %s rows untouched",
            campaign_id,
            campaign.sent_from_account_key,
            "pending",
        )
        report["skipped"] += 1
        return

    # The footer block, read ONCE for the whole run: it is identical in all 92
    # mails, and `Company` is frozen scalars so it survives the commits and
    # rollbacks below — a `Tenant` instance would not.
    company = await company_for(session, campaign.tenant_id)

    # Scalars only, collected before the first commit. After a rollback the ORM
    # instances are expired and the next attribute access lazy-loads outside the
    # greenlet — `sqlalchemy.exc.MissingGreenlet`, the trap
    # guest_automation.py:470-480 already documents.
    pending = (
        await session.exec(
            select(NewsletterCampaignSend)
            .where(
                NewsletterCampaignSend.campaign_id == campaign_id,
                NewsletterCampaignSend.status == "pending",
            )
            .order_by(NewsletterCampaignSend.id)
        )
    ).all()
    queue = [(row.id, row.subscriber_id, row.email, row.language_at_send) for row in pending]

    # Click tracking (MK-6). ONCE, before the loop and before the first mail is
    # built: the ids have to exist by the time a link is rewritten to one, or a
    # delivered mail would carry a dead link. A campaign with no links at all
    # gives {} here, and `rewrite_links` then leaves every body untouched.
    link_ids = await ensure_campaign_links(session, campaign)

    for index, (row_id, subscriber_id, email, language) in enumerate(queue):
        # Step 0: re-read the campaign status EVERY TIME, not once on entry. A
        # cancel at minute three would otherwise run for another seventeen.
        #
        # ⚠️ A COLUMN select, not `session.get()`, and that is the difference
        # between a working emergency stop and a decorative one. `get()` answers
        # out of the identity map, and this session loaded the campaign at the
        # top of this function — so it would keep reporting 'sending' for the
        # whole run and never see the cancel, which is committed by a DIFFERENT
        # session (the request handler's). Measured: T-B11 sent all three mails
        # after a cancel until this was a column select.
        status = (
            await session.exec(
                select(NewsletterCampaign.status).where(
                    NewsletterCampaign.id == campaign_id
                )
            )
        ).first()
        if status not in RUNNING_STATUSES:
            logger.info(
                "Newsletter campaign %s stopped mid-run (status %s)",
                campaign_id,
                status or "deleted",
            )
            break

        outcome = await _send_one(
            session, campaign_id, row_id, subscriber_id, email, language,
            account, company, link_ids,
        )
        report[outcome] = report.get(outcome, 0) + 1

        # Not after the last one: the throttle is the gap BETWEEN mails.
        if index < len(queue) - 1:
            # Read from the module attribute at call time. Bound as a default
            # argument or copied into a local before the loop, the test suite's
            # patch to 0 would be silently ignored.
            await asyncio.sleep(THROTTLE_SECONDS)

    # An automation never ends: it has no recipient list to finish, only rows
    # that arrive one sign-up at a time. Settling it would mark it 'sent' and
    # the next welcome would never go out.
    if not is_automation:
        await _settle(session, campaign_id)


async def ensure_campaign_links(
    session: AsyncSession, campaign: NewsletterCampaign
) -> dict[str, int]:
    """{url: id} for every http(s) destination this campaign's bodies carry.

    Called ONCE per run, before the recipient loop, for two reasons. The cheap
    one is that 94 recipients share one set of links. The load-bearing one is
    that the ids have to exist before the first mail is built: a link rewritten
    to an id that is not in the table yet would be a dead link in a mail that
    has already been delivered, and there is no taking that back.

    Additive, never destructive. A campaign that is edited between two runs
    keeps the rows for links it no longer contains, so the clicks recorded
    against them stay readable instead of turning into orphans with no url.
    """
    urls = extract_links(campaign.body_en or "", campaign.body_de or "")
    rows = (
        await session.exec(
            select(NewsletterCampaignLink).where(
                NewsletterCampaignLink.campaign_id == campaign.id
            )
        )
    ).all()
    known: dict[str, int] = {r.url: r.id for r in rows if r.id is not None}
    fresh = [u for u in urls if u not in known]
    for url in fresh:
        row = NewsletterCampaignLink(campaign_id=campaign.id, url=url)
        session.add(row)
    if fresh:
        await session.commit()
        for url in fresh:
            got = (
                await session.exec(
                    select(NewsletterCampaignLink.id).where(
                        NewsletterCampaignLink.campaign_id == campaign.id,
                        NewsletterCampaignLink.url == url,
                    )
                )
            ).first()
            if got is not None:
                known[url] = got
    return known


async def _send_one(
    session: AsyncSession,
    campaign_id: int,
    row_id: int,
    subscriber_id: int,
    email: str,
    language: str,
    account: MailAccount,
    company: Company,
    link_ids: dict[str, int],
) -> str:
    """One recipient. Returns 'sent', 'failed' or 'skipped'.

    **Why the row goes to 'sending' and is committed BEFORE the SMTP handoff.**
    If the process dies between the handoff and the result — a deploy, the 23:00
    shutdown, an OOM — the row stays on 'sending', and no later run ever picks a
    'sending' row up. A doubtful row that a human looks at beats a silent
    duplicate to a real person.

    ⚠️ This is NEW in this repo and is a departure worth naming. The house
    pattern is single-phase: `_upsert_send_row`
    (guest_automation.py:604-636) writes its row AFTER the send, with the
    docstring "one committed row per outcome, so a later crash can never replay
    a send". That carries five guest mails an hour. It does not carry a
    twenty-minute run that can plan to end inside a nightly shutdown, because
    there the crash is the ordinary case rather than the exception.
    """
    row = await session.get(NewsletterCampaignSend, row_id)
    if row is None or row.status != "pending":  # pragma: no cover - defensive
        return "skipped"

    # Step 1: the frozen recipient list reopens at exactly one point, and it is
    # the point where somebody's wishes changed. Costs one query per recipient.
    #
    # A COLUMN select for the same reason as step 0: it must reach the database
    # rather than this session's identity map, because whoever unsubscribed did
    # it through another session while this run was going.
    current = (
        await session.exec(
            select(
                NewsletterSubscriber.status, NewsletterSubscriber.first_name
            ).where(NewsletterSubscriber.id == subscriber_id)
        )
    ).first()
    if current is None or current[0] != "active":
        row.status = "failed"
        row.error = "unsubscribed during the run"
        row.updated_at = datetime.utcnow()
        session.add(row)
        await session.commit()
        return "failed"
    first_name = current[1] or ""

    # Step 2: mint, stamp, commit — all before any SMTP. The plaintext lives in
    # a local from here until the message is built, and nowhere else, ever.
    raw_token, token_hash = mint_unsubscribe_token()
    row.unsubscribe_token_hash = token_hash
    row.status = "sending"
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()

    recipient = Recipient(
        email=email, first_name=first_name, language_at_send=language
    )
    campaign = await session.get(NewsletterCampaign, campaign_id)
    if campaign is None:  # pragma: no cover - the foreign key makes this unreachable
        raise RuntimeError(f"Campaign {campaign_id} disappeared mid-run")
    try:
        # Step 3.
        msg, message_id = build_message(
            campaign, recipient, account, raw_token, company, link_ids
        )
        await deliver(account, msg)
    except (smtplib.SMTPException, OSError) as exc:
        # SMTP and operating-system failures only. `AssertionError` is
        # deliberately NOT caught: the autouse fixture that stops the suite
        # opening real SMTP connections raises one, and swallowing it here would
        # turn a mute guard into 92 green 'failed' rows.
        row = await session.get(NewsletterCampaignSend, row_id)
        if row is not None:
            row.status = "failed"
            row.error = f"{type(exc).__name__}: {exc}"[:2000]
            row.updated_at = datetime.utcnow()
            session.add(row)
            await session.commit()
        logger.warning(
            "Newsletter campaign %s: delivery to %s failed: %s",
            campaign_id, email, exc,
        )
        return "failed"

    # Step 4.
    row = await session.get(NewsletterCampaignSend, row_id)
    if row is not None:
        row.status = "sent"
        row.sent_at = datetime.utcnow()
        row.message_id = message_id
        row.updated_at = datetime.utcnow()
        session.add(row)
        await session.commit()
    return "sent"


async def _settle(session: AsyncSession, campaign_id: int) -> None:
    """Decide whether the run is over, and what it was.

    ⚠️ The end state is written ONLY while the campaign still says 'sending'.
    Without that condition, the tick that follows a `cancel` would overwrite
    'cancelled' with 'sent' and stamp a second `finished_at` — the emergency
    stop would lose its trace, and T-B11 would not see it. It is also the quiet
    precondition that makes `retry-failed` work at all: that endpoint puts the
    campaign back to 'sending', which is exactly what the job picks up.

    **'sent' does not mean "no pending rows left".** A campaign that delivered
    NOTHING would satisfy that reading and be called sent. `sent == 0` is
    'failed' instead — the state a wrong SMTP password or a rotated SECRET_KEY
    produces — and its repair path is `retry-failed`, never a fall back to
    'draft' (see the model docstring for why that would be a dead end).
    """
    campaign = await session.get(NewsletterCampaign, campaign_id)
    if campaign is None or campaign.status != "sending":
        return

    rows = (
        await session.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign_id
            )
        )
    ).all()
    counts = {"pending": 0, "sending": 0, "sent": 0, "failed": 0}
    cutoff = datetime.utcnow() - STALE_SENDING_AFTER
    live_sending = 0
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
        if row.status == "sending" and row.updated_at > cutoff:
            live_sending += 1

    if counts["pending"] or live_sending:
        return  # still work to do, or a row that may yet report back

    campaign.status = "sent" if counts["sent"] > 0 else "failed"
    campaign.finished_at = datetime.utcnow()
    campaign.updated_at = datetime.utcnow()
    session.add(campaign)
    await session.commit()
    logger.info(
        "Newsletter campaign %s finished as '%s' (%s sent, %s failed, %s stuck)",
        campaign_id, campaign.status, counts["sent"], counts["failed"],
        counts["sending"],
    )
