"""MEET-2: speakers, the seekable copy, and the honest time estimate.

  T-S1   assignment: a segment takes the speaker it overlaps most, the nearest
         one within a second, or none; numbers follow first appearance
  T-S2   the stored transcript carries "Speaker N:" and reads back; a
         transcript made WITHOUT separation keeps such words as words
  T-S3   the prompt breaks paragraphs where the speaker changes and uses the
         names; the system prompt switches to the labelled rule
  T-S4   pipeline: the job asks for the copy and the separation with the
         chosen count; the count, the note and the front matter are stored
  T-S5   a separation that could not run leaves an unlabelled transcript and
         says why, it never fails the recording
  T-S6   naming: only real numbers, one line each, 409 without labels; the
         rewrite uses the names, keeps the Telegram receipt and the finish
  T-S7   the player gets the seekable copy when it exists; older recordings
         get theirs from an idle tick, once per process
  T-S8   the worker: copies first, `remux_only` stops there, the separation
         runs on the samples whisper saw
  T-S9   a real stream copy (PyAV): a WebM without a length gets one
  T-S10  tenant isolation on the two new write paths
"""
import io
import json
import sys
import types
import uuid
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.models.meeting_recording import MeetingRecording
from app.services import meeting_audio, meeting_minutes, meeting_pipeline, meeting_storage
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_meetings import (  # noqa: F401 - fixtures are used by name
    _create_body,
    _person,
    _uploaded,
    stub_minutes,
)


def _speaker_result(**extra) -> dict:
    result = {
        "language": "en",
        "duration_seconds": 300,
        "seconds": 40,
        "segments": [
            {"start": 0.0, "end": 4.0, "text": "Welcome to Oakhill.", "part": 0, "speaker": 1},
            {"start": 4.0, "end": 9.0, "text": "Thanks, the deck is 42 square metres.", "part": 0, "speaker": 2},
            {"start": 9.0, "end": 12.0, "text": "I will send the quote on Friday.", "part": 0, "speaker": 2},
            {"start": 12.0, "end": 15.0, "text": "Good.", "part": 0, "speaker": 1},
        ],
        "speaker_count": 2,
        "diarization_seconds": 7,
        "play_made": 1,
        "play_errors": [],
    }
    result.update(extra)
    return result


@pytest.fixture
def speaker_transcriber(monkeypatch):
    jobs: list[dict] = []
    replies: list[dict] = []

    async def fake(job):
        jobs.append(job)
        return replies.pop(0) if replies else _speaker_result()

    monkeypatch.setattr(meeting_pipeline, "run_transcriber", fake)
    return types.SimpleNamespace(jobs=jobs, replies=replies)


# ── T-S1 assignment ──────────────────────────────────────────────────────────

def test_segments_take_the_speaker_they_overlap_most():
    turns = [(0.0, 3.0, 7), (3.0, 10.0, 4), (20.0, 25.0, 7)]
    segments = [
        {"start": 0.5, "end": 2.5},    # inside the first turn → raw 7 → Speaker 1
        {"start": 2.0, "end": 8.0},    # 1 s of 7, 5 s of 4 → raw 4 → Speaker 2
        {"start": 10.5, "end": 11.0},  # in no turn, 0.5 s after one → nearest, raw 4
        {"start": 15.0, "end": 16.0},  # 4 s from anything → no speaker
        {"start": 21.0, "end": 22.0},  # raw 7 again → still Speaker 1
    ]
    assert meeting_audio.assign_speakers(segments, turns) == 2
    assert [s.get("speaker") for s in segments] == [1, 2, 2, None, 1]


def test_minor_voices_fold_into_the_nearest_main_voice():
    # Voice 5 has 2 s of 102 s (under 3 %), voice 8 has 10 s: 5 is folded into
    # whichever main turn is nearest in time, the others stay.
    turns = [(0.0, 50.0, 1), (50.5, 52.5, 5), (60.0, 100.0, 2), (100.0, 110.0, 8)]
    assert meeting_audio.fold_minor_speakers(turns, 0.03) == [
        (0.0, 50.0, 1), (50.5, 52.5, 1), (60.0, 100.0, 2), (100.0, 110.0, 8),
    ]
    # Off, and nothing to fold: unchanged. The largest voice always stays.
    assert meeting_audio.fold_minor_speakers(turns, 0.0) == turns
    assert meeting_audio.fold_minor_speakers([(0.0, 1.0, 3)], 0.9) == [(0.0, 1.0, 3)]


# ── T-S2 / T-S3 transcript and prompt ───────────────────────────────────────

def test_speaker_labels_round_trip_and_unlabelled_text_stays_text():
    text = meeting_minutes.transcript_text(_speaker_result()["segments"])
    assert text.splitlines()[1] == "[00:00:04] Speaker 2: Thanks, the deck is 42 square metres."
    back = meeting_pipeline.segments_from_transcript(text)
    assert [s.get("speaker") for s in back] == [1, 2, 2, 1]
    assert back[1]["text"] == "Thanks, the deck is 42 square metres."

    # Someone who SAID "Speaker 2: ..." in a meeting recorded before MEET-2.
    old = "[00:00:01] Speaker 2: please hold the microphone."
    unlabelled = meeting_pipeline.segments_from_transcript(old, labelled=False)
    assert unlabelled == [{"start": 1, "end": 1, "text": "Speaker 2: please hold the microphone."}]


def test_prompt_paragraphs_follow_the_speaker_and_use_names():
    segments = meeting_pipeline.segments_from_transcript(
        meeting_minutes.transcript_text(_speaker_result()["segments"]))
    prompt = meeting_minutes.prompt_paragraphs(segments, {"2": "Jarek"})
    assert prompt.split("\n\n") == [
        "[00:00:00] Speaker 1: Welcome to Oakhill.",
        "[00:00:04] Jarek: Thanks, the deck is 42 square metres. I will send the quote on Friday.",
        "[00:00:12] Speaker 1: Good.",
    ]
    # Without labels nothing changes from MEET-1.
    plain = [{"start": 0, "end": 4, "text": "a"}, {"start": 4, "end": 9, "text": "b"}]
    assert meeting_minutes.prompt_paragraphs(plain) == "[00:00:00] a b"
    assert "has no speaker labels" in meeting_minutes.system_prompt(labelled=False)
    assert "told apart automatically by voice" in meeting_minutes.system_prompt(labelled=True)


def test_speaker_names_are_cleaned_to_one_short_line():
    cleaned = meeting_minutes.clean_speaker_names({
        "1": "  Rupert\nSampson  ", "2": "", "x": "nope", "03": "A" * 100, "4": 5,
    })
    assert cleaned == {"1": "Rupert Sampson", "3": "A" * meeting_minutes.SPEAKER_NAME_MAX}


# ── T-S4 / T-S5 pipeline ─────────────────────────────────────────────────────

async def test_pipeline_asks_for_copy_and_speakers_and_stores_them(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, tenants[0].id, "Two", "Voices")
    created = await client.post("/api/v1/meetings", headers=headers,
                                json=_create_body(person_id, expected_speakers=2))
    assert created.status_code == 201, created.text
    for bad in (0, 11):
        r = await client.post("/api/v1/meetings", headers=headers,
                              json=_create_body(person_id, expected_speakers=bad))
        assert r.status_code == 422, bad
    up = await _finalize_one(client, headers, created.json()["id"])

    await meeting_pipeline.process_recording(up)

    job = speaker_transcriber.jobs[0]
    assert job["diarization"]["num_speakers"] == 2
    assert job["diarization"]["model_dir"] == settings.meeting_diarization_dir
    assert job["diarization"]["threshold"] == settings.meeting_diarization_threshold
    assert len(job["play"]) == 1 and job["play"][0][1].endswith("play-0.webm")

    detail = (await client.get(f"/api/v1/meetings/{up}", headers=headers)).json()
    assert detail["status"] == "done", detail["failure_reason"]
    assert detail["expected_speakers"] == 2
    assert detail["speaker_count"] == 2 and detail["diarization_seconds"] == 7
    assert detail["speaker_note"] is None and detail["speaker_names"] == {}
    assert "[00:00:04] Speaker 2: Thanks" in detail["transcript"]
    assert 'speakers: "told apart by voice: Speaker 1, Speaker 2"' in detail["minutes_md"]

    system, user = stub_minutes[-1]["messages"]
    assert "told apart automatically by voice" in system["content"]
    assert "Speakers in the transcript (told apart by voice): Speaker 1, Speaker 2" in user["content"]
    assert "[00:00:04] Speaker 2: Thanks" in user["content"]


async def test_separation_that_could_not_run_leaves_an_unlabelled_transcript(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    note = "Speaker separation is not installed on this server."
    plain = [{k: v for k, v in s.items() if k != "speaker"} for s in _speaker_result()["segments"]]
    speaker_transcriber.replies.append(_speaker_result(
        segments=plain, speaker_count=None, diarization_seconds=None, diarization_error=note))
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, tenants[0].id, "No", "Models")
    up = await _uploaded(client, headers, person_id, [(0, b"n" * 10)])
    await meeting_pipeline.process_recording(up["id"])

    detail = (await client.get(f"/api/v1/meetings/{up['id']}", headers=headers)).json()
    assert detail["status"] == "done"
    assert detail["speaker_count"] is None and detail["speaker_note"] == note
    assert "Speaker 1" not in detail["transcript"]
    assert f'speakers: "{note}"' in detail["minutes_md"]
    system, user = stub_minutes[-1]["messages"]
    assert "has no speaker labels" in system["content"]
    assert "Speakers in the transcript" not in user["content"]
    # Naming is refused where there is nothing to name.
    r = await client.patch(f"/api/v1/meetings/{up['id']}", headers=headers,
                           json={"speaker_names": {"1": "Rupert"}})
    assert r.status_code == 409


async def _finalize_one(client, headers, meeting_id: int, data: bytes = b"s" * 10) -> int:
    from tests.test_meetings import _put, _sha
    assert (await _put(client, headers, meeting_id, 0, data)).status_code == 200
    fin = await client.post(f"/api/v1/meetings/{meeting_id}/finalize", headers=headers, json={
        "chunk_count": 1, "total_bytes": len(data),
        "manifest_sha256": meeting_storage.manifest_hash([_sha(data)]),
        "client_duration_seconds": 300,
    })
    assert fin.status_code == 200, fin.text
    return meeting_id


# ── T-S6 naming and rewrite ──────────────────────────────────────────────────

async def test_names_reach_the_rewritten_minutes_without_a_second_telegram(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, tenants[0].id, "Name", "Me")
    up = await _uploaded(client, headers, person_id, [(0, b"m" * 10)])
    meeting_id = up["id"]
    # Rewrite before there are minutes: refused.
    assert (await client.post(f"/api/v1/meetings/{meeting_id}/rewrite", headers=headers)).status_code == 409
    await meeting_pipeline.process_recording(meeting_id)

    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        first_finish = row.finished_at - timedelta(days=3)
        row.finished_at = first_finish
        row.notified_at = datetime.utcnow()
        s.add(row)
        await s.commit()

    bad = await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                             json={"speaker_names": {"3": "Nobody"}})
    assert bad.status_code == 422
    named = await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                               json={"speaker_names": {"1": "Tobias\nHazel", "2": "Jarek"}})
    assert named.status_code == 200, named.text
    assert named.json()["speaker_names"] == {"1": "Tobias Hazel", "2": "Jarek"}
    # The stored transcript keeps the numbers: renaming is never lossy.
    assert "Speaker 2: Thanks" in named.json()["transcript"]

    calls_before = len(speaker_transcriber.jobs)
    rewrite = await client.post(f"/api/v1/meetings/{meeting_id}/rewrite", headers=headers)
    assert rewrite.status_code == 200 and rewrite.json()["status"] == "analysing"
    await meeting_pipeline.process_recording(meeting_id)

    assert len(speaker_transcriber.jobs) == calls_before  # no second transcription
    detail = (await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)).json()
    assert detail["status"] == "done"
    assert 'speakers: "told apart by voice: Tobias Hazel, Jarek"' in detail["minutes_md"]
    _, user = stub_minutes[-1]["messages"]
    assert "[00:00:04] Jarek: Thanks, the deck is 42 square metres." in user["content"]
    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        assert row.notified_at is not None
        assert row.finished_at == first_finish


# ── T-S7 player copy and backfill ────────────────────────────────────────────

async def test_player_gets_the_copy_and_old_recordings_get_one_when_idle(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
    monkeypatch,
):
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, tenants[0].id, "Play", "Back")
    up = await _uploaded(client, headers, person_id, [(0, b"o" * 10)])
    await meeting_pipeline.process_recording(up["id"])
    async with session_factory() as s:
        row = await s.get(MeetingRecording, up["id"])
        public_id, mime = row.public_id, row.mime_type

    detail = (await client.get(f"/api/v1/meetings/{up['id']}", headers=headers)).json()
    assert detail["playable"] is False
    original = await client.get(f"/api/v1/meetings/{up['id']}/audio", headers=headers)
    assert original.content == b"o" * 10

    # An idle tick makes the missing copy, through the worker, copies only.
    remux_jobs: list[dict] = []

    async def fake_remux(job):
        remux_jobs.append(job)
        for _source, target in job["play"]:
            with open(target, "wb") as out:
                out.write(b"PLAYABLE")
        return {"play_made": len(job["play"]), "play_errors": []}

    monkeypatch.setattr(meeting_pipeline, "run_transcriber", fake_remux)
    monkeypatch.setattr(meeting_pipeline, "_remux_tried", set())
    for _ in range(10):  # leftovers of other tests may come first
        result = await meeting_pipeline.run_meeting_pipeline_tick()
        if meeting_pipeline._running is not None:
            await meeting_pipeline._running
        if result.get("idle") or meeting_storage.play_path(public_id, 0, mime).exists():
            break
    assert remux_jobs and all(j["remux_only"] for j in remux_jobs)
    assert meeting_storage.play_path(public_id, 0, mime).exists()

    detail = (await client.get(f"/api/v1/meetings/{up['id']}", headers=headers)).json()
    assert detail["playable"] is True
    served = await client.get(f"/api/v1/meetings/{up['id']}/audio", headers=headers)
    assert served.content == b"PLAYABLE"
    # The original is untouched beside it (its hash is the confirmed one).
    assert meeting_storage.segment_path(public_id, 0, mime).read_bytes() == b"o" * 10

    # Once per process: a copy that cannot be made is not retried every minute.
    meeting_storage.play_path(public_id, 0, mime).unlink()
    remux_jobs.clear()
    result = await meeting_pipeline.run_meeting_pipeline_tick()
    assert result.get("remux") != up["id"]


def test_estimate_only_for_the_recording_in_progress():
    now = datetime.utcnow()
    row = MeetingRecording(
        public_id=str(uuid.uuid4()), tenant_id=1, target_type="person", target_id=1,
        consent_confirmed_at=now, consent_user_id=1, recorded_by_user_id=1,
        status="transcribing", stage_started_at=now, client_duration_seconds=3600,
    )
    ready = meeting_pipeline.estimated_ready_at(row, running=True)
    assert ready == now + timedelta(seconds=3600 * meeting_pipeline.ESTIMATED_WORK_PER_AUDIO_SECOND + 30)
    assert meeting_pipeline.estimated_ready_at(row, running=False) is None
    row.status = "analysing"
    assert meeting_pipeline.estimated_ready_at(row, running=True) is None


# ── T-S8 the worker ──────────────────────────────────────────────────────────

def _fake_whisper(monkeypatch, segments_by_call):
    seen: list = []

    class FakeModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            seen.append(audio)
            segs = [types.SimpleNamespace(**s) for s in segments_by_call.pop(0)]
            return iter(segs), types.SimpleNamespace(language="en", duration=len(audio) / 16000)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", types.SimpleNamespace(
        decode_audio=lambda path, sampling_rate: [float(len(seen))] * (2 * sampling_rate)))
    return seen


def test_worker_copies_first_and_separates_on_the_samples_whisper_saw(monkeypatch, tmp_path):
    from app.services import meeting_transcribe

    monkeypatch.setattr(meeting_transcribe, "_exit_when_orphaned", lambda parent: None)
    monkeypatch.setattr(meeting_transcribe.os, "nice", lambda n: 0)
    order: list[str] = []
    monkeypatch.setattr(meeting_audio, "remux", lambda s, t: order.append("remux") or 1.0)

    # remux_only: copies, and nothing of whisper is even imported.
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    only = meeting_transcribe.run({"remux_only": True, "play": [["a", "b"]]})
    assert only == {"play_made": 1, "play_errors": []}

    seen = _fake_whisper(monkeypatch, [
        [{"start": 0.0, "end": 1.5, "text": "first"}],
        [{"start": 0.2, "end": 1.0, "text": "second"}],
    ])
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    for name in (meeting_audio.SEGMENTATION_FILE, meeting_audio.EMBEDDING_FILE):
        (model_dir / name).write_bytes(b"onnx")
    got: dict = {}

    def fake_diarize(audio, **kwargs):
        order.append("diarize")
        got.update(kwargs, samples=len(audio))
        return [(0.0, 1.5, 9), (2.0, 3.0, 4)], 0.4

    monkeypatch.setattr(meeting_audio, "diarize", fake_diarize)
    order.clear()
    result = meeting_transcribe.run({
        "files": ["a.webm", "b.webm"], "model": "medium", "hf_cache": "", "threads": 2,
        "play": [["a.webm", "pa.webm"]],
        "diarization": {"model_dir": str(model_dir), "num_speakers": 2, "threshold": 0.8, "threads": 2},
    })
    assert order == ["remux", "diarize"]
    # Both parts, concatenated: 2 s + 2 s at 16 kHz, the same samples whisper got.
    assert got["samples"] == 4 * 16000 and len(seen) == 2
    assert got["num_speakers"] == 2 and got["threshold"] == 0.8
    assert result["speaker_count"] == 2
    assert [s["speaker"] for s in result["segments"]] == [1, 2]
    assert result["segments"][1]["start"] == 2.2  # offset by the first part

    # Without the model files: a sentence, and the transcript is still there.
    seen = _fake_whisper(monkeypatch, [[{"start": 0.0, "end": 1.0, "text": "alone"}]])
    result = meeting_transcribe.run({
        "files": ["a.webm"], "model": "medium", "hf_cache": "", "threads": 1,
        "diarization": {"model_dir": str(tmp_path / "missing")},
    })
    assert result["diarization_error"] == "Speaker separation is not installed on this server."
    assert result["segments"][0]["text"] == "alone" and "speaker" not in result["segments"][0]


# ── T-S9 a real stream copy ─────────────────────────────────────────────────

class _NoSeek(io.RawIOBase):
    """A write-only stream that cannot seek: how MediaRecorder's file looks."""

    def __init__(self):
        self.buffer = bytearray()

    def writable(self):
        return True

    def seekable(self):
        return False

    def write(self, data):
        self.buffer += data
        return len(data)


def test_remux_gives_a_streamed_webm_its_length(tmp_path):
    av = pytest.importorskip("av")
    import numpy as np

    sink = _NoSeek()
    with av.open(sink, "w", format="webm") as out:
        stream = out.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        tone = (np.sin(np.arange(48000 * 3) * 2 * np.pi * 440 / 48000) * 0.3).astype(np.float32)
        frame = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="flt", layout="mono")
        frame.sample_rate = 48000
        for packet in stream.encode(frame):
            out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    source = tmp_path / "audio-0.webm"
    source.write_bytes(bytes(sink.buffer))
    with av.open(str(source)) as check:
        assert not check.duration  # the problem: no length in the header

    target = tmp_path / "play-0.webm"
    duration = meeting_audio.remux(str(source), str(target))
    assert 2.9 < duration < 3.2
    assert not (tmp_path / "play-0.webm.tmp").exists()
    assert source.read_bytes() == bytes(sink.buffer)  # original untouched


# ── T-S10 tenant isolation on the new write paths ────────────────────────────

async def test_foreign_tenant_can_neither_name_nor_rewrite(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, umber.id, "Other", "Firm")
    up = await _uploaded(client, headers, person_id, [(0, b"f" * 10)])
    await meeting_pipeline.process_recording(up["id"])
    fern42_only = await create_user_with_modules(
        client, headers, fern42.id, f"meet2-f21-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "manage"}, tenant_ids=[fern42.id],
    )
    assert (await client.patch(f"/api/v1/meetings/{up['id']}", headers=fern42_only,
                               json={"speaker_names": {"1": "X"}})).status_code == 404
    assert (await client.post(f"/api/v1/meetings/{up['id']}/rewrite",
                              headers=fern42_only)).status_code == 404
    viewer = await create_user_with_modules(
        client, headers, umber.id, f"meet2-view-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "view"}, tenant_ids=[umber.id],
    )
    assert (await client.post(f"/api/v1/meetings/{up['id']}/rewrite",
                              headers=viewer)).status_code == 403
    detail = (await client.get(f"/api/v1/meetings/{up['id']}", headers=headers)).json()
    assert detail["speaker_names"] == {}
