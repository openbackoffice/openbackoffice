"""MEET-3: separating the voices again, after the minutes, with a given count.

the operator, 2026-11-15: three people in the room, two voices in the minutes, and no
way to correct it afterwards. The count had stayed on "Automatic".

  T-R1   the flow: a done recording with 2 voices, "3" → `separating`; the
         worker gets the stored lines WITHOUT labels and the count; the new
         labels replace the old ones, the names are cleared, the words, the
         minutes, the Telegram receipt and the finish stay; no model call
  T-R2   whatever fails, the recording stays done and readable: a crash, a
         separation that could not run, audio gone in the meantime
  T-R3   refusals: count out of range, not finished, no audio, an interview
         with an article; naming while it runs
  T-R4   a transcript in two parts reads back with its parts and writes the
         "recording resumed" line again
  T-R5   the worker: no whisper model, the parts decoded and concatenated
  T-R6   the time estimate for a separation
  T-R7   tenant isolation and the manage level on the new route
"""
import sys
import types
import uuid
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from app.models.content import ContentItem
from app.models.content_interview import ContentInterview
from app.models.meeting_recording import MeetingRecording
from app.services import meeting_audio, meeting_minutes, meeting_pipeline
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_meetings import _person, _uploaded, stub_minutes  # noqa: F401 - fixture by name
from tests.test_meetings_speakers import _speaker_result, speaker_transcriber  # noqa: F401

THREE = [
    {"start": 0, "end": 4, "text": "Welcome to Oakhill.", "speaker": 1},
    {"start": 4, "end": 9, "text": "Thanks, the deck is 42 square metres.", "speaker": 2},
    {"start": 9, "end": 12, "text": "I will send the quote on Friday.", "speaker": 3},
    {"start": 12, "end": 12, "text": "Good.", "speaker": 1},
]


async def _done_with_two_voices(client, headers, session_factory, tenant_id, last="Three") -> int:
    person_id = await _person(session_factory, tenant_id, "Lars", last)
    up = await _uploaded(client, headers, person_id, [(0, b"r" * 10)])
    await meeting_pipeline.process_recording(up["id"])
    return up["id"]


async def _separate(client, headers, meeting_id, count=3):
    return await client.post(f"/api/v1/meetings/{meeting_id}/separate-voices", headers=headers,
                             json={"count": count})


# ── T-R1 the flow ────────────────────────────────────────────────────────────

async def test_separating_again_relabels_and_keeps_words_minutes_and_receipt(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    headers = auth_headers(admin_user)
    meeting_id = await _done_with_two_voices(client, headers, session_factory, tenants[0].id)
    named = await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                               json={"speaker_names": {"1": "Tobias", "2": "Rupert"}})
    assert named.status_code == 200
    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        row.notified_at = datetime.utcnow()
        row.finished_at = row.finished_at - timedelta(days=2)
        finished, minutes = row.finished_at, row.minutes_md
        s.add(row)
        await s.commit()
    model_calls = len(stub_minutes)

    started = await _separate(client, headers, meeting_id)
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "separating"
    assert started.json()["expected_speakers"] == 3
    # Naming now would name voices that are about to change.
    busy = await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                              json={"speaker_names": {"1": "X"}})
    assert busy.status_code == 409

    speaker_transcriber.replies.append({
        "segments": [dict(s) for s in THREE], "speaker_count": 3, "diarization_seconds": 5,
    })
    await meeting_pipeline.process_recording(meeting_id)

    job = speaker_transcriber.jobs[-1]
    assert job["separate_only"] is True
    assert job["diarization"]["num_speakers"] == 3
    assert len(job["files"]) == 1 and job["output"].endswith("speakers.json")
    # The stored lines, words unchanged, labels taken off.
    assert [s["text"] for s in job["segments"]] == [s["text"] for s in _speaker_result()["segments"]]
    assert all("speaker" not in s for s in job["segments"])

    detail = (await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)).json()
    assert detail["status"] == "done"
    assert detail["speaker_count"] == 3 and detail["diarization_seconds"] == 5
    assert detail["speaker_names"] == {} and detail["speaker_note"] is None
    assert "[00:00:09] Speaker 3: I will send the quote on Friday." in detail["transcript"]
    assert detail["minutes_md"] == minutes
    assert len(stub_minutes) == model_calls  # the minutes wait for the names
    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        assert row.finished_at == finished and row.notified_at is not None

    # The third voice can be named now, and the rewrite is the existing one.
    third = await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                               json={"speaker_names": {"1": "Tobias", "2": "Rupert", "3": "Lars"}})
    assert third.status_code == 200, third.text
    assert (await client.post(f"/api/v1/meetings/{meeting_id}/rewrite", headers=headers)).status_code == 200


# ── T-R2 failures keep the recording ─────────────────────────────────────────

async def test_a_separation_that_goes_wrong_leaves_the_recording_as_it_was(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
    monkeypatch,
):
    headers = auth_headers(admin_user)
    meeting_id = await _done_with_two_voices(client, headers, session_factory, tenants[0].id, "Fail")
    await client.patch(f"/api/v1/meetings/{meeting_id}", headers=headers,
                       json={"speaker_names": {"1": "Tobias"}})
    before = (await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)).json()

    async def check(note_part: str):
        detail = (await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)).json()
        assert detail["status"] == "done"
        assert note_part in (detail["speaker_note"] or "")
        for key in ("transcript", "speaker_count", "speaker_names", "minutes_md"):
            assert detail[key] == before[key], key

    # 1. The separation could not run.
    assert (await _separate(client, headers, meeting_id)).status_code == 200
    speaker_transcriber.replies.append({"segments": [], "diarization_error": "Speaker separation failed: x"})
    await meeting_pipeline.process_recording(meeting_id)
    await check("Speaker separation failed")

    # 2. The worker crashed.
    async def crash(job):
        raise RuntimeError("Transcription failed (exit 137).")

    monkeypatch.setattr(meeting_pipeline, "run_transcriber", crash)
    assert (await _separate(client, headers, meeting_id)).status_code == 200
    await meeting_pipeline.process_recording(meeting_id)
    await check("exit 137")

    # 3. The audio went between the click and the run.
    assert (await _separate(client, headers, meeting_id)).status_code == 200
    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        row.audio_deleted_at = datetime.utcnow()
        s.add(row)
        await s.commit()
    await meeting_pipeline.process_recording(meeting_id)
    await check("no longer on the server")


# ── T-R3 refusals ────────────────────────────────────────────────────────────

async def test_separating_again_is_refused_where_it_cannot_be_right(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    headers = auth_headers(admin_user)
    person_id = await _person(session_factory, tenants[0].id, "Not", "Yet")
    pending = await _uploaded(client, headers, person_id, [(0, b"p" * 10)])
    assert (await _separate(client, headers, pending["id"])).status_code == 409  # not finished

    meeting_id = await _done_with_two_voices(client, headers, session_factory, tenants[0].id, "Refuse")
    for bad in (0, 11):
        assert (await _separate(client, headers, meeting_id, bad)).status_code == 422, bad
    extra = await client.post(f"/api/v1/meetings/{meeting_id}/separate-voices", headers=headers,
                              json={"count": 3, "threshold": 0.5})
    assert extra.status_code == 422  # extra='forbid'

    async with session_factory() as s:
        row = await s.get(MeetingRecording, meeting_id)
        item = ContentItem(tenant_id=row.tenant_id, kind="article", title="An interview",
                           occurred_at=datetime.utcnow())
        s.add(item)
        await s.commit()
        await s.refresh(item)
        s.add(ContentInterview(tenant_id=row.tenant_id, item_id=item.id, recording_id=meeting_id,
                               interviewee_speaker=2, interviewee_name="Rupert"))
        await s.commit()
    refused = await _separate(client, headers, meeting_id)
    assert refused.status_code == 409 and "article" in refused.json()["detail"]

    other = await _done_with_two_voices(client, headers, session_factory, tenants[0].id, "Gone")
    async with session_factory() as s:
        row = await s.get(MeetingRecording, other)
        row.audio_deleted_at = datetime.utcnow()
        s.add(row)
        await s.commit()
    gone = await _separate(client, headers, other)
    assert gone.status_code == 409 and "no longer on the server" in gone.json()["detail"]


# ── T-R4 parts survive the round trip ────────────────────────────────────────

def test_a_transcript_in_two_parts_reads_back_with_its_parts():
    segments = [
        {"start": 1, "end": 2, "text": "one", "speaker": 1},
        {"start": 3725, "end": 3726, "text": "two", "part": 1, "speaker": 2},
    ]
    text = meeting_minutes.transcript_text(segments)
    assert text == "[00:00:01] Speaker 1: one\n[— recording resumed —]\n[01:02:05] Speaker 2: two"
    back = meeting_pipeline.segments_from_transcript(text)
    assert "part" not in back[0] and back[1]["part"] == 1
    assert meeting_minutes.transcript_text(back) == text


# ── T-R5 the worker ──────────────────────────────────────────────────────────

def test_worker_separates_without_whisper_on_the_concatenated_parts(monkeypatch, tmp_path):
    from app.services import meeting_transcribe

    monkeypatch.setattr(meeting_transcribe, "_exit_when_orphaned", lambda parent: None)
    monkeypatch.setattr(meeting_transcribe.os, "nice", lambda n: 0)

    class NoWhisper:
        def __init__(self, *a, **k):
            raise AssertionError("whisper must not be loaded to separate voices again")

    decoded: list[str] = []

    def decode(path, sampling_rate):
        decoded.append(path)
        return [0.0] * (2 * sampling_rate)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=NoWhisper))
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", types.SimpleNamespace(decode_audio=decode))
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    for name in (meeting_audio.SEGMENTATION_FILE, meeting_audio.EMBEDDING_FILE):
        (model_dir / name).write_bytes(b"onnx")
    got: dict = {}

    def fake_diarize(audio, **kwargs):
        got.update(kwargs, samples=len(audio))
        return [(0.0, 1.0, 5), (1.0, 2.0, 6), (2.0, 4.0, 7)], 0.3

    monkeypatch.setattr(meeting_audio, "diarize", fake_diarize)
    result = meeting_transcribe.run({
        "separate_only": True, "files": ["a.webm", "b.webm"],
        "segments": [{"start": 0, "end": 1, "text": "a"}, {"start": 1, "end": 2, "text": "b"},
                     {"start": 2, "end": 4, "text": "c", "part": 1}],
        "diarization": {"model_dir": str(model_dir), "num_speakers": 3, "threads": 1},
    })
    assert decoded == ["a.webm", "b.webm"]
    assert got["samples"] == 4 * 16000 and got["num_speakers"] == 3
    assert result["speaker_count"] == 3
    assert [s["speaker"] for s in result["segments"]] == [1, 2, 3]
    assert [s["text"] for s in result["segments"]] == ["a", "b", "c"]
    assert result["segments"][2]["part"] == 1


# ── T-R6 the estimate ────────────────────────────────────────────────────────

def test_estimate_for_a_separation_uses_its_own_rate():
    now = datetime.utcnow()
    row = MeetingRecording(
        public_id=str(uuid.uuid4()), tenant_id=1, target_type="person", target_id=1,
        consent_confirmed_at=now, consent_user_id=1, recorded_by_user_id=1,
        status="separating", stage_started_at=now, client_duration_seconds=3600,
    )
    ready = meeting_pipeline.estimated_ready_at(row, running=True)
    assert ready == now + timedelta(seconds=3600 * meeting_pipeline.ESTIMATED_SEPARATION_PER_AUDIO_SECOND + 30)


# ── T-R7 tenant isolation ────────────────────────────────────────────────────

async def test_foreign_tenant_and_viewer_cannot_separate_again(
    client: AsyncClient, admin_user, tenants, session_factory, stub_minutes, speaker_transcriber,
):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    meeting_id = await _done_with_two_voices(client, headers, session_factory, umber.id, "Iso")
    fern42_only = await create_user_with_modules(
        client, headers, fern42.id, f"meet3-f21-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "manage"}, tenant_ids=[fern42.id],
    )
    assert (await _separate(client, fern42_only, meeting_id)).status_code == 404
    viewer = await create_user_with_modules(
        client, headers, umber.id, f"meet3-view-{uuid.uuid4().hex[:6]}@example.com",
        {"contacts": "view"}, tenant_ids=[umber.id],
    )
    assert (await _separate(client, viewer, meeting_id)).status_code == 403
    detail = (await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)).json()
    assert detail["status"] == "done" and detail["expected_speakers"] is None


@pytest.fixture(autouse=True)
def _no_real_transcriber(speaker_transcriber):  # noqa: F811 - every test here uses the fake
    return speaker_transcriber
