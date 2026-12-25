"""relationship_uniqueness

Revision ID: 6f7f7ab3d6e2
Revises: 65973d717687
Create Date: 2026-07-02 10:56:19.155350

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision: str = '6f7f7ab3d6e2'
down_revision: Union[str, None] = '65973d717687'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Dedup existing rows before the constraint can be enforced: keep the
    # lowest-id row per (person_id, company_id, case-insensitive role),
    # treating NULL/blank role as its own bucket rather than relying on
    # plain SQL NULL semantics (NULL <> NULL would let blank-role dupes
    # keep slipping through a plain composite unique constraint).
    op.execute("""
        DELETE FROM relationships r
        USING relationships r2
        WHERE r.id > r2.id
          AND r.person_id = r2.person_id
          AND r.company_id = r2.company_id
          AND COALESCE(LOWER(r.role), '') = COALESCE(LOWER(r2.role), '')
    """)
    op.execute("""
        CREATE UNIQUE INDEX ix_relationships_person_company_role
        ON relationships (person_id, company_id, (COALESCE(LOWER(role), '')))
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_relationships_person_company_role")
