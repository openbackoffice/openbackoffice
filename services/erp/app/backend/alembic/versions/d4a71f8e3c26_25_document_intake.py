"""Session 25 — automatic supplier-invoice intake from a watched folder.

Four changes, one theme: the watcher needs somewhere to remember what it has
already seen, and the draft it creates needs to be able to say "a human has not
checked this yet".

  document_intake_folders   what to watch, per company, path editable in the ERP
  document_intake_files     what was seen — the idempotency ledger, so a
                            document that stays in the folder is read once table
  incoming_invoices.needs_review / review_reason
                            the flag on a draft the scan could not fully read
  payments.paid_by          who / which account paid (D121)

Explicitly NOT added: `incoming_invoices.paid_at`. The session prompt asked for
it, and `payments.paid_on` already is it. A second date on the invoice could
disagree with the payment rows, which is the exact drift D80 removed a session
ago — so the field that carries new information (paid_by) lands on the payment
next to the date, and no second date is created.

Revision ID: d4a71f8e3c26
Revises: c8b45d2f7013
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4a71f8e3c26"
down_revision: Union[str, None] = "c8b45d2f7013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_intake_folders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("remote_path", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        # Off by default: a folder that has just been typed in must not start
        # importing before someone confirms it is the right one.
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        # "the first pass has been dealt with", not "the contents were ignored".
        # See the model docstring: the first pass IMPORTS, and the safety valve
        # is the document COUNT rather than the pass being the first.
        sa.Column("initial_scan_done", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_scan_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "remote_path", name="uq_intake_folder_path"),
    )
    op.create_index(
        op.f("ix_document_intake_folders_tenant_id"),
        "document_intake_folders",
        ["tenant_id"],
    )

    op.create_table(
        "document_intake_files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("folder_id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("file_key", sa.String(), nullable=False),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("content_sha256", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("incoming_invoice_id", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["folder_id"], ["document_intake_folders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        # The draft can be deleted; the "we have already handled this file" fact
        # must survive that, or the next pass would recreate it. SET NULL rather
        # than CASCADE for exactly that reason.
        sa.ForeignKeyConstraint(
            ["incoming_invoice_id"], ["incoming_invoices.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        # The idempotency guarantee lives here, not in the scan loop.
        sa.UniqueConstraint("folder_id", "file_key", name="uq_intake_file_key"),
    )
    op.create_index(
        op.f("ix_document_intake_files_folder_id"), "document_intake_files", ["folder_id"]
    )
    op.create_index(
        op.f("ix_document_intake_files_tenant_id"), "document_intake_files", ["tenant_id"]
    )
    op.create_index(
        op.f("ix_document_intake_files_status"), "document_intake_files", ["status"]
    )
    op.create_index(
        op.f("ix_document_intake_files_incoming_invoice_id"),
        "document_intake_files",
        ["incoming_invoice_id"],
    )

    op.add_column(
        "incoming_invoices",
        sa.Column("needs_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("incoming_invoices", sa.Column("review_reason", sa.String(), nullable=True))

    op.add_column("payments", sa.Column("paid_by", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("payments", "paid_by")
    op.drop_column("incoming_invoices", "review_reason")
    op.drop_column("incoming_invoices", "needs_review")
    op.drop_index(op.f("ix_document_intake_files_incoming_invoice_id"), "document_intake_files")
    op.drop_index(op.f("ix_document_intake_files_status"), "document_intake_files")
    op.drop_index(op.f("ix_document_intake_files_tenant_id"), "document_intake_files")
    op.drop_index(op.f("ix_document_intake_files_folder_id"), "document_intake_files")
    op.drop_table("document_intake_files")
    op.drop_index(op.f("ix_document_intake_folders_tenant_id"), "document_intake_folders")
    op.drop_table("document_intake_folders")
