"""Speech to text for one meeting, as a separate process (MEET-1).

    python -m app.services.meeting_transcribe <job.json>

Run by `meeting_pipeline` through `asyncio.create_subprocess_exec`, never
imported into the web process, for three reasons that are each enough alone:

  * **Memory.** `medium` peaks at 2.7 GB (step-0 measurement on the bot). In a
    subprocess that memory is returned to the box the moment the meeting is
    done; in the uvicorn worker it would stay resident next to every request.
  * **Priority.** The process lowers itself to nice 19 before loading anything,
    so a transcription yields to the ERP, the bot and Ollama. All the speed
    figures (MEET-2: real-time factor 0.38, plus 0.06 for the speakers) were
    measured at exactly this setting.
  * **Isolation.** A decoder that dies inside a C extension takes this process
    with it, not the only uvicorn worker (the 520 lesson of 2026-08-12, see
    ai-routing.md §4).

The job file names the audio, the model and the vocabulary hints; the result is
written as JSON to the path the job names. Since MEET-2 the same process also
makes the seekable copies (`play`, first, in seconds) and separates the
speakers (`diarization`, last, after whisper has given its memory back) — see
`meeting_audio`. `remux_only` does just the copies, for recordings that were
transcribed before MEET-2. Nothing here touches the database or
the network: the model is loaded from a DIRECTORY when the box's Hugging Face
cache is mounted, so not even a hub lookup leaves the machine.
"""
import glob
import json
import os
import sys
import time
from pathlib import Path


def resolve_model(name: str, hf_cache: str) -> str:
    """A model directory inside the mounted cache, or the bare name (dev).

    faster-whisper accepts either. Passing the directory is what keeps
    production offline: with a name, it would ask the hub which revision is
    current before looking at the cache.
    """
    if not hf_cache:
        return name
    from faster_whisper.utils import _MODELS  # name -> hub repo id

    repo = _MODELS.get(name, name)
    pattern = os.path.join(
        hf_cache, "hub", "models--" + repo.replace("/", "--"), "snapshots", "*", "model.bin"
    )
    matches = sorted(glob.glob(pattern))
    if not matches:
        raise SystemExit(
            f"Whisper model '{name}' is not in the mounted cache ({hf_cache}). "
            "It has to be on the box before a meeting can be transcribed."
        )
    return os.path.dirname(matches[-1])


def _exit_when_orphaned(parent: int) -> None:
    """Die with the process that started us.

    The pipeline treats a recording whose worker it no longer holds as orphaned
    and starts it AGAIN. A worker that outlived its parent would then run twice
    side by side, eight threads each. In production a restart takes the whole
    container down, so this cannot happen there; under `uvicorn --reload` it was
    measured (MEET-1 E2E: three reloads, one surviving worker). One thread,
    a check every five seconds.
    """
    import threading

    def watch() -> None:
        while True:
            time.sleep(5)
            if os.getppid() != parent:
                os._exit(3)

    threading.Thread(target=watch, daemon=True).start()


def make_playable(pairs: list[list[str]]) -> dict:
    """MEET-2: a seekable copy of every audio file. A failure is reported, not raised:
    the original still plays (without seeking), and the transcript matters more."""
    from app.services import meeting_audio

    errors: list[str] = []
    made = 0
    for source, target in pairs:
        try:
            meeting_audio.remux(source, target)
            made += 1
        except Exception as exc:  # noqa: BLE001 - any decoder error, keep its sentence
            errors.append(f"{os.path.basename(source)}: {exc}"[:300])
    return {"play_made": made, "play_errors": errors}


def separate_speakers(job: dict, parts: list, segments: list[dict]) -> dict:
    """MEET-2: label the segments with speakers. Never raises — a transcript without
    labels is still a transcript, and the reason goes to the recording."""
    from app.services import meeting_audio

    spec = job.get("diarization") or {}
    if not spec:
        return {}
    model_dir = spec.get("model_dir") or ""
    if not meeting_audio.models_present(model_dir):
        return {"diarization_error": "Speaker separation is not installed on this server."}
    try:
        import numpy as np

        audio = parts[0] if len(parts) == 1 else np.concatenate(parts)
        turns, seconds = meeting_audio.diarize(
            audio,
            model_dir=model_dir,
            num_speakers=spec.get("num_speakers") or None,
            threshold=float(spec.get("threshold") or 0.9),
            threads=int(spec.get("threads") or 8),
            min_share=float(spec.get("min_share") or 0.0),
        )
    except Exception as exc:  # noqa: BLE001 - keep the sentence, keep the transcript
        return {"diarization_error": f"Speaker separation failed: {exc}"[:400]}
    count = meeting_audio.assign_speakers(segments, turns)
    return {"speaker_count": count, "diarization_seconds": int(round(seconds))}


def run(job: dict) -> dict:
    _exit_when_orphaned(os.getppid())
    try:
        os.nice(19)
    except OSError:  # pragma: no cover - already at the floor, or not permitted
        pass

    # Seconds, not minutes: done first, so the player can seek while whisper runs.
    playable = make_playable(job.get("play") or [])
    if job.get("remux_only"):
        return playable
    if job.get("separate_only"):
        return separate_again(job)

    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio

    started = time.monotonic()
    model = WhisperModel(
        resolve_model(job["model"], job.get("hf_cache") or ""),
        device="cpu",
        compute_type="int8",
        cpu_threads=int(job.get("threads") or 0),
    )

    # Feedback B (2026-10-16): the language is chosen at the start. `mixed`
    # re-detects per window; a fixed language does not, because per-window
    # detection read "guest cottage" as "Gestkottage" in an English meeting.
    choice = job.get("language") or "mixed"
    fixed = choice if choice in ("en", "de") else None

    segments_out: list[dict] = []
    offset = 0.0
    languages: list[str] = []
    # Decoded once and kept: whisper and the speaker separation must see the
    # SAME samples, or the two time lines drift apart across a long meeting.
    # 3 hours at 16 kHz float32 is ~690 MB, next to ~11 GB free on the bot.
    parts: list = []
    for index, path in enumerate(job["files"]):
        audio = decode_audio(path, sampling_rate=16000)
        if job.get("diarization"):
            parts.append(audio)
        segments, info = model.transcribe(
            audio,
            beam_size=5,
            # Mixed: `multilingual` re-detects per window instead of fixing
            # the language from the first 30 seconds, which would translate or
            # garble every German passage of an English meeting. The minutes
            # are English either way.
            language=fixed,
            multilingual=fixed is None,
            # Silence is skipped rather than transcribed: shorter runs, and
            # whisper's well-known habit of inventing text in silence goes away.
            vad_filter=True,
            initial_prompt=job.get("initial_prompt") or None,
            # Names that whisper got wrong in step 0 (a place, Kaaimans) and
            # the people in the room. `hotwords` is fed into EVERY window, the
            # initial prompt only into the first.
            hotwords=job.get("hotwords") or None,
        )
        for seg in segments:
            text = seg.text.strip()
            if text:
                segments_out.append({
                    "start": round(offset + seg.start, 2),
                    "end": round(offset + seg.end, 2),
                    "text": text,
                    "part": index,
                })
        languages.append(info.language)
        offset += float(info.duration or 0)

    dominant = max(set(languages), key=languages.count) if languages else None
    seconds = int(round(time.monotonic() - started))
    del model  # whisper's memory back before the separation loads its models
    speakers = separate_speakers(job, parts, segments_out) if segments_out else {}
    return {
        "language": dominant,
        "duration_seconds": int(round(offset)),
        "segments": segments_out,
        "seconds": seconds,
        **speakers,
        **playable,
    }


def separate_again(job: dict) -> dict:
    """MEET-3: the separation alone, over segments read back from the transcript.

    No whisper model is loaded. The parts are decoded the way `run` decodes
    them and concatenated in the same order, so the clock of the stored
    transcript (offset per part) and the clock of the turns agree.
    """
    from faster_whisper.audio import decode_audio

    parts = [decode_audio(path, sampling_rate=16000) for path in job["files"]]
    segments = [dict(s) for s in job.get("segments") or []]
    speakers = separate_speakers(job, parts, segments) if segments else {}
    return {"segments": segments, **speakers}


def main() -> None:
    job = json.loads(Path(sys.argv[1]).read_text())
    result = run(job)
    out = Path(job["output"])
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(result))
    tmp.replace(out)


if __name__ == "__main__":
    main()
