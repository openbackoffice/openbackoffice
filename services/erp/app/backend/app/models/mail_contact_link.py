"""
Mail ↔ CRM links, written by the auto-matcher at ingest time (exact address →
domain fallback) or manually via the API. Exactly one of person_id/company_id
is set per row. match_type records HOW the link came about — the UI can show
"auto-matched" vs "linked by hand" and the matcher can safely re-run without
clobbering manual links.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

# "booking": a guest automation mail, linked to its booking's CRM person
# regardless of the address (mail_crm_link.link_booking_guest).
# "booking_relay" (RENT-FIN-0): a mail from or to a Booking.com message relay
# `<reservation no.>-…@guest.booking.com`, linked to the guest of the booking
# carrying that reservation number (mail_crm_link.relay_reservation_number).
MATCH_TYPES = ["exact_from", "exact_to_or_cc", "domain", "manual", "booking", "booking_relay"]


class MailContactLink(SQLModel, table=True):
    __tablename__ = "mail_contact_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    mail_id: int = Field(foreign_key="mails.id", index=True)
    person_id: Optional[int] = Field(default=None, foreign_key="persons.id", index=True)
    company_id: Optional[int] = Field(default=None, foreign_key="companies.id", index=True)
    match_type: str  # one of MATCH_TYPES
    created_at: datetime = Field(default_factory=datetime.utcnow)
