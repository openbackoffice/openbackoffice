"""
Online indemnity submissions from the guest site (GS-1, 2026-10-07).

The website's indemnity form (guest-site.example/guest/indemnity) stores
every submission as a text file on the web host AND mails it to info@tenant B.
The mail is what the ERP reads: that mailbox is already synced into `mails`,
so no new credential, no timer and no access to the web host was needed
(the operator’s choice in the GS-1 scope sync). One row here per submission mail.

What a row does:
  * links the guest to a CRM person (found by email, then phone; created when
    neither matches),
  * names the booking it belongs to (unit slug + arrival ±1 day) — or says
    why it could not: `ambiguous` (more than one stay fits) and `unmatched`
    (none does yet) are left for a human in the review list, and an
    unmatched one is retried on every pass, because the stay is often typed
    into the ERP after the guest filled the form,
  * gives the booking its "Indemnity confirmed ✓" with time and text version.

It is NOT the legal record. The record is the submission on the web host and
the mail itself; this table is the index that makes it usable. Three years
after submission the personal fields are blanked (privacy notice; the operator,
2026-10-08: anonymise, not delete) — `indemnity.anonymize_expired`. The source
MAIL is not touched by that: it lives in the mail module and the IMAP mailbox,
whose deletion is a decision of its own (docs/mail-safety.md).

Tenant: the tenant of the mailbox it arrived in (tenant B). Access follows the
rentals module, cross-tenant like bookings.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

#: matched    — linked to exactly one booking (automatically or by a human)
#: ambiguous  — more than one stay fits; `candidate_booking_ids` lists them
#: unmatched  — no stay fits (yet); retried on every pass
#: test       — a submission the website team marked as a test; never linked
#: unreadable — the mail did not parse; the error says what was missing
INDEMNITY_STATUSES = ["matched", "ambiguous", "unmatched", "test", "unreadable"]


class IndemnitySubmission(SQLModel, table=True):
    __tablename__ = "indemnity_submissions"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: The source mail. Unique — a mail is read exactly once. NULL only after
    #: the mail itself was deleted. All four links below are SET NULL, and
    #: declared here rather than only in the migration, because the test
    #: schema is built from the models: a delete rule that lives only in the
    #: migration is never exercised by the suite.
    mail_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("mails.id", ondelete="SET NULL"),
            nullable=True, unique=True,
        ),
    )

    status: str = Field(default="unmatched", index=True)  # see INDEMNITY_STATUSES
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: True once a human chose the booking; automatic matching then never
    #: touches the row again.
    matched_manually: bool = Field(default=False)

    #: "2026-10-07", from "text version 2026-10-07 (DE, English text prevails)".
    text_version: Optional[str] = None
    #: 'en' | 'de' — the language the guest READ the text in.
    text_language: Optional[str] = None
    unit_slug: Optional[str] = None
    property_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("properties.id", ondelete="SET NULL"),
            nullable=True, index=True,
        ),
    )
    arrival: Optional[date] = None
    departure: Optional[date] = None

    guest_name: Optional[str] = None
    guest_email: Optional[str] = Field(default=None, index=True)
    guest_phone: Optional[str] = None
    adults: Optional[int] = None
    children: Optional[int] = None
    other_adults: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    indemnity_accepted: bool = Field(default=False)
    privacy_accepted: bool = Field(default=False)
    signature: Optional[str] = None
    #: The website's own timestamp, converted to naive UTC like every other
    #: datetime column in this schema.
    submitted_at: Optional[datetime] = Field(default=None, index=True)
    ip_address: Optional[str] = None
    #: Set when the personal fields were blanked after the retention period
    #: (3 years from submission, per the privacy notice; the operator, 2026-10-08:
    #: "nach drei Jahren anonymisieren"). See indemnity.anonymize_expired.
    anonymized_at: Optional[datetime] = None

    person_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("persons.id", ondelete="SET NULL"),
            nullable=True, index=True,
        ),
    )
    booking_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("bookings.id", ondelete="SET NULL"),
            nullable=True, index=True,
        ),
    )
    candidate_booking_ids: list = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
