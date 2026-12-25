"""The meeting pipeline: transcribe, then write minutes, one recording at a time.

A scheduler tick (`run_meeting_pipeline_tick`, every minute) does three things:

  1. Retention: audio older than `meeting_audio_retention_days` after the
     recording finished (done OR failed) is deleted; uploads that never
     completed are given up after the same time.
  2. If this process is already working on a recording, nothing else.
  3. Otherwise it picks the oldest recording in `transcribing`/`analysing` and
     starts a background task for it, then returns at once.

**Resume after a restart is (3), not a special case.** The task handle lives
in this process only. After a deploy or a reboot there is no handle, so every
row still in a pipeline status is by definition orphaned — and the same pick
that starts a fresh recording starts that one's stage again. `attempts` counts
starts per stage; a recording that kills the worker three times is failed with
that sentence instead of looping for ever.

  4. (MEET-2) With nothing in the pipeline: one finished recording from
     before MEET-2 gets its seekable copy (`_next_without_play_copy`).

**One at a time** is the module-level handle. A 2-hour meeting is ~54 minutes
of eight CPU threads (MEET-2 measurement; step 0 had said 21); two of them at
once would take the box's whole CPU from the ERP, the bot and Ollama.
"""
import asyncio
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from sqlmodel import select

from app.core import database
from app.core.config import settings
from app.models.company import Company
from app.models.meeting_recording import PIPELINE_STATUSES, MeetingRecording
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.tenant import Tenant
from app.models.user import User
from app.services import (
    ai_client,
    ai_provider,
    instance_arming,
    instance_values,
    meeting_minutes,
    meeting_storage,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
#: A transcription that has not finished after this long is stuck, not slow.
#: 3 hours of audio measured at ~32 minutes; 4 hours is far past any real run.
TRANSCRIBE_TIMEOUT_SECONDS = 4 * 60 * 60

#: Seconds of work per second of audio, for the "ready around" on screen.
#: MEET-2, measured on the bot on a 52-minute recording of dense speech:
#: whisper medium 0.38 (English 0.375, mixed 0.38), speaker separation 0.06.
#: The step-0 figure of 0.18 came from a sparser recording and does not hold.
ESTIMATED_WORK_PER_AUDIO_SECOND = 0.45
#: MEET-3: separating the voices again, without whisper: the 0.06 above.
ESTIMATED_SEPARATION_PER_AUDIO_SECOND = 0.06


def estimated_ready_at(row: MeetingRecording, running: bool) -> Optional[datetime]:
    """When a recording that is being worked on NOW should be done, or None.

    Only for the one in progress: a queued recording waits for an unknown rest
    of another one, and a guess there would be a promise.
    """
    factors = {
        "transcribing": ESTIMATED_WORK_PER_AUDIO_SECOND,
        "separating": ESTIMATED_SEPARATION_PER_AUDIO_SECOND,
    }
    if not running or row.status not in factors or row.stage_started_at is None:
        return None
    audio = row.client_duration_seconds or row.audio_duration_seconds
    if not audio:
        return None
    return row.stage_started_at + timedelta(seconds=audio * factors[row.status] + 30)

#: How the choice made at the start reads in the minutes' front matter.
LANGUAGE_LABELS = {"en": "English", "de": "German", "mixed": "Mixed (detected per passage)"}

_running: Optional[asyncio.Task] = None
_running_id: Optional[int] = None


def busy_with() -> Optional[int]:
    return _running_id if _running is not None and not _running.done() else None


# ── The tick ─────────────────────────────────────────────────────────────────

async def run_meeting_pipeline_tick() -> dict[str, Any]:
    global _running, _running_id
    cleaned = await apply_retention()
    current = busy_with()
    if current is not None:
        return {"busy": current, "cleaned": cleaned}

    async with database.AsyncSessionLocal() as session:
        row = (await session.exec(
            select(MeetingRecording.id)
            .where(MeetingRecording.status.in_(PIPELINE_STATUSES))  # type: ignore[attr-defined]
            .order_by(MeetingRecording.upload_confirmed_at, MeetingRecording.id)
        )).first()
    if row is None:
        backfill = await _next_without_play_copy()
        if backfill is None:
            return {"idle": True, "cleaned": cleaned}
        _running_id = backfill
        _running = asyncio.create_task(_guarded_remux(backfill), name=f"meeting-remux-{backfill}")
        return {"remux": backfill, "cleaned": cleaned}

    _running_id = row
    _running = asyncio.create_task(_guarded(row), name=f"meeting-{row}")
    return {"started": row, "cleaned": cleaned}


# ── Seekable copies for recordings from before MEET-2 ────────────────────────

#: Recordings whose copy this process already tried to make. A copy that fails
#: is tried again after the next restart, not every minute.
_remux_tried: set[int] = set()


async def _next_without_play_copy() -> Optional[int]:
    """A finished recording that still has its audio but no seekable copy.

    New recordings get their copy inside the transcription job; this is the
    path for the ones transcribed before MEET-2, one per tick, only when there
    is nothing else to do. It ends by itself: 30 days after MEET-2 every
    recording either has its copy or no audio at all.
    """
    async with database.AsyncSessionLocal() as session:
        rows = (await session.exec(
            select(MeetingRecording.id, MeetingRecording.public_id,
                   MeetingRecording.mime_type, MeetingRecording.segment_count)
            .where(
                MeetingRecording.status.in_(("done", "failed")),  # type: ignore[attr-defined]
                MeetingRecording.upload_confirmed_at != None,  # noqa: E711
                MeetingRecording.audio_deleted_at == None,  # noqa: E711
                MeetingRecording.segment_count > 0,
            )
            .order_by(MeetingRecording.id)
        )).all()
    for rid, public_id, mime_type, segment_count in rows:
        if rid in _remux_tried:
            continue
        if meeting_storage.missing_play_copies(public_id, mime_type, segment_count):
            return rid
    return None


async def _guarded_remux(recording_id: int) -> None:
    global _running, _running_id
    _remux_tried.add(recording_id)
    try:
        async with database.AsyncSessionLocal() as session:
            row = await session.get(MeetingRecording, recording_id)
        if row is None:
            return
        pairs = meeting_storage.missing_play_copies(row.public_id, row.mime_type, row.segment_count or 0)
        if not pairs:
            return
        result = await run_transcriber({
            "remux_only": True,
            "play": [[str(a), str(b)] for a, b in pairs],
            "output": str(meeting_storage.recording_dir(row.public_id) / "remux.json"),
        })
        for error in result.get("play_errors") or []:
            logger.warning("Meeting %s: no seekable copy: %s", recording_id, error)
        logger.info("Meeting %s: %s seekable cop(ies) made", recording_id, result.get("play_made"))
    except Exception:  # pragma: no cover - the copy is a convenience, never a crash
        logger.exception("Meeting %s: making the seekable copy failed", recording_id)
    finally:
        _running, _running_id = None, None


async def _guarded(recording_id: int) -> None:
    global _running, _running_id
    try:
        await process_recording(recording_id)
    except Exception:  # pragma: no cover - a bug here must not kill the loop
        logger.exception("Meeting pipeline crashed on recording %s", recording_id)
        await _fail(recording_id, "The pipeline stopped with an internal error. Press Retry.")
    finally:
        _running, _running_id = None, None


async def process_recording(recording_id: int) -> None:
    """Run every stage the recording still needs. The test seam for the pipeline."""
    for _ in range(3):
        status = await _status(recording_id)
        if status == "transcribing":
            await transcribe_stage(recording_id)
        elif status == "analysing":
            await analyse_stage(recording_id)
        elif status == "separating":
            await separate_stage(recording_id)
        else:
            return


# ── Helpers on the row ───────────────────────────────────────────────────────

async def _status(recording_id: int) -> Optional[str]:
    # A column select, not session.get(): the identity map would hand back a
    # stale row (memory: session.get liest aus der Identity-Map).
    async with database.AsyncSessionLocal() as session:
        return (await session.exec(
            select(MeetingRecording.status).where(MeetingRecording.id == recording_id)
        )).first()


async def _update(recording_id: int, **fields: Any) -> None:
    async with database.AsyncSessionLocal() as session:
        row = await session.get(MeetingRecording, recording_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = datetime.utcnow()
        session.add(row)
        await session.commit()


async def _fail(recording_id: int, reason: str) -> None:
    logger.warning("Meeting %s failed: %s", recording_id, reason)
    await _update(
        recording_id, status="failed", failure_reason=reason[:2000],
        finished_at=datetime.utcnow(), stage_started_at=None,
    )


async def _begin_stage(recording_id: int) -> Optional[MeetingRecording]:
    """Count the start; refuse the fourth. Returns a detached copy of the row."""
    async with database.AsyncSessionLocal() as session:
        row = await session.get(MeetingRecording, recording_id)
        if row is None:
            return None
        if row.attempts >= MAX_ATTEMPTS:
            stage = row.status
            row.status = "failed"
            row.failure_reason = (
                f"Stopped after {MAX_ATTEMPTS} attempts at {stage}. The process was "
                "interrupted each time (restart or crash). Press Retry to try again."
            )
            row.finished_at = datetime.utcnow()
            session.add(row)
            await session.commit()
            return None
        row.attempts += 1
        row.stage_started_at = datetime.utcnow()
        row.updated_at = datetime.utcnow()
        session.add(row)
        await session.commit()
        await session.refresh(row)
        session.expunge(row)
        return row


async def _contact_hints(session, row: MeetingRecording) -> tuple[str, list[str]]:
    """(label for the minutes, names for whisper) from the contact."""
    names: list[str] = []
    label = "Unknown contact"
    if row.target_type == "person":
        person = await session.get(Person, row.target_id)
        if person:
            label = f"{person.first_name} {person.last_name}".strip()
            names.append(label)
            company_ids = (await session.exec(
                select(Relationship.company_id).where(Relationship.person_id == person.id)
            )).all()
            companies = [await session.get(Company, cid) for cid in company_ids]
            companies = [c for c in companies if c]
            names += [c.name for c in companies]
            if companies:
                # The first affiliation qualifies the name in the minutes.
                label = f"{label} ({companies[0].name})"
    else:
        company = await session.get(Company, row.target_id)
        if company:
            label = company.name
            names.append(company.name)
    return label, names


def participant_names(participants: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,;\n]+", participants or "") if p.strip()]


def vocabulary_words(value: str) -> list[str]:
    return [w.strip() for w in re.split(r"[,;\n]+", value or "") if w.strip()]


# ── Stage 1: transcription ───────────────────────────────────────────────────

async def run_transcriber(job: dict) -> dict:
    """Start the subprocess and wait for it. Tests replace exactly this."""
    job_path = Path(job["output"]).with_name("job.json")
    job_path.write_text(json.dumps(job))
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.services.meeting_transcribe", str(job_path),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), TRANSCRIBE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("Transcription took longer than four hours and was stopped.")
    if proc.returncode != 0:
        tail = (stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError(
            f"Transcription failed (exit {proc.returncode}). {tail[0][:400]}".strip()
        )
    return json.loads(Path(job["output"]).read_text())


async def transcribe_stage(recording_id: int) -> None:
    row = await _begin_stage(recording_id)
    if row is None:
        return
    if row.audio_deleted_at is not None or not row.segment_count:
        await _fail(recording_id, "The audio is no longer on the server.")
        return
    files = meeting_storage.segment_files(row.public_id, row.mime_type, row.segment_count)
    if not all(f.exists() for f in files):
        await _fail(recording_id, "An audio file of this recording is missing on the server.")
        return

    async with database.AsyncSessionLocal() as session:
        label, names = await _contact_hints(session, row)
        tenant = await session.get(Tenant, row.tenant_id)
        # Places, company and product names this installation says every day
        # (step 0: a place and Kaaimans were wrong in every model). An instance
        # value, not a list in the code: it is THIS installation's vocabulary
        # (NI-1). the bot's row comes from migration f3a9c1e7b4d8.
        vocabulary = vocabulary_words(
            await instance_values.get(session, instance_values.MEETING_VOCABULARY)
        )
    if tenant:
        names.append(tenant.display_name)
    names += participant_names(row.participants)
    hotwords = ", ".join(dict.fromkeys(n for n in names + vocabulary if n))
    output = meeting_storage.recording_dir(row.public_id) / "transcript.json"
    job = {
        "files": [str(f) for f in files],
        "model": settings.meeting_whisper_model,
        "hf_cache": settings.meeting_hf_cache_path,
        "threads": settings.meeting_whisper_threads,
        "initial_prompt": f"Meeting with {label}. " + (
            f"Also present: {', '.join(participant_names(row.participants))}. "
            if row.participants.strip() else ""
        ) + (", ".join(vocabulary) + "." if vocabulary else ""),
        "hotwords": hotwords,
        "language": row.language,
        "output": str(output),
        # MEET-2: seekable copies first (seconds), speakers last (minutes).
        "play": [[str(a), str(b)] for a, b in meeting_storage.missing_play_copies(
            row.public_id, row.mime_type, row.segment_count)],
        "diarization": {
            "model_dir": settings.meeting_diarization_dir,
            "num_speakers": row.expected_speakers,
            "threshold": settings.meeting_diarization_threshold,
            "min_share": settings.meeting_diarization_min_share,
            "threads": settings.meeting_whisper_threads,
        },
    }
    logger.info("Meeting %s: transcription started (%s, %s file(s))",
                recording_id, settings.meeting_whisper_model, len(files))
    try:
        result = await run_transcriber(job)
    except Exception as exc:  # the subprocess said why; keep its sentence
        await _fail(recording_id, str(exc) or type(exc).__name__)
        return

    segments = result.get("segments") or []
    if not segments:
        await _fail(recording_id, "No speech was found in the recording.")
        return
    logger.info(
        "Meeting %s: transcribed %ss of audio in %ss (%s, %s segments); speakers %s in %ss",
        recording_id, result.get("duration_seconds"), result.get("seconds"),
        result.get("language"), len(segments),
        result.get("speaker_count"), result.get("diarization_seconds"),
    )
    for error in result.get("play_errors") or []:
        # The original still plays, only without seeking: worth a log line, not a failure.
        logger.warning("Meeting %s: no seekable copy: %s", recording_id, error)
    await _update(
        recording_id,
        transcript=meeting_minutes.transcript_text(segments),
        transcript_language=result.get("language"),
        audio_duration_seconds=result.get("duration_seconds"),
        stt_model=f"faster-whisper {settings.meeting_whisper_model}",
        stt_seconds=result.get("seconds"),
        speaker_count=result.get("speaker_count"),
        speaker_note=result.get("diarization_error"),
        diarization_seconds=result.get("diarization_seconds"),
        status="analysing",
        attempts=0,
        stage_started_at=None,
    )


# ── Separating the voices again (MEET-3) ────────────────────────────────────

async def separate_stage(recording_id: int) -> None:
    """Label the stored transcript's lines again, with the count the user gave.

    the operator, 2026-11-15: three people in the room, two voices in the minutes,
    and nothing to do about it afterwards. The count had stayed on Automatic,
    where a quiet voice is folded into a louder one (`fold_minor_speakers`).
    This reruns ONLY the separation, on the same audio, over the segments read
    back from the transcript: about 0.06 s of work per second of audio instead
    of 0.45 for a new transcription, and the words stay exactly as they were.

    It never fails the recording: the minutes are finished and stay readable.
    Whatever goes wrong becomes `speaker_note` and the status goes back to
    "done". The old names are cleared on success, because "Speaker 2" now
    means a different voice; the minutes are NOT rewritten here. The user
    names the voices first, then rewrites (one model call, not two).
    `finished_at` and `notified_at` are kept, like a rewrite.
    """
    row = await _begin_stage(recording_id)
    if row is None:
        return

    async def keep(note: str) -> None:
        logger.warning("Meeting %s: voices not separated again: %s", recording_id, note)
        await _update(recording_id, status="done", speaker_note=note[:400], attempts=0,
                      stage_started_at=None)

    if row.audio_deleted_at is not None or not row.segment_count:
        await keep("The audio is no longer on the server, so the voices could not be separated again.")
        return
    files = meeting_storage.segment_files(row.public_id, row.mime_type, row.segment_count)
    if not all(f.exists() for f in files):
        await keep("An audio file of this recording is missing on the server.")
        return
    segments = segments_from_transcript(row.transcript or "", labelled=bool(row.speaker_count))
    if not segments:
        await keep("There is no transcript to label.")
        return
    for seg in segments:
        seg.pop("speaker", None)

    job = {
        "separate_only": True,
        "files": [str(f) for f in files],
        "segments": segments,
        "output": str(meeting_storage.recording_dir(row.public_id) / "speakers.json"),
        "diarization": {
            "model_dir": settings.meeting_diarization_dir,
            "num_speakers": row.expected_speakers,
            "threshold": settings.meeting_diarization_threshold,
            "min_share": settings.meeting_diarization_min_share,
            "threads": settings.meeting_whisper_threads,
        },
    }
    logger.info("Meeting %s: separating the voices again (%s expected)",
                recording_id, row.expected_speakers or "automatic")
    try:
        result = await run_transcriber(job)
    except Exception as exc:  # the subprocess said why; keep its sentence
        await keep(str(exc) or type(exc).__name__)
        return
    if result.get("diarization_error") or not result.get("speaker_count"):
        await keep(result.get("diarization_error") or "No voices were found in the audio.")
        return
    logger.info("Meeting %s: %s voices in %ss", recording_id,
                result.get("speaker_count"), result.get("diarization_seconds"))
    await _update(
        recording_id,
        transcript=meeting_minutes.transcript_text(result["segments"]),
        speaker_count=result["speaker_count"],
        speaker_names_json="{}",
        speaker_note=None,
        diarization_seconds=result.get("diarization_seconds"),
        status="done",
        attempts=0,
        stage_started_at=None,
    )


# ── Stage 2: minutes ─────────────────────────────────────────────────────────

_LINE = re.compile(r"^\[(\d{2}):(\d{2}):(\d{2})\]\s?(?:Speaker (\d+): )?(.*)$")
RESUMED_LINE = meeting_minutes.RESUMED_LINE


def segments_from_transcript(transcript: str, *, labelled: bool = True) -> list[dict]:
    """Back from the stored text to timed segments, so a Retry of the analysis
    (and, since MEET-2, "Rewrite minutes" after naming the speakers) works
    after the audio and its JSON are gone.

    `labelled=False` reads a transcript made WITHOUT speaker separation: there,
    "Speaker 2: …" at the start of a line would be words someone said.

    MEET-3: the "recording resumed" line between two parts sets `part` on the
    segments after it (only from the second part on, so a one-part transcript
    reads back exactly as before), and `transcript_text` writes the line again.
    """
    segments: list[dict] = []
    part = 0
    for line in (transcript or "").splitlines():
        if line.strip() == RESUMED_LINE:
            part += 1
            continue
        match = _LINE.match(line.strip())
        if not match:
            continue
        h, m, s, speaker, text = match.groups()
        if speaker and not labelled:
            text, speaker = f"Speaker {speaker}: {text}", None
        start = int(h) * 3600 + int(m) * 60 + int(s)
        if segments:
            segments[-1]["end"] = max(segments[-1]["start"], start)
        segment = {"start": start, "end": start, "text": text}
        if part:
            segment["part"] = part
        if speaker:
            segment["speaker"] = int(speaker)
        segments.append(segment)
    return segments


def speaker_names(row: MeetingRecording) -> dict[str, str]:
    try:
        return meeting_minutes.clean_speaker_names(json.loads(row.speaker_names_json or "{}"))
    except ValueError:
        return {}


def speakers_summary(segments: list[dict], names: dict[str, str]) -> str:
    """"a colleague, Speaker 2, the operator": the labels in order of first appearance."""
    seen = list(dict.fromkeys(s["speaker"] for s in segments if s.get("speaker")))
    return ", ".join(meeting_minutes.speaker_label(n, names) for n in seen)


def gaps_note(gaps_json: str) -> str:
    try:
        gaps = json.loads(gaps_json or "[]")
    except ValueError:
        return ""
    if not gaps:
        return ""
    items = []
    for gap in gaps:
        at = meeting_minutes.format_clock(float(gap.get("at_seconds") or 0))
        length = int(gap.get("duration_seconds") or 0)
        kind = "screen off / app in background" if gap.get("kind") == "hidden" else "recorder restarted"
        items.append(f"{at} for {length}s ({kind})")
    return "Possible gaps in the recording: " + "; ".join(items) + "."


async def analyse_stage(recording_id: int) -> None:
    row = await _begin_stage(recording_id)
    if row is None:
        return
    async with database.AsyncSessionLocal() as session:
        # Sensitive recordings resolve their OWN task, which inherits nothing:
        # no route from here to the ordinary model exists for them.
        task_key = (ai_provider.TASK_MEETING_MINUTES_PRIVATE if row.private_minutes
                    else ai_provider.TASK_MEETING_MINUTES)
        config = await ai_provider.resolve(session, task_key)
        label, _ = await _contact_hints(session, row)
        tenant = await session.get(Tenant, row.tenant_id)
        recorder = await session.get(User, row.recorded_by_user_id)
        consenter = await session.get(User, row.consent_user_id)

    if not config.configured and row.private_minutes:
        await _fail(recording_id, (
            "The private model is not set up for the ERP on this machine ("
            + (config.status_detail or "no model.") + "). The transcript is kept; "
            "nothing was sent anywhere. See known-context.md, MEET-1, then press Retry."
        ))
        return
    if not config.configured:
        await _fail(recording_id, (
            "Meeting minutes are not configured: " + (config.status_detail or "no model.")
            + " The transcript is kept. Set the task under Settings → AI, then press Retry."
        ))
        return
    # the operator’s rule for this task: no silent switch. A cloud model on a machine
    # where cloud AI is not armed FAILS with that sentence; it does not quietly
    # fall back to a local model. Checked here rather than left to the transport,
    # because in observe mode the transport would let the call through.
    if not config.local and not instance_arming.armed("ai_cloud"):
        await _fail(recording_id, (
            "Cloud AI is not armed on this machine, so the minutes were not written. "
            "The transcript is kept. Arm 'AI (cloud)' under Settings → Instance, then press Retry."
        ))
        return

    segments = segments_from_transcript(row.transcript or "", labelled=bool(row.speaker_count))
    names = speaker_names(row)
    speakers = speakers_summary(segments, names)
    meeting_date = (row.started_at or row.created_at).strftime("%d %b %Y")
    messages = meeting_minutes.build_messages(
        contact_label=label,
        company_label=tenant.display_name if tenant else "",
        participants=row.participants,
        meeting_date=meeting_date,
        duration=meeting_minutes.format_duration(row.audio_duration_seconds),
        transcript_for_prompt=meeting_minutes.prompt_paragraphs(segments, names),
        speakers=speakers,
    )

    started = time.monotonic()
    try:
        result = await meeting_minutes.generate(messages, config, user_id=row.recorded_by_user_id)
    except (ai_client.AiNotConfigured, ai_client.AiProviderError,
            instance_arming.InstanceNotArmed) as exc:
        reason = str(exc) or type(exc).__name__
        await _fail(recording_id, f"The minutes could not be written: {reason} The transcript is kept; press Retry.")
        return
    seconds = int(round(time.monotonic() - started))

    body = meeting_minutes.clean_answer(result.content)
    fields = [
        ("contact", label),
        ("contact_type", row.target_type),
        ("company", tenant.display_name if tenant else ""),
        ("date", (row.started_at or row.created_at).strftime("%Y-%m-%d")),
        ("duration", meeting_minutes.format_duration(row.audio_duration_seconds)),
        ("participants", row.participants.strip() or "not entered"),
        ("language_chosen", LANGUAGE_LABELS.get(row.language, row.language)),
        ("language_spoken", row.transcript_language or "unknown"),
        ("speakers", f"told apart by voice: {speakers}" if speakers else (
            row.speaker_note or "not separated")),
        ("stt_model", row.stt_model or ""),
        ("minutes_model", config.model),
        ("minutes_privacy", "private model (hardware enclave)" if row.private_minutes else "standard"),
        ("recorded_by", recorder.name if recorder else ""),
        ("consent", f"confirmed {meeting_minutes.utc_label(row.consent_confirmed_at)} by "
                    f"{consenter.name if consenter else 'unknown'}"),
    ]
    markdown = meeting_minutes.assemble_markdown(
        title=row.title or f"Meeting with {label}, {meeting_date}",
        fields=fields,
        body=body,
        gaps_note=gaps_note(row.gaps_json),
    )
    logger.info("Meeting %s: minutes written in %ss by %s (%s in / %s out tokens)",
                recording_id, seconds, config.model, result.prompt_tokens, result.completion_tokens)
    await _update(
        recording_id,
        minutes_md=markdown,
        minutes_model=config.model,
        analysis_seconds=seconds,
        status="done",
        failure_reason=None,
        attempts=0,
        stage_started_at=None,
        # A rewrite (MEET-2) keeps the first finish: the audio's 30 days count
        # from the first minutes, not from the latest edit.
        finished_at=row.finished_at or datetime.utcnow(),
    )


# ── Retention ────────────────────────────────────────────────────────────────

#: INTERVIEW-1 (Baustein I): the longest an interview's audio is kept for an
#: article that is never published, counted from the end of the recording.
#:
#: ⚠️ Chosen, and the reasoning is the length of the work, not a guess at
#: storage. An interview article goes out to a person outside the company and
#: comes back: a first draft, their reading, corrections, sometimes a second
#: round, and a publication date that may wait for the season it is about. Six
#: months holds two review rounds and a holiday between them. Past that the
#: draft is abandoned in practice, and the recording of a person's voice — not
#: in the backup, never published — should not outlive the reason it was kept.
INTERVIEW_AUDIO_MAX_DAYS = 180


async def interview_holds(session, recording_ids: list[int]) -> dict[int, Optional[datetime]]:
    """{recording_id: first publication time or None} for recordings an
    interview article was written from. Absent = no article holds it."""
    if not recording_ids:
        return {}
    # Imported here: the content models are not needed by the rest of the
    # pipeline, and the meeting side must not depend on the content side to start.
    from sqlalchemy import func

    from app.models.content import ContentPublication
    from app.models.content_interview import ContentInterview

    links = (await session.exec(
        select(ContentInterview.recording_id, ContentInterview.item_id).where(
            ContentInterview.recording_id.in_(recording_ids)  # type: ignore[attr-defined]
        )
    )).all()
    if not links:
        return {}
    items = [item_id for _rid, item_id in links]
    published = dict((await session.exec(
        select(ContentPublication.item_id, func.min(ContentPublication.published_at))
        .where(
            ContentPublication.item_id.in_(items),  # type: ignore[attr-defined]
            ContentPublication.status == "published",
            ContentPublication.published_at != None,  # noqa: E711
        )
        .group_by(ContentPublication.item_id)
    )).all())
    holds: dict[int, Optional[datetime]] = {}
    for recording_id, item_id in links:
        when = published.get(item_id)
        if recording_id not in holds:
            holds[recording_id] = when
            continue
        # Several articles from one recording (the bridge makes one, but a
        # person could delete and recreate): the audio stays for the LAST of
        # them, so one unpublished article keeps holding it.
        previous = holds[recording_id]
        holds[recording_id] = None if previous is None or when is None else max(previous, when)
    return holds


def audio_delete_after(
    row: MeetingRecording, held: bool, published_at: Optional[datetime], days: int
) -> Optional[datetime]:
    """When this recording's audio goes. None = it is not scheduled to go.

    An ordinary recording: `days` after it finished. One an interview article
    was written from: `days` after the article was first published, or — never
    published — `INTERVIEW_AUDIO_MAX_DAYS` after it finished. The quotes are
    checked by listening, and the listening has to be possible until the text
    is out.
    """
    if days <= 0 or row.finished_at is None:
        return None
    if not held:
        return row.finished_at + timedelta(days=days)
    if published_at is not None:
        return published_at + timedelta(days=days)
    return row.finished_at + timedelta(days=max(days, INTERVIEW_AUDIO_MAX_DAYS))


async def apply_retention(now: Optional[datetime] = None) -> int:
    """Delete audio past its time. Returns how many recordings lost their audio."""
    days = settings.meeting_audio_retention_days
    if days <= 0:
        return 0
    moment = now or datetime.utcnow()
    cutoff = moment - timedelta(days=days)
    cleaned = 0
    async with database.AsyncSessionLocal() as session:
        candidates = (await session.exec(
            select(MeetingRecording).where(
                MeetingRecording.status.in_(("done", "failed")),  # type: ignore[attr-defined]
                MeetingRecording.audio_deleted_at == None,  # noqa: E711
                MeetingRecording.finished_at != None,  # noqa: E711
                MeetingRecording.finished_at < cutoff,
            )
        )).all()
        # INTERVIEW-1: a recording an article was written from stays until the
        # article is out (Baustein I). Every candidate is past the ordinary
        # cutoff; the hold decides whether it is past ITS cutoff.
        holds = await interview_holds(session, [r.id for r in candidates])
        finished = []
        for row in candidates:
            due = audio_delete_after(row, row.id in holds, holds.get(row.id), days)
            if due is not None and due <= moment:
                finished.append(row)
        abandoned = (await session.exec(
            select(MeetingRecording).where(
                MeetingRecording.status.in_(("recorded", "uploading")),  # type: ignore[attr-defined]
                MeetingRecording.audio_deleted_at == None,  # noqa: E711
                MeetingRecording.created_at < cutoff,
            )
        )).all()
        stamp = now or datetime.utcnow()
        for row in finished:
            meeting_storage.delete_audio(row.public_id)
            row.audio_deleted_at = stamp
            session.add(row)
            cleaned += 1
        for row in abandoned:
            meeting_storage.delete_audio(row.public_id)
            row.audio_deleted_at = stamp
            row.status = "failed"
            row.failure_reason = f"The upload never completed and was given up after {days} days."
            row.finished_at = stamp
            session.add(row)
            cleaned += 1
        if cleaned:
            await session.commit()
    if cleaned:
        logger.info("Meeting retention: audio of %s recording(s) deleted", cleaned)
    return cleaned
