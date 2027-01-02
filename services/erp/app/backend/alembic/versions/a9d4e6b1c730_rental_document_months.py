"""RENT-FIN-5b: one task per month of documents, and a folder to drop them in.

Revision ID: a9d4e6b1c730
Revises: f3c8a1d6b297
Create Date: 2027-01-01

Every open document had a task of its own. The next pass makes one task per
month and person instead, so the old ones are ticked off here. What a person had
ticked or deleted stays closed, exactly as the last pass would have left it.
"""
import sqlalchemy as sa
from alembic import op

revision = "a9d4e6b1c730"
down_revision = "f3c8a1d6b297"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rental_document_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("written", sa.String(), nullable=False),
        sa.Column("closed_by_erp", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "month", "user_id", name="uq_rental_document_tasks_month_user"),
    )
    for column in ("tenant_id", "task_id"):
        op.create_index(f"ix_rental_document_tasks_{column}", "rental_document_tasks", [column])

    op.add_column("rental_expected_documents", sa.Column("month", sa.Date(), nullable=True))
    # The planned rows carry their month in the key; a commission invoice that
    # came by mail is issued in the month after the one it is about.
    op.execute("""
        UPDATE rental_expected_documents SET month = CASE
            WHEN dedupe_key ~ '^[a-z_]+:[0-9]{4}-[0-9]{2}(:|-|$)'
                THEN to_date(substring(dedupe_key from ':([0-9]{4}-[0-9]{2})'), 'YYYY-MM')
            WHEN rule = 'bk_commission' THEN (date_trunc('month', file_day) - interval '1 month')::date
            ELSE date_trunc('month', file_day)::date END
    """)
    op.alter_column("rental_expected_documents", "month", nullable=False)
    op.create_index("ix_rental_expected_documents_month", "rental_expected_documents", ["month"])

    op.execute("""
        UPDATE rental_expected_documents d SET status = 'done', closed_at = now() AT TIME ZONE 'utc',
               note = coalesce(d.note, CASE WHEN d.task_id IS NULL THEN 'Task deleted' ELSE 'Task completed' END)
        WHERE d.status = 'open' AND d.task_made AND (d.task_id IS NULL OR EXISTS (
            SELECT 1 FROM tasks t WHERE t.id = d.task_id AND t.completed_at IS NOT NULL))
    """)
    op.execute("""
        UPDATE tasks SET completed_at = now() AT TIME ZONE 'utc'
        WHERE completed_at IS NULL
          AND id IN (SELECT task_id FROM rental_expected_documents WHERE task_id IS NOT NULL)
    """)
    op.drop_column("rental_expected_documents", "task_id")
    op.drop_column("rental_expected_documents", "task_made")

    op.add_column("document_intake_folders",
                  sa.Column("purpose", sa.String(), nullable=False, server_default="invoices"))


def downgrade() -> None:
    op.drop_column("document_intake_folders", "purpose")
    op.add_column("rental_expected_documents",
                  sa.Column("task_made", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("rental_expected_documents", sa.Column(
        "task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_rental_expected_documents_task_id", "rental_expected_documents", ["task_id"])
    op.drop_index("ix_rental_expected_documents_month", table_name="rental_expected_documents")
    op.drop_column("rental_expected_documents", "month")
    op.drop_table("rental_document_tasks")
