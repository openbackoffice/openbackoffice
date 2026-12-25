"""Session 9: guest-communication automation — guest_message_templates,
guest_message_sends plus bookings.automation_mode/automation_touchpoints.

Revision ID: b2c8e4a97d31
Revises: f4a8c2d91e63
Create Date: 2026-07-24 12:00:00.000000

Templates: property_id NULL = global default set (checklist-template pattern,
D30). The composite unique constraint only covers property-specific rows
(Postgres NULLs are distinct), so a partial unique index guards the global
set — one template per touchpoint per scope, upserts stay race-safe.

Sends: one row per (booking, touchpoint) — the unique constraint IS the
double-send guard for the hourly runner.

bookings.automation_mode defaults to 'off' for every existing row: nothing
ever starts mailing guests because of this migration (hard requirement).

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel
from sqlalchemy.dialects.postgresql import JSONB


revision: str = 'b2c8e4a97d31'
down_revision: Union[str, None] = 'f4a8c2d91e63'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'guest_message_templates',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=True),
        sa.Column('touchpoint', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('subject', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('body_html', sa.Text(), nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('property_id', 'touchpoint', name='uq_guest_template_property_touchpoint'),
    )
    op.create_index(
        op.f('ix_guest_message_templates_property_id'),
        'guest_message_templates', ['property_id'],
    )
    # The global default set (property_id IS NULL) sits outside the composite
    # constraint — this partial index enforces one global row per touchpoint.
    op.create_index(
        'uq_guest_template_global_touchpoint',
        'guest_message_templates', ['touchpoint'],
        unique=True,
        postgresql_where=sa.text('property_id IS NULL'),
    )

    op.create_table(
        'guest_message_sends',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('booking_id', sa.Integer(), nullable=False),
        sa.Column('touchpoint', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('due_date', sa.Date(), nullable=False),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('mail_id', sa.Integer(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['booking_id'], ['bookings.id']),
        sa.ForeignKeyConstraint(['mail_id'], ['mails.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('booking_id', 'touchpoint', name='uq_guest_send_booking_touchpoint'),
    )
    op.create_index(
        op.f('ix_guest_message_sends_booking_id'),
        'guest_message_sends', ['booking_id'],
    )

    # NEVER on by default: every existing booking gets mode 'off'.
    op.add_column(
        'bookings',
        sa.Column('automation_mode', sqlmodel.sql.sqltypes.AutoString(),
                  nullable=False, server_default='off'),
    )
    op.add_column(
        'bookings',
        sa.Column('automation_touchpoints', JSONB(),
                  nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column('bookings', 'automation_touchpoints')
    op.drop_column('bookings', 'automation_mode')
    op.drop_index(op.f('ix_guest_message_sends_booking_id'), table_name='guest_message_sends')
    op.drop_table('guest_message_sends')
    op.drop_index('uq_guest_template_global_touchpoint', table_name='guest_message_templates')
    op.drop_index(op.f('ix_guest_message_templates_property_id'), table_name='guest_message_templates')
    op.drop_table('guest_message_templates')
