"""
Symmetric encryption for credentials the app must be able to REPLAY, not just
verify — mailbox passwords (Session 18). Hashing is wrong here: we have to hand
the plaintext to an IMAP server on every poll.

Key source (D96, scope-sync 2026-07-29): derived from the existing SECRET_KEY
via HKDF-SHA256 rather than a second environment variable. The reasoning is
operational, not cryptographic — a separate MAIL_ENCRYPTION_KEY is one more
value to set on dev AND staging AND in the compose file, and the failure mode
of forgetting it is a feature that breaks silently after the credentials are
already typed in. SECRET_KEY is always present, already the thing that must
stay secret, and already the value whose leak is game over.

The price, documented and accepted: rotating SECRET_KEY invalidates every
stored mailbox password. They have to be re-entered. `SecretDecryptionError`
exists so that shows up as a readable message on the account card instead of a
stack trace during a poll.

The `info` string namespaces this derivation. A second consumer of encrypted
values gets its own info string and therefore its own key, so a value encrypted
for one purpose can never be decrypted by another.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

_INFO = b"bf2.mail_account_credentials.v1"

#: Second consumer (Session SEC-2FA), exactly as the module docstring promised:
#: its own info string, therefore its own derived key. A TOTP secret can never
#: be decrypted by mail code or vice versa.
_INFO_TOTP = b"bf2.totp_secret.v1"

#: Third consumer (CAL-MULTI): the secret address of a subscribed calendar.
_INFO_CALENDAR = b"bf2.calendar_url.v1"


class SecretDecryptionError(RuntimeError):
    """Stored ciphertext could not be read with the current key."""


def _fernet(info: bytes = _INFO) -> Fernet:
    # Not cached: SECRET_KEY is static per process, but tests monkeypatch it to
    # prove the rotation behaviour, and deriving costs microseconds.
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info)
    key = hkdf.derive(settings.secret_key.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a credential for storage. Empty string stays empty (an unset
    password must not become an unreadable blob)."""
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise SecretDecryptionError(
            "Stored credential could not be decrypted — the application secret "
            "changed. Re-enter the mailbox password."
        ) from exc


def encrypt_totp_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet(_INFO_TOTP).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_totp_secret(ciphertext: str) -> str:
    """Fails CLOSED by raising — the login's TOTP step turns this into a refusal,
    never into "no second factor today". After a SECRET_KEY rotation (SEC-ROT
    style) every enrolled account therefore needs break-glass plus re-enrolment;
    that price is documented in recovery.md next to the break-glass procedure,
    the same way mailbox passwords document re-entry."""
    if not ciphertext:
        return ""
    try:
        return _fernet(_INFO_TOTP).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise SecretDecryptionError(
            "Stored TOTP secret could not be decrypted — the application secret "
            "changed. Break-glass and re-enrol (docs/recovery.md)."
        ) from exc


def encrypt_calendar_url(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet(_INFO_CALENDAR).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_calendar_url(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet(_INFO_CALENDAR).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise SecretDecryptionError(
            "The stored calendar address could not be decrypted because the "
            "application secret changed. Enter the address again."
        ) from exc
