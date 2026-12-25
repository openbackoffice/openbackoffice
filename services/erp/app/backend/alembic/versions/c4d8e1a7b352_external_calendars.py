"""CAL-MULTI: several calendars, personal and shared.

The one Google calendar of the installation becomes a shared calendar for
everybody (the operator, 2026-12-23), its address encrypted on the way.

Revision ID: c4d8e1a7b352
Revises: b9f4d2e6a817
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

from app.core.secrets import decrypt_calendar_url, encrypt_calendar_url

revision = "c4d8e1a7b352"
down_revision = "b9f4d2e6a817"
branch_labels = None
depends_on = None

OLD_KEY = "google_cal_ics_url"


def upgrade() -> None:
    op.create_table(
        "external_calendars",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("color", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("url_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "owner_user_id IS NULL OR tenant_id IS NULL", name="ck_external_calendars_one_scope"
        ),
    )
    op.create_index("ix_external_calendars_owner_user_id", "external_calendars", ["owner_user_id"])
    op.create_index("ix_external_calendars_tenant_id", "external_calendars", ["tenant_id"])

    conn = op.get_bind()
    url = conn.execute(
        sa.text("SELECT value FROM app_settings WHERE key = :k"), {"k": OLD_KEY}
    ).scalar()
    if url and url.strip():
        conn.execute(
            sa.text(
                "INSERT INTO external_calendars (name, color, active, url_enc, created_at, updated_at) "
                "VALUES ('Team calendar', 'violet', true, :u, now(), now())"
            ),
            {"u": encrypt_calendar_url(url.strip())},
        )
    conn.execute(sa.text("DELETE FROM app_settings WHERE key = :k"), {"k": OLD_KEY})


def downgrade() -> None:
    # The old version knows one calendar, visible to everybody. Only one that
    # already was may become it.
    conn = op.get_bind()
    url_enc = conn.execute(sa.text(
        "SELECT url_enc FROM external_calendars "
        "WHERE owner_user_id IS NULL AND tenant_id IS NULL AND active AND url_enc <> '' "
        "ORDER BY id LIMIT 1"
    )).scalar()
    if url_enc:
        conn.execute(
            sa.text("INSERT INTO app_settings (key, value, updated_at) VALUES (:k, :v, now())"),
            {"k": OLD_KEY, "v": decrypt_calendar_url(url_enc)},
        )
    op.drop_table("external_calendars")
