"""Telling a wrong password apart from a bad line (A3), and acting on it.

The rule this module exists to enforce is one sentence from
`docs/mail-safety.md`: **an auth error is permanent, a network error is
transient, and the two must never share a retry path.**

It is not an abstract distinction. On 2026-09-09/10 the mail poll retried a
credential the provider had already rejected, every five minutes, on two
accounts, forever. Ten failed logins an hour is the csf/lfd threshold at
domains.co.za, so the provider blocked the whole line's IP — mail, Outlook and
every website on that connection, several times a day, for days.

Two counters, two behaviours:

* **auth** — `535`, `AUTHENTICATIONFAILED`, `LOGIN failed`. Three in a row and
  the account is switched off with `disabled_reason='auth_failed'`. No further
  attempt without a person reactivating it. Retrying cannot help; it can only
  get the IP blocked.
* **network** — timeout, DNS, connection refused, TLS. Exponential backoff
  (5 -> 10 -> 20 -> 40 -> 60 minutes) written to `retry_after`. A line that is
  down for an hour must not cost anybody their mailbox.

Anything unrecognised counts as **network**, deliberately. Getting an unknown
error wrong in that direction delays a poll; getting it wrong in the other
direction disables a working mailbox on the third odd exception.
"""
import imaplib
import logging
import smtplib
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.mail_account import MailAccountConfig
from app.services.mail_filter_host import FilterHostAuthError

logger = logging.getLogger(__name__)

AUTH = "auth"
NETWORK = "network"

#: Three strikes, per `docs/mail-safety.md` A3. Not one: a provider under load
#: can answer a valid login with a temporary refusal, and one such answer must
#: not cost a mailbox. Not ten either — ten is the number that gets an IP
#: blocked.
AUTH_FAILURE_LIMIT = 3

#: 5 -> 10 -> 20 -> 40 -> 60, then 60 forever.
BACKOFF_MINUTES = (5, 10, 20, 40, 60)

REASON_AUTH = "auth_failed"
REASON_DECRYPTION = "decryption_failed"

#: SMTP reply codes that mean "your credentials are wrong", not "try later".
#: 535 is the one the incident produced; the others are the same class of answer
#: from servers that word it differently.
_AUTH_SMTP_CODES = frozenset({530, 534, 535, 538})

#: Substrings from IMAP servers. `imaplib` raises a bare `IMAP4.error` carrying
#: the server's own words, so there is nothing structured to match on.
_AUTH_IMAP_MARKERS = (
    "authenticationfailed",
    "authentication failed",
    "login failed",
    "invalid credentials",
    "invalid login",
    "auth failed",
    "password",
)


def classify_mail_error(exc: BaseException) -> str:
    """`AUTH` or `NETWORK` for one failed mail server interaction.

    Unrecognised errors return `NETWORK` on purpose — see the module docstring
    for which way this is safe to be wrong in.
    """
    if isinstance(exc, (smtplib.SMTPAuthenticationError, FilterHostAuthError)):
        return AUTH
    if isinstance(exc, smtplib.SMTPResponseException):
        return AUTH if exc.smtp_code in _AUTH_SMTP_CODES else NETWORK
    if isinstance(exc, imaplib.IMAP4.error):
        text = str(exc).lower()
        return AUTH if any(m in text for m in _AUTH_IMAP_MARKERS) else NETWORK
    return NETWORK


def is_auth_error(exc: BaseException) -> bool:
    return classify_mail_error(exc) == AUTH


def backoff_for(consecutive_network_failures: int) -> timedelta:
    """How long to wait before the next attempt, after N network failures."""
    index = min(max(consecutive_network_failures, 1), len(BACKOFF_MINUTES)) - 1
    return timedelta(minutes=BACKOFF_MINUTES[index])


def skip_reason(
    config: MailAccountConfig, now: Optional[datetime] = None
) -> Optional[str]:
    """Why this account must not be contacted right now, or None.

    Takes the CONFIG row rather than the resolved `MailAccount` because the
    caller that needs it holds the row anyway, and because `retry_after` is
    state rather than configuration — putting it on the value object would
    invite somebody to cache it.
    """
    now = now or datetime.utcnow()
    if not config.active:
        return config.disabled_reason or "deactivated"
    if config.retry_after and config.retry_after > now:
        return f"backing off until {config.retry_after.isoformat(timespec='seconds')}"
    return None


async def _row(session: AsyncSession, account_key: str) -> Optional[MailAccountConfig]:
    return (
        await session.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == account_key)
        )
    ).first()


async def record_failure(
    session: AsyncSession, account_key: str, exc: BaseException
) -> str:
    """Count one failed interaction and apply its consequence. Commits.

    Returns the classification so the caller can log it in its own words.
    """
    config = await _row(session, account_key)
    if config is None:  # pragma: no cover - the account was deleted mid-poll
        return NETWORK

    kind = classify_mail_error(exc)
    now = datetime.utcnow()
    config.last_error = f"{type(exc).__name__}: {exc}"[:2000]
    config.last_error_at = now

    if kind == AUTH:
        config.consecutive_auth_failures += 1
        # A connection that succeeded and then failed to authenticate says
        # nothing about the line, so the network counter is left alone rather
        # than reset — two independent facts about the same account.
        if config.consecutive_auth_failures >= AUTH_FAILURE_LIMIT:
            config.active = False
            config.disabled_reason = REASON_AUTH
            config.retry_after = None
            logger.error(
                "Mail account '%s' disabled after %d consecutive authentication "
                "failures. The password must be corrected and the mailbox "
                "reactivated in Settings. Last error: %s",
                config.key, config.consecutive_auth_failures, config.last_error,
            )
        else:
            logger.warning(
                "Mail account '%s': authentication failed (%d of %d before it is "
                "disabled): %s",
                config.key, config.consecutive_auth_failures,
                AUTH_FAILURE_LIMIT, config.last_error,
            )
    else:
        config.consecutive_network_failures += 1
        config.retry_after = now + backoff_for(config.consecutive_network_failures)
        logger.info(
            "Mail account '%s': network failure %d, next attempt after %s: %s",
            config.key, config.consecutive_network_failures,
            config.retry_after.isoformat(timespec="seconds"), config.last_error,
        )

    config.updated_at = now
    session.add(config)
    await session.commit()
    return kind


async def record_success(session: AsyncSession, account_key: str) -> None:
    """One clean interaction clears both counters and the backoff window.

    Writes nothing when there is nothing to clear — the poll runs every five
    minutes, and an UPDATE per account per tick would be noise in the change log
    and in every backup diff that follows this table.
    """
    config = await _row(session, account_key)
    if config is None:  # pragma: no cover
        return
    if not (
        config.consecutive_auth_failures
        or config.consecutive_network_failures
        or config.retry_after
        or config.last_error
    ):
        return
    config.consecutive_auth_failures = 0
    config.consecutive_network_failures = 0
    config.retry_after = None
    config.last_error = None
    config.last_error_at = None
    config.updated_at = datetime.utcnow()
    session.add(config)
    await session.commit()


async def disable_for_unreadable_credentials(
    session: AsyncSession, account_key: str
) -> None:
    """A4: a credential that cannot be decrypted disables the mailbox.

    Until now such an account merely failed `imap_configured` and was skipped on
    every poll, logging one ERROR line each time and otherwise looking exactly
    like "nothing to do". Skipping was already correct — Fernet is
    authenticated, so a wrong `SECRET_KEY` raises rather than handing a
    connection some byte salad, which is the one thing `docs/mail-safety.md`
    gets wrong about the 2026-09-10 incident. What was missing is that the
    condition is PERMANENT: the plaintext is unrecoverable and the password has
    to be re-entered, so the mailbox belongs in a state the settings screen can
    explain, not in a loop that re-discovers it every five minutes.
    """
    config = await _row(session, account_key)
    if config is None or not config.active:
        return
    config.active = False
    config.disabled_reason = REASON_DECRYPTION
    config.last_error = (
        "Stored credentials could not be decrypted (SECRET_KEY changed). "
        "Re-enter the mailbox password in Settings."
    )
    config.last_error_at = datetime.utcnow()
    config.updated_at = config.last_error_at
    session.add(config)
    await session.commit()
    logger.error(
        "Mail account '%s' disabled: stored credentials are unreadable. "
        "No connection attempt was made.", config.key,
    )
