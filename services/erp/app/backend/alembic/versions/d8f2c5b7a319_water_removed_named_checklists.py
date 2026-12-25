"""Water metering removed; named checklist lists (kinds, rounds, groups)

Revision ID: d8f2c5b7a319
Revises: c6a1d3e8f942
Create Date: 2026-07-21 20:00:00.000000

Rentals finetuning round 1, part B (the operator’s scope answers, 2026-07-21):

(a) Water metering goes ENTIRELY — only one rental has its own water meter,
    not worth running the machinery; water costs are recorded manually in the
    ledger (category utilities_water stays). Verified before writing this:
    no booking carried water readings and no auto water ledger entry existed.
    The is_auto flip below is a defensive no-op guard against rows created
    between check and upgrade (the dev system is in live use).

(b) Named checklists: templates get a kind ("booking" flows vs. "standalone"
    lists like maintenance/amenities) and an optional recurrence interval;
    live items get a group_name snapshot (the list they belong to — survives
    template edits, which null the provenance link). Existing booking items
    are backfilled through their still-intact provenance links.

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'd8f2c5b7a319'
down_revision: Union[str, None] = 'c6a1d3e8f942'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # (a) water out — auto water costs lose their basis, keep them as manual
    # history should any exist (defensive; verified zero at authoring time).
    op.execute(
        "UPDATE property_ledger_entries SET is_auto = FALSE "
        "WHERE category = 'utilities_water' AND is_auto"
    )
    op.drop_column('bookings', 'water_meter_start')
    op.drop_column('bookings', 'water_meter_end')
    op.drop_column('properties', 'water_meter_number')
    op.drop_column('properties', 'water_price_per_kl')

    # (b) named lists
    op.add_column('checklist_templates', sa.Column(
        'kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default='booking'
    ))
    op.add_column('checklist_templates', sa.Column('recurrence_months', sa.Integer(), nullable=True))
    op.add_column('checklist_items', sa.Column('group_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.execute(
        "UPDATE checklist_items ci SET group_name = ct.name "
        "FROM checklist_template_items cti "
        "JOIN checklist_templates ct ON ct.id = cti.template_id "
        "WHERE ci.template_item_id = cti.id AND ci.group_name IS NULL"
    )

    # Seed titles said "electricity/water" — rename only if still unedited.
    op.execute(
        "UPDATE checklist_template_items SET title = 'Read electricity meter (before guest)' "
        "WHERE title = 'Read electricity/water meters (before guest)'"
    )
    op.execute(
        "UPDATE checklist_template_items SET title = 'Read electricity meter (after guest)' "
        "WHERE title = 'Read electricity/water meters (after guest)'"
    )


def downgrade() -> None:
    op.drop_column('checklist_items', 'group_name')
    op.drop_column('checklist_templates', 'recurrence_months')
    op.drop_column('checklist_templates', 'kind')
    op.add_column('properties', sa.Column('water_price_per_kl', sa.Numeric(8, 4), nullable=True))
    op.add_column('properties', sa.Column('water_meter_number', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('bookings', sa.Column('water_meter_end', sa.Numeric(12, 2), nullable=True))
    op.add_column('bookings', sa.Column('water_meter_start', sa.Numeric(12, 2), nullable=True))
