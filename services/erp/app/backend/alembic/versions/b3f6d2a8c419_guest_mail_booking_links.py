"""Guest mails already sent get their link to the booking's CRM person.

Revision ID: b3f6d2a8c419
Revises: c3e8a1f5d7b2
Create Date: 2026-10-11

Until here a sent guest mail reached the contact page only through the address
matcher, and that misses whenever the booking's address differs from the one
on the (create-only) CRM person. Found with Paul Heyn's booking confirmation on
2026-10-11. The code now links every guest mail to its booking's person
(`mail_crm_link.link_booking_guest`); this backfills the mails sent before.

Only where the send row names its Sent record, the booking names a person that
still exists, and that link is not there yet. Idempotent by the NOT EXISTS.

Downgrade removes nothing: the links are data, and a link the matcher or a
human would also have made is indistinguishable once it exists.
"""
from alembic import op

revision = "b3f6d2a8c419"
down_revision = "c3e8a1f5d7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO mail_contact_links (mail_id, person_id, match_type, created_at)
        SELECT DISTINCT s.mail_id, b.crm_person_id, 'booking', now()
        FROM guest_message_sends s
        JOIN bookings b ON b.id = s.booking_id
        JOIN persons p ON p.id = b.crm_person_id
        JOIN mails m ON m.id = s.mail_id
        WHERE s.mail_id IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM mail_contact_links l
            WHERE l.mail_id = s.mail_id AND l.person_id = b.crm_person_id
          )
        """
    )


def downgrade() -> None:
    pass
