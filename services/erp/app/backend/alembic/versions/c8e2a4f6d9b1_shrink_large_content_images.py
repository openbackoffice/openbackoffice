"""SOCIAL-VIDEO-1: shrink the catalogue's oversized pictures to 2048 px, once.

Revision ID: c8e2a4f6d9b1
Revises: b5d1f8e3a6c7
Create Date: 2026-10-25

Post 130 failed on all three channels on 2026-10-25 because one of its two
pictures was a 5712×4284 camera JPEG of 8.9 MB: Facebook and X timed out while
the bot uploaded it, Instagram while Meta downloaded it from our tunnel. New
uploads are shrunk by `content_assets.shrink_image` from now on; this does the
same for what is already stored, so post 130 can be rescheduled unchanged
(the operator’s scope sync). On production that was 5 JPEGs, 22.4 MB together.

Data only, files and rows:
  * every image whose longest edge passes `MAX_IMAGE_EDGE`, in a format
    `shrink_image` handles, is rewritten IN PLACE (same ref, same URL — a
    picture already on Instagram or in WordPress keeps its address);
  * the original is kept next to it as `<ref>.pre-shrink`, so the downgrade can
    put it back. ⚠️ `/media/content` is a `StaticFiles` mount (`main.py`) and
    WILL serve that file to anyone who knows its name. Accepted on purpose:
    the name is the same unguessable uuid, and the bytes are the same picture
    that is public by definition (`models/content.py`), only larger. Once the
    rescheduled posts have gone out, the copies can be deleted;
  * sha256, phash, byte_size, width and height follow the new bytes;
  * a row whose shrunk bytes would equal another row's hash in the same
    company is left alone rather than breaking `uq_content_asset_sha`.

⚠️ Files are not transactional. If the upgrade fails half way, the database
rolls back while some files are already shrunk; their `.pre-shrink` copies are
there, and running the downgrade restores them.
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "c8e2a4f6d9b1"
down_revision = "b5d1f8e3a6c7"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

BACKUP_SUFFIX = ".pre-shrink"
SHRINKABLE = ("image/jpeg", "image/png", "image/webp")


def _update_row(bind, row_id: int, data: bytes) -> None:
    from app.services import content_assets as ca

    width, height = ca._dimensions(data, "image")
    bind.execute(
        sa.text(
            "UPDATE content_assets SET sha256 = :sha, phash = :phash, byte_size = :size, "
            "width = :w, height = :h WHERE id = :id"
        ),
        {
            "sha": ca.sha256_of(data), "phash": ca.dhash(data), "size": len(data),
            "w": width, "h": height, "id": row_id,
        },
    )


def upgrade() -> None:
    from app.services import content_assets as ca

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, tenant_id, ref, mime FROM content_assets "
            "WHERE kind = 'image' AND GREATEST(width, height) > :edge AND mime IN :mimes"
        ).bindparams(sa.bindparam("mimes", expanding=True)),
        {"edge": ca.MAX_IMAGE_EDGE, "mimes": list(SHRINKABLE)},
    ).fetchall()
    shrunk = 0
    for row_id, tenant_id, ref, mime in rows:
        path = ca.path_for(ref)
        if not path.exists():
            logger.info("shrink: asset %s has no file (%s), skipped", row_id, ref)
            continue
        original = path.read_bytes()
        small = ca.shrink_image(original, mime)
        if small is original or len(small) >= len(original):
            continue
        clash = bind.execute(
            sa.text(
                "SELECT 1 FROM content_assets WHERE tenant_id = :t AND sha256 = :sha AND id <> :id"
            ),
            {"t": tenant_id, "sha": ca.sha256_of(small), "id": row_id},
        ).first()
        if clash:
            logger.info("shrink: asset %s would duplicate another, left as it is", row_id)
            continue
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if not backup.exists():
            backup.write_bytes(original)
        path.write_bytes(small)
        _update_row(bind, row_id, small)
        shrunk += 1
        logger.info("shrink: asset %s %d KB -> %d KB", row_id, len(original) // 1024, len(small) // 1024)
    logger.info("shrink: %d of %d oversized picture(s) shrunk", shrunk, len(rows))


def downgrade() -> None:
    from app.services import content_assets as ca

    bind = op.get_bind()
    if not ca.CONTENT_DIR.exists():
        return
    for backup in sorted(ca.CONTENT_DIR.glob("*" + BACKUP_SUFFIX)):
        ref = backup.name[: -len(BACKUP_SUFFIX)]
        row = bind.execute(
            sa.text("SELECT id FROM content_assets WHERE ref = :ref"), {"ref": ref}
        ).first()
        original = backup.read_bytes()
        ca.path_for(ref).write_bytes(original)
        if row is not None:
            _update_row(bind, row[0], original)
        backup.unlink()
