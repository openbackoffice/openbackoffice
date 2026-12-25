"""Annotated screenshots posted into a channel (Session 23-X).

the operator asked for one movement: capture the screen, draw on it, post it into the
"Bugs, Issues, Improvement Proposals" channel — from anywhere in the app.

WHY THIS IS NOT IN services/uploads.py
--------------------------------------
That module states its own criterion, and a screenshot fails it. Avatars and
product photos live under public static mounts because a face someone chose to
show and a bottle of beer are not secrets. **A screenshot of this ERP can
contain anything** — a bank account field, a staff record, an invoice total,
somebody's ID number. The rule from `uploads.py` applies exactly as written:
anything carrying PII goes behind an authenticated route.

So these files are never mounted. They are streamed by an endpoint that first
resolves the channel and the caller's membership, which means the channel
boundary that governs everything else in this module governs the pixels too. A
screenshot in a private channel is readable by its members and by nobody else,
for the same reason and through the same check as its text.

WHY `ref` IS A BARE FILENAME
----------------------------
The stored value is `<channel_id>_<uuid>.png` and nothing else — no directory,
no separator. The read path re-applies `Path(...).name` before joining. Two
independent barriers, because the value travels through the database and a
resource row is otherwise something a client can create: if a caller could ever
put `../../etc/passwd` in `ref`, the serving endpoint would read it. (That is
also why `POST /channels/{id}/resources` refuses `kind='image'` outright — an
image resource can only be born here, where the filename is generated rather
than accepted.)

BACKUP
------
/app/data is what the artefact archive tars every night, so these ride along
with the invoice PDFs and staff documents without anything new to remember.
"""
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, UploadFile

SCREENSHOTS_DIR = Path("/app/data/channel-screenshots")

#: PNG first because that is what a canvas exports and what a screenshot tool
#: puts on the clipboard. JPEG and WebP are accepted so a phone photo of a
#: screen works too — the operator tests on his phone, where neither the clipboard nor
#: getDisplayMedia is a realistic path.
ALLOWED_CONTENT_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}

#: Larger than the 3 MB avatar cap on purpose: a lossless PNG of a 1440p screen
#: is routinely 3–5 MB, and the point of a bug report is that the text in it is
#: readable. Still bounded — the annotation editor exports at device resolution,
#: not at some arbitrary upscale.
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024


async def save_screenshot(channel_id: int, file: UploadFile) -> tuple[str, int]:
    """Validate and persist one screenshot. Returns (bare filename, byte size).

    Raises HTTPException with a message a person can act on — this runs behind a
    button someone just pressed, so "Screenshot must be smaller than 8 MB" is
    worth more than a 413.
    """
    ext = ALLOWED_CONTENT_TYPES.get(file.content_type or "")
    if not ext:
        raise HTTPException(400, "A screenshot must be a PNG, JPEG or WebP image")

    data = await file.read()
    if not data:
        raise HTTPException(400, "That image is empty")
    if len(data) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(
            400,
            f"That screenshot is {len(data) // (1024 * 1024)} MB. The limit is "
            f"{MAX_SCREENSHOT_BYTES // (1024 * 1024)} MB — crop it, or capture "
            "the window rather than the whole desktop.",
        )

    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{channel_id}_{uuid.uuid4().hex}.{ext}"
    (SCREENSHOTS_DIR / filename).write_bytes(data)
    return filename, len(data)


def screenshot_file(ref: Optional[str]) -> Optional[Path]:
    """Resolve a stored `ref` to a file on disk, or None.

    `Path(ref).name` is applied here as well as at write time. Belt and braces
    on purpose: this is the only function that turns a database string into a
    filesystem read, so it is the one place a traversal would have to pass
    through.
    """
    if not ref:
        return None
    target = SCREENSHOTS_DIR / Path(ref).name
    return target if target.is_file() else None


def content_type_for(ref: str) -> str:
    suffix = Path(ref).suffix.lower().lstrip(".")
    return {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}.get(
        suffix, "application/octet-stream"
    )


def delete_screenshot(ref: Optional[str]) -> None:
    target = screenshot_file(ref)
    if target is not None:
        target.unlink(missing_ok=True)
