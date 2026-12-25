"""FB10 Teil 2a: rentals back-link on the ledger + honest attachment counts

Revision ID: c7e4a1b93d52
Revises: b3d1f9a27c04
Create Date: 2026-08-13

WHY — the rentals back-link (IMP3)
----------------------------------
A supplier bill the operator paid for the tenant A furnishing is money that went
into a rental, but Finance and Rentals are deliberately decoupled
(models/property_ledger.py: "No property_id on Invoice/IncomingInvoice, no link
in either direction"), so the only way to make it count towards that property's
ROI was to type the amount a second time — where it then sat with no connection
to the document it came from.

The link goes on the LEDGER, pointing back at the receipt. That keeps the
decision intact: Finance still knows nothing about properties, and the ROI still
reads exactly one table.

ON DELETE SET NULL mirrors mail_attachments.incoming_invoice_id. Both delete
paths on the invoice refuse while an assignment exists (409), so this only
catches a route nobody thought of — and the survivable outcome there is a ledger
entry that lost its receipt, never a 500 or a vanished booking.

The partial unique index is the real rule: ONE ledger entry per invoice, v1 has
no split across properties, and it belongs in the database because a double
click is exactly how the second entry would be born.

WHY — the attachment counts
---------------------------
`mails.attachment_count` drives the paperclip in the list, and it counted every
stored part — including the inline images the body embeds via cid:. Measured on
production: the operator’s reply to a supplier showed ONE attachment, his Outlook
signature logo, which read as "the mail module swallowed my PDF"; a newsletter
in the same mailbox contributed thirteen layout GIFs, and a PayGate confirmation
one zero-byte tracking pixel.

The ingest now counts what a person would call an attachment. This backfills the
rows already stored, using the same test the code uses: referenced by the body,
or empty. NOTHING IS DELETED — every part stays on disk and downloadable, and
the frontend applies the same rule when it decides what to show. A count is a
claim about the mail; the files are evidence, and evidence is not tidied away.
"""
from alembic import op
import sqlalchemy as sa


revision = "c7e4a1b93d52"
down_revision = "b3d1f9a27c04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "property_ledger_entries",
        sa.Column("incoming_invoice_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_property_ledger_incoming_invoice",
        "property_ledger_entries",
        "incoming_invoices",
        ["incoming_invoice_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_property_ledger_entries_incoming_invoice_id",
        "property_ledger_entries",
        ["incoming_invoice_id"],
    )
    op.create_index(
        "uq_property_ledger_incoming_invoice",
        "property_ledger_entries",
        ["incoming_invoice_id"],
        unique=True,
        postgresql_where=sa.text("incoming_invoice_id IS NOT NULL"),
    )

    # Recount existing mails. The LIKE mirrors is_inline_referenced() in
    # services/mail_imap.py — an image is inline when the body actually uses its
    # cid, not merely when it carries a Content-ID (some clients tag every part,
    # and one the body never references is a real attachment).
    op.execute(
        """
        UPDATE mails m
           SET attachment_count = (
               SELECT count(*)
                 FROM mail_attachments a
                WHERE a.mail_id = m.id
                  AND a.size_bytes > 0
                  AND NOT (
                        a.content_id IS NOT NULL
                    AND m.body_html IS NOT NULL
                    AND m.body_html LIKE '%cid:' || a.content_id || '%'
                  )
           )
         WHERE EXISTS (SELECT 1 FROM mail_attachments a WHERE a.mail_id = m.id)
        """
    )


def downgrade() -> None:
    # The counts are not restored: the old numbers counted inline images, and
    # recreating that on the way down would mean re-introducing the bug on
    # purpose. The attachment rows themselves were never touched, so a recount
    # in either direction is derivable from them at any time.
    op.drop_index("uq_property_ledger_incoming_invoice", table_name="property_ledger_entries")
    op.drop_index(
        "ix_property_ledger_entries_incoming_invoice_id",
        table_name="property_ledger_entries",
    )
    op.drop_constraint(
        "fk_property_ledger_incoming_invoice",
        "property_ledger_entries",
        type_="foreignkey",
    )
    op.drop_column("property_ledger_entries", "incoming_invoice_id")
