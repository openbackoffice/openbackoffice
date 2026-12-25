"""
Property plans (PDF) and photos. Same storage discipline as staff documents:
files on disk under /app/data/property-files/{property_id}/, never
StaticFiles-mounted, served only through the authenticated download endpoint.
(Property photos are far less sensitive than HR PII, but one consistent
serving path beats a second mounting convention; Session 6 decides whether
gallery serving needs anything faster.)
"""
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile

DATA_DIR = Path("/app/data")
PROPERTY_FILES_DIR = DATA_DIR / "property-files"

# Per kind: plans are documents, images are pictures.
ALLOWED_CONTENT_TYPES: dict[str, dict[str, str]] = {
    "plan": {"application/pdf": "pdf"},
    "image": {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"},
}
MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB, same cap as staff documents


async def save_property_file(
    property_id: int, kind: str, file: UploadFile
) -> tuple[str, str, str, int]:
    """Validate + persist. Returns (relative_path, original_filename, mime_type,
    size_bytes); the relative path is resolved against DATA_DIR at download time."""
    allowed = ALLOWED_CONTENT_TYPES.get(kind)
    if allowed is None:
        raise HTTPException(400, "kind must be: plan (photos live in linked OneDrive folders)")
    ext = allowed.get(file.content_type)
    if not ext:
        expected = "a PDF" if kind == "plan" else "a JPEG, PNG, or WebP image"
        raise HTTPException(400, f"A {kind} upload must be {expected}")

    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(400, "File must be smaller than 20 MB")

    dest_dir = PROPERTY_FILES_DIR / str(property_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    (dest_dir / stored_name).write_bytes(data)

    relative_path = str((dest_dir / stored_name).relative_to(DATA_DIR))
    return relative_path, file.filename or stored_name, file.content_type, len(data)


def file_abs_path(relative_path: str) -> Path:
    full = (DATA_DIR / relative_path).resolve()
    if not str(full).startswith(str(DATA_DIR.resolve())):
        raise HTTPException(400, "Invalid file path")
    return full


def delete_file(relative_path: str) -> None:
    full = DATA_DIR / relative_path
    if full.exists():
        full.unlink()
