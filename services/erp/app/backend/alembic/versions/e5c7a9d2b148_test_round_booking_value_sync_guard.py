"""Test-round fixes: booking value, sync guard flag, link categories

Revision ID: e5c7a9d2b148
Revises: d8f2c5b7a319
Create Date: 2026-07-23 13:30:00.000000

the operator’s rentals test round (2026-07-23, testing_rentalsV1.odt):

- bookings.booking_value: what the guest pays — derives an auto income ledger
  entry (category from the channel), the ROI numerator he was missing.
- bookings.user_modified: set on the first manual edit/cancel of an imported
  booking; from then on the iCal sync only follows date moves and never
  touches status/summary or auto-cancels (the sync had reverted his curated
  guest data back to "CLOSED - Not available").
- property_links.category: 'general' (Files tab, OneDrive folders) vs.
  'booking_admin' (master data — direct links to the platforms' reservation
  admin pages: Airbnb / Booking.com / Hodlstay / …).

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'e5c7a9d2b148'
down_revision: Union[str, None] = 'd8f2c5b7a319'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bookings', sa.Column('booking_value', sa.Numeric(12, 2), nullable=True))
    op.add_column('bookings', sa.Column(
        'user_modified', sa.Boolean(), nullable=False, server_default=sa.false()
    ))
    op.add_column('property_links', sa.Column(
        'category', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default='general'
    ))


def downgrade() -> None:
    op.drop_column('property_links', 'category')
    op.drop_column('bookings', 'user_modified')
    op.drop_column('bookings', 'booking_value')
