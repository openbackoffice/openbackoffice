"""Storage for catalogue images and videos (Session SO-1).

WHY THIS IS NOT services/uploads.py AND NOT services/screenshots.py
-------------------------------------------------------------------
Those two files already draw the line this module has to sit on, and it is worth
restating because getting it wrong is a data leak in one direction and a broken
feature in the other.

`uploads.py`: avatars and product photos are mounted publicly, because "a face
someone chose to show and a bottle of beer are not secrets". `screenshots.py`:
never mounted, streamed behind an authenticated route, because a screenshot of
this ERP can contain a bank field or somebody's ID number.

**Catalogue assets belong on the public side, and not by analogy — by fact.**
Every one of them has already been published to Instagram, Facebook, X or a
public WordPress media library. SO-0 measured 32 of them sitting at
`tenant-b.example/wp-content/uploads/` with no authentication at all, permanently,
because Instagram *requires* publicly fetchable image URLs. Serving a copy from
`/media/content` does not widen anything.

It is a separate module rather than three more constants in `uploads.py` because
of what it has to do that neither of the others does: fetch bytes over HTTP from
a third party, deduplicate by content hash, and accept video.

VIDEO
-----
Added in the SO-1 scope sync (the operator: "1. und auch videos erlauben, wenn
möglich"). Instagram already holds two from 2025-12 that the backfill pulls in.

⚠️ **`duration_s` and the dimensions of a video stay NULL, on purpose.** The
image has Pillow but no `ffprobe`, so there is no way to read them that is not a
guess, and a wrong duration in a catalogue is worse than a blank one — it is a
number a person would believe. Adding `ffmpeg` to the image is the clean fix the
day anyone needs them; the columns are there and nothing has to change.

⚠️ **The video cap is deliberately low, and the reason is the backup.**
`/app/data` is what the nightly artefact archive tars whole, next to invoice
PDFs and staff documents. A generous video limit does not cost disk once, it
costs disk every night. 60 MB comfortably holds the kind of clip that ends up on
an Instagram feed and would notice a 4K screen recording.

WHY THE HASH IS THE PRIMARY KEY OF REALITY HERE
-----------------------------------------------
The same photo reaches Instagram and Facebook as two separate uploads with two
unrelated ids. Without content hashing the catalogue would hold it twice, and
"reuse what we had" — the entire point of the bucket — would show duplicates.
The hash also does a second job the importer depends on: two publications that
share an image are the same round. That is a fact about the bytes, not a
heuristic about timestamps.
"""
import hashlib
import io
import logging
import uuid
from pathlib import Path
from typing import Optional

import httpx

from app.services import outbound_http

logger = logging.getLogger(__name__)

CONTENT_DIR = Path("/app/data/content")

#: Extension per accepted content type. GIF is in for images because Meta serves
#: some older assets that way; it is stored as-is and never re-encoded.
IMAGE_TYPES: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
VIDEO_TYPES: dict[str, str] = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
}
ALLOWED_TYPES: dict[str, str] = {**IMAGE_TYPES, **VIDEO_TYPES}

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_VIDEO_BYTES = 60 * 1024 * 1024
#: The SSRF guard's hard ceiling for a download (F2), set ABOVE the largest
#: real asset on purpose: `store_bytes` keeps the per-type limit and, as its
#: docstring explains, is where a too-large asset is rejected WITH a message
#: saying what. This only stops a URL pointed somewhere it should not be from
#: streaming without end before `store_bytes` ever sees it.
ASSET_FETCH_CEILING = MAX_VIDEO_BYTES + 8 * 1024 * 1024

#: File signatures, not a parse — the same control as `uploads.py` (SEC-A-10)
#: and for the same measured reason: asking the uploader what they uploaded is
#: not a check. A caller could otherwise park arbitrary bytes under an
#: unauthenticated URL on this application's own origin.
#:
#: The container formats (mp4/mov/webm) are matched at an offset rather than a
#: prefix, because both ISO-BMFF ('ftyp' at byte 4) and Matroska carry their
#: marker past the start; each entry is (offset, signature).
_MAGIC: dict[str, tuple[tuple[int, bytes], ...]] = {
    "png": ((0, b"\x89PNG\r\n\x1a\n"),),
    "jpg": ((0, b"\xff\xd8\xff"),),
    "webp": ((0, b"RIFF"), (8, b"WEBP")),
    "gif": ((0, b"GIF87a"), (0, b"GIF89a")),
    "mp4": ((4, b"ftyp"),),
    "mov": ((4, b"ftyp"),),
    "webm": ((0, b"\x1a\x45\xdf\xa3"),),
}


class AssetRejected(Exception):
    """The bytes are not what they claim, or are too large.

    An exception rather than a return code because every caller — importer and
    upload route alike — has exactly one sane reaction: skip this file, keep
    going, and say which one it was.
    """


def _signature_ok(ext: str, data: bytes) -> bool:
    """True when the bytes carry a signature this extension accepts.

    GIF and WebP list alternatives (any one matches); WebP additionally needs
    both of its pieces, since 'RIFF' alone is also a WAV file. The two rules are
    distinguished by whether any listed offset repeats — no listed format needs
    both semantics at once.
    """
    sigs = _MAGIC.get(ext)
    if not sigs:
        return False
    if ext == "webp":
        return all(data[off:off + len(sig)] == sig for off, sig in sigs)
    return any(data[off:off + len(sig)] == sig for off, sig in sigs)


def _kind_for(mime: str) -> str:
    return "video" if mime in VIDEO_TYPES else "image"


def _dimensions(data: bytes, kind: str) -> tuple[Optional[int], Optional[int]]:
    """Width and height for images. `(None, None)` for video — see module docstring.

    Pillow failures are swallowed on purpose: a catalogue entry whose pixels are
    fine but whose dimensions could not be read is still a usable entry, and the
    columns are nullable precisely so that stays true.
    """
    if kind != "image":
        return None, None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return int(im.width), int(im.height)
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.info("content asset: dimensions unreadable (%s)", exc)
        return None, None


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


#: Longest edge a stored picture keeps (SOCIAL-VIDEO-1, 2026-10-25). Facebook
#: shows 2048, Instagram 1080, X up to 4096 but compresses anyway, a blog
#: column far less. Measured reason, not taste: post 130 carried a 5712×4284
#: camera JPEG of 8.9 MB, and all three channels timed out on it — Facebook and
#: X while we uploaded it, Instagram while Meta downloaded it from our tunnel.
#: The pictures that had gone out before were 1080×1080 at 0.2–0.4 MB.
MAX_IMAGE_EDGE = 2048
#: JPEG/WebP quality of a shrunk picture. High enough that nobody sees it at
#: 2048 px; a 2048×1536 photo lands around 0.5–1 MB.
SHRINK_QUALITY = 88
#: Pictures this large are not decoded here at all; `store_bytes` refuses them
#: with its size cap. A guard against a decompression bomb, not a limit people
#: meet: a camera JPEG of 24 MP is ~9 MB.
_SHRINK_MAX_INPUT_BYTES = 40 * 1024 * 1024
_SHRINK_MAX_PIXELS = 120_000_000


def shrink_image(data: bytes, mime: str) -> bytes:
    """A picture longer than `MAX_IMAGE_EDGE`, scaled down in its own format.

    Called BEFORE the hash by every writer (upload route, importer): both look
    up a duplicate by `sha256` of what they would store, so the hash must be
    of the shrunk bytes. Shrinking inside `store_bytes` would make the same
    photo uploaded twice a unique-constraint error instead of a duplicate.

    Returns the input unchanged for video, GIF (animation), anything already
    small enough, and anything Pillow cannot read — a picture that cannot be
    shrunk is still a picture, and `store_bytes` decides whether to keep it.
    The EXIF orientation is applied, because the rotation flag does not
    survive the re-encode and a portrait photo would otherwise lie on its side.
    """
    mime = (mime or "").split(";")[0].strip().lower()
    fmt = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}.get(mime)
    if fmt is None or not data or len(data) > _SHRINK_MAX_INPUT_BYTES:
        return data
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as im:
            if max(im.size) <= MAX_IMAGE_EDGE or im.width * im.height > _SHRINK_MAX_PIXELS:
                return data
            if fmt == "JPEG":
                # Decode at a reduced scale where the codec can: far less memory
                # for a 24 MP photo than a full decode followed by a resize.
                im.draft("RGB", (MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            icc = im.info.get("icc_profile")
            out_im = ImageOps.exif_transpose(im)
            out_im.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.LANCZOS)
            if fmt == "JPEG" and out_im.mode not in ("RGB", "L"):
                out_im = out_im.convert("RGB")
            buf = io.BytesIO()
            options: dict = {"optimize": True}
            if fmt in ("JPEG", "WEBP"):
                options["quality"] = SHRINK_QUALITY
            if fmt == "JPEG":
                options["progressive"] = True
            if icc:
                options["icc_profile"] = icc
            out_im.save(buf, format=fmt, **options)
            return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.info("content asset: not shrunk (%s)", exc)
        return data


#: The measured gap. See `models/content.py` for the full reasoning; the short
#: version is that across all 8 778 pairs of the 133 images the first production
#: import stored, the Hamming distances form two clumps — 0–8 (the same photo,
#: re-encoded by a different CDN) and 12 upwards (different photos) — with
#: NOTHING at 9, 10 or 11. This constant sits in that hole rather than being
#: picked from a blog post.
PHASH_MAX_DISTANCE = 8


def dhash(data: bytes, size: int = 8) -> Optional[str]:
    """Difference hash: 64 bits describing the MOTIF, as 16 hex characters.

    Greyscale, resize to `(size+1) × size`, then one bit per horizontal
    neighbour pair — "is the left pixel brighter than the right one". What
    survives that is the structure of the image, which is exactly what a resize
    and a re-encode preserve and what `sha256` does not.

    Returns None when the bytes are not a readable image (video, or a file
    Pillow cannot open). A None here is not an error: it means this asset takes
    part in exact deduplication only, which is the honest fallback.
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            small = im.convert("L").resize((size + 1, size), Image.LANCZOS)
            px = list(small.getdata())
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.info("content asset: no perceptual hash (%s)", exc)
        return None

    bits = 0
    for row in range(size):
        base = row * (size + 1)
        for col in range(size):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)

    # ⚠️ An all-zero or all-one hash carries no motif at all — it is what a flat
    # surface produces, since every neighbour comparison comes out the same. Two
    # unrelated plain-colour images would then sit at distance 0 and be folded
    # into one another. Returning None instead sends them down the exact-match
    # path, which is the only honest answer for a picture with no structure.
    if bits in (0, (1 << (size * size)) - 1):
        return None
    return f"{bits:016x}"


def phash_distance(left: Optional[str], right: Optional[str]) -> Optional[int]:
    """Hamming distance between two hex hashes, or None if either is missing.

    None rather than a large number on purpose: "we cannot tell" and "these are
    very different" are not the same answer, and a caller that treats them alike
    would silently group every video together.
    """
    if not left or not right:
        return None
    try:
        return bin(int(left, 16) ^ int(right, 16)).count("1")
    except ValueError:
        return None


def looks_like(left: Optional[str], right: Optional[str]) -> bool:
    """Same motif, allowing for a different CDN's re-encode."""
    distance = phash_distance(left, right)
    return distance is not None and distance <= PHASH_MAX_DISTANCE


class FileTransaction:
    """The files one database transaction writes and replaces, kept in step
    with it.

    Files are not transactional, and that cost 491 MB once (2026-11-08): the
    hourly import wrote an 18 MB Instagram video, then failed on the INSERT
    (an `origin_url` over 1000 characters), the row rolled back and the file
    stayed. Every hour for 25 hours — 27 byte-identical copies nothing pointed
    at, all riding in the nightly artefact backup. The opposite hole sat in the
    perceptual-twin branch: it deleted the OLD file before the commit, so a
    rollback restored a row pointing at a file that was gone.

    The rule this enforces: a file written here survives only if
    `await tx.commit(session)` ran; a file it replaces is deleted only after
    that commit. Leaving the `with` block any other way — an exception, a
    cancelled job, an early `return` — removes what was written.

        with content_assets.FileTransaction() as files:
            stored = content_assets.store_bytes(data, mime, files=files)
            session.add(ContentAsset(**stored))
            await files.commit(session)

    ⚠️ `files.commit` must BE the transaction's commit. Committing the session
    some other way after leaving the block would persist rows whose files were
    just deleted.
    """

    def __init__(self) -> None:
        self._written: list[str] = []
        self._replaced: list[str] = []
        self._committed = False

    def wrote(self, ref: str) -> None:
        self._written.append(ref)

    def delete_after_commit(self, ref: str) -> None:
        self._replaced.append(ref)

    async def commit(self, session) -> None:
        await session.commit()
        self._committed = True
        for ref in self._replaced:
            _unlink_quietly(ref, "replaced file")
        self._replaced.clear()
        self._written.clear()

    def __enter__(self) -> "FileTransaction":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if not self._committed and self._written:
            logger.warning(
                "content assets: transaction did not commit, removing %d file(s) it wrote",
                len(self._written),
            )
            for ref in self._written:
                _unlink_quietly(ref, "uncommitted file")
        self._replaced.clear()
        self._written.clear()
        return False


def _unlink_quietly(ref: str, what: str) -> None:
    """Best effort: a leftover file is a waste, an exception here would mask
    the error that is already on its way up."""
    try:
        path_for(ref).unlink(missing_ok=True)
    except OSError as exc:
        logger.info("content assets: could not remove %s %s (%s)", what, ref, exc)


def store_bytes(data: bytes, mime: str, *, files: FileTransaction) -> dict:
    """Validate and write one asset. Returns the fields a `ContentAsset` needs.

    Deliberately returns a plain dict and touches no database: the caller owns
    the transaction, and the importer needs to look up an existing row by hash
    BEFORE deciding to write a file at all.

    `files` is required, not optional, on purpose: a write that nobody can
    remove on rollback is the bug `FileTransaction` exists for, and an optional
    argument is one a new caller forgets.
    """
    mime = (mime or "").split(";")[0].strip().lower()
    ext = ALLOWED_TYPES.get(mime)
    if not ext:
        raise AssetRejected(f"unsupported content type {mime!r}")

    kind = _kind_for(mime)
    cap = MAX_VIDEO_BYTES if kind == "video" else MAX_IMAGE_BYTES
    if len(data) > cap:
        raise AssetRejected(
            f"{kind} is {len(data) // 1024 // 1024} MB, cap is {cap // 1024 // 1024} MB"
        )
    if not data:
        raise AssetRejected("empty file")
    if not _signature_ok(ext, data):
        raise AssetRejected(f"bytes do not carry a {ext} signature")

    digest = sha256_of(data)
    width, height = _dimensions(data, kind)

    CONTENT_DIR.mkdir(parents=True, exist_ok=True)
    #: A bare filename with no directory part, for the reason spelled out in
    #: `screenshots.py`: the value travels through the database, and the read
    #: side re-applies `Path(...).name` before joining. Two barriers, not one.
    ref = f"{uuid.uuid4().hex}.{ext}"
    # Recorded BEFORE the write: a write that fails half way must be cleaned up
    # too, and unlinking a file that never appeared costs nothing.
    files.wrote(ref)
    (CONTENT_DIR / ref).write_bytes(data)

    return {
        "kind": kind,
        "ref": ref,
        "sha256": digest,
        "phash": dhash(data) if kind == "image" else None,
        "mime": mime,
        "byte_size": len(data),
        "width": width,
        "height": height,
        "duration_s": None,
    }


def path_for(ref: str) -> Path:
    """Resolve a stored ref to a path, re-applying the barrier.

    `Path(ref).name` strips any directory component that ever reached the
    column, whatever put it there.
    """
    return CONTENT_DIR / Path(ref).name


async def fetch(
    url: str, *, client: Optional[httpx.AsyncClient] = None, channel: str = "social"
) -> tuple[bytes, str]:
    """Download one asset. Returns `(bytes, content_type)`.

    ⚠️ The size cap is enforced by `store_bytes`, not here, and that is a
    deliberate ordering: a streamed early abort would leave the caller unable to
    say *what* it rejected. These are a few dozen files from three known hosts,
    fetched once during a backfill — the simple read is the right one, and the
    timeout is what keeps it bounded.
    """
    # A caller that passes its own client (the WordPress push) opened it through
    # `outbound_http` already, on its own channel.
    if client is not None:
        response = await client.get(url)
    else:
        # The URL comes from a feed we do not control, so it goes through the
        # SSRF guard (F2): public https only, the local network refused, each
        # redirect re-checked. `UnsafeUrl` is an `httpx.HTTPError`, which the
        # importer's asset step already catches and treats as unreachable.
        response = await outbound_http.get_public(
            channel, url, context="asset download",
            timeout=60.0, max_bytes=ASSET_FETCH_CEILING,
        )
    response.raise_for_status()
    mime = response.headers.get("content-type", "")
    return response.content, mime
