"""A sender nobody wants mail from any more (MAIL-BLOCK).

One row per MAILBOX, not one global list: the filter rule at the mail host
belongs to a mailbox, and so does the right to see it. A personal mailbox's
block is visible to its owner alone, which follows from resolving the row
through the mailbox (`visible_accounts`) instead of copying the owner here.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

KIND_ADDRESS = "address"
KIND_DOMAIN = "domain"

#: The ERP hides the sender from the moment the row exists. `server_state` only
#: says whether the mail host does so too, i.e. whether Outlook sees the mail.
SERVER_PENDING = "pending"
SERVER_ACTIVE = "active"
SERVER_FAILED = "failed"


class BlockedSender(SQLModel, table=True):
    __tablename__ = "mail_blocked_senders"
    __table_args__ = (
        UniqueConstraint("mail_account_id", "kind", "value", name="uq_mail_blocked_senders"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: CASCADE: without its mailbox a block has no meaning and no owner.
    mail_account_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mail_accounts.id", ondelete="CASCADE"),
            nullable=False, index=True,
        )
    )
    kind: str  # KIND_ADDRESS | KIND_DOMAIN
    #: Lower case. A whole address, or the exact domain after the "@" — never
    #: its subdomains: a shop's receipts and its newsletter often differ in
    #: nothing else.
    value: str
    server_state: str = Field(default=SERVER_PENDING)
    server_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
