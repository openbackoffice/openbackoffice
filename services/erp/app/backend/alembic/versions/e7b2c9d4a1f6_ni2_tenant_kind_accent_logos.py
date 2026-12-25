"""NI-2: tenant kind + accent colour, logos move into the data volume.

Revision ID: e7b2c9d4a1f6
Revises: d1f4a2c7e9b3
Create Date: 2026-09-25

WHAT
----
1. `tenants.kind` (company | person, NI-0 N2), `tenants.accent_color` and
   `tenants.accent_color_deep`. The frontend derives the whole accent from these
   at runtime; until now it was a CSS block per hard-coded slug.
2. Every tenant logo that still lives in the IMAGE (`static/logos/…`) is copied
   into the data volume (`/app/data/logos/…`) and `logo_path` follows. Generic —
   no company named: on a fresh installation there are no tenants when this
   runs, so nothing happens. The file is copied BYTE FOR BYTE, not re-encoded:
   the gate for NI-2 is that the bot's invoice PDF keeps its size, and a
   re-encoded logo would shrink it (NI-0: 119.7 KB → 28.7 KB). Shrinking is what
   the upload does; an operator who wants the smaller PDF uploads the logo again.
3. the bot only (marker as in `d1f4a2c7e9b3`): the two brand colours exactly as
   `tokens.css` had them, the instance name the login page showed, and the
   tenant B marks as the app logo.

WHY FILE COPIES IN A MIGRATION
------------------------------
The alternative was a startup hook in the app. But this is a one-time data move
with a schema change attached, it has to happen exactly once and before the new
code reads `logo_path`, and that is what a migration is. It runs in the backend
container, where `/app/data` is mounted. If the copy fails (no volume, read-only)
the row keeps its legacy path, which `services/branding.logo_file` still
resolves — the letterhead does not go missing either way.

The source files stay in the image for this release so the copy has something
to read. Removing them from the repo is the follow-up (NI-2 b).
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from alembic import op
import sqlalchemy as sa

revision = "e7b2c9d4a1f6"
down_revision = "d1f4a2c7e9b3"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

APP_STATIC = Path(__file__).resolve().parents[2] / "app" / "static"
LOGOS_DIR = Path("/app/data/logos")

#: tokens.css until NI-2 (TENANTS in scripts/build_theme_tokens.mjs).
INSTANCE_A_ACCENTS = {
    "tenant A": ("#00a7e1", "#0474ba"),
    "tenant B": ("#ffa630", "#f17720"),
}
#: The subtitle LoginPage.tsx showed under "OpenBackoffice".
INSTANCE_A_INSTANCE_NAME = "tenant A + tenant B"
#: The app marks, per theme (useAppearance.BRAND_LOGO until NI-2).
INSTANCE_A_APP_LOGOS = {
    "instance_logo": "tenant B-logo-light.svg",
    "instance_logo_dark": "tenant B-logo-dark.svg",
}


def _copy(src: Path, dst: Path) -> bool:
    try:
        LOGOS_DIR.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copyfile(src, dst)
        return dst.is_file()
    except OSError as exc:
        logger.warning("NI-2: could not copy %s to %s: %s", src, dst, exc)
        return False


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("kind", sa.String(), nullable=False, server_default="company"),
    )
    op.add_column("tenants", sa.Column("accent_color", sa.String(), nullable=True))
    op.add_column("tenants", sa.Column("accent_color_deep", sa.String(), nullable=True))

    bind = op.get_bind()
    for name, (bright, deep) in INSTANCE_A_ACCENTS.items():
        bind.execute(
            sa.text(
                "UPDATE tenants SET accent_color = :b, accent_color_deep = :d "
                "WHERE name = :n AND accent_color IS NULL"
            ),
            {"b": bright, "d": deep, "n": name},
        )

    # Logos out of the image (generic).
    rows = bind.execute(
        sa.text("SELECT id, logo_path FROM tenants WHERE logo_path LIKE 'static/logos/%'")
    ).fetchall()
    for tenant_id, logo_path in rows:
        src = APP_STATIC / logo_path[len("static/"):]
        if not src.is_file():
            logger.warning("NI-2: tenant %s logo %s not in the image, left as is", tenant_id, logo_path)
            continue
        if not _copy(src, LOGOS_DIR / src.name):
            continue
        mail = src.with_name(src.stem + "-email.png")
        if mail.is_file():
            _copy(mail, LOGOS_DIR / mail.name)
        bind.execute(
            sa.text("UPDATE tenants SET logo_path = :p WHERE id = :i"),
            {"p": f"logos/{src.name}", "i": tenant_id},
        )

    # the bot: instance name and app logos.
    is_instance_a = bind.execute(sa.text(f"SELECT {MARKER}")).scalar()
    if not is_instance_a:
        return
    values = {"instance_name": INSTANCE_A_INSTANCE_NAME}
    for key, filename in INSTANCE_A_APP_LOGOS.items():
        src = APP_STATIC / "branding" / filename
        if src.is_file() and _copy(src, LOGOS_DIR / filename):
            values[key] = f"logos/{filename}"
    for key, value in values.items():
        bind.execute(
            sa.text(
                "INSERT INTO app_settings (key, value, updated_at) "
                "VALUES (:k, :v, now()) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": value},
        )


def downgrade() -> None:
    bind = op.get_bind()
    # Back to the image path where the image still has the file. Files in the
    # volume are left alone: they are data, and a downgrade deletes no data.
    rows = bind.execute(
        sa.text("SELECT id, logo_path FROM tenants WHERE logo_path LIKE 'logos/%'")
    ).fetchall()
    for tenant_id, logo_path in rows:
        name = logo_path[len("logos/"):]
        if (APP_STATIC / "logos" / name).is_file():
            bind.execute(
                sa.text("UPDATE tenants SET logo_path = :p WHERE id = :i"),
                {"p": f"static/logos/{name}", "i": tenant_id},
            )
    bind.execute(
        sa.text(
            "DELETE FROM app_settings WHERE key IN "
            "('instance_name', 'instance_logo', 'instance_logo_dark')"
        )
    )
    op.drop_column("tenants", "accent_color_deep")
    op.drop_column("tenants", "accent_color")
    op.drop_column("tenants", "kind")
