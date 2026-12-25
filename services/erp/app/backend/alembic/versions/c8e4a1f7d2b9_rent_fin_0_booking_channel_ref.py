"""RENT-FIN-0: a booking carries its channel's booking number.

Revision ID: c8e4a1f7d2b9
Revises: f2c7a9d4b1e3
Create Date: 2026-12-02

Schema only, no data (the rule for new migrations since ID-3). Existing
bookings get their number from the NightsBridge mails they were imported from,
at runtime: `nightsbridge_mail.backfill_channel_refs`, run by every import pass.
"""
from alembic import op
import sqlalchemy as sa

revision = "c8e4a1f7d2b9"
down_revision = "f2c7a9d4b1e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("channel_ref", sa.String(), nullable=True))
    op.create_index("ix_bookings_channel_ref", "bookings", ["channel_ref"])


def downgrade() -> None:
    op.drop_index("ix_bookings_channel_ref", table_name="bookings")
    op.drop_column("bookings", "channel_ref")
