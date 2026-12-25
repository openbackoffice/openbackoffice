"""the test box-1 ② and ③: a document logo per company; the accounting folder is no
longer named after OneDrive.

Revision ID: a7f2c9e4b1d6
Revises: e2b7c4d9a1f3
Create Date: 2026-11-18

Instance B found both (blueprint the test box-1):

② A company had one logo slot, previewed on the dark theme, while invoices
  print on white. A light mark made for the app disappears on paper. New column
  `tenants.logo_document_path`; NULL keeps today's behaviour everywhere.

③ The accounting folder lived in `tenants.settings["accounting_onedrive_root"]`
  and its rule refused anything but `remote:relative`. The folder may be any
  rclone target (blueprint E74), so the key becomes `accounting_root`. Moved for
  every company that has one, on every installation: it is a rename of a key,
  not an installation's value, and the code reads only the new key.
"""
from alembic import op
import sqlalchemy as sa

revision = "a7f2c9e4b1d6"
down_revision = "e2b7c4d9a1f3"
branch_labels = None
depends_on = None

OLD_KEY = "accounting_onedrive_root"
NEW_KEY = "accounting_root"


def _move(conn, old: str, new: str) -> None:
    conn.execute(
        sa.text(
            "UPDATE tenants SET settings = ("
            "  (settings::jsonb - CAST(:old AS text))"
            "  || jsonb_build_object(CAST(:new AS text), settings::jsonb -> CAST(:old AS text))"
            ")::json "
            "WHERE settings IS NOT NULL AND settings::jsonb ? CAST(:old AS text)"
        ),
        {"old": old, "new": new},
    )


def upgrade() -> None:
    op.add_column("tenants", sa.Column("logo_document_path", sa.String(), nullable=True))
    _move(op.get_bind(), OLD_KEY, NEW_KEY)


def downgrade() -> None:
    _move(op.get_bind(), NEW_KEY, OLD_KEY)
    op.drop_column("tenants", "logo_document_path")
