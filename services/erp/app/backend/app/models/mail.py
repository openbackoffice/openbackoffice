"""
Mail module (Session 7): locally-cached copies of IMAP mailboxes plus records
of mails sent through the app. One row per message per account folder.

Multi-account by design: `account_key` names the configured mail account
(services/mail_accounts.py — only "tenant B" exists in Session 7, tenant A is a
phase-2 config addition, not a code change). `tenant_id` is derived from the
account's config at ingest time; mail is tenant-BOUND (class-4 style — a
tenant B inbox is tenant B data, no cross-tenant view).

Dedup key is (account_key, uid, imap_folder) — the session prompt said
(tenant_id, uid, imap_folder), but a tenant may run two accounts one day
(info@ + bookings@) and UIDs are only unique per mailbox+folder, so the
account is the correct scope. Locally-created "Sent" records have uid NULL
(Postgres treats NULLs as distinct, so the constraint ignores them).
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class Mail(SQLModel, table=True):
    __tablename__ = "mails"
    __table_args__ = (
        UniqueConstraint("account_key", "uid", "imap_folder", name="uq_mails_account_uid_folder"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    account_key: str = Field(index=True)  # e.g. "tenant B" — see services/mail_accounts.py
    # IMAP UID within (account, folder). NULL for records created locally on
    # send — those never round-trip through the IMAP poll.
    uid: Optional[int] = Field(default=None)
    imap_folder: str = Field(default="INBOX", index=True)  # "INBOX" | "Sent"

    # RFC-822 headers. message_id indexed: reply-threading looks parents up by it.
    message_id: Optional[str] = Field(default=None, index=True)
    in_reply_to: Optional[str] = None
    # Raw References header of THIS mail — needed to build a standards-correct
    # References chain on outgoing replies (RFC 5322: parent refs + parent id).
    # Named *_header because bare "references" is a reserved SQL word.
    references_header: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # Normalized root Message-ID of the conversation (references[0] falling back
    # to in_reply_to falling back to own message_id) — one value per thread.
    thread_id: str = Field(index=True)

    subject: Optional[str] = None
    from_addr: str = Field(index=True)
    from_name: Optional[str] = None
    to_addrs: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    cc_addrs: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))

    body_html: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    body_text: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # Denormalized count so the inbox list can render a paperclip without an
    # N+1 join; kept in sync at ingest/send time only (attachments are immutable).
    attachment_count: int = Field(default=0)

    received_at: datetime = Field(index=True)  # Date header (fallback: ingest time); send time for Sent
    read_at: Optional[datetime] = None
    replied_at: Optional[datetime] = None
    starred: bool = Field(default=False)
    # Local-only delete (scope-sync 2026-07-23): hides the mail in v2, the
    # server copy is never touched. Reversible flag, no IMAP expunge ever.
    soft_deleted: bool = Field(default=False)

    # Who sent an outbound mail through the app (folder="Sent"); NULL on inbound.
    sent_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    # Session 18 / D94: NULL = shared company mailbox (everyone holding
    # tenant_id sees it — the D29 semantics). Set = a PERSONAL mailbox, visible
    # only to this user. Denormalised at ingest/send from the account config for
    # the same reason tenant_id is: visibility must not depend on a config row
    # that can later be edited, deactivated or deleted. A row whose owner is
    # NULLed by a user purge therefore does not fall back to "shared" —
    # user_purge treats this column as a blocker instead of a clearable stamp.
    owner_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)

    created_at: datetime = Field(default_factory=datetime.utcnow)
