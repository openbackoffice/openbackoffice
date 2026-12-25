from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
import uuid

import bcrypt
from jose import jwt

from app.core.config import settings


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


PASSWORD_RULES: list[tuple[str, "re.Pattern[str] | None"]] = [
    ("at least 10 characters", None),
    ("one uppercase letter", re.compile(r"[A-Z]")),
    ("one lowercase letter", re.compile(r"[a-z]")),
    ("one number", re.compile(r"[0-9]")),
]


def password_strength_errors(password: str) -> list[str]:
    """Same rule set across every code path that sets a password (create, admin-set,
    self-service change, reset) — v1 was inconsistent (weaker rule just for admin-created
    users), deliberately not repeating that here."""
    errors = []
    if len(password) < 10:
        errors.append("at least 10 characters")
    for label, pattern in PASSWORD_RULES[1:]:
        if not pattern.search(password):
            errors.append(label)
    return errors


def generate_reset_token() -> str:
    return secrets.token_urlsafe(32)


def hash_reset_token(token: str) -> str:
    # sha256, not bcrypt: the token itself is already a high-entropy random value
    # (not a user-chosen password), and a deterministic hash lets the endpoint look
    # it up with a plain WHERE clause instead of scanning+checking every open token.
    return hashlib.sha256(token.encode()).hexdigest()


def hash_opaque_token(token: str) -> str:
    """Same treatment for the SEC-2FA values that are not passwords either:
    recovery codes, the pending-login token, the trusted-device cookie.

    A separate name rather than calling `hash_reset_token` from the TOTP code,
    because these are not reset tokens and a future change to reset-token
    hashing must not silently redefine what is stored in three other tables.
    The implementations are identical today, and that is a coincidence worth
    keeping visible.
    """
    return hashlib.sha256(token.encode()).hexdigest()


# ── Refresh-token storage (SEC-A-08, fixed in B/1) ───────────────────────────
# This used to reuse `hash_password`/`verify_password`, i.e. bcrypt. bcrypt
# TRUNCATES AT 72 BYTES, and a refresh JWT is ~203 bytes long, so the comparison
# only ever covered:
#
#     {"sub":"41","exp":17885322
#      … the rest of exp, the type, and the whole jti were never compared
#
# Measured consequence: two DIFFERENT refresh tokens for the same user issued
# inside the same ~100-second window verified against each other's hash, so a
# rotated token still worked and "Refresh token reuse detected" never fired.
# Nobody could FORGE one — `decode_token` checks the signature first — but the
# rotation guarantee was weaker than it read.
#
# The irony worth keeping: Session 0.5 added the `jti` precisely because tokens
# minted in the same second were otherwise identical. It was there the whole
# time, sitting past byte 72.
#
# sha256 is the right tool for the same reason `hash_reset_token` gives: this is
# a high-entropy random value, not a user-chosen password, so it needs no salt
# and no work factor — it needs to be compared in full.


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify_refresh_token(token: str, stored: str) -> bool:
    """Constant-time compare against the stored digest.

    Returns False for a bcrypt hash left over from before B/1 rather than trying
    to verify it. The effect on a real person is one extra sign-in, once: their
    refresh fails, the SPA sends them to the login form, and the next login
    writes a sha256 digest. Accepting both formats would have meant keeping the
    72-byte comparison alive to do it.
    """
    if not stored or stored.startswith(("$2a$", "$2b$", "$2y$")):
        return False
    return secrets.compare_digest(hash_refresh_token(token), stored)


def create_access_token(subject: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.access_token_expire_minutes
    )
    return jwt.encode(
        {"sub": subject, "exp": expire, "type": "access", "jti": str(uuid.uuid4())},
        settings.secret_key,
        algorithm=settings.algorithm,
    )


def create_refresh_token(subject: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        days=settings.refresh_token_expire_days
    )
    return jwt.encode(
        {"sub": subject, "exp": expire, "type": "refresh", "jti": str(uuid.uuid4())},
        settings.secret_key,
        algorithm=settings.algorithm,
    )


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
