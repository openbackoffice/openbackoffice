"""RENT-FIN-1: payments for stays as rows, payment links, the check list.

Revision ID: d3a7f2c9e5b1
Revises: c8e4a1f7d2b9
Create Date: 2026-12-02

Schema only, no data (the rule for new migrations since ID-3). What the old
field `bookings.amount_prepaid` held is turned into payment rows at runtime by
`rental_payments.convert_prepaid`, after the payment mails were read, so a card
deposit that has its mail becomes that mail's row and not a second one.
"""
from alembic import op
import sqlalchemy as sa

revision = "d3a7f2c9e5b1"
down_revision = "c8e4a1f7d2b9"
branch_labels = None
depends_on = None


def _money(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.Numeric(12, 2), nullable=nullable)


def upgrade() -> None:
    op.add_column("bookings", sa.Column("collection", sa.String(), nullable=True))
    op.add_column("bookings", sa.Column("invoice_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_bookings_invoice_id", "bookings", "invoices", ["invoice_id"], ["id"])
    op.create_index("ix_bookings_invoice_id", "bookings", ["invoice_id"])

    op.create_table(
        "rental_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=False),
        _money("amount_gross", nullable=False),
        _money("fee"),
        _money("amount_net"),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("bank_confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("bank_confirmed_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("booking_ref", sa.String(), nullable=True),
        sa.Column("settled_by_payment_id", sa.Integer(),
                  sa.ForeignKey("rental_payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reverses_payment_id", sa.Integer(),
                  sa.ForeignKey("rental_payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mail_id", sa.Integer(), sa.ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source", "external_id",
                            name="uq_rental_payments_tenant_source_external"),
    )
    for col in ("tenant_id", "source", "state", "booking_ref", "settled_by_payment_id",
                "reverses_payment_id", "mail_id"):
        op.create_index(f"ix_rental_payments_{col}", "rental_payments", [col])

    op.create_table(
        "rental_payment_allocations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("payment_id", sa.Integer(),
                  sa.ForeignKey("rental_payments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("bookings.id"), nullable=False),
        _money("amount", nullable=False),
        _money("fee"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("payment_id", "booking_id", name="uq_rental_allocation_payment_booking"),
    )
    for col in ("tenant_id", "payment_id", "booking_id"):
        op.create_index(f"ix_rental_payment_allocations_{col}", "rental_payment_allocations", [col])

    op.create_table(
        "rental_payment_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("link_code", sa.String(), nullable=False),
        sa.Column("booking_ref", sa.String(), nullable=False),
        sa.Column("booking_id", sa.Integer(),
                  sa.ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True),
        _money("amount"),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("mail_id", sa.Integer(), sa.ForeignKey("mails.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "link_code", name="uq_rental_payment_links_tenant_code"),
    )
    for col in ("tenant_id", "booking_ref", "booking_id", "mail_id"):
        op.create_index(f"ix_rental_payment_links_{col}", "rental_payment_links", [col])

    op.create_table(
        "rental_mail_reads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("mail_id", sa.Integer(), sa.ForeignKey("mails.id", ondelete="SET NULL"),
                  nullable=True, unique=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("payment_id", sa.Integer(),
                  sa.ForeignKey("rental_payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("link_id", sa.Integer(),
                  sa.ForeignKey("rental_payment_links.id", ondelete="SET NULL"), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    for col in ("tenant_id", "outcome", "payment_id", "link_id"):
        op.create_index(f"ix_rental_mail_reads_{col}", "rental_mail_reads", [col])

    op.create_table(
        "rental_payment_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("booking_id", sa.Integer(),
                  sa.ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True),
        sa.Column("payment_id", sa.Integer(),
                  sa.ForeignKey("rental_payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("erp_value", sa.String(), nullable=True),
        sa.Column("sheet_value", sa.String(), nullable=True),
        _money("proposed_value"),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("resolution_note", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_rental_reviews_tenant_key"),
    )
    for col in ("tenant_id", "booking_id", "payment_id", "status"):
        op.create_index(f"ix_rental_payment_reviews_{col}", "rental_payment_reviews", [col])


def downgrade() -> None:
    op.drop_table("rental_payment_reviews")
    op.drop_table("rental_mail_reads")
    op.drop_table("rental_payment_links")
    op.drop_table("rental_payment_allocations")
    op.drop_table("rental_payments")
    op.drop_index("ix_bookings_invoice_id", table_name="bookings")
    op.drop_constraint("fk_bookings_invoice_id", "bookings", type_="foreignkey")
    op.drop_column("bookings", "invoice_id")
    op.drop_column("bookings", "collection")
