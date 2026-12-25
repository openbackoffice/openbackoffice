"""Session 26: onboarding submissions, photos, emergency contact, link flag

Revision ID: f1c8a4d20e77
Revises: e4a17c2b98d1
Create Date: 2026-08-12

WHAT THIS ADDS
--------------
Two new tables, three columns on `employees`, one on `staff_access_tokens`.

`onboarding_submissions` is the reason the rest exists: it is where a new hire's
own answers land, so that the public endpoint never writes into `employees`.
Nothing here is a personnel record — HR transfers it field by field through the
authenticated update path, and only THAT write reaches the file, the change log
and the CRM card.

THE PARTIAL UNIQUE INDEX IS THE ONE THING TO GET RIGHT
------------------------------------------------------
`uq_onboarding_submission_open_per_employee` is unique over `employee_id` but
ONLY where status is 'draft' or 'submitted'. A plain UNIQUE constraint would be
correct exactly once: after the first transfer, the closed row (kept as a record
of the process) would block every later submission for the same person — a
re-hire, or a second attempt after a rejection — forever, with an error message
about a constraint nobody would connect to the cause.

`onboarding_photos.submission_id` cascades. These rows have no meaning without
their submission, and the files are cleaned up explicitly by the transfer and
rejection paths (and by the employee hard-delete), so the cascade is the safety
net rather than the plan.

`include_competency_check` is nullable and stays NULL for the two older token
purposes — the same shape as `annual_review_id`, which is only set on review_prep
links. A boolean that means "not applicable" for two thirds of the rows is
better nullable than defaulted to false.

DOWNGRADE
---------
Drops both tables and the four columns. Honest, with one thing worth saying out
loud: dropping `onboarding_submissions` discards submissions that HR has not
looked at yet, and the photo FILES on disk under /app/data/onboarding are NOT
touched by a database downgrade. If this is ever run against a system in use,
that directory has to be cleared by hand — a downgrade removing the pointers
while leaving ID photos behind would be exactly the wrong half.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "f1c8a4d20e77"
down_revision = "e4a17c2b98d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "onboarding_submissions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=False),
        # The link currently pointing at this submission — re-pointed when HR
        # mints a fresh one, so it answers "which link is live", not "which links
        # existed". That history is in staff_access_tokens.
        sa.Column("token_id", sa.Integer(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "competency_result",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("ocr_scan_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("reviewed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("review_note", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"]),
        sa.ForeignKeyConstraint(["token_id"], ["staff_access_tokens.id"]),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_onboarding_submissions_tenant_id", "onboarding_submissions", ["tenant_id"]
    )
    op.create_index(
        "ix_onboarding_submissions_employee_id", "onboarding_submissions", ["employee_id"]
    )
    op.create_index(
        "ix_onboarding_submissions_token_id", "onboarding_submissions", ["token_id"]
    )
    op.create_index(
        "ix_onboarding_submissions_status", "onboarding_submissions", ["status"]
    )
    # See the module docstring: partial, not unconditional.
    op.create_index(
        "uq_onboarding_submission_open_per_employee",
        "onboarding_submissions",
        ["employee_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'submitted')"),
    )

    op.create_table(
        "onboarding_photos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("submission_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("file_path", sa.String(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["submission_id"], ["onboarding_submissions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_onboarding_photos_submission_id", "onboarding_photos", ["submission_id"]
    )

    op.add_column(
        "employees", sa.Column("emergency_contact_name", sa.String(), nullable=True)
    )
    op.add_column(
        "employees", sa.Column("emergency_contact_phone", sa.String(), nullable=True)
    )
    op.add_column(
        "employees",
        sa.Column("emergency_contact_relationship", sa.String(), nullable=True),
    )

    op.add_column(
        "staff_access_tokens",
        sa.Column("include_competency_check", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("staff_access_tokens", "include_competency_check")
    op.drop_column("employees", "emergency_contact_relationship")
    op.drop_column("employees", "emergency_contact_phone")
    op.drop_column("employees", "emergency_contact_name")
    op.drop_index("ix_onboarding_photos_submission_id", table_name="onboarding_photos")
    op.drop_table("onboarding_photos")
    op.drop_index(
        "uq_onboarding_submission_open_per_employee", table_name="onboarding_submissions"
    )
    op.drop_index("ix_onboarding_submissions_status", table_name="onboarding_submissions")
    op.drop_index("ix_onboarding_submissions_token_id", table_name="onboarding_submissions")
    op.drop_index(
        "ix_onboarding_submissions_employee_id", table_name="onboarding_submissions"
    )
    op.drop_index(
        "ix_onboarding_submissions_tenant_id", table_name="onboarding_submissions"
    )
    op.drop_table("onboarding_submissions")
