"""FB8: backfill the customer on existing "Send invoice X" reminders

Revision ID: a7c31f9e05b2
Revises: b5f2a8c41d93
Create Date: 2026-08-10

WHAT THIS FIXES
---------------
`_send_reminder_task` has written `links=["/finance/invoices/<id>"]` and
`module="finance"` since FB1, but never a contact. The reminders therefore
showed the TENANT badge where a reader looks for the customer, and never
appeared on the customer's own contact page.

The code no longer does that. This migration is only about the rows that
already exist.

MEASURED ON PRODUCTION BEFORE WRITING THIS (2026-08-10)
-------------------------------------------------------
    ohne_kontakt=10, mit_kontakt=0, gesamt=10, ohne_kontakt_offen=9
    empfaenger_person=0, empfaenger_firma=10, rechnung_fehlt=0

Ten rows, every one resolvable, nine of them still open — which is why this is
a migration rather than a note asking someone to click ten times. It is also
why the query below is written to be a no-op on any row it cannot resolve
with certainty.

⚠️ THIS WRITES DATA. Take a named backup first (docs/known-context.md: the
daily dump carries only the date and a second run the same day OVERWRITES it):

    ssh the bot@192.0.2.10 'bash ~/bf2/deploy/bf2-backup-db.sh'

NO downgrade(), deliberately
----------------------------
The reverse of this migration is not "clear contact_id on these rows". By the
time anyone runs it, some of those tasks may have been linked BY HAND to a
different contact, and a blanket NULL would silently discard that work. There
is no column recording which rows this migration touched, and inventing one to
support an undo nobody has asked for would cost more than the undo is worth.
The forward step is idempotent instead: it only ever fills rows that are still
empty, so running it twice changes nothing.

WHY THE JSONB IS QUERIED ELEMENT-WISE
-------------------------------------
`links` is JSONB and also holds OneDrive URLs. A `LIKE '%/finance/invoices/%'`
on the serialised column would match `https://onedrive…/finance/invoices/…`
and read a foreign id out of somebody's document path. Asking the ARRAY
ELEMENTS with a leading-slash anchor makes an absolute URL structurally unable
to match.
"""
from alembic import op

revision = "a7c31f9e05b2"
down_revision = "b5f2a8c41d93"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # One statement, and every guard in it earns its place:
    #   module = 'finance'        -- only ever written by the system, never by
    #                                the dashboard task form
    #   contact_id IS NULL        -- never overwrite an existing link, which is
    #                                also what makes this idempotent
    #   AND contact_type IS NULL  -- a half-written link is a data question, not
    #                                something to complete by guessing
    #   the invoice must exist    -- the id comes out of a text path; a stale
    #                                link must not produce a dangling contact
    #   recipient must be set     -- both columns are nullable and there is no
    #                                CHECK tying them together
    op.execute(
        """
        UPDATE tasks AS t
        SET contact_id = CASE
                WHEN i.recipient_company_id IS NOT NULL THEN i.recipient_company_id
                ELSE i.recipient_person_id
            END,
            contact_type = CASE
                WHEN i.recipient_company_id IS NOT NULL THEN 'company'
                ELSE 'person'
            END
        FROM invoices AS i
        WHERE t.module = 'finance'
          AND t.contact_id IS NULL
          AND t.contact_type IS NULL
          AND i.id = (
              SELECT (regexp_match(link, '^/finance/invoices/(\\d+)$'))[1]::int
              FROM jsonb_array_elements_text(t.links) AS link
              WHERE link ~ '^/finance/invoices/\\d+$'
              LIMIT 1
          )
          AND (i.recipient_company_id IS NOT NULL OR i.recipient_person_id IS NOT NULL)
        """
    )


def downgrade() -> None:
    """Deliberately empty — see the module docstring.

    Not `raise`, because a downgrade past this point must stay possible for the
    migrations around it; the data simply stays as it is.
    """
