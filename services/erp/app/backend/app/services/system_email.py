"""Where the SYSTEM mailbox credentials come from (Session 21).

`someone@example.com` is the address the ERP itself writes from: password-reset
links and HR notifications. Until now it lived only in `.env` and on the host —
the third credential to follow that pattern, after the mailboxes (Session 18)
and the LLM key (Session 20), and it is dissolved here for the same reason
the operator gave both times: a credential you have to SSH in to change is a
credential that silently expires.

Resolution order per field, deliberately identical to the other two:

    stored setting  ->  environment

The environment stays a working fallback rather than a legacy path — a fresh
checkout and the test suite keep working without anyone clicking through a
settings screen first. The database simply shadows it.

**This is NOT a mailbox in the mail module, and must not become one.** It has no
IMAP, no inbox and no thread; it only sends. `someone@example.com` is
excluded from the ERP entirely on the operator’s instruction (2026-07-28), and
`erp@` sits deliberately outside `mail_accounts` so nobody polls it into a
shared inbox where three users would read password-reset mails addressed to each
other. The guest automation is a separate path again: it sends through the
company mailbox of the property's company, never through this account.
"""
import logging
import smtplib
from dataclasses import dataclass, field
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.secrets import SecretDecryptionError, decrypt_secret
from app.models.app_setting import AppSetting
from app.services.mail_health import AUTH_FAILURE_LIMIT, is_auth_error
from app.services.mail_transport import smtp_connection

logger = logging.getLogger(__name__)

# AppSetting keys. `_enc` on the password is load-bearing: `GET /settings`
# filters on that suffix, so the ciphertext can never ride along in the generic
# list every module-holding user may read.
KEY_HOST = "system_email_host"
KEY_PORT = "system_email_port"
KEY_USER = "system_email_user"
KEY_CREDENTIAL = "system_email_password_enc"
KEY_FROM_EMAIL = "system_email_from_email"
KEY_FROM_NAME = "system_email_from_name"
KEY_USE_TLS = "system_email_use_tls"

SYSTEM_EMAIL_KEYS = (
    KEY_HOST,
    KEY_PORT,
    KEY_USER,
    KEY_CREDENTIAL,
    KEY_FROM_EMAIL,
    KEY_FROM_NAME,
    KEY_USE_TLS,
)


@dataclass(frozen=True)
class SystemEmailConfig:
    host: str
    port: int
    user: str
    #: ⚠️ `repr=False`, and THIS object is the one that proved why it is needed.
    #:
    #: On 2026-09-10 the `captured_mail` fixture in `test_login_hardening.py`
    #: failed its `assert env_config().configured` — because `SMTP_HOST` had been
    #: emptied by hand while the mail incident was being contained. pytest
    #: explains a failed assertion by printing the object, so the live password
    #: of `someone@example.com` went into the test output in plain text, five
    #: times in one run, on the account the invoices go out on.
    #:
    #: The lesson is not "be careful what you log". Nobody logged anything: the
    #: test framework printed it. The only reliable answer is that the value is
    #: not in the repr to begin with.
    password: str = field(repr=False)
    from_email: str
    from_name: str
    use_tls: bool
    #: True when the password in effect came from the database rather than the
    #: environment. Labels the settings screen; never decides anything.
    password_from_settings: bool = False
    #: False when a stored password cannot be decrypted (SECRET_KEY rotated).
    #: Same philosophy as a mail account: it still resolves and still says who it
    #: is, it just cannot send, and the screen can explain why.
    credentials_readable: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.password and self.credentials_readable)


def env_config() -> SystemEmailConfig:
    """What `.env` alone says. Also the answer for callers with no session —
    the test suite and any future sync path."""
    return SystemEmailConfig(
        host=settings.smtp_host or "",
        port=settings.smtp_port,
        user=settings.smtp_user or "",
        password=settings.smtp_password or "",
        from_email=settings.smtp_from_email or settings.smtp_user or "",
        from_name=settings.smtp_from_name,
        use_tls=settings.smtp_use_tls,
    )


async def load_stored(session: AsyncSession) -> dict[str, str]:
    rows = (
        await session.exec(
            select(AppSetting).where(AppSetting.key.in_(SYSTEM_EMAIL_KEYS))  # type: ignore[attr-defined]
        )
    ).all()
    return {row.key: (row.value or "") for row in rows}


def _int(value: str, fallback: int) -> int:
    """A stored port that is not a number falls back rather than crashing the
    send path. The field is validated on write; this guards a hand-edited row."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _bool(value: str, fallback: bool) -> bool:
    if value == "":
        return fallback
    return value.lower() in ("1", "true", "yes", "on")


def resolve_from(stored: dict[str, str]) -> SystemEmailConfig:
    env = env_config()
    stored_password = stored.get(KEY_CREDENTIAL) or ""
    password = ""
    readable = True
    if stored_password:
        try:
            password = decrypt_secret(stored_password)
        except SecretDecryptionError:
            logger.error(
                "System email: the stored password is unreadable — SECRET_KEY "
                "changed. It must be re-entered in Settings -> Integrations."
            )
            readable = False
    return SystemEmailConfig(
        host=stored.get(KEY_HOST) or env.host,
        port=_int(stored.get(KEY_PORT, ""), env.port),
        user=stored.get(KEY_USER) or env.user,
        password=password or (env.password if not stored_password else ""),
        from_email=stored.get(KEY_FROM_EMAIL) or stored.get(KEY_USER) or env.from_email,
        from_name=stored.get(KEY_FROM_NAME) or env.from_name,
        use_tls=_bool(stored.get(KEY_USE_TLS, ""), env.use_tls),
        password_from_settings=bool(stored_password),
        credentials_readable=readable,
    )


async def resolve(session: AsyncSession) -> SystemEmailConfig:
    return resolve_from(await load_stored(session))


class SystemEmailAuthBlocked(RuntimeError):
    """The system mailbox is refusing to authenticate; stop trying.

    A `RuntimeError` for the same reason `MailOutboundDisabled` is one: the
    notification and digest paths catch `Exception` around a send and carry on,
    and this has to reach a log line rather than become a silent "sent zero".
    """


class _AuthBreaker:
    """Three `535`s in a row and this account stops dialling until something
    changes.

    Deliberately process-local rather than a row with columns, unlike the
    per-account breaker in `mail_health`: this configuration is a handful of
    `app_settings` rows plus `.env`, and `send_via` is synchronous with no
    session to write through. It is keyed on the credentials themselves, so
    correcting the password in Settings clears the breaker on the next send
    without anybody having to remember it exists — the situation where a person
    fixes the cause is exactly the situation where a manual reset gets forgotten.

    What it buys is the failure the incident actually produced: the hourly
    digest tick and the notification path answering `535` once an hour, forever.
    """

    def __init__(self) -> None:
        self._fingerprint: Optional[tuple[str, int, str, str]] = None
        self._failures = 0

    @staticmethod
    def _key(config: SystemEmailConfig) -> tuple[str, int, str, str]:
        return (config.host, config.port, config.user, config.password)

    def check(self, config: SystemEmailConfig) -> None:
        if self._fingerprint != self._key(config):
            # Different credentials — a different question, so no verdict yet.
            self._fingerprint = None
            self._failures = 0
            return
        if self._failures >= AUTH_FAILURE_LIMIT:
            raise SystemEmailAuthBlocked(
                f"The system mailbox ({config.user}) was refused "
                f"{self._failures} times in a row. Sending is paused until the "
                f"password is corrected in Settings -> Integrations. Retrying a "
                f"rejected login is what gets the server's IP blocked "
                f"(docs/mail-safety.md)."
            )

    def record_auth_failure(
        self, config: SystemEmailConfig, exc: BaseException
    ) -> None:
        key = self._key(config)
        if self._fingerprint != key:
            self._fingerprint = key
            self._failures = 0
        self._failures += 1
        level = logger.error if self._failures >= AUTH_FAILURE_LIMIT else logger.warning
        level(
            "System mailbox %s: authentication failed (%d of %d before sending "
            "is paused): %s",
            config.user, self._failures, AUTH_FAILURE_LIMIT, exc,
        )

    def record_success(self) -> None:
        self._fingerprint = None
        self._failures = 0


_auth_breaker = _AuthBreaker()


def send_via(config: SystemEmailConfig, to_address: str, message: MIMEMultipart) -> None:
    """The one place that sends AS the system account.

    The socket itself comes from `mail_transport.smtp_connection` since A1 — the
    port-465 split, the verifying TLS context and the outbound guard live there
    now. This function keeps the part that is specific to this account: an
    envelope sender that is `erp@`, and a circuit breaker of its own.

    ⚠️ The breaker is process-local, unlike the per-account one on
    `mail_accounts`, and the difference is structural rather than laziness: this
    configuration is a handful of `app_settings` rows plus `.env`, not a row
    with columns to count on, and this function is synchronous with no session
    to write through. What it does buy is the thing that actually went wrong —
    the hourly digest tick and the notification path stop hammering a `535`
    after three tries instead of once per hour forever. A restart or a changed
    configuration clears it, which is also when a wrong password plausibly got
    fixed.
    """
    _auth_breaker.check(config)
    try:
        with smtp_connection(
            config.host, config.port, timeout=10, use_tls=config.use_tls,
        ) as server:
            server.login(config.user, config.password)
            server.sendmail(config.from_email, [to_address], message.as_string())
    except smtplib.SMTPAuthenticationError as exc:
        _auth_breaker.record_auth_failure(config, exc)
        raise
    except smtplib.SMTPException as exc:
        # Everything that is NOT an authentication refusal. A greylisting, a
        # refused recipient or a dropped connection says nothing about the
        # credentials, and counting it towards the breaker would disable the
        # system mailbox over a bad afternoon at the provider.
        if is_auth_error(exc):
            _auth_breaker.record_auth_failure(config, exc)
        raise
    else:
        _auth_breaker.record_success()


def build_message(
    config: SystemEmailConfig,
    to_address: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{config.from_name} <{config.from_email}>"
    msg["To"] = to_address
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    return msg


def send_test_email(config: SystemEmailConfig, to_address: str) -> None:
    """Prove the settings actually work, from the screen that just saved them.

    Deliberately not silent-on-failure like the notification paths: the whole
    point of pressing this button is to hear about the failure.
    """
    text_body = (
        "This is a test message from OpenBackoffice.\n\n"
        f"If you are reading it, the system mailbox ({config.from_email}) can "
        "send. Password resets and notifications will reach their recipients.\n"
    )
    html_body = (
        "<p>This is a test message from OpenBackoffice.</p>"
        f"<p>If you are reading it, the system mailbox (<strong>{config.from_email}</strong>) "
        "can send. Password resets and notifications will reach their recipients.</p>"
    )
    message = build_message(
        config, to_address, "OpenBackoffice test message", html_body, text_body
    )
    send_via(config, to_address, message)


def describe_unconfigured(config: Optional[SystemEmailConfig]) -> str:
    """Why sending is off, in words a person can act on."""
    if config is None:
        return "No system mailbox is configured."
    if not config.credentials_readable:
        return (
            "The stored password cannot be decrypted (the server key changed). "
            "Re-enter it in Settings -> Integrations."
        )
    missing = [
        label
        for label, value in (("SMTP server", config.host), ("username", config.user),
                             ("password", config.password))
        if not value
    ]
    if missing:
        return "The system mailbox is missing its " + ", ".join(missing) + "."
    return "The system mailbox is configured."
