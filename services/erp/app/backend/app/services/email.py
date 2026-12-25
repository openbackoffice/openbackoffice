"""
Outbound system email (password-reset links, HR notifications).

Separate from the mail module: this account only SENDS, has no inbox and is not
a `mail_accounts` row (see services/system_email.py for why that separation is
deliberate). The address is `someone@example.com` — the existing tagged
ERP-notifications inbox from scoping-decisions.md, not a new one.

Since Session 21 the credentials are a RECORD, resolved by
`system_email.resolve(session)` and handed in by the caller. The `config=None`
default still resolves to `.env`, which keeps every sync path and the test suite
working unchanged.
"""
import logging
from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader

from app.core.templating import markup_autoescape

from app.core.config import settings
from app.services import invitation_template, placeholders
from app.services.mail_smtp import html_to_text
from app.services.system_email import (
    SystemEmailConfig,
    build_message,
    describe_unconfigured,
    env_config,
    send_via,
)

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
# Autoescape policy: `app/core/templating.py` — shared with the PDF environment,
# and see there for what it was doing before B/1 (SEC-B-17). It matters more here
# than anywhere: these strings leave the building. `invitation_email.html.jinja`
# is the one template that deliberately renders raw HTML, and it says `| safe`.
_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=markup_autoescape(),
)

PASSWORD_RESET_EXPIRES_HOURS = 1

#: An invitation uses the SAME token as a reset — one token type, one code path,
#: one place a bug can hide — but a different clock. One hour is right for "I
#: forgot my password", because the person is at the keyboard waiting for the
#: mail. It is useless for an invitation, which gets sent on a Friday evening
#: and read on Monday. Seven days survives a weekend and a day off, and a
#: expired one is one click to resend (the operator’s scope-sync choice, 24-PRE-2).
INVITATION_EXPIRES_DAYS = 7


def send_email(
    to_address: str,
    subject: str,
    html_body: str,
    text_body: str,
    config: Optional[SystemEmailConfig] = None,
) -> None:
    """Send a single email via the system SMTP account. Raises on failure."""
    config = config or env_config()
    message = build_message(config, to_address, subject, html_body, text_body)
    send_via(config, to_address, message)


def send_password_reset_email(
    to_email: str,
    to_name: str,
    reset_token: str,
    config: Optional[SystemEmailConfig] = None,
) -> None:
    config = config or env_config()
    reset_link = f"{settings.frontend_base_url}/reset-password?token={reset_token}"

    if not config.configured:
        # Dev convenience: no SMTP creds set yet — log the link so a developer
        # can carry on without a mail server.
        #
        # Gated on the environment since 24-PRE-2. A reset link is a
        # password-change credential; in production, writing it to the journal
        # turns "can read the logs" into "can take over any account", and it
        # would do so exactly when the mailbox is broken, i.e. when nobody is
        # watching the logs for anything else. Production says why it could not
        # send and stops there.
        if settings.environment == "development":
            logger.warning(
                "System email not configured — password reset link for %s: %s",
                to_email, reset_link,
            )
        else:
            logger.error(
                "Password reset requested for %s but the system mailbox is not "
                "configured: %s. Fix it under Settings, Integrations — the link "
                "is deliberately NOT logged in %s.",
                to_email,
                describe_unconfigured(config),
                settings.environment,
            )
        return

    template = _env.get_template("password_reset_email.html.jinja")
    html_body = template.render(
        name=to_name,
        reset_link=reset_link,
        expires_in_hours=PASSWORD_RESET_EXPIRES_HOURS,
    )
    text_body = (
        f"Hi {to_name},\n\n"
        f"We received a request to reset your OpenBackoffice password.\n"
        f"Open this link to choose a new one (expires in {PASSWORD_RESET_EXPIRES_HOURS} hour(s)):\n"
        f"{reset_link}\n\n"
        f"If you didn't request this, you can ignore this email.\n"
    )

    try:
        send_email(
            to_email, "Reset your OpenBackoffice password", html_body, text_body, config
        )
    except Exception:
        # Never leak SMTP failures to the caller (forgot-password must stay a generic 200
        # to avoid user enumeration) — log server-side so it's still diagnosable.
        logger.exception("Failed to send password reset email to %s", to_email)


def render_invitation(
    *,
    to_name: str,
    inviter_name: str,
    reset_link: str,
    subject: Optional[str] = None,
    body_html: Optional[str] = None,
) -> tuple[str, str, str]:
    """(subject, html_body, text_body) for one invitation.

    Split out of the sender so the settings screen can preview exactly what
    would go out, with the same substitution and the same shell, instead of
    approximating it in the frontend and being subtly wrong.

    `subject`/`body_html` default to the repo suggestion, which keeps this
    callable without a database — the test suite and a fresh checkout both rely
    on that.
    """
    values = invitation_template.values(
        name=to_name,
        inviter_name=inviter_name,
        app_url=settings.frontend_base_url,
        expires_in_days=INVITATION_EXPIRES_DAYS,
        reset_link=reset_link,
    )
    raw_subject = subject or invitation_template.SUGGESTED_SUBJECT
    raw_body = body_html or invitation_template.SUGGESTED_BODY_HTML

    rendered_subject = placeholders.render(raw_subject, values, escape_html=False)
    rendered_body = placeholders.render(raw_body, values, escape_html=True)

    template = _env.get_template("invitation_email.html.jinja")
    html_body = template.render(
        heading=rendered_subject,
        body_html=rendered_body,
        reset_link=reset_link,
        expires_in_days=INVITATION_EXPIRES_DAYS,
    )
    # Derived from the rendered HTML rather than hand-written. Until 24-ONB
    # there was a second, hand-maintained plain-text wording here; the moment
    # the HTML became editable that twin could only drift, and nobody would
    # notice because almost every client shows the HTML part.
    #
    # De-indented per line: html_to_text keeps line structure and drops tags,
    # so the shell's own source indentation would otherwise show up as ragged
    # leading spaces in the text alternative.
    text_body = "\n".join(
        line.strip() for line in html_to_text(html_body).splitlines()
    ).strip()
    return rendered_subject, html_body, text_body


def send_invitation_email(
    to_email: str,
    to_name: str,
    inviter_name: str,
    reset_token: str,
    config: Optional[SystemEmailConfig] = None,
    *,
    subject: Optional[str] = None,
    body_html: Optional[str] = None,
) -> None:
    """Welcome mail with a set-your-password link. Raises on failure.

    The opposite error policy to the reset mail above, and deliberately so:
    `forgot-password` must answer identically whether or not the address exists,
    so it can only log a failure. An invitation is sent BY an admin who is
    looking at the screen, and "the mail did not go out" is the one thing they
    need to be told — otherwise a new colleague waits for a link nobody sent.

    Since 24-ONB the prose is a record an admin edits (see
    services/invitation_template); `subject`/`body_html` are what the caller
    resolved from the database. Omitting them sends the repo suggestion.
    """
    config = config or env_config()
    reset_link = f"{settings.frontend_base_url}/reset-password?token={reset_token}"

    if not config.configured:
        raise RuntimeError(
            "No system mailbox is configured — set one up under Settings, "
            "Integrations before sending invitations."
        )

    rendered_subject, html_body, text_body = render_invitation(
        to_name=to_name,
        inviter_name=inviter_name,
        reset_link=reset_link,
        subject=subject,
        body_html=body_html,
    )
    send_email(to_email, rendered_subject, html_body, text_body, config)
