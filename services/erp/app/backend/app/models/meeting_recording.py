"""Meeting recordings at a contact (MEET-1).

the operator, 2026-10-15: *"könnte man allenfalls ins erp bei den kontakten was
einbauen, wo steht record meeting, es nimmt dann die ganze audiospur auf,
speichert es lokal bis man fertig klickt, und dann wird es intern
transkribiert, analysiert und abgelegt als meeting minutes md?"*

THE STATUS MACHINE LIVES HERE, NOT IN A PROCESS
-----------------------------------------------
    recorded → uploading → transcribing → analysing → done
                                  └──────────┴────────→ failed

  recorded      the browser created the row; no audio has arrived yet
  uploading     at least one chunk is on the server, the upload is not confirmed
  transcribing  the assembled audio is confirmed (length + hash) and waits for,
                or is in, faster-whisper
  analysing     the transcript exists; the minutes call waits or runs
  done          minutes are stored
  failed        `failure_reason` says why, in a sentence for a person

A box restart in the middle of `transcribing` loses the subprocess, never the
row: the pipeline (`services/meeting_pipeline.py`) treats every row in
`transcribing`/`analysing` that no task of the CURRENT process is working on as
orphaned and starts that stage again. `attempts` caps the loop so a recording
that kills the worker cannot do so forever.

TENANT
------
A recording inherits the tenant of the contact it hangs off, exactly like a
CRM note (`history._create_note`): the CRM is cross-tenant, but every row
belongs to one company, and reading it requires that company in
`user_tenant_permissions`.

WHAT IS NOT HERE
----------------
The audio itself. It lives under `/app/data/meetings/<public_id>/` and is
deliberately NOT in the backup (the operator, scope sync: audio 30 days, not backed
up; transcript and minutes are rows and so are backed up with the database).
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

MEETING_STATUSES: tuple[str, ...] = (
    "recorded",
    "uploading",
    "transcribing",
    "analysing",
    "done",
    "failed",
    # MEET-3: finished minutes whose voices are being separated again with a
    # count the user gave afterwards. Ends in "done" either way.
    "separating",
)

#: The statuses the pipeline works on. Everything else is either waiting for the
#: browser or finished.
PIPELINE_STATUSES: tuple[str, ...] = ("transcribing", "analysing", "separating")


class MeetingRecording(SQLModel, table=True):
    __tablename__ = "meeting_recordings"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Generated IN THE BROWSER before any network exists (the recording must
    #: not depend on the server). Creating the row is idempotent on it, so a
    #: create whose response was lost is simply sent again.
    public_id: str = Field(unique=True, index=True, max_length=36)

    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    target_type: str  # 'person' | 'company'
    target_id: int = Field(index=True)

    title: str = ""
    #: Free text: who else was in the room. Also feeds whisper's vocabulary
    #: hints, which is why it is asked for BEFORE the recording starts.
    participants: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))

    #: The mandatory checkbox "All participants consented" (CH: Art. 179ter
    #: StGB), with the moment it was ticked and by whom. A row without it cannot
    #: be created — the API refuses, not the form.
    consent_confirmed_at: datetime
    consent_user_id: int = Field(foreign_key="users.id")
    recorded_by_user_id: int = Field(foreign_key="users.id", index=True)

    #: Client clock. Advisory: the server measures the audio itself.
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    client_duration_seconds: Optional[int] = None
    mime_type: str = ""
    #: What was chosen at the start (MEET-1 feedback B, the operator 2026-10-16):
    #: `en` or `de` fixes whisper's language; `mixed` re-detects per window.
    #: English is the default because per-window detection misread English
    #: words as German in the E2E ("guest cottage" -> "Gestkottage").
    language: str = Field(default="en", sa_column_kwargs={"server_default": "en"})
    #: the operator, 2026-10-16: "die Option des privaten Modells für sensible
    #: Meetings". Ticked at the start; the minutes then go to the private
    #: (TEE) lane, `meeting_minutes_private`, and never to the ordinary one.
    private_minutes: bool = Field(default=False, sa_column_kwargs={"server_default": "false"})
    #: JSON list of {"at_seconds", "duration_seconds", "kind"}: moments the page
    #: was hidden or the recorder had to restart. Shown with the minutes so a
    #: missing minute reads as "the phone was locked", not as nobody speaking.
    gaps_json: str = Field(default="[]", sa_column=Column(Text, nullable=False, server_default="[]"))
    #: MEET-2: "How many people will speak?" at the start. Fixes the speaker
    #: separation's count; empty = it counts by itself (less reliable: on a
    #: one-voice recording the automatic count found 2 to 8 in the measurement).
    expected_speakers: Optional[int] = None

    # ── Interview (INTERVIEW-1) ──────────────────────────────────────────
    #: Ticked at the start, never afterwards: the consent the interviewee heard
    #: is the one in `consent_text`, and switching a recording to "interview"
    #: later would make the stored consent say something they never agreed to.
    is_interview: bool = Field(default=False, sa_column_kwargs={"server_default": "false"})
    #: The exact consent sentence shown when the box was ticked, stored with
    #: `consent_confirmed_at`. NULL on recordings from before INTERVIEW-1, which
    #: showed "All participants consented to this recording." and nothing else.
    consent_text: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: JSON list of {"id", "start_seconds", "end_seconds", "by_user_id", "at"}:
    #: stretches of an interview marked "off the record". They never reach the
    #: article model and never an export; the internal minutes ignore them.
    off_record_json: str = Field(default="[]", sa_column=Column(Text, nullable=False, server_default="[]"))

    status: str = Field(default="recorded", index=True)
    failure_reason: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    attempts: int = 0
    stage_started_at: Optional[datetime] = None

    # ── Upload, confirmed ────────────────────────────────────────────────
    chunk_count: Optional[int] = None
    segment_count: Optional[int] = None
    audio_bytes: Optional[int] = None
    #: sha256 over the per-chunk sha256 hex digests, newline-joined, in seq
    #: order — recomputed from the ASSEMBLED files before the server confirms.
    manifest_sha256: Optional[str] = None
    upload_confirmed_at: Optional[datetime] = None
    audio_deleted_at: Optional[datetime] = None

    # ── Transcript ───────────────────────────────────────────────────────
    transcript: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    transcript_language: Optional[str] = None
    audio_duration_seconds: Optional[int] = None
    stt_model: Optional[str] = None
    stt_seconds: Optional[int] = None

    # ── Speakers (MEET-2) ────────────────────────────────────────────────
    #: How many speakers the separation found. NULL = the transcript has no
    #: speaker labels (recorded before MEET-2, or the separation did not run;
    #: `speaker_note` then says why). The labels themselves are in the
    #: transcript text, "[00:01:02] Speaker 1: …", so they survive the audio.
    speaker_count: Optional[int] = None
    #: JSON object {"1": "a colleague", …}: names given afterwards in the transcript.
    #: Applied when the transcript is shown and when the minutes are written;
    #: the stored transcript keeps the numbers, so a rename is never lossy.
    speaker_names_json: str = Field(default="{}", sa_column=Column(Text, nullable=False, server_default="{}"))
    speaker_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    diarization_seconds: Optional[int] = None

    # ── Minutes ──────────────────────────────────────────────────────────
    minutes_md: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    minutes_model: Optional[str] = None
    analysis_seconds: Optional[int] = None

    finished_at: Optional[datetime] = None
    #: Set when the bot confirms the "Minutes ready" message reached Telegram.
    notified_at: Optional[datetime] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class MeetingChunk(SQLModel, table=True):
    """One received piece of audio. The row is the receipt; the bytes are a file.

    `(recording_id, seq)` is unique, which is what makes a chunk sent twice a
    chunk stored once. A second send with a DIFFERENT hash is refused (409): two
    different pieces of audio claiming the same place is a client bug, and
    keeping either silently would corrupt the recording.
    """

    __tablename__ = "meeting_recording_chunks"
    __table_args__ = (UniqueConstraint("recording_id", "seq", name="uq_meeting_chunk_seq"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    recording_id: int = Field(foreign_key="meeting_recordings.id", index=True)
    seq: int
    #: A new segment starts whenever the browser had to start a new
    #: MediaRecorder (each one writes its own container header). Segments are
    #: assembled into separate files; concatenating two headers is not audio.
    segment: int = 0
    size_bytes: int
    sha256: str
    received_at: datetime = Field(default_factory=datetime.utcnow)
