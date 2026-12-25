"""leave module: leave_types, leave_policies, leave_requests, peak_seasons,
annual_reviews, staff_inbox_items (Session 4b)

Revision ID: c8f3a2d6e4b1
Revises: e5b1c9d3a7f2
Create Date: 2026-07-16 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "c8f3a2d6e4b1"
down_revision: Union[str, None] = "e5b1c9d3a7f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "leave_types",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("code", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("name_display", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("default_days_per_year", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("allow_negative_balance", sa.Boolean(), nullable=False),
        sa.Column("tracked_yearly", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_leave_type_tenant_code"),
    )
    op.create_index(op.f("ix_leave_types_tenant_id"), "leave_types", ["tenant_id"], unique=False)

    op.create_table(
        "leave_policies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=False),
        sa.Column("leave_type_id", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("entitled_days", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("used_days", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("carry_over_from_previous", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"]),
        sa.ForeignKeyConstraint(["leave_type_id"], ["leave_types.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("employee_id", "leave_type_id", "year", name="uq_leave_policy_employee_type_year"),
    )
    op.create_index(op.f("ix_leave_policies_employee_id"), "leave_policies", ["employee_id"], unique=False)

    op.create_table(
        "leave_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=False),
        sa.Column("leave_type_id", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("workdays_count", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("peak_season_conflict", sa.Boolean(), nullable=False),
        sa.Column("is_historic", sa.Boolean(), nullable=False),
        sa.Column("document_url", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decision_note", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["decided_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"]),
        sa.ForeignKeyConstraint(["leave_type_id"], ["leave_types.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_leave_requests_employee_id"), "leave_requests", ["employee_id"], unique=False)
    op.create_index(op.f("ix_leave_requests_status"), "leave_requests", ["status"], unique=False)

    op.create_table(
        "peak_seasons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("name_display", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("start_month", sa.Integer(), nullable=False),
        sa.Column("start_day", sa.Integer(), nullable=False),
        sa.Column("end_month", sa.Integer(), nullable=False),
        sa.Column("end_day", sa.Integer(), nullable=False),
        sa.Column("block_types", JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_peak_seasons_tenant_id"), "peak_seasons", ["tenant_id"], unique=False)

    op.create_table(
        "annual_reviews",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("employee_highlights", sa.Text(), nullable=True),
        sa.Column("employee_lowlights", sa.Text(), nullable=True),
        sa.Column("employee_general", sa.Text(), nullable=True),
        sa.Column("manager_highlights", sa.Text(), nullable=True),
        sa.Column("manager_lowlights", sa.Text(), nullable=True),
        sa.Column("manager_general", sa.Text(), nullable=True),
        sa.Column("employee_input_released", sa.Boolean(), nullable=False),
        sa.Column("manager_input_released", sa.Boolean(), nullable=False),
        sa.Column("bonus_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("carry_over_days", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("days_paid_out", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("outcome_note", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("completed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["completed_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("employee_id", "year", name="uq_annual_review_employee_year"),
    )
    op.create_index(op.f("ix_annual_reviews_employee_id"), "annual_reviews", ["employee_id"], unique=False)

    op.create_table(
        "staff_inbox_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("submitted_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("request_kind", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("matched_employee_id", sa.Integer(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("resolved_by_user_id", sa.Integer(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["matched_employee_id"], ["employees.id"]),
        sa.ForeignKeyConstraint(["resolved_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_staff_inbox_items_tenant_id"), "staff_inbox_items", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_staff_inbox_items_status"), "staff_inbox_items", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_staff_inbox_items_status"), table_name="staff_inbox_items")
    op.drop_index(op.f("ix_staff_inbox_items_tenant_id"), table_name="staff_inbox_items")
    op.drop_table("staff_inbox_items")
    op.drop_index(op.f("ix_annual_reviews_employee_id"), table_name="annual_reviews")
    op.drop_table("annual_reviews")
    op.drop_index(op.f("ix_peak_seasons_tenant_id"), table_name="peak_seasons")
    op.drop_table("peak_seasons")
    op.drop_index(op.f("ix_leave_requests_status"), table_name="leave_requests")
    op.drop_index(op.f("ix_leave_requests_employee_id"), table_name="leave_requests")
    op.drop_table("leave_requests")
    op.drop_index(op.f("ix_leave_policies_employee_id"), table_name="leave_policies")
    op.drop_table("leave_policies")
    op.drop_index(op.f("ix_leave_types_tenant_id"), table_name="leave_types")
    op.drop_table("leave_types")
