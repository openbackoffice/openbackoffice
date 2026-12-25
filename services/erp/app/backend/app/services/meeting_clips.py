"""A short piece of a recording, cut on the server (INTERVIEW-1 Durchspiel).

the operator, 2026-10-19, checking quotes on the first real interview: *"loading
audio dauert extrem lange … nach loading audio erscheint einfach ein
play-element, aber der play button ist grau und nicht spielbar"* — and
*"am besten spielt es direkt am Ort des Zitats"*.

WHY A CLIP AND NOT THE WHOLE FILE
---------------------------------
The meeting player (MEET-2) downloads the WHOLE recording as one blob before it
can play anything: an `<audio src>` cannot carry the bearer token, and the
server cannot answer a byte range (Starlette 0.37's `FileResponse` has no
Range support, measured 2026-10-19). For an hour of interview that is tens of
megabytes through the tunnel before the first second plays. To check a quote
the listener needs half a minute around one moment.

So the server cuts exactly that: from `CLIP_BEFORE` seconds before the time to
`CLIP_LENGTH` seconds later, decoded from the stored audio and re-encoded as
AAC in an MP4 container. ~250 KB for 30 seconds, and AAC/MP4 is the one format
every browser plays — Safari included, which is not true of the WebM/Opus that
Chrome on Android records.

The cut decodes, so it does not depend on the stored file being seekable or
even having a duration; `av.open` reads both the originals and MEET-2's
seekable copies. The time is the transcript's, which counts across the parts
of a recording (`meeting_transcribe`: offset + segment time).
"""
from __future__ import annotations

import io
from pathlib import Path

import av

#: Seconds before the quote's time: whisper's line starts a little late more
#: often than early, and a listener wants the lead-in.
CLIP_BEFORE = 3.0
#: Long enough for a sentence or two, short enough to be instant.
CLIP_LENGTH = 30.0
OUTPUT_RATE = 44_100
OUTPUT_BITRATE = 64_000


class ClipUnavailable(RuntimeError):
    """The audio is not there, or the time lies past its end."""


def _duration(path: Path) -> float:
    """Seconds in one part. The container's own figure when it has one (the
    MEET-2 copies do), otherwise counted by decoding (the raw originals)."""
    with av.open(str(path)) as container:
        if container.duration:
            return container.duration / av.time_base
        stream = container.streams.audio[0]
        total = 0.0
        for frame in container.decode(stream):
            total += frame.samples / frame.sample_rate
        return total


def locate(parts: list[Path], at: float) -> tuple[int, float]:
    """(part index, seconds into that part) for a transcript time."""
    offset = 0.0
    for index, path in enumerate(parts):
        length = _duration(path)
        if at < offset + length or index == len(parts) - 1:
            return index, max(0.0, at - offset)
        offset += length
    raise ClipUnavailable("This recording has no audio.")


def cut(parts: list[Path], at: float, *, before: float = CLIP_BEFORE,
        length: float = CLIP_LENGTH) -> bytes:
    """An AAC/MP4 clip from `at - before` for `length` seconds."""
    if not parts or not all(p.is_file() for p in parts):
        raise ClipUnavailable("The audio of this recording is no longer on the server.")
    index, local = locate(parts, max(0.0, at - before))
    start, end = local, local + length

    buffer = io.BytesIO()
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=OUTPUT_RATE)
    with av.open(str(parts[index])) as source, av.open(buffer, "w", format="mp4") as out:
        stream_in = source.streams.audio[0]
        stream_out = out.add_stream("aac", rate=OUTPUT_RATE)
        stream_out.bit_rate = OUTPUT_BITRATE
        stream_out.layout = "mono"
        fifo = av.AudioFifo()
        written = 0
        for frame in source.decode(stream_in):
            if frame.time is None:
                continue
            frame_end = frame.time + frame.samples / frame.sample_rate
            if frame_end <= start:
                continue
            if frame.time >= end:
                break
            frame.pts = None
            for resampled in resampler.resample(frame):
                fifo.write(resampled)
            frame_size = stream_out.codec_context.frame_size or 1024
            while fifo.samples >= frame_size:
                chunk = fifo.read(frame_size)
                chunk.pts = written
                written += chunk.samples
                for packet in stream_out.encode(chunk):
                    out.mux(packet)
        for resampled in resampler.resample(None):
            fifo.write(resampled)
        if fifo.samples:
            chunk = fifo.read()
            chunk.pts = written
            written += chunk.samples
            for packet in stream_out.encode(chunk):
                out.mux(packet)
        for packet in stream_out.encode(None):
            out.mux(packet)
        if written == 0:
            raise ClipUnavailable("There is no audio at that time.")
    return buffer.getvalue()
