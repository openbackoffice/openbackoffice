"""Google-Maps link replaces lat/lon; property_links table (OneDrive folders)

Revision ID: c6a1d3e8f942
Revises: b9e4f7a2c815
Create Date: 2026-07-21 18:30:00.000000

Rentals finetuning round 1 (the operator, 2026-07-21): (a) addresses keep the text
field but the two GPS number fields become ONE pasted Google-Maps link —
verified before writing this: no row carried gps values, so a plain drop
loses nothing (downgrade re-adds empty columns); (b) named external links per
property, primarily OneDrive FOLDERS picked via the shared picker — uploads
stay ERP-local, the OneDrive world gets linked alongside (4e link-not-upload
philosophy).

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'c6a1d3e8f942'
down_revision: Union[str, None] = 'b9e4f7a2c815'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('properties', sa.Column('google_maps_url', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.drop_column('properties', 'gps_lat')
    op.drop_column('properties', 'gps_lon')

    op.create_table(
        'property_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('property_id', sa.Integer(), nullable=False),
        sa.Column('label', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('url', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['property_id'], ['properties.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_property_links_property_id', 'property_links', ['property_id'])


def downgrade() -> None:
    op.drop_index('ix_property_links_property_id', table_name='property_links')
    op.drop_table('property_links')
    op.add_column('properties', sa.Column('gps_lat', sa.Numeric(9, 6), nullable=True))
    op.add_column('properties', sa.Column('gps_lon', sa.Numeric(9, 6), nullable=True))
    op.drop_column('properties', 'google_maps_url')
