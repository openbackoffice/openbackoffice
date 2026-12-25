"""Session 5: rentals core — properties, bookings, checklists, property ledger

Revision ID: e7a2c5f19d84
Revises: d3a9c4f81b22
Create Date: 2026-07-20 12:00:00.000000

The Assets/Rentals backbone (scope-sync 2026-07-20): Property (cross-tenant
badge semantics like the CRM — the operator’s decision, overriding the class-4
assumption), Booking (manual + iCal import, meter readings per guest),
checklist templates/items with shared completion, and the asset-local finance
ledger (deliberately decoupled from the Finance module) that feeds the ROI
math. Partial unique index keeps the auto-derived utility entries to one per
booking+category so recalculation is an upsert.

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'e7a2c5f19d84'
down_revision: Union[str, None] = 'd3a9c4f81b22'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'properties',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('type', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('address', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('gps_lat', sa.Numeric(9, 6), nullable=True),
        sa.Column('gps_lon', sa.Numeric(9, 6), nullable=True),
        sa.Column('bedrooms', sa.Integer(), nullable=True),
        sa.Column('max_guests', sa.Integer(), nullable=True),
        sa.Column('listing_url_airbnb', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('listing_url_booking', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('ical_url_airbnb', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('ical_url_booking', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('electricity_meter_number', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('electricity_price_per_kwh', sa.Numeric(8, 4), nullable=True),
        sa.Column('water_meter_number', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('water_price_per_kl', sa.Numeric(8, 4), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_properties_tenant_id'), 'properties', ['tenant_id'], unique=False)

    op.create_table(
        'property_files',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=False),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('file_path', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('filename', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('mime_type', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('uploaded_at', sa.DateTime(), nullable=False),
        sa.Column('uploaded_by_user_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['uploaded_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_property_files_property_id'), 'property_files', ['property_id'], unique=False)

    op.create_table(
        'bookings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=False),
        sa.Column('guest_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('guest_email', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('guest_phone', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('guests_count', sa.Integer(), nullable=True),
        sa.Column('check_in', sa.Date(), nullable=False),
        sa.Column('check_out', sa.Date(), nullable=False),
        sa.Column('source', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('platform_ref', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('ical_uid', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('ical_summary', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('electricity_meter_start', sa.Numeric(12, 2), nullable=True),
        sa.Column('electricity_meter_end', sa.Numeric(12, 2), nullable=True),
        sa.Column('water_meter_start', sa.Numeric(12, 2), nullable=True),
        sa.Column('water_meter_end', sa.Numeric(12, 2), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('crm_person_id', sa.Integer(), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['crm_person_id'], ['persons.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('property_id', 'ical_uid', name='uq_booking_property_ical_uid'),
    )
    op.create_index(op.f('ix_bookings_property_id'), 'bookings', ['property_id'], unique=False)
    op.create_index(op.f('ix_bookings_check_in'), 'bookings', ['check_in'], unique=False)
    op.create_index(op.f('ix_bookings_status'), 'bookings', ['status'], unique=False)

    op.create_table(
        'checklist_templates',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=True),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_checklist_templates_property_id'), 'checklist_templates', ['property_id'], unique=False
    )

    op.create_table(
        'checklist_template_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('template_id', sa.Integer(), nullable=False),
        sa.Column('title', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('anchor', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('offset_days', sa.Integer(), nullable=False),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['template_id'], ['checklist_templates.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_checklist_template_items_template_id'), 'checklist_template_items',
        ['template_id'], unique=False,
    )

    op.create_table(
        'checklist_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=False),
        sa.Column('booking_id', sa.Integer(), nullable=True),
        sa.Column('template_item_id', sa.Integer(), nullable=True),
        sa.Column('title', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('due_date', sa.Date(), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.Column('completed_by_user_id', sa.Integer(), nullable=True),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['booking_id'], ['bookings.id']),
        sa.ForeignKeyConstraint(['template_item_id'], ['checklist_template_items.id']),
        sa.ForeignKeyConstraint(['completed_by_user_id'], ['users.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_checklist_items_property_id'), 'checklist_items', ['property_id'], unique=False)
    op.create_index(op.f('ix_checklist_items_booking_id'), 'checklist_items', ['booking_id'], unique=False)
    op.create_index(op.f('ix_checklist_items_due_date'), 'checklist_items', ['due_date'], unique=False)

    op.create_table(
        'property_ledger_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=False),
        sa.Column('booking_id', sa.Integer(), nullable=True),
        sa.Column('entry_type', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('category', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
        sa.Column('entry_date', sa.Date(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('is_auto', sa.Boolean(), nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['booking_id'], ['bookings.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_property_ledger_entries_property_id'), 'property_ledger_entries',
        ['property_id'], unique=False,
    )
    op.create_index(
        op.f('ix_property_ledger_entries_booking_id'), 'property_ledger_entries',
        ['booking_id'], unique=False,
    )
    op.create_index(
        op.f('ix_property_ledger_entries_entry_date'), 'property_ledger_entries',
        ['entry_date'], unique=False,
    )
    # One auto utility entry per booking+category (recalc = in-place update).
    op.create_index(
        'uq_property_ledger_auto_booking_category', 'property_ledger_entries',
        ['booking_id', 'category'],
        unique=True,
        postgresql_where=sa.text('is_auto'),
    )


def downgrade() -> None:
    op.drop_index('uq_property_ledger_auto_booking_category', table_name='property_ledger_entries')
    op.drop_index(op.f('ix_property_ledger_entries_entry_date'), table_name='property_ledger_entries')
    op.drop_index(op.f('ix_property_ledger_entries_booking_id'), table_name='property_ledger_entries')
    op.drop_index(op.f('ix_property_ledger_entries_property_id'), table_name='property_ledger_entries')
    op.drop_table('property_ledger_entries')
    op.drop_index(op.f('ix_checklist_items_due_date'), table_name='checklist_items')
    op.drop_index(op.f('ix_checklist_items_booking_id'), table_name='checklist_items')
    op.drop_index(op.f('ix_checklist_items_property_id'), table_name='checklist_items')
    op.drop_table('checklist_items')
    op.drop_index(op.f('ix_checklist_template_items_template_id'), table_name='checklist_template_items')
    op.drop_table('checklist_template_items')
    op.drop_index(op.f('ix_checklist_templates_property_id'), table_name='checklist_templates')
    op.drop_table('checklist_templates')
    op.drop_index(op.f('ix_bookings_status'), table_name='bookings')
    op.drop_index(op.f('ix_bookings_check_in'), table_name='bookings')
    op.drop_index(op.f('ix_bookings_property_id'), table_name='bookings')
    op.drop_table('bookings')
    op.drop_index(op.f('ix_property_files_property_id'), table_name='property_files')
    op.drop_table('property_files')
    op.drop_index(op.f('ix_properties_tenant_id'), table_name='properties')
    op.drop_table('properties')
