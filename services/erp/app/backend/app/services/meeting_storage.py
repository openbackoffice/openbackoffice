"""Where meeting audio lives on disk, and how it is put back together (MEET-1).

Same discipline as `property_files.py`: files under `/app/data`, never
StaticFiles-mounted, served only through an authenticated endpoint. One
directory per recording, named by its `public_id`:

    /app/data/meetings/<public_id>/chunks/000042.part   while uploading
    /app/data/meetings/<public_id>/audio-0.webm         after confirmation
    /app/data/meetings/<public_id>/audio-1.webm         (a second segment)
    /app/data/meetings/<public_id>/play-0.webm          seekable copy (MEET-2)

⚠️ **`data/meetings` is excluded from the backup** (`deploy/bf2-backup-db.sh`,
the operator’s scope sync: audio 30 days, not backed up). Transcript and minutes are
database rows and ARE backed up. The host audit checks the exclude.

THE CONFIRMATION IS THE WHOLE POINT
-----------------------------------
The browser deletes its local copy only when the server confirms the ASSEMBLED
audio — not when the last chunk was accepted. So `assemble()` does not trust the
receipts: it writes the segment files, then reads them BACK, cuts them at the
recorded chunk sizes and recomputes every chunk's sha256 from the bytes that are
actually on disk. The manifest hash built from those is what goes back to the
browser, and the browser compares it with the one it computed itself.
"""
import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.models.meeting_recording import MeetingChunk

DATA_DIR = Path("/app/data")
MEETINGS_DIR = DATA_DIR / "meetings"

#: 30-second slices of 48 kbit/s audio are ~180 KB. 10 MB is a generous ceiling
#: that still bounds what one request can make the server hold in memory.
MAX_CHUNK_BYTES = 10 * 1024 * 1024
#: 3 hours (the recorder's hard stop) at 30-second slices is 360 chunks; the
#: slack covers segment restarts and a browser that slices finer.
MAX_CHUNKS = 2_000

#: What the browser may record in. Opus in WebM (Chrome, Firefox, Android) and
#: AAC in MP4 (WebKit — which includes Chrome on the iPhone).
EXTENSIONS: dict[str, str] = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
}


class AssemblyError(RuntimeError):
    """The assembled audio does not match what the receipts promised."""


def mime_base(mime_type: str) -> str:
    return (mime_type or "").split(";", 1)[0].strip().lower()


def extension_for(mime_type: str) -> str:
    return EXTENSIONS.get(mime_base(mime_type), "bin")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_hash(chunk_hashes: list[str]) -> str:
    """The recording's fingerprint: sha256 of the chunk digests, in seq order.

    Hash-of-hashes rather than a hash of the whole file, because the browser
    cannot hash incrementally (`crypto.subtle` digests one buffer) and three
    hours of audio in one buffer is ~65 MB on a phone. Every chunk digest is
    still recomputed from the assembled bytes, so nothing is taken on trust.
    """
    return sha256_hex("\n".join(chunk_hashes).encode("ascii"))


def recording_dir(public_id: str) -> Path:
    # public_id is validated as a UUID at the API; resolve() is the second fence.
    path = (MEETINGS_DIR / public_id).resolve()
    if not str(path).startswith(str(MEETINGS_DIR.resolve())):
        raise ValueError("invalid recording path")
    return path


def chunk_path(public_id: str, seq: int) -> Path:
    return recording_dir(public_id) / "chunks" / f"{seq:06d}.part"


def segment_path(public_id: str, segment: int, mime_type: str) -> Path:
    return recording_dir(public_id) / f"audio-{segment}.{extension_for(mime_type)}"


def write_chunk(public_id: str, seq: int, data: bytes) -> None:
    path = chunk_path(public_id, seq)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-rename: a crash mid-write leaves a .tmp, never a short .part
    # that a later assembly would read as the real chunk.
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def read_chunk(public_id: str, seq: int) -> bytes | None:
    path = chunk_path(public_id, seq)
    return path.read_bytes() if path.exists() else None


@dataclass(frozen=True)
class Assembled:
    total_bytes: int
    manifest_sha256: str
    segment_count: int


def assemble(public_id: str, mime_type: str, chunks: list[MeetingChunk]) -> Assembled:
    """Concatenate the chunks into one file per segment and verify by reading back.

    `chunks` must be complete and in seq order (the caller checked for gaps).
    Raises `AssemblyError` when a chunk file is missing or its bytes no longer
    match its receipt — the browser then keeps its copy and the user sees why.
    """
    by_segment: dict[int, list[MeetingChunk]] = {}
    for chunk in chunks:
        by_segment.setdefault(chunk.segment, []).append(chunk)

    # Files are numbered 0..n-1 in segment order, whatever numbers the browser
    # used: a restart that produced no audio leaves no hole in the file names.
    ordered = sorted(by_segment.items())
    for index, (_segment, members) in enumerate(ordered):
        target = segment_path(public_id, index, mime_type)
        tmp = target.with_suffix(target.suffix + ".tmp")
        with tmp.open("wb") as out:
            for chunk in members:
                data = read_chunk(public_id, chunk.seq)
                if data is None:
                    tmp.unlink(missing_ok=True)
                    raise AssemblyError(f"Chunk {chunk.seq} is recorded but its file is missing.")
                out.write(data)
        tmp.replace(target)

    # Read BACK and recompute. This is the check the browser's delete waits on.
    digests: list[str] = []
    total = 0
    for index, (segment, members) in enumerate(ordered):
        with segment_path(public_id, index, mime_type).open("rb") as handle:
            for chunk in members:
                data = handle.read(chunk.size_bytes)
                if len(data) != chunk.size_bytes or sha256_hex(data) != chunk.sha256:
                    raise AssemblyError(
                        f"Chunk {chunk.seq} does not match its receipt after assembly."
                    )
                digests.append(chunk.sha256)
                total += len(data)
            if handle.read(1):
                raise AssemblyError(f"Segment {segment} is longer than its chunks.")

    return Assembled(
        total_bytes=total,
        manifest_sha256=manifest_hash(digests),
        segment_count=len(by_segment),
    )


def drop_chunks(public_id: str) -> None:
    shutil.rmtree(recording_dir(public_id) / "chunks", ignore_errors=True)


def segment_files(public_id: str, mime_type: str, segment_count: int) -> list[Path]:
    return [segment_path(public_id, s, mime_type) for s in range(segment_count)]


def play_path(public_id: str, segment: int, mime_type: str) -> Path:
    """MEET-2: the seekable copy of a segment, beside the original (`meeting_audio.remux`).

    The original is never replaced: the confirmed manifest hash was computed
    over its bytes. The copy is what the player gets when it exists.
    """
    return recording_dir(public_id) / f"play-{segment}.{extension_for(mime_type)}"


def play_files(public_id: str, mime_type: str, segment_count: int) -> list[Path]:
    return [play_path(public_id, s, mime_type) for s in range(segment_count)]


def missing_play_copies(public_id: str, mime_type: str, segment_count: int) -> list[tuple[Path, Path]]:
    """(original, copy) for every segment whose original exists and copy does not."""
    return [
        (original, copy)
        for original, copy in zip(
            segment_files(public_id, mime_type, segment_count),
            play_files(public_id, mime_type, segment_count),
        )
        if original.exists() and not copy.exists()
    ]


def delete_audio(public_id: str) -> None:
    """Remove every audio byte of a recording (segments AND leftover chunks)."""
    shutil.rmtree(recording_dir(public_id), ignore_errors=True)
