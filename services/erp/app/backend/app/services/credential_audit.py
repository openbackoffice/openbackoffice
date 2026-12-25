"""Does this non-production database still hold production credentials? (A2)

`docs/mail-safety.md` R2 says a dump must be sanitised on the way into a
non-production stack, and calls that "part of the restore script, not of the
developer's discipline". There was no restore script — the dump that caused the
2026-09-09/10 incident was loaded by hand — so the sanitising lives in
`scripts/sanitize-nonprod-db.sh`, and a script somebody has to remember is
exactly the discipline R2 refuses to rely on.

This module is the half that does not need remembering: every boot outside
production counts what is still there and says so, once, with the command that
fixes it. It does NOT delete anything. Wiping a database as a side effect of
starting an application would be the kind of surprise that gets a guardrail
switched off, and `MAIL_OUTBOUND_ENABLED` (A1) already stops this stack from
using any of it.

⚠️ Counting only, and only counting things that can be USED. `password_hash` is
deliberately absent: it is bcrypt, it has to be cracked before it is worth
anything, and a dev copy nobody can log into is a dev copy nobody keeps.
"""
import logging
from typing import Optional

from sqlalchemy import func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.ai_config import AiTaskConfig
from app.models.app_setting import AppSetting
from app.models.external_calendar import ExternalCalendar
from app.models.mail_account import MailAccountConfig
from app.models.user import User

logger = logging.getLogger(__name__)

SANITIZE_COMMAND = "bash scripts/sanitize-nonprod-db.sh"


async def stored_credential_counts(session: AsyncSession) -> dict[str, int]:
    """How many rows still carry something usable against a live third party.

    Returns every key, zeros included — a caller that only ever sees non-zero
    keys cannot tell "clean" from "this check no longer looks at that table".
    """
    mailboxes = await session.scalar(
        select(func.count()).select_from(MailAccountConfig).where(
            or_(
                MailAccountConfig.imap_password_enc != "",
                MailAccountConfig.smtp_password_enc != "",
            )
        )
    )
    encrypted_settings = await session.scalar(
        select(func.count()).select_from(AppSetting).where(
            AppSetting.key.like(r"%\_enc")  # type: ignore[attr-defined]
        )
    )
    ai_keys = await session.scalar(
        select(func.count()).select_from(AiTaskConfig).where(AiTaskConfig.api_key_enc != "")
    )
    service_tokens = await session.scalar(
        select(func.count()).select_from(User).where(User.service_token_hash.is_not(None))  # type: ignore[union-attr]
    )
    totp_secrets = await session.scalar(
        select(func.count()).select_from(User).where(User.totp_secret_enc.is_not(None))  # type: ignore[union-attr]
    )
    calendars = await session.scalar(
        select(func.count()).select_from(ExternalCalendar).where(ExternalCalendar.url_enc != "")
    )
    return {
        "mailbox passwords": int(mailboxes or 0),
        "encrypted app settings": int(encrypted_settings or 0),
        "AI provider keys": int(ai_keys or 0),
        "service tokens": int(service_tokens or 0),
        "TOTP secrets": int(totp_secrets or 0),
        "calendar addresses": int(calendars or 0),
    }


def describe_leftover_credentials(counts: dict[str, int]) -> Optional[str]:
    """One line naming what is there and how to remove it, or None when clean.

    Split from the query so the wording is testable without a database, and so
    the boot path has nothing in it that can raise.
    """
    present = {name: n for name, n in counts.items() if n > 0}
    if not present:
        return None
    listed = ", ".join(f"{n} {name}" for name, n in sorted(present.items()))
    return (
        f"This is not a production stack, but the database still holds "
        f"credentials that work against live services: {listed}. Outgoing mail "
        f"is blocked (MAIL_OUTBOUND_ENABLED), so nothing is being used — but "
        f"switching that on for a test would arm all of it at once. Remove them "
        f"with: {SANITIZE_COMMAND}  (docs/mail-safety.md, A2)"
    )


async def warn_about_leftover_credentials(session: AsyncSession) -> Optional[str]:
    """Boot-time check. Logs at WARNING and returns the message it logged.

    Never raises: a stack that refuses to start because an audit query failed
    would be a worse outcome than the thing being audited.
    """
    try:
        message = describe_leftover_credentials(await stored_credential_counts(session))
    except Exception:  # pragma: no cover - defensive, never block startup
        logger.warning("Credential audit could not run", exc_info=True)
        return None
    if message:
        logger.warning(message)
    return message
