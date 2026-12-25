"""What the ERP read in the newsletter mailbox, one row per mail (NL-WEB-1).

The guest website mails every newsletter sign-up to a mailbox the ERP polls
(the "Mail-Vertrag" in docs/known-context.md). Bounces of our own mailings land
in the same mailbox. Each such mail becomes ONE row here, so a mail is read
exactly once and the marketing screen can show what became of it.

Two kinds:

  signup  a website form submission. `status` says what it did:
            done        applied to a subscriber (`outcome` says how)
            test        the name carried "(TEST" — the website team's own test
            unreadable  the mail did not carry an address; a needs-you case
                        until somebody dismisses it
  bounce  a delivery failure report for a mail we sent. `status`:
            open        a needs-you case (scope sync 2026-10-14: "nur melden" —
                        the ERP reports it, a human sets the subscriber to
                        'bounced'). Settles itself once the subscriber at
                        `email` is no longer active, or by Dismiss.
            dismissed   a human looked and decided nothing needs doing
  other   anything else that arrived in the newsletter mailbox (a person
          writing to it, an auto-reply). That mailbox is hidden from the Mail
          module, so this row is the only place such a mail is seen: listed on
          the marketing screen with a link to the mail, never a needs-you case
          (spam would make one an hour). `open` until dismissed.

Strictly tenant-bound like the rest of marketing: `tenant_id` is the company of
the mailbox the mail arrived in.

`mail_id` and `subscriber_id` are SET NULL, declared here and not only in the
migration because the test schema is built from the models (the rule of
indemnity.py and booking_mail.py).
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Text
from sqlmodel import Field, SQLModel

INTAKE_KINDS = ["signup", "bounce", "other"]
INTAKE_STATUSES = ["done", "test", "unreadable", "open", "dismissed"]
#: What a 'done' sign-up did to its subscriber.
#:   created      a new subscriber, on the magazine channel only
#:   subscribed   an active subscriber, now also on the magazine channel
#:   reactivated  an unsubscribed or bounced subscriber, active again and on the
#:                magazine channel only (a new sign-up is a new consent)
#:   updated      already on the magazine channel; a missing name or an
#:                'unknown' language was filled in
#:   unchanged    already active and on the magazine channel, nothing to add
INTAKE_OUTCOMES = ["created", "subscribed", "reactivated", "updated", "unchanged"]


class NewsletterIntake(SQLModel, table=True):
    __tablename__ = "newsletter_intake"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: Unique: a mail is read exactly once. NULL only after the mail was deleted.
    mail_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mails.id", ondelete="SET NULL"),
            nullable=True, unique=True,
        ),
    )
    kind: str = Field(index=True)                    # see INTAKE_KINDS
    status: str = Field(index=True)                  # see INTAKE_STATUSES
    outcome: Optional[str] = None                    # see INTAKE_OUTCOMES
    #: The address signed up, or for a bounce the address that failed (NULL
    #: when the report names none we could read). Blanked when the subscriber
    #: is erased.
    email: Optional[str] = Field(default=None, index=True)
    name: Optional[str] = None
    #: 'en' | 'de', from the form.
    language: Optional[str] = None
    #: tenant B-WEB-1: the `Site` field of the company site's form ("tenant-b.example"
    #: on the bot), NULL for the guest website. It decided the channel.
    site: Optional[str] = None
    submitted_at: Optional[datetime] = None
    subscriber_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("newsletter_subscribers.id", ondelete="SET NULL"),
            nullable=True, index=True,
        ),
    )
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    dismissed_at: Optional[datetime] = None
    #: Not a foreign key, the `created_by_user_id` rule of models/marketing.py.
    dismissed_by_user_id: Optional[int] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
