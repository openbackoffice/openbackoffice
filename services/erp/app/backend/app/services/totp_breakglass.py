"""Break-glass: taking a second factor off an account that nobody can get into.

**This is the ONLY way back in, and it deliberately has no route.** the operator,
2026-08-07: an admin reset button in the product would be one account that can
strip every second factor in the system, reachable from anywhere the moment the
tunnel opens. So the way back needs a shell on the box — a capability an
attacker on the outside does not have, and one that already implies full access
to the data anyway. The procedure lives in `docs/recovery.md`; the CLI wrapper
is `backend/scripts/totp_breakglass.py`.

`clear_totp` is shared with the self-service disable endpoint on purpose. Two
implementations of "switch this off" would eventually disagree, and the way they
would disagree is predictable: one of them would forget the recovery codes and
leave a back door with a shelf life.
"""
import logging
from datetime import datetime

from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.totp import TotpRecoveryCode, TotpTrustedDevice
from app.models.user import User

logger = logging.getLogger(__name__)


async def clear_totp(user: User, session: AsyncSession) -> None:
    """Back to a one-factor account, leaving nothing that could half-work.

    Does not commit — the caller owns the transaction.
    """
    user.totp_secret_enc = None
    user.totp_enabled_at = None
    user.totp_last_counter = None
    user.totp_pending_token_hash = None
    user.totp_pending_expires_at = None

    now = datetime.utcnow()
    outstanding = (
        await session.exec(
            select(TotpRecoveryCode).where(
                TotpRecoveryCode.user_id == user.id,
                TotpRecoveryCode.used_at == None,  # noqa: E711
                TotpRecoveryCode.invalidated_at == None,  # noqa: E711
            )
        )
    ).all()
    for row in outstanding:
        row.invalidated_at = now
        session.add(row)

    await session.exec(
        sa_delete(TotpTrustedDevice).where(TotpTrustedDevice.user_id == user.id)
    )
    session.add(user)


async def clear_totp_for_email(email: str, session: AsyncSession) -> dict:
    """Look the account up by address and clear it. Commits.

    Returns a small report rather than raising, because the caller is a person
    at a terminal at an awkward moment: "no account with that address" is
    something to read and correct, not a stack trace.

    Deliberately affects EXACTLY ONE account. A break-glass with a
    "--all" would be the master key this design refuses to build.
    """
    user = (await session.exec(select(User).where(User.email == email))).first()
    if not user:
        return {
            "cleared": False,
            "message": f"No account found for {email}. Check the spelling.",
        }
    if not user.totp_enabled_at:
        return {
            "cleared": False,
            "message": (
                f"{email} does not have two-factor authentication on. "
                "Nothing to clear — the sign-in problem is something else."
            ),
        }

    enabled_since = user.totp_enabled_at
    await clear_totp(user, session)
    await session.commit()
    logger.warning(
        "BREAK-GLASS: TOTP cleared for %s (user %s, enabled since %s)",
        email,
        user.id,
        enabled_since,
    )
    return {
        "cleared": True,
        "message": (
            f"Two-factor authentication removed for {email} "
            f"(was on since {enabled_since:%Y-%m-%d %H:%M} UTC). "
            "They sign in with the password alone now, and should set it up "
            "again from Settings, Profile, Security."
        ),
    }
