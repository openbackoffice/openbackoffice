"""Messenger bindings (BOT-1a, D198): which messenger account speaks for which user.

The instance's messenger bot acts AS the user it talks to — the same module and
company rights the browser has, never more (blueprint E90, rule 1). It does so
with an ordinary `api_tokens` row of scope `bot`, so the rights come out of the
one authorization path that already exists (`auth_context` -> `load_permissions`
with `is_read_only=True`). This file holds only what that path cannot know:
which messenger account the token was handed to, and how it got there.

Two tables:

  messenger_pairing_codes  a one-time code the user creates in Settings ->
                           Profile while signed in. Only its sha256 is stored.
                           Ten minutes, single use, claimed by the UPDATE that
                           still carries `used_at IS NULL` (D80/D135 shape), so
                           two bots racing with the same code cannot both win.
  messenger_bindings       the result: messenger + account id -> user, plus the
                           token minted for it. Revoked, never deleted: the row
                           is the record that the account once spoke for the
                           user, which is what you want after a lost phone.

**At most one ACTIVE binding per messenger account** (partial unique index).
A Telegram account that pairs again for the SAME user replaces its binding; for
a DIFFERENT user the pairing is refused, because "this phone now reads a colleague’s
invoices instead of mine" must never be something that happens by accident.
"""
from datetime import datetime
from typing import Optional

import sqlalchemy as sa
from sqlmodel import Field, SQLModel

#: The messengers a binding can name. Nostr joins in BOT-1c.
MESSENGERS = ("telegram",)

#: How long a pairing code is valid. Long enough to pick up the phone, short
#: enough that a code on a screenshot is dead by the time anyone reads it.
PAIRING_CODE_MINUTES = 10


class MessengerPairingCode(SQLModel, table=True):
    __tablename__ = "messenger_pairing_codes"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    code_hash: str = Field(unique=True, index=True)  # sha256 hex, never the code
    messenger: str = Field(default="telegram")
    expires_at: datetime
    used_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class MessengerBinding(SQLModel, table=True):
    __tablename__ = "messenger_bindings"
    __table_args__ = (
        sa.Index(
            "uq_messenger_bindings_active_account",
            "messenger",
            "account_id",
            unique=True,
            postgresql_where=sa.text("revoked_at IS NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    messenger: str
    #: The messenger's stable id of the ACCOUNT (Telegram: the numeric user id,
    #: as text). Not the display name, which its owner can change at will.
    account_id: str
    #: The private chat the bot answers in. In Telegram's private chats it
    #: equals the user id; stored apart so a later messenger may differ.
    chat_id: str
    #: What the account called itself at pairing ("@name" or a first name).
    #: For the user's own list only; nothing authorizes on it.
    display: str = Field(default="", max_length=120)
    api_token_id: int = Field(foreign_key="api_tokens.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    revoked_at: Optional[datetime] = None
    #: user | admin | repaired | account_deactivated — who ended it.
    revoked_reason: Optional[str] = None
