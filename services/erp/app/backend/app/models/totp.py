"""Second-factor storage (Session SEC-2FA, T-2 of the tunnel sequence).

Two tables next to three columns on `users` (see user.py). The split follows
what each value IS:

  * the TOTP secret is ONE replayable credential per user -> a column,
    encrypted like a mailbox password (core/secrets.py, its own HKDF info
    string).
  * recovery codes are MANY one-shot credentials with a consumption history
    -> rows. A used code keeps its row (`used_at` is the audit trail the
    prompt asks for); a regenerated set marks the old rows `invalidated_at`
    instead of deleting them, so "when was which code burned" stays
    answerable after the fact.
  * trusted devices are MANY per user (a colleague reads on more than one
    machine - the same fact that put `theme` on the account) -> rows, each
    a hashed random token that a browser holds as an HttpOnly cookie for
    seven days (the operator, 2026-08-08: 7, not 30).

Everything here stores sha256 digests, never the value itself - the same
pattern as reset tokens (D175) and the 4f magic link: high-entropy random
values need no bcrypt work factor, and a digest lets the login look them up
with a plain WHERE clause.

`ondelete="CASCADE"` sits HERE and not only in the migration, deliberately:
the test schema is built from these models, so a delete rule that lived only
in the migration would never be tested (documented lesson, testsuite-schema).
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel


class TotpRecoveryCode(SQLModel, table=True):
    __tablename__ = "totp_recovery_codes"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    #: sha256 of the normalized code (upper-case, separators stripped).
    code_hash: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    #: Set exactly once, when the code signs somebody in or authorizes a
    #: disable/regenerate. A used code is dead; the row is its receipt.
    used_at: Optional[datetime] = None
    #: Set when a NEW set is generated (or TOTP is disabled) while this code
    #: was still unused. Dead as well, but distinguishable from "spent".
    invalidated_at: Optional[datetime] = None


class TotpTrustedDevice(SQLModel, table=True):
    __tablename__ = "totp_trusted_devices"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    #: sha256 of the 256-bit token the browser holds. The cookie is HttpOnly,
    #: so unlike the access token it is not readable from a hijacked page.
    token_hash: str
    #: Trimmed User-Agent at issue time. A label for the profile screen, not
    #: an identity - two Chromes look alike, and that is fine.
    user_agent: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    #: Hard expiry, seven days from issue. No sliding window: a device that
    #: keeps being used still re-asks for a code once a week.
    expires_at: datetime
