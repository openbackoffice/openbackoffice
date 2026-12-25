"""FB4: OneDrive folder link on the personnel file

the operator, after the FB3 deploy: "pro mitarbeiter soll ein ordner verlinkt werden
können." The same column the CRM got in FB2 (`persons.onedrive_folder_url`),
now on `employees` — a URL, never an upload, which is the rule everywhere else
too (D75: the ERP holds no Microsoft credential; D166: EmployeeDocument is
link-only).

It sits beside the per-document links on the Documents tab rather than
replacing them: those point at one contract or one ID scan, this points at the
folder they live in.

Revision ID: c1f74b8e2a09
Revises: a9d31e5c7b04
Create Date: 2026-08-05
"""
from alembic import op
import sqlalchemy as sa

revision = "c1f74b8e2a09"
down_revision = "a9d31e5c7b04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "employees",
        sa.Column("onedrive_folder_url", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("employees", "onedrive_folder_url")
