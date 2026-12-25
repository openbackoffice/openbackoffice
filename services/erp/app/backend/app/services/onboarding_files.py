"""
Onboarding photo storage (Session 26).

Files live under /app/data/onboarding/{submission_id}/ — the same host-persisted
bind mount as staff documents, and served the same way: through an endpoint that
checks something, never from a public /media mount. The rule is the one written
down in staff_documents.py, applied to a picture of somebody's ID book.

**This directory is a corridor, not an archive.** `purge_submission_files` is
called by the transfer path (for whatever HR did not tick), by the rejection
path (for everything) and by the employee hard-delete. After any of those, the
submission's directory does not exist. Without that, ID and bank-card photos of
abandoned or rejected applications would sit on the disk and in every nightly
backup because somebody forgot a checkbox — which is the failure mode this
module is shaped against.
"""
import logging
import shutil
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile

logger = logging.getLogger(__name__)

DATA_DIR = Path("/app/data")
ONBOARDING_DIR = DATA_DIR / "onboarding"

#: JPEG and PNG only — deliberately NOT WebP, although the avatar path allows it.
#: A photo taken here can end up as an EmployeeDocument, and
#: staff_documents.ALLOWED_CONTENT_TYPES accepts PDF/JPEG/PNG. Letting a format
#: in here that cannot be uploaded to the personnel file directly would mean the
#: transfer step could produce a document nobody could have filed by hand.
ALLOWED_CONTENT_TYPES: dict[str, str] = {"image/jpeg": "jpg", "image/png": "png"}

#: 10 MB. Sits deliberately between the two limits in staff_documents.py:
#: MAX_DOCUMENT_BYTES is 20 MB (where a transferred photo ends up) and
#: MAX_PHOTO_BYTES is 3 MB, "same as an avatar". The 3 MB one is the wrong
#: neighbour: that is a portrait thumbnail, this is a phone camera pointed at an
#: ID document where the digits have to stay readable enough for OCR.
MAX_PHOTO_BYTES = 10 * 1024 * 1024

#: Most photos one submission may hold. ID front/back, permit, bank card and two
#: retakes is already generous; the cap is what keeps an unauthenticated route
#: from being free disk space.
MAX_PHOTOS_PER_SUBMISSION = 6

# File signatures, not a parse — the SEC-A-10 lesson: asking the uploader what
# they uploaded is not a check. Same table as uploads.py, minus WebP.
_MAGIC: dict[str, tuple[bytes, ...]] = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
}


def _looks_like(data: bytes, ext: str) -> bool:
    return any(data.startswith(sig) for sig in _MAGIC[ext])


def submission_dir(submission_id: int) -> Path:
    return ONBOARDING_DIR / str(submission_id)


async def save_onboarding_photo(
    submission_id: int, file: UploadFile
) -> tuple[str, str, int]:
    """Validate + persist one wizard photo.

    Returns (relative_path, content_type, size_bytes). The stored path is
    relative to DATA_DIR and is resolved again at serve time, so the value in the
    database never contains an absolute or parent path.
    """
    ext = ALLOWED_CONTENT_TYPES.get(file.content_type or "")
    if not ext:
        raise HTTPException(400, "Please upload a JPEG or PNG photo")

    data = await file.read()
    if not data:
        raise HTTPException(400, "That file is empty — please take the photo again")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(
            400, f"Photo must be smaller than {MAX_PHOTO_BYTES // (1024 * 1024)} MB"
        )
    if not _looks_like(data, ext):
        raise HTTPException(400, "Please upload a JPEG or PNG photo")

    dest_dir = submission_dir(submission_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    (dest_dir / stored_name).write_bytes(data)

    relative_path = str((dest_dir / stored_name).relative_to(DATA_DIR))
    return relative_path, file.content_type, len(data)


def photo_abs_path(relative_path: str) -> Path:
    """Resolve a stored relative path, refusing anything that escapes DATA_DIR.

    Defence in depth: these paths are ours, written by the function above. The
    check costs nothing and covers the day somebody adds a second writer.
    """
    full = (DATA_DIR / relative_path).resolve()
    if not str(full).startswith(str(DATA_DIR.resolve())):
        raise HTTPException(400, "Invalid photo path")
    return full


def delete_photo_file(relative_path: str) -> None:
    full = DATA_DIR / relative_path
    if full.exists():
        full.unlink()


def purge_submission_files(submission_id: int) -> None:
    """Remove the submission's whole photo directory.

    Never raises: this runs after the decision that matters has been committed,
    and a leftover directory is a cleanup problem, not a reason to fail a
    transfer that already happened. It IS logged, because a directory that keeps
    failing to go away is exactly the thing nobody would otherwise notice.
    """
    target = submission_dir(submission_id)
    if not target.exists():
        return
    try:
        shutil.rmtree(target)
    except OSError:
        logger.exception(
            "Could not remove onboarding photo directory for submission %s", submission_id
        )
