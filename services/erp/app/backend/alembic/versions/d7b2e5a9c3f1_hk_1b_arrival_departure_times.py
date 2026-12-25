"""HK-1b: agreed arrival and departure time on a booking.

Revision ID: d7b2e5a9c3f1
Revises: c4e9a2d7f1b3
Create Date: 2026-10-16

the operator, after the first look at the week view (2026-10-16): the calendar's
24-hour grid makes no sense for rentals, but the check-in and check-out
window does — "wenn ein Gast schreibt, er kommt ca. um 16 Uhr an, oder ein
anderer muss bereits um 9 statt um 10 auschecken, dann gibt es dafür ein
Feld und es wird im Kalender übernommen". Standard 15:00 in, 10:00 out, per
guest changeable.

Two nullable columns: NULL is the house rule (constants in
`app/models/booking.py`), so existing bookings need no backfill and a later
change of the rule reaches every stay without one.
"""
import sqlalchemy as sa
from alembic import op

revision = "d7b2e5a9c3f1"
down_revision = "c4e9a2d7f1b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("arrival_time", sa.Time(), nullable=True))
    op.add_column("bookings", sa.Column("departure_time", sa.Time(), nullable=True))


def downgrade() -> None:
    op.drop_column("bookings", "departure_time")
    op.drop_column("bookings", "arrival_time")
