"""Session 16-B: guest-facing receipt links + delivery record

Revision ID: a3e6b90c7d15
Revises: c2f9a71d4b83
Create Date: 2026-07-29

One table, no backfill. Sales that already exist simply have no link yet — the
day-end list mints one on demand, so nothing needs rewriting here.

Written by hand (4e lesson). The column set is the three facts the delivery
record has to keep apart — issued / retrieved / sent — rather than a single
"delivered" boolean, because collapsing them would claim proof the system does
not have: a guest who never scans leaves no retrieval, and "made available" is
not "handed over".

Two things this table deliberately does NOT have:

  expires_at  no expiry (D90). A receipt is a document, not an access grant. This
              is where it parts company with staff_access_tokens (4f), whose
              links write into a live HR workflow and therefore die after 48h.
  a unique constraint on sale_id
              a sale may accumulate several links. The plaintext token cannot be
              recovered after creation, so re-showing the QR means minting again,
              and forcing that to replace the previous row would silently break
              the bookmark of a guest who already scanned.
  revoked_at  offered alongside D90 and declined — more screen for a case that
              will not come up on a receipt for a beer. A dead column waiting for
              a writer is worse than a later migration.
"""
from alembic import op
import sqlalchemy as sa


revision = "a3e6b90c7d15"
down_revision = "c2f9a71d4b83"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "receipt_links",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sale_id", sa.Integer(), nullable=False),
        # sha256 hex of the plaintext, same treatment as staff_access_tokens and
        # users.password_reset_token_hash: a database leak hands out no working
        # links, and the unique index makes the lookup exact.
        sa.Column("token_hash", sa.String(), nullable=False),
        # Fact 1 — issued.
        sa.Column("issued_at", sa.DateTime(), nullable=False),
        sa.Column("issued_by_user_id", sa.Integer(), nullable=True),
        # Fact 2 — retrieved.
        sa.Column("first_retrieved_at", sa.DateTime(), nullable=True),
        sa.Column("last_retrieved_at", sa.DateTime(), nullable=True),
        sa.Column("retrieved_count", sa.Integer(), nullable=False, server_default="0"),
        # Fact 3 — sent, by staff, through their own device's share sheet.
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("sent_channel", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["sale_id"], ["sales.id"]),
        # Nullable + no cascade: purging a user account leaves the delivery
        # record standing and merely unattributed, exactly like sales.seller_user_id.
        sa.ForeignKeyConstraint(["issued_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_receipt_links_sale_id", "receipt_links", ["sale_id"])
    op.create_index("ix_receipt_links_token_hash", "receipt_links", ["token_hash"], unique=True)
    op.create_index("ix_receipt_links_issued_at", "receipt_links", ["issued_at"])


def downgrade() -> None:
    op.drop_table("receipt_links")
