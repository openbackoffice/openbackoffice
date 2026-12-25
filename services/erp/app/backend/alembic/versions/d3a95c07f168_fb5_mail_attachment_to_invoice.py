"""FB5: a mail attachment can point at the draft it was read into

The second supplier-invoice route (the operator, FB5): "da der umweg über den
invoices ordner erstens nicht immer sauber funktioniert und zweitens eigentlich
redundant ist, wenn wir invoices direkt an die im system gepflegte
emailadressen bekommen … rechnungen direkt gelesen und als draft erstellt
werden können."

One nullable column rather than a ledger table like the folder intake's. The
folder pass runs unattended and must never recreate a draft somebody deleted;
this one is a button a person presses, so ON DELETE SET NULL is the right rule
— throwing away a bad draft and reading the attachment again is the repair, not
a thing to prevent.

Revision ID: d3a95c07f168
Revises: b7e42f19c8d3
Create Date: 2026-08-06
"""
from alembic import op
import sqlalchemy as sa

revision = "d3a95c07f168"
down_revision = "b7e42f19c8d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mail_attachments",
        sa.Column("incoming_invoice_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_mail_attachments_incoming_invoice_id",
        "mail_attachments",
        ["incoming_invoice_id"],
    )
    op.create_foreign_key(
        "fk_mail_attachments_incoming_invoice",
        "mail_attachments",
        "incoming_invoices",
        ["incoming_invoice_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_mail_attachments_incoming_invoice", "mail_attachments", type_="foreignkey"
    )
    op.drop_index("ix_mail_attachments_incoming_invoice_id", table_name="mail_attachments")
    op.drop_column("mail_attachments", "incoming_invoice_id")
