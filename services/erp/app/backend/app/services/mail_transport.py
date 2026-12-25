"""The ONLY place that opens a socket to a mail server (A1).

There used to be five: `mail_imap._fetch_new`, `mail_imap._test_imap_login`,
`mail_smtp._deliver`, `mail_smtp.test_smtp_login` and `system_email.send_via`.
Each instantiated `smtplib`/`imaplib` itself, so each would have had to carry
the guard separately — and the next sender would simply have forgotten it. That
is exactly the instruction in `docs/mail-safety.md` A1: the guard belongs in the
connection factory, not in the jobs.

Three things converge here, not just the guard:

* **The environment gate** (`mail_outbound_allowed`). Outside
  `ENVIRONMENT=production` outgoing mail is OFF until somebody sets
  `MAIL_OUTBOUND_ENABLED=true`. The incident of 2026-09-10 was a second,
  complete bf2 stack on the developer notebook polling the production
  mailboxes until the provider blocked the whole line's IP.
* **The verifying TLS context.** `imaplib` and `smtplib` in Python 3.11 verify
  NO certificate by default; both callers carried their own copy of the same
  line for it.
* **The HELO rule.** Without `local_hostname` a container greets the mail
  server as `[172.19.0.3]`, the private Docker address cp68 recorded verbatim
  in the headers of a mail GMX quarantined on 2026-07-29.

⚠️ `imaplib.IMAP4_SSL` and `smtplib.SMTP*` are reached as MODULE ATTRIBUTES,
never via `from imaplib import IMAP4_SSL`. The mail tests replace
`mail_imap.imaplib.IMAP4_SSL` with a fake, and that is the same module object
as the one here — a bound import would walk straight past it.
"""
import imaplib
import logging
import smtplib
import ssl
from contextlib import contextmanager
from typing import Iterator, Optional

import httpx

from app.core.config import settings
from app.services import instance_arming, outbound_http

logger = logging.getLogger(__name__)

#: Both protocols share one verifying context. Without it, imaplib and smtplib
#: on Python 3.11 accept any certificate.
_SSL_CONTEXT = ssl.create_default_context()


class MailOutboundDisabled(RuntimeError):
    """This stack must not open a mail server connection.

    ⚠️ Deliberately a `RuntimeError` and NOT an `OSError` or an
    `smtplib.SMTPException`. The newsletter send loop catches exactly those two
    per recipient and writes 'failed', so an exception from that family would
    produce 92 tidy failure rows instead of stopping the run. Same reasoning
    that makes the test suite's refusal an `AssertionError`.
    """


class MailInstanceNotArmed(MailOutboundDisabled, instance_arming.InstanceNotArmed):
    """The env gate is open but this machine is not armed for `mail` (SAFE-1b).

    Both parents on purpose: every caller that already treats
    `MailOutboundDisabled` as "not this account's fault, no strike" (the poll
    loop, `mail_health`) handles this the same way without being touched, and
    the 409 handler in `main.py` recognises it as an arming refusal.
    """

    def __init__(self, context: str):
        instance_arming.InstanceNotArmed.__init__(self, "mail", context)


def mail_outbound_allowed() -> bool:
    """May this stack call a mail server at all?

    Production always may — sending mail IS what that stack is for. Everything
    else (development, staging, a test, a script) needs an explicit opt-in. Not
    "configurable off" but off until somebody switches it on: R1 in
    `docs/mail-safety.md`.
    """
    if settings.is_production:
        return True
    return settings.mail_outbound_enabled


#: Once per process, then silent. A poller every five minutes and an hourly
#: digest tick would otherwise turn the log itself into the second problem.
_announced = False


def announce_blocked(context: str) -> None:
    """One INFO line the first time, silence afterwards."""
    global _announced
    if _announced:
        return
    _announced = True
    logger.info(
        "Outgoing mail is disabled in this environment (ENVIRONMENT=%s, "
        "MAIL_OUTBOUND_ENABLED=%s) — %s, and every further mail job will no-op. "
        "Set MAIL_OUTBOUND_ENABLED=true to allow it. See docs/mail-safety.md.",
        settings.environment, settings.mail_outbound_enabled, context,
    )


def _guard(protocol: str, host: str, port: int) -> None:
    """Two gates, AND-linked (SAFE-1b E5): the environment (A1) and the arming
    of this machine for `mail` (R6). Neither replaces the other."""
    if not mail_outbound_allowed():
        announce_blocked(f"a {protocol} connection to {host}:{port} was refused")
        raise MailOutboundDisabled(
            f"{protocol} connection to {host}:{port} refused: outgoing mail is off "
            f"in ENVIRONMENT={settings.environment}. Set MAIL_OUTBOUND_ENABLED=true "
            f"to allow it (docs/mail-safety.md)."
        )
    context = f"a {protocol} connection to {host}:{port}"
    if not instance_arming.allow("mail", context):
        raise MailInstanceNotArmed(context)


@contextmanager
def imap_connection(host: str, port: int, *, timeout: int) -> Iterator[imaplib.IMAP4_SSL]:
    """A connected IMAPS client. The caller logs in — the two users (poll and
    connection test) do different things afterwards."""
    _guard("IMAP", host, port)
    with imaplib.IMAP4_SSL(host, port, timeout=timeout, ssl_context=_SSL_CONTEXT) as client:
        yield client


@contextmanager
def smtp_connection(
    host: str,
    port: int,
    *,
    timeout: int,
    local_hostname: Optional[str] = None,
    use_tls: bool = True,
) -> Iterator[smtplib.SMTP]:
    """A connected SMTP client with TLS already negotiated. The caller logs in.

    Port 465 means implicit TLS (`SMTP_SSL`); anything else is plain with an
    optional STARTTLS upgrade. That split is the provider's rule, not ours, and
    it is why the port is a field rather than a checkbox.

    `use_tls` applies to the STARTTLS branch only; on 465 TLS is the connection
    itself and the parameter carries no meaning.
    """
    _guard("SMTP", host, port)
    if port == 465:
        with smtplib.SMTP_SSL(
            host, port, timeout=timeout, context=_SSL_CONTEXT,
            local_hostname=local_hostname,
        ) as server:
            yield server
    else:
        with smtplib.SMTP(
            host, port, timeout=timeout, local_hostname=local_hostname,
        ) as server:
            if use_tls:
                server.starttls(context=_SSL_CONTEXT)
            yield server


#: cPanel's webmail service. It answers cPanel's own API for ONE mailbox, with
#: that mailbox's password, so no key to the whole hosting account is needed.
WEBMAIL_PORT = 2096


@contextmanager
def webmail_client(host: str, *, timeout: int) -> Iterator[httpx.Client]:
    """HTTPS client for the mail host's filter API (MAIL-BLOCK).

    Not a mail protocol, but it logs in to the same server with the same
    password, so a wrong one counts towards the same IP ban. Hence the same
    guard. Redirects stay off: a login page is an answer, not a detour.
    """
    _guard("webmail", host, WEBMAIL_PORT)
    with outbound_http.sync_client(
        "mail", context=f"a webmail connection to {host}",
        base_url=f"https://{host}:{WEBMAIL_PORT}", timeout=timeout, follow_redirects=False,
    ) as client:
        yield client
