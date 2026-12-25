"""Audio work beside the transcription: a playable copy and who spoke when (MEET-2).

Imported ONLY by the worker subprocess (`meeting_transcribe`), never by the
web process, for the same three reasons that module gives: memory, priority
and a C extension that may die without taking uvicorn with it. PyAV and
sherpa-onnx are both C extensions.

PLAYABLE COPY (feedback C, the operator 2026-10-16)
---------------------------------------------
Chrome's MediaRecorder writes a WebM that is streamed, not finished: the
header carries no duration and there is no cue index, so an `<audio>` element
shows no length and cannot seek until it has played through (measured on
the bot: PyAV reports `duration = None` for a 52-minute recording). A stream
copy through PyAV's muxer, which writes to a seekable file, fixes both: no
re-encoding, 2.3 s for those 52 minutes, and the copy reports 3134.7 s.

The ORIGINAL stays untouched beside it. The manifest hash the browser waited
for was computed over the original bytes, and the transcription reads the
original too; the copy exists only to be listened to.

WHO SPOKE WHEN (MEET-2 scope sync, the operator 2026-10-16)
-----------------------------------------------------
sherpa-onnx with the pyannote segmentation-3.0 model (MIT) and a WeSpeaker
ResNet34 embedding (CC-BY-4.0). No torch, no Hugging Face account; the models
are files in the image. Measured on the bot: 52 minutes in about 3 minutes,
1.5 GB peak.

Speakers are numbered in the order they FIRST speak, so "Speaker 1" is
whoever opened the meeting, the same way every time the same audio is run.
"""
import os
import time
from typing import Optional

#: The two files the Dockerfile puts into `meeting_diarization_dir`.
SEGMENTATION_FILE = "segmentation.onnx"
EMBEDDING_FILE = "embedding.onnx"

SAMPLE_RATE = 16_000

#: How far a whisper segment may sit from every speaker turn and still take
#: the nearest one. Further away it stays without a speaker rather than guess.
NEAREST_TURN_SECONDS = 1.0


# ── Playable copy ────────────────────────────────────────────────────────────

def remux(source: str, target: str) -> float:
    """Stream-copy `source` into `target` (same container family, finished file).

    Returns the duration of the copy in seconds. Writes to a temporary name and
    renames, so a half-written copy is never served.
    """
    import av

    tmp = target + ".tmp"
    # Explicit format: the temporary name has no extension to guess from.
    fmt = "ipod" if target.endswith(".m4a") else ("webm" if target.endswith(".webm") else None)
    options = {"movflags": "+faststart"} if fmt == "ipod" else {}
    with av.open(source) as src:
        stream_in = src.streams.audio[0]
        with av.open(tmp, "w", format=fmt, options=options) as dst:
            stream_out = dst.add_stream_from_template(stream_in)
            for packet in src.demux(stream_in):
                # The flush packet at the end of a demux carries no data.
                if packet.dts is None:
                    continue
                packet.stream = stream_out
                dst.mux(packet)
    with av.open(tmp) as check:
        duration = (check.duration or 0) / 1_000_000
    if duration <= 0:
        os.unlink(tmp)
        raise RuntimeError("the copy has no duration either")
    os.replace(tmp, target)
    return duration


# ── Who spoke when ───────────────────────────────────────────────────────────

def models_present(model_dir: str) -> bool:
    return bool(model_dir) and all(
        os.path.isfile(os.path.join(model_dir, name)) for name in (SEGMENTATION_FILE, EMBEDDING_FILE)
    )


def diarize(
    audio, *, model_dir: str, num_speakers: Optional[int], threshold: float, threads: int,
    min_share: float = 0.0,
) -> tuple[list[tuple[float, float, int]], float]:
    """Speaker turns `(start, end, raw_label)` for 16 kHz mono float32 audio.

    `num_speakers` fixes the count when the recorder said how many people
    would speak; otherwise the clustering `threshold` decides and voices
    under `min_share` of the talk are folded (`fold_minor_speakers`).
    Returns the turns and the seconds it took.
    """
    import sherpa_onnx

    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=os.path.join(model_dir, SEGMENTATION_FILE),
            ),
            num_threads=threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=os.path.join(model_dir, EMBEDDING_FILE), num_threads=threads,
        ),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=num_speakers if num_speakers else -1, threshold=threshold,
        ),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    if not config.validate():
        raise RuntimeError("the speaker separation models could not be loaded")
    started = time.monotonic()
    result = sherpa_onnx.OfflineSpeakerDiarization(config).process(audio).sort_by_start_time()
    turns = [(float(r.start), float(r.end), int(r.speaker)) for r in result]
    if not num_speakers:
        turns = fold_minor_speakers(turns, min_share)
    return turns, time.monotonic() - started


def fold_minor_speakers(
    turns: list[tuple[float, float, int]], min_share: float
) -> list[tuple[float, float, int]]:
    """Give the turns of a voice with under `min_share` of the talk time to the
    nearest main voice. Only for the automatic count.

    Measured (MEET-2, AMI ES2004a, 4 people): at threshold 0.9 the clustering
    found 12 "speakers", 8 of them with under 30 seconds each, fragments of
    the four real ones (laughter, overlap, a cough); at 1.0 it found 7. Seven
    names to fill in is not what "count + rename" meant. Folding at 5 % gave
    exactly 4, and a LOWER error than before (24 % vs 26 % frame DER). The largest voice is always kept. When the recorder
    gave the count, nothing is folded: the clustering already has its number.
    """
    if not turns or min_share <= 0:
        return turns
    talk: dict[int, float] = {}
    for start, end, label in turns:
        talk[label] = talk.get(label, 0.0) + (end - start)
    total = sum(talk.values()) or 1.0
    largest = max(talk, key=talk.get)
    major = {label for label, seconds in talk.items() if seconds / total >= min_share} | {largest}
    if len(major) == len(talk):
        return turns
    anchors = [t for t in turns if t[2] in major]
    folded = []
    for start, end, label in turns:
        if label not in major:
            label = min(
                anchors,
                key=lambda a: max(a[0] - end, start - a[1], 0.0),
            )[2]
        folded.append((start, end, label))
    return folded


def assign_speakers(segments: list[dict], turns: list[tuple[float, float, int]]) -> int:
    """Give each whisper segment the speaker it overlaps most. Returns the count.

    Mutates `segments` (adds `"speaker": n`, 1-based, in order of first
    appearance). A segment that overlaps no turn takes the nearest one within
    `NEAREST_TURN_SECONDS`, otherwise it gets no speaker. Segments are ~5 s and
    a speaker change inside one goes to whoever had more of it: the transcript
    is labelled per line, not per word.
    """
    numbering: dict[int, int] = {}
    for seg in segments:
        best, best_overlap = None, 0.0
        for start, end, label in turns:
            if start >= seg["end"]:
                break
            overlap = min(end, seg["end"]) - max(start, seg["start"])
            if overlap > best_overlap:
                best, best_overlap = label, overlap
        if best is None:
            best = _nearest(seg, turns)
        if best is None:
            continue
        if best not in numbering:
            numbering[best] = len(numbering) + 1
        seg["speaker"] = numbering[best]
    return len(numbering)


def _nearest(seg: dict, turns: list[tuple[float, float, int]]) -> Optional[int]:
    best, best_gap = None, NEAREST_TURN_SECONDS
    for start, end, label in turns:
        gap = max(start - seg["end"], seg["start"] - end, 0.0)
        if gap <= best_gap:
            best, best_gap = label, gap
    return best
