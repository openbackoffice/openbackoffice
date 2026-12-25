"""4f: staff access tokens (self-service magic links)

Revision ID: b7f4e2a91d55
Revises: ce118ed98380
Create Date: 2026-07-19 10:20:00.000000

Self-service magic links (Session 4f): staff_access_tokens stores sha256 hashes
of the links sent to employees via WhatsApp/mail, plus leave_requests learns
self_service_token_id so a request filed through such a link is auditable as
employee-filed (created_by_user_id stays NULL there).

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = 'b7f4e2a91d55'
down_revision: Union[str, None] = 'ce118ed98380'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'staff_access_tokens',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('employee_id', sa.Integer(), nullable=False),
        sa.Column('purpose', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('annual_review_id', sa.Integer(), nullable=True),
        sa.Column('token_hash', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('used_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['employee_id'], ['employees.id']),
        sa.ForeignKeyConstraint(['annual_review_id'], ['annual_reviews.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_staff_access_tokens_employee_id'), 'staff_access_tokens', ['employee_id'], unique=False)
    op.create_index(op.f('ix_staff_access_tokens_token_hash'), 'staff_access_tokens', ['token_hash'], unique=True)

    op.add_column('leave_requests', sa.Column('self_service_token_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_leave_requests_self_service_token_id', 'leave_requests',
        'staff_access_tokens', ['self_service_token_id'], ['id'],
    )


def downgrade() -> None:
    op.drop_constraint('fk_leave_requests_self_service_token_id', 'leave_requests', type_='foreignkey')
    op.drop_column('leave_requests', 'self_service_token_id')
    op.drop_index(op.f('ix_staff_access_tokens_token_hash'), table_name='staff_access_tokens')
    op.drop_index(op.f('ix_staff_access_tokens_employee_id'), table_name='staff_access_tokens')
    op.drop_table('staff_access_tokens')
