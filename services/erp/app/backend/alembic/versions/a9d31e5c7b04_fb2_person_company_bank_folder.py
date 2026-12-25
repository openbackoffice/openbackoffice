"""FB2: Person and Company get their own bank details, profession, OneDrive folder link.

The columns are the same five bank fields the Tenant and Employee models carry,
so anywhere in the app "how do we pay this counterparty" is one shape and not
three; Person also gains `profession` (the operator’s example: a person, Jaco
a person — small operators for whom opening a Company row is more paperwork than
the contact ever gets) and `website` (missing but obvious). Both grow an
`onedrive_folder_url` for the whole-contact analogue of `crm_notes.document_url`.

All nullable, no backfill — nothing depends on them being populated. The
Company columns are IGNORED on the two own-company cards (D168, mirrored from
the Tenant); the sync stays one-way, so an accidental Bank change in the CRM
side of an own company cannot leak into what Finance prints.

Revision ID: a9d31e5c7b04
Revises: f6d92a318c04
Create Date: 2026-08-04
"""

from alembic import op
import sqlalchemy as sa


revision = "a9d31e5c7b04"
down_revision = "f6d92a318c04"
branch_labels = None
depends_on = None


BANK_COLUMNS = [
    ("bank_name", sa.String()),
    ("bank_account_holder", sa.String()),
    ("bank_account_number", sa.String()),
    ("bank_branch_code", sa.String()),
    ("bank_swift_bic", sa.String()),
]


def upgrade() -> None:
    with op.batch_alter_table("persons") as batch:
        batch.add_column(sa.Column("website", sa.String(), nullable=True))
        batch.add_column(sa.Column("profession", sa.String(), nullable=True))
        for name, kind in BANK_COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))
        batch.add_column(sa.Column("onedrive_folder_url", sa.String(), nullable=True))

    with op.batch_alter_table("companies") as batch:
        for name, kind in BANK_COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))
        batch.add_column(sa.Column("onedrive_folder_url", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("companies") as batch:
        batch.drop_column("onedrive_folder_url")
        for name, _ in reversed(BANK_COLUMNS):
            batch.drop_column(name)

    with op.batch_alter_table("persons") as batch:
        batch.drop_column("onedrive_folder_url")
        for name, _ in reversed(BANK_COLUMNS):
            batch.drop_column(name)
        batch.drop_column("profession")
        batch.drop_column("website")
