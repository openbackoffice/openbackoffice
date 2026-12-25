"""
Employee document storage. Files live on disk under /app/data/staff-documents/
{employee_id}/ — the same host-persisted, gitignored bind-mount as invoice PDFs.

Unlike avatars (public /media mount), these are sensitive HR PII and are served
ONLY through the authenticated GET /staff/documents/{id}/download endpoint. The
directory is never mounted with StaticFiles.
"""
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile

DATA_DIR = Path("/app/data")
STAFF_DOCS_DIR = DATA_DIR / "staff-documents"

# MIME whitelist (scanned IDs, certificates, contracts) — no executables/office macros.
ALLOWED_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
}
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024  # 20 MB


async def save_employee_document(employee_id: int, file: UploadFile) -> tuple[str, str, str, int]:
    """
    Validate + persist an uploaded employee document.

    Returns (relative_path, original_filename, mime_type, size_bytes). The relative
    path is stored on EmployeeDocument.file_path and resolved against DATA_DIR at
    download time — the stored value never contains an absolute or parent path.
    """
    ext = ALLOWED_CONTENT_TYPES.get(file.content_type)
    if not ext:
        raise HTTPException(400, "Document must be a PDF, JPEG, or PNG file")

    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise HTTPException(400, "Document must be smaller than 20 MB")

    dest_dir = STAFF_DOCS_DIR / str(employee_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    (dest_dir / stored_name).write_bytes(data)

    relative_path = str((STAFF_DOCS_DIR / str(employee_id) / stored_name).relative_to(DATA_DIR))
    original_filename = file.filename or stored_name
    return relative_path, original_filename, file.content_type, len(data)


STAFF_PHOTOS_DIR = DATA_DIR / "staff-photos"
PHOTO_CONTENT_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
MAX_PHOTO_BYTES = 3 * 1024 * 1024  # 3 MB, same as an avatar


async def save_employee_photo(
    employee_id: int, file: UploadFile, previous_path: str | None
) -> str:
    """Validate + persist the personnel-file photo (D67).

    Stored beside the documents rather than with the public avatars, and served
    only through GET /staff/employees/{id}/photo. A user avatar is published
    inside the app by its owner; a staff photo is a field of a class-4 record
    held about someone else, and putting it on a public mount would be the one
    line that quietly opens the personnel file to anyone with the URL.
    """
    ext = PHOTO_CONTENT_TYPES.get(file.content_type)
    if not ext:
        raise HTTPException(400, "Photo must be a JPEG, PNG, or WebP image")

    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(400, "Photo must be smaller than 3 MB")

    STAFF_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = f"{employee_id}_{uuid.uuid4().hex}.{ext}"
    (STAFF_PHOTOS_DIR / stored_name).write_bytes(data)

    if previous_path:
        delete_document_file(previous_path)

    return str((STAFF_PHOTOS_DIR / stored_name).relative_to(DATA_DIR))


def document_abs_path(relative_path: str) -> Path:
    """Resolve a stored relative path to an absolute one, refusing anything that
    escapes DATA_DIR (defence in depth — stored paths are ours, but never trust)."""
    full = (DATA_DIR / relative_path).resolve()
    if not str(full).startswith(str(DATA_DIR.resolve())):
        raise HTTPException(400, "Invalid document path")
    return full


def delete_document_file(relative_path: str) -> None:
    full = DATA_DIR / relative_path
    if full.exists():
        full.unlink()
