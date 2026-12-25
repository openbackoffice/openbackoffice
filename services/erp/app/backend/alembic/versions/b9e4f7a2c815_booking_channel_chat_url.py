"""Booking business channel + guest chat link

Revision ID: b9e4f7a2c815
Revises: e7a2c5f19d84
Create Date: 2026-07-21 17:00:00.000000

the operator (2026-07-21, after the live iCal test): per booking he needs (a) where
the booking CAME FROM as a business channel — direct, airbnb, booking,
referral, or free text (distinct from `source`, which only records how the
row entered the system) — and (b) a deep link to the guest conversation.

Backfill: existing iCal imports know their channel by construction
(ical_airbnb -> airbnb, ical_booking -> booking_com) — the same mapping the
import service now applies on create. Manual rows stay NULL for the user to
fill in.

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'b9e4f7a2c815'
down_revision: Union[str, None] = 'e7a2c5f19d84'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bookings', sa.Column('channel', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('bookings', sa.Column('guest_chat_url', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.execute(
        "UPDATE bookings SET channel = 'airbnb' "
        "WHERE source = 'ical_airbnb' AND channel IS NULL"
    )
    op.execute(
        "UPDATE bookings SET channel = 'booking_com' "
        "WHERE source = 'ical_booking' AND channel IS NULL"
    )


def downgrade() -> None:
    op.drop_column('bookings', 'guest_chat_url')
    op.drop_column('bookings', 'channel')
