"""4e: employee/contract/review fields for PDF generators

Revision ID: 6324e56b45ef
Revises: a4d7c1e93b25
Create Date: 2026-07-17 07:26:18.064920

Adds the fields the four PDF generators need (contract, employee information form,
review, proof of work certificate). See docs/ROADMAP-STAFF-PHASE2.md -> 4e.

Hand-adjusted after --autogenerate, which produced three things that would have hurt:

1. NOT NULL columns without a server_default. `employees` and `employment_contracts`
   already hold rows, so ADD COLUMN NOT NULL without a default fails outright.
2. `skills_acquired` / `duties` as nullable JSONB. Existing rows would read NULL, but
   EmployeeOut.skills_acquired is a list, not Optional[list] — every GET on a
   pre-existing employee would then fail response validation. Empty list, not NULL.
3. Two unrelated constraint changes (communication_logs.body, tasks.links) dropping
   NOT NULL. That is model/DB drift, not part of this migration, and the direction is
   wrong: the append-only log must not accept empty bodies. Removed here and fixed at
   the model declarations instead, so autogenerate stops proposing it.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel
from sqlalchemy.dialects import postgresql

revision: str = '6324e56b45ef'
down_revision: Union[str, None] = 'a4d7c1e93b25'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── annual_reviews: the employer-side rating (D9) + the OneDrive pointer ──
    # The Proof of Work Certificate reads punctuality/reliability from the most recent
    # completed review; nullable because reviews written before this migration have none
    # (D10 covers that case: the issuer fills them in by hand instead of being blocked).
    op.add_column('annual_reviews', sa.Column('punctuality', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('annual_reviews', sa.Column('reliability', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('annual_reviews', sa.Column('rating_note', sa.Text(), nullable=True))
    op.add_column('annual_reviews', sa.Column('document_url', sqlmodel.sql.sqltypes.AutoString(), nullable=True))

    # ── employees: the Employee Information Form field set ──
    op.add_column('employees', sa.Column('sars_income_tax_ref', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('uif_reference_no', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('date_of_birth', sa.Date(), nullable=True))
    op.add_column('employees', sa.Column('gender', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('marital_status', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('nationality', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('bank_account_holder', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employees', sa.Column('working_hours_per_day', sa.Numeric(precision=4, scale=2), nullable=True))
    # Registration status. Defaults match the model and the reality on the info form:
    # everyone under the earnings threshold is UIF-registered, PAYE is the exception.
    op.add_column('employees', sa.Column(
        'uif_contributor', sa.Boolean(), nullable=False, server_default=sa.text('true')))
    op.add_column('employees', sa.Column(
        'paye_applicable', sa.Boolean(), nullable=False, server_default=sa.text('false')))
    # Empty list, never NULL — see note 2 in the docstring.
    op.add_column('employees', sa.Column(
        'skills_acquired', postgresql.JSONB(astext_type=sa.Text()),
        nullable=False, server_default=sa.text("'[]'::jsonb")))

    # ── employment_contracts: clause 2 (duties), 3 (duration), 4 (hours), 5.1 (13th) ──
    op.add_column('employment_contracts', sa.Column('reports_to', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employment_contracts', sa.Column('department', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employment_contracts', sa.Column('summer_hours', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employment_contracts', sa.Column('winter_hours', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('employment_contracts', sa.Column(
        'duties', postgresql.JSONB(astext_type=sa.Text()),
        nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column('employment_contracts', sa.Column(
        'thirteenth_cheque_eligible', sa.Boolean(), nullable=False, server_default=sa.text('false')))
    # Added nullable first so existing rows survive, then backfilled from the data we
    # already have, then locked down. A blanket 'indefinite' would be a lie for every
    # contract that carries an end_date — and worse, it would produce exactly the
    # combination the API now rejects (indefinite + end_date => 400), so those rows
    # would be unsaveable through the UI afterwards.
    op.add_column('employment_contracts', sa.Column(
        'contract_type', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.execute("""
        UPDATE employment_contracts
           SET contract_type = CASE WHEN end_date IS NULL THEN 'indefinite' ELSE 'fixed_term' END
    """)
    op.alter_column('employment_contracts', 'contract_type', nullable=False,
                    server_default='indefinite')


def downgrade() -> None:
    op.drop_column('employment_contracts', 'contract_type')
    op.drop_column('employment_contracts', 'thirteenth_cheque_eligible')
    op.drop_column('employment_contracts', 'duties')
    op.drop_column('employment_contracts', 'winter_hours')
    op.drop_column('employment_contracts', 'summer_hours')
    op.drop_column('employment_contracts', 'department')
    op.drop_column('employment_contracts', 'reports_to')
    op.drop_column('employees', 'skills_acquired')
    op.drop_column('employees', 'paye_applicable')
    op.drop_column('employees', 'uif_contributor')
    op.drop_column('employees', 'working_hours_per_day')
    op.drop_column('employees', 'bank_account_holder')
    op.drop_column('employees', 'nationality')
    op.drop_column('employees', 'marital_status')
    op.drop_column('employees', 'gender')
    op.drop_column('employees', 'date_of_birth')
    op.drop_column('employees', 'uif_reference_no')
    op.drop_column('employees', 'sars_income_tax_ref')
    op.drop_column('annual_reviews', 'document_url')
    op.drop_column('annual_reviews', 'rating_note')
    op.drop_column('annual_reviews', 'reliability')
    op.drop_column('annual_reviews', 'punctuality')
