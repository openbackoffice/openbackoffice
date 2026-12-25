"""Cases that need a human, and whether the team has been told (RENT-MAIL-1).

2026-10-14: two NightsBridge bookings waited in the review list and were found
"nur zufällig". The list is a screen nobody opens unless something sends them
there. So every case that needs a human now sends ONE mail to the address in
the instance value `attention_email`, with a link to where it is settled.

The cases themselves are STATES, derived from their own tables on every pass
(`services/attention.open_cases`) — an unmatched booking mail, a guest mail
that missed its whole window, a mailbox the circuit breaker switched off. This
table holds only the one fact a state cannot: that a mail about it left the
building. Same reasoning as `users.notification_digest_last_sent_at` (D150:
events need rows, states do not).

One row per case key, for its whole life:
  * the case appears             → row created, `mailed_at` NULL → mailed
  * the case is settled          → `resolved_at` set, nothing sent
  * the same case appears again  → reopened (`resolved_at`, `mailed_at` back
                                   to NULL) and mailed once more; a mailbox
                                   switched off a second time is news again
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel

#: booking_import — a NightsBridge mail the importer could not settle
#: guest_send     — an automatic guest mail that failed through its whole window
#: mail_account   — a mailbox switched off by the machine (auth / decryption)
#: newsletter_signup — a website sign-up mail that could not be read (NL-WEB-1)
#: newsletter_bounce — a bounce of a mailing, subscriber still active
ATTENTION_KINDS = [
    "booking_import", "guest_send", "mail_account", "newsletter_signup", "newsletter_bounce",
]

#: Sends tried per case before giving up. Hourly, so five hours. A failure here
#: is the system mailbox itself; the bell still shows the case.
MAX_ATTEMPTS = 5


class AttentionAlert(SQLModel, table=True):
    __tablename__ = "attention_alerts"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: "booking_import:7", "guest_send:12", "mail_account:2" — the case's
    #: identity across passes.
    case_key: str = Field(unique=True, index=True)
    kind: str                                   # see ATTENTION_KINDS
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)
    #: What the mail said, kept so the log reads without the source row.
    title: str
    opened_at: datetime = Field(default_factory=datetime.utcnow)
    mailed_at: Optional[datetime] = None
    attempts: int = Field(default=0)
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    resolved_at: Optional[datetime] = Field(default=None, index=True)
