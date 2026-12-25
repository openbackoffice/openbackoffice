"""What each channel has configured, and the one-shot test behind "Test & arm".

E3 in SAFE-1a: arming is a knowing act after a successful test, never a
checkbox. Each probe makes EXACTLY ONE connection attempt per stored credential
set and never retries (R3 in `docs/mail-safety.md`): a wrong password is not
made right by repetition, it gets the line blocked.

Every probe runs inside `instance_arming.probe(channel)`, which lifts the
arming half of the gate for that channel only. The env gate (A1) and the
circuit breakers stay in force: a dev stack without MAIL_OUTBOUND_ENABLED
refuses the mail probe exactly as it refuses a send.

Nothing is sent. Mail is probed with a login, AI with the model list, the HTTP
channels with one read.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.services import connection_settings, instance_arming

logger = logging.getLogger(__name__)


@dataclass
class ProbeAttempt:
    target: str
    ok: bool
    error: str = ""


@dataclass
class ProbeResult:
    channel: str
    attempts: list[ProbeAttempt] = field(default_factory=list)
    tested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def ok(self) -> bool:
        """At least one attempt, and none failed. Zero attempts is NOT a pass:
        a channel with nothing to test has nothing to arm."""
        return bool(self.attempts) and all(a.ok for a in self.attempts)


# ── What is configured ───────────────────────────────────────────────────────

async def _ai_configs(session: AsyncSession) -> list:
    from app.services import ai_provider

    rows = await ai_provider.load_rows(session)
    configs = [ai_provider.resolve_from(k, rows) for k in ai_provider.CALLABLE_TASK_KEYS]
    return [c for c in configs if c.configured]


async def _feed_urls(session: AsyncSession) -> list[str]:
    """The Airbnb/Booking feeds. Subscribed calendars: `_calendars`."""
    from app.models.property import Property

    urls: list[str] = []
    props = (await session.exec(select(Property))).all()
    for prop in props:
        for url in (prop.ical_url_airbnb, prop.ical_url_booking):
            if url and url.strip() and url.strip() not in urls:
                urls.append(url.strip())
    return urls


async def _calendars(session: AsyncSession) -> list:
    from app.models.external_calendar import ExternalCalendar

    return list((await session.exec(
        select(ExternalCalendar)
        .where(ExternalCalendar.active == True, ExternalCalendar.url_enc != "")  # noqa: E712
        .order_by(ExternalCalendar.id)
    )).all())


async def configured_channels(session: AsyncSession) -> dict[str, bool]:
    """Per channel: is there anything stored that this instance could use?"""
    from app.services import boltcard, company_website, system_email
    from app.services.mail_accounts import get_mail_accounts

    accounts = await get_mail_accounts(session)
    mail = any(a.imap_configured or a.smtp_configured for a in accounts)
    if not mail:
        mail = (await system_email.resolve(session)).configured
    ai = await _ai_configs(session)
    return {
        "mail": mail,
        "ai_cloud": any(not c.local for c in ai),
        "ai_local": any(c.local for c in ai),
        "social": connection_settings.social().configured,
        "website": (await company_website.resolve(session)).anything_configured,
        "feeds": bool(await _feed_urls(session) or await _calendars(session)),
        "btcpay": connection_settings.btcpay().configured,
        "boltcard": boltcard.configured(),
        "messenger": _messenger_configured(),
    }


def _messenger_configured() -> bool:
    """A shared secret here AND a bot that said it holds a messenger token.

    The token itself never reaches this backend (D198), so the bot's own last
    word is the only source for the second half. A bot that has never reported
    counts as not configured: there is nothing this instance could arm.
    """
    from app.services import messenger_presence

    seen = messenger_presence.last()
    return settings.messenger_configured and seen is not None and seen.token_present


# ── The probes ───────────────────────────────────────────────────────────────

async def _attempt(result: ProbeResult, target: str, call: Callable[[], Awaitable[object]]) -> None:
    try:
        await call()
        result.attempts.append(ProbeAttempt(target, True))
    except Exception as exc:  # the server's own words are the useful part
        logger.info("Arming probe %s → %s failed: %s", result.channel, target, exc)
        result.attempts.append(ProbeAttempt(target, False, str(exc)[:300]))


def _system_email_login(config) -> None:
    """Login only, through the same factory and breaker as a real send."""
    import smtplib

    from app.services import system_email
    from app.services.mail_transport import smtp_connection

    system_email._auth_breaker.check(config)
    try:
        with smtp_connection(config.host, config.port, timeout=10, use_tls=config.use_tls) as server:
            server.login(config.user, config.password)
    except smtplib.SMTPAuthenticationError as exc:
        system_email._auth_breaker.record_auth_failure(config, exc)
        raise


async def _probe_mail(session: AsyncSession, result: ProbeResult) -> None:
    from app.services import mail_smtp, system_email
    from app.services.mail_accounts import get_mail_accounts
    from app.services.mail_imap import _test_imap_login

    for account in await get_mail_accounts(session):
        if account.imap_configured:
            await _attempt(result, f"IMAP {account.key}",
                           lambda a=account: run_in_threadpool(_test_imap_login, a))
        if account.smtp_configured:
            await _attempt(result, f"SMTP {account.key}",
                           lambda a=account: run_in_threadpool(mail_smtp.test_smtp_login, a))
    config = await system_email.resolve(session)
    if config.configured:
        await _attempt(result, "SMTP system mail",
                       lambda: run_in_threadpool(_system_email_login, config))


async def _probe_ai(session: AsyncSession, result: ProbeResult, local: bool) -> None:
    from app.services.ai_client import list_provider_models
    from app.services.ai_provider import endpoint_host

    seen: set[tuple[str, str]] = set()
    for config in await _ai_configs(session):
        if config.local != local or (config.base_url, config.api_key) in seen:
            continue
        seen.add((config.base_url, config.api_key))
        await _attempt(result, f"models at {endpoint_host(config.base_url)}",
                       lambda c=config: list_provider_models(c.base_url, c.api_key))


async def _probe_social(result: ProbeResult) -> None:
    from app.services import content_import

    social = connection_settings.social()
    if social.meta_configured:
        await _attempt(result, "Facebook page", content_import._facebook_page_token)

    if social.x_configured:
        async def x_user() -> None:
            url = f"https://api.twitter.com/2/users/{social.x_user_id}"
            header = content_import.oauth1_header("GET", url, {})
            response = await content_import._http("GET", url, headers={"Authorization": header})
            if response.status_code != 200:
                raise RuntimeError(f"X: {response.status_code} {response.text[:160]}")

        await _attempt(result, "X user", x_user)


async def _probe_website(session: AsyncSession, result: ProbeResult) -> None:
    """tenant B-WEB-1, replaces the WordPress login probe (D13): the GitHub token
    is valid and can write the repository, the feed is readable, and the upload
    account logs in. Each only where it is set."""
    from fastapi.concurrency import run_in_threadpool

    from app.services import company_website, content_github

    config = await company_website.resolve(session)
    if config.github_configured:
        await _attempt(result, f"GitHub repository {config.repo}",
                       lambda: content_github.check_access(config))
    if config.feed_configured:
        await _attempt(result, "blog feed", lambda: company_website.fetch_feed(config))
    if config.media_configured:
        await _attempt(result, f"picture upload at {config.ftp_host}",
                       lambda: run_in_threadpool(company_website.ftp_login_check, config))


async def _probe_feeds(session: AsyncSession, result: ProbeResult) -> None:
    from urllib.parse import urlsplit

    from app.services.ical_import import fetch_feed

    for url in await _feed_urls(session):
        # The host only: the path of an ICS export link IS the secret (H27).
        await _attempt(result, f"feed at {urlsplit(url).hostname}", lambda u=url: fetch_feed(u))

    calendars = await _calendars(session)
    for calendar in calendars:
        if calendar.owner_user_id is None:
            await _attempt(result, f"calendar {calendar.name}", lambda c=calendar: _read_calendar(c))
    if result.attempts:
        return
    # Nothing but personal calendars. The admin may not learn whose or which,
    # and one person's dead address must not keep the channel unarmed for the
    # others: one that answers is proof enough.
    if calendars:
        async def any_personal() -> None:
            for calendar in calendars:
                try:
                    return await _read_calendar(calendar)
                except Exception:
                    continue
            raise RuntimeError("none of the personal calendars could be read")

        await _attempt(result, "personal calendars", any_personal)


async def _read_calendar(calendar) -> None:
    from app.core.secrets import decrypt_calendar_url
    from app.services import external_calendars

    await external_calendars.fetch(decrypt_calendar_url(calendar.url_enc))


async def _probe_btcpay(result: ProbeResult) -> None:
    """Key valid, store readable, and the key can do NOTHING beyond that.

    The last part is why this is more than a ping: the whole design rests on the
    ERP holding no right that moves money, and a key issued with one box too
    many ticked would otherwise pass every other test there is.
    """
    from app.services import btcpay

    if not connection_settings.btcpay().configured:
        return

    async def key() -> None:
        check = await btcpay.check_key()
        if check.excess:
            raise RuntimeError(
                "the API key has rights the till must not hold: " + ", ".join(check.excess)
            )
        if check.missing:
            raise RuntimeError("the API key is missing: " + ", ".join(check.missing))

    await _attempt(result, "BTCPay key and store", key)


async def _probe_boltcard(result: ProbeResult) -> None:
    """Settings only — there is no fixed server to test (POS-BTC-2).

    Every other channel has ONE counterparty to read from. A Bolt Card's
    issuer is whoever made the guest's card, known only at the tap, so a
    network test here would have to pick a stranger's server at random. What
    can be checked is what this box contributes: a cap above zero and a
    BTCPay that is itself armed — a card can only pay a BTCPay invoice. The
    host rules (https, public addresses only, pinned IP) live in
    services/boltcard.py and hold for every call, armed or not.
    """
    from app.services import boltcard

    if not boltcard.configured():
        return

    async def check() -> None:
        if not instance_arming.armed("btcpay"):
            raise RuntimeError("arm BTCPay first: a card can only pay a BTCPay invoice")
        if boltcard.max_amount() <= 0:
            raise RuntimeError("BOLTCARD_MAX_AMOUNT is 0, card payments are off")

    await _attempt(result, f"Bolt Card settings (cap {boltcard.max_amount():.2f}, no network call)", check)


async def _probe_messenger(result: ProbeResult) -> None:
    """The bot is running and holds a token: no network call from here.

    This backend cannot test the messenger token, because it never holds it
    (D198), and the bot may not open a messenger connection before it is armed.
    So the test is what the ERP can see: a heartbeat within the last two
    minutes that says a token is present. Whether the token is VALID shows
    within 30 seconds of arming, in Settings -> Profile -> Messenger ("connected
    as @name", or the messenger's refusal).
    """
    from app.services import messenger_presence

    if not settings.messenger_configured:
        return

    async def check() -> None:
        seen = messenger_presence.last()
        if seen is None:
            raise RuntimeError("the bot has not reported in since this backend started")
        if not messenger_presence.fresh():
            raise RuntimeError(
                f"the bot last reported {int(messenger_presence.age_seconds() or 0)} s ago; "
                "is its container running?"
            )
        if not seen.token_present:
            raise RuntimeError("the bot runs without a messenger token")

    await _attempt(result, "messenger bot heartbeat (no network call)", check)


async def probe_channel(session: AsyncSession, channel: str) -> ProbeResult:
    result = ProbeResult(channel)
    with instance_arming.probe(channel):
        if channel == "mail":
            await _probe_mail(session, result)
        elif channel == "ai_cloud":
            await _probe_ai(session, result, local=False)
        elif channel == "ai_local":
            await _probe_ai(session, result, local=True)
        elif channel == "social":
            await _probe_social(result)
        elif channel == "website":
            await _probe_website(session, result)
        elif channel == "feeds":
            await _probe_feeds(session, result)
        elif channel == "btcpay":
            await _probe_btcpay(result)
        elif channel == "boltcard":
            await _probe_boltcard(result)
        elif channel == "messenger":
            await _probe_messenger(result)
        else:  # pragma: no cover - the API validates the key first
            raise ValueError(channel)
    return result
