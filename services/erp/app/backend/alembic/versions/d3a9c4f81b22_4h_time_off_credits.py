"""4h: time-off credits for public-holiday/Sunday work

Revision ID: d3a9c4f81b22
Revises: b7f4e2a91d55
Create Date: 2026-07-20 09:30:00.000000

Session 4h (D21-D24): working a public holiday or Sunday earns a time-off
credit (BCEA s18/s16, converted flat 1:1, fractions in 0.25 steps) with a
per-credit expiry (12 months by contract clause 4.1). Spending happens through
a normal leave request of the new credit_based type `time_off_in_lieu`;
approval writes redemption rows (earliest expiry first). leave_requests learns
half_day so fractional credits have a fractional way out.

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'd3a9c4f81b22'
down_revision: Union[str, None] = 'b7f4e2a91d55'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'time_off_credits',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('employee_id', sa.Integer(), nullable=False),
        sa.Column('worked_on', sa.Date(), nullable=False),
        sa.Column('occasion', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('holiday_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('days', sa.Numeric(4, 2), nullable=False),
        sa.Column('expires_on', sa.Date(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['employee_id'], ['employees.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('employee_id', 'worked_on', name='uq_time_off_credit_employee_day'),
    )
    op.create_index(
        op.f('ix_time_off_credits_employee_id'), 'time_off_credits', ['employee_id'], unique=False
    )

    op.create_table(
        'time_off_redemptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('credit_id', sa.Integer(), nullable=False),
        sa.Column('leave_request_id', sa.Integer(), nullable=False),
        sa.Column('days', sa.Numeric(4, 2), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['credit_id'], ['time_off_credits.id']),
        sa.ForeignKeyConstraint(['leave_request_id'], ['leave_requests.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'credit_id', 'leave_request_id', name='uq_time_off_redemption_credit_request'
        ),
    )
    op.create_index(
        op.f('ix_time_off_redemptions_credit_id'), 'time_off_redemptions', ['credit_id'], unique=False
    )
    op.create_index(
        op.f('ix_time_off_redemptions_leave_request_id'), 'time_off_redemptions',
        ['leave_request_id'], unique=False,
    )

    # Existing rows are all full-day requests; server_default keeps them honest.
    op.add_column(
        'leave_requests',
        sa.Column('half_day', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column('leave_requests', 'half_day')
    op.drop_index(op.f('ix_time_off_redemptions_leave_request_id'), table_name='time_off_redemptions')
    op.drop_index(op.f('ix_time_off_redemptions_credit_id'), table_name='time_off_redemptions')
    op.drop_table('time_off_redemptions')
    op.drop_index(op.f('ix_time_off_credits_employee_id'), table_name='time_off_credits')
    op.drop_table('time_off_credits')
