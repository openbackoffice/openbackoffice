"""
Public image uploads — user avatars and, since Session 16, POS product photos.
Stored on disk under /app/data/{avatars,products} — same host-persisted
bind-mount pattern as pdf.py's INVOICES_DIR (backend/data/ is already gitignored).

Both directories are mounted publicly (see main.py). That is the criterion for
belonging in this module: an avatar is a face its owner chose to show inside the
app and a product photo is a bottle of beer, so unauthenticated static serving is
fine on a LAN-only deployment. Anything carrying PII does NOT belong here —
employee photos live behind an authenticated endpoint in staff_documents.py, and
invoice PDFs are streamed by their route, never mounted.
"""
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, UploadFile

AVATARS_DIR = Path("/app/data/avatars")
PRODUCTS_DIR = Path("/app/data/products")
ALLOWED_CONTENT_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
MAX_AVATAR_BYTES = 3 * 1024 * 1024  # 3 MB


# ── What the bytes actually are (SEC-A-10) ───────────────────────────────────
# The check used to be `ALLOWED_CONTENT_TYPES.get(file.content_type)` and
# nothing else — i.e. it asked the uploader what they had uploaded. Measured:
#
#   HTML bytes declared as image/png  -> 200, stored as …png, served verbatim
#   SVG with <script> as image/png    -> 200, same
#
# So a signed-in account could park arbitrary content under an UNAUTHENTICATED
# URL on the application's own origin. Script execution was never reached (the
# response's Content-Type stays image/png and browsers do not sniff HTML out of
# that), but "no browser does this today" is not a control.
#
# These are file signatures, not a parse. A file that starts with the PNG magic
# is a PNG as far as any consumer is concerned; whether the rest is well-formed
# is Pillow's problem, not an access-control question.
_MAGIC: dict[str, tuple[bytes, ...]] = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    # RIFF....WEBP — the size field sits between, so this one is checked in two
    # pieces below rather than as a single prefix.
    "webp": (b"RIFF",),
}


def _looks_like(data: bytes, ext: str) -> bool:
    if ext == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return any(data.startswith(sig) for sig in _MAGIC[ext])


async def save_avatar(user_id: int, file: UploadFile, previous_path: Optional[str]) -> str:
    """
    Validate + persist an uploaded avatar. Returns the bare filename to store on
    User.avatar_path — the mount in main.py is scoped to exactly this directory
    (/media/avatars -> /app/data/avatars), so no parent-path prefix is needed or
    wanted (keeps the stored value from ever accidentally pointing outside it).
    """
    ext = ALLOWED_CONTENT_TYPES.get(file.content_type)
    if not ext:
        raise HTTPException(400, "Avatar must be a JPEG, PNG, or WebP image")

    data = await file.read()
    if len(data) > MAX_AVATAR_BYTES:
        raise HTTPException(400, "Avatar must be smaller than 3 MB")
    if not data:
        raise HTTPException(400, "Empty file")
    if not _looks_like(data, ext):
        raise HTTPException(400, "Avatar must be a JPEG, PNG, or WebP image")

    AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{user_id}_{uuid.uuid4().hex}.{ext}"
    (AVATARS_DIR / filename).write_bytes(data)

    if previous_path:
        old_file = AVATARS_DIR / Path(previous_path).name
        if old_file.exists():
            old_file.unlink()

    return filename


def avatar_url(avatar_path: Optional[str]) -> Optional[str]:
    return f"/media/avatars/{avatar_path}" if avatar_path else None


async def save_product_image(product_id: int, file: UploadFile, previous_path: Optional[str]) -> str:
    """Validate + persist a POS product photo. Returns the bare filename.

    Same rules and same size cap as an avatar — both are a small square shown in
    a grid, and a second limit to remember would only be a second thing to get
    wrong.
    """
    ext = ALLOWED_CONTENT_TYPES.get(file.content_type)
    if not ext:
        raise HTTPException(400, "Product image must be a JPEG, PNG, or WebP image")

    data = await file.read()
    if len(data) > MAX_AVATAR_BYTES:
        raise HTTPException(400, "Product image must be smaller than 3 MB")
    if not data:
        raise HTTPException(400, "Empty file")
    if not _looks_like(data, ext):
        raise HTTPException(400, "Product image must be a JPEG, PNG, or WebP image")

    PRODUCTS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{product_id}_{uuid.uuid4().hex}.{ext}"
    (PRODUCTS_DIR / filename).write_bytes(data)

    if previous_path:
        old_file = PRODUCTS_DIR / Path(previous_path).name
        if old_file.exists():
            old_file.unlink()

    return filename


def product_image_url(image_path: Optional[str]) -> Optional[str]:
    return f"/media/products/{image_path}" if image_path else None


def delete_product_image(image_path: Optional[str]) -> None:
    if not image_path:
        return
    target = PRODUCTS_DIR / Path(image_path).name
    if target.exists():
        target.unlink()
