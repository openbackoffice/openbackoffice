"""Meeting recordings at a contact (MEET-1).

Every route is under the Contacts gate (router.py), level from the method like
the rest of the CRM. Two further rules are enforced HERE, per row:

  * **Tenant.** A recording belongs to its contact's company, like a CRM note.
    A recording of a company the caller may not see answers 404 — the house
    rule (`assert_tenant_allowed`), indistinguishable from "does not exist".
  * **Only the recorder writes audio.** Chunks and the finalize call are
    refused (403) for anyone but the user who created the recording. A second
    account must not be able to append minutes of audio to someone else's
    meeting, even inside the same company.

The upload contract, in the order the browser uses it:

    POST  /meetings                       create (idempotent on public_id)
    PUT   /meetings/{id}/chunks/{seq}     one piece, raw body, X-Chunk-Sha256
    GET   /meetings/{id}/upload           which seqs the server holds
    POST  /meetings/{id}/finalize         assemble, verify, confirm (or 409 + missing)

The browser deletes its local copy only on a `confirmed: true` whose
`manifest_sha256` and `total_bytes` equal its own (frontend/src/lib/meetings).

The Telegram half (`notices_router`) is a SECOND router at Contacts `view`,
because the bot's token is capped at view on the module axis; its single write
path is opened in `TOKEN_WRITE_PATHS` (deps.py), as XE-1 did for its ack.
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, assert_tenant_allowed, current_user, user_permissions
from app.core.config import settings
from app.core.database import get_session
from app.models.company import Company
from app.models.meeting_recording import MeetingChunk, MeetingRecording
from app.models.person import Person
from app.models.user import User
from app.services import meeting_consent, meeting_minutes, meeting_pipeline, meeting_storage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/meetings", tags=["meetings"])
notices_router = APIRouter(prefix="/meeting-notices", tags=["meetings"])

#: The recorder stops itself at 3:00 (scope sync). A little slack for the
#: client clock; anything beyond is not a meeting this recorder produced.
MAX_DURATION_SECONDS = 3 * 60 * 60 + 15 * 60
#: How far back the Telegram outbox looks. A deploy that brings the bot thread
#: up for the first time must not announce old meetings.
NOTICE_WINDOW = timedelta(days=7)
#: The "How many people will speak?" choice offers up to this many. A meeting
#: with more voices is better left to the automatic count.
MAX_SPEAKERS = 10


# ── Schemas ──────────────────────────────────────────────────────────────────

class MeetingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_id: str
    target_type: Literal["person", "company"]
    target_id: int
    title: str = Field(default="", max_length=200)
    participants: str = Field(default="", max_length=2000)
    #: Must be literally true. The checkbox is mandatory in the form; this makes
    #: it mandatory for every other caller too.
    consent_confirmed: Literal[True]
    consent_confirmed_at: datetime
    started_at: Optional[datetime] = None
    mime_type: str = Field(max_length=100)
    #: Feedback B: the spoken language, chosen at the start. Default English.
    language: Literal["en", "de", "mixed"] = "en"
    #: Sensitive meeting: minutes from the private (TEE) model.
    private: bool = False
    #: MEET-2: "How many people will speak?" Empty = counted automatically.
    expected_speakers: Optional[int] = Field(default=None, ge=1, le=MAX_SPEAKERS)
    #: INTERVIEW-1: "This is an interview", ticked at the start. Only here —
    #: there is no route that turns an existing recording into one.
    interview: bool = False
    #: The consent sentence the screen showed (`services/meeting_consent.py`).
    consent_text: Optional[str] = Field(default=None, max_length=1000)


class OffRecordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(ge=1)


class OffRecordSet(BaseModel):
    """The whole list, replacing what is stored. An empty list clears it."""

    model_config = ConfigDict(extra="forbid")
    ranges: list[OffRecordIn] = Field(default_factory=list, max_length=200)


class OffRecordOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    start_seconds: int
    end_seconds: int
    by_name: str
    at: datetime


class MeetingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(default=None, max_length=200)
    participants: Optional[str] = Field(default=None, max_length=2000)
    #: MEET-2: {"1": "a colleague"}. Replaces the whole mapping; an empty name
    #: removes it. Only numbers the transcript actually has are accepted.
    speaker_names: Optional[dict[str, str]] = Field(default=None, max_length=MAX_SPEAKERS * 3)


class GapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at_seconds: float = Field(ge=0)
    duration_seconds: float = Field(ge=0)
    kind: Literal["hidden", "restart"]


class FinalizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_count: int = Field(ge=1, le=meeting_storage.MAX_CHUNKS)
    total_bytes: int = Field(ge=1)
    manifest_sha256: str = Field(min_length=64, max_length=64)
    ended_at: Optional[datetime] = None
    client_duration_seconds: Optional[int] = Field(default=None, ge=0, le=MAX_DURATION_SECONDS)
    gaps: list[GapIn] = Field(default_factory=list, max_length=500)


class MeetingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    public_id: str
    target_type: str
    target_id: int
    title: str
    participants: str
    status: str
    failure_reason: Optional[str]
    started_at: Optional[datetime]
    ended_at: Optional[datetime]
    duration_seconds: Optional[int]
    created_at: datetime
    finished_at: Optional[datetime]
    recorded_by_user_id: int
    recorded_by_name: str
    consent_confirmed_at: datetime
    consent_by_name: str
    has_audio: bool
    has_minutes: bool
    #: True while THIS process is transcribing or analysing it (vs. queued).
    in_progress: bool
    language: str
    private: bool
    #: INTERVIEW-1
    is_interview: bool = False
    #: NULL for recordings from before INTERVIEW-1 (they showed RECORDING_V1).
    consent_text: Optional[str] = None


class GapOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at_seconds: float
    duration_seconds: float
    kind: str


class MeetingDetailOut(MeetingOut):
    transcript: Optional[str]
    transcript_language: Optional[str]
    minutes_md: Optional[str]
    gaps: list[GapOut]
    segment_count: Optional[int]
    audio_bytes: Optional[int]
    audio_deleted_at: Optional[datetime]
    #: When the audio will be deleted (finished + retention), if it still exists.
    audio_delete_after: Optional[datetime]
    stt_model: Optional[str]
    stt_seconds: Optional[int]
    minutes_model: Optional[str]
    analysis_seconds: Optional[int]
    mime_type: str
    # MEET-2
    expected_speakers: Optional[int]
    #: NULL = the transcript has no speaker labels; `speaker_note` says why.
    speaker_count: Optional[int]
    speaker_names: dict[str, str]
    speaker_note: Optional[str]
    diarization_seconds: Optional[int]
    #: Every segment has its seekable copy (the player can show a length).
    playable: bool
    stage_started_at: Optional[datetime]
    #: Only while this recording is being transcribed right now.
    estimated_ready_at: Optional[datetime]
    # INTERVIEW-1
    off_record: list[OffRecordOut] = []
    #: The interview article written from this recording, if any. Only its id:
    #: the article is in Marketing, which the caller may not hold.
    article_item_id: Optional[int] = None
    #: True while an unpublished article keeps the audio past the usual 30 days.
    audio_held_for_article: bool = False


class UploadStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    received: list[int]
    confirmed: bool
    total_bytes: Optional[int]
    manifest_sha256: Optional[str]


class FinalizeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: bool
    total_bytes: int
    manifest_sha256: str
    segment_count: int
    status: str


class NoticeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: Literal["ready", "failed"]
    contact_name: str
    title: str
    duration_seconds: Optional[int]
    failure_reason: Optional[str]
    #: Relative; the bot puts its public base (BF2_LINK_BASE) in front.
    link_path: str


class NoticesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notices: list[NoticeOut]


class NoticeAckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(max_length=200)


# ── Helpers ──────────────────────────────────────────────────────────────────

async def _contact(session: AsyncSession, target_type: str, target_id: int):
    model = Person if target_type == "person" else Company
    contact = await session.get(model, target_id)
    if contact is None:
        raise HTTPException(404, "Contact not found")
    return contact


def _contact_name(contact) -> str:
    if isinstance(contact, Person):
        return f"{contact.first_name} {contact.last_name}".strip()
    return contact.name


async def _load(session: AsyncSession, meeting_id: int, perms: Permissions) -> MeetingRecording:
    row = await session.get(MeetingRecording, meeting_id)
    if row is None:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(row.tenant_id, perms)
    return row


def _naive_utc(moment: datetime) -> datetime:
    """Stored as naive UTC like every timestamp here. Converted, not stripped:
    `.replace(tzinfo=None)` on "11:00+02:00" would store 11:00 instead of 09:00."""
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _require_recorder(row: MeetingRecording, user: User) -> None:
    if row.recorded_by_user_id != user.id:
        raise HTTPException(403, "Only the person who recorded this meeting can upload its audio.")


async def _user_name(session: AsyncSession, user_id: int, cache: dict[int, str]) -> str:
    if user_id not in cache:
        user = await session.get(User, user_id)
        cache[user_id] = user.name if user else "Unknown"
    return cache[user_id]


def _has_audio(row: MeetingRecording) -> bool:
    return row.upload_confirmed_at is not None and row.audio_deleted_at is None


async def _out(session: AsyncSession, row: MeetingRecording, names: dict[int, str]) -> dict:
    return dict(
        id=row.id,
        public_id=row.public_id,
        target_type=row.target_type,
        target_id=row.target_id,
        title=row.title,
        participants=row.participants,
        status=row.status,
        failure_reason=row.failure_reason,
        started_at=row.started_at,
        ended_at=row.ended_at,
        duration_seconds=row.audio_duration_seconds or row.client_duration_seconds,
        created_at=row.created_at,
        finished_at=row.finished_at,
        recorded_by_user_id=row.recorded_by_user_id,
        recorded_by_name=await _user_name(session, row.recorded_by_user_id, names),
        consent_confirmed_at=row.consent_confirmed_at,
        consent_by_name=await _user_name(session, row.consent_user_id, names),
        has_audio=_has_audio(row),
        has_minutes=bool(row.minutes_md),
        in_progress=meeting_pipeline.busy_with() == row.id,
        language=row.language,
        private=row.private_minutes,
        is_interview=row.is_interview,
        consent_text=row.consent_text,
    )


def _off_record_items(row: MeetingRecording) -> list[dict]:
    try:
        items = json.loads(row.off_record_json or "[]")
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


async def _off_record_out(session: AsyncSession, row: MeetingRecording) -> list[OffRecordOut]:
    names: dict[int, str] = {}
    out: list[OffRecordOut] = []
    for item in _off_record_items(row):
        try:
            out.append(OffRecordOut(
                id=str(item["id"]),
                start_seconds=int(item["start_seconds"]),
                end_seconds=int(item["end_seconds"]),
                by_name=await _user_name(session, int(item.get("by_user_id") or 0), names),
                at=datetime.fromisoformat(str(item["at"])),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda r: r.start_seconds)


async def _article_link(session: AsyncSession, row: MeetingRecording) -> Optional[int]:
    from app.models.content_interview import ContentInterview

    return (await session.exec(
        select(ContentInterview.item_id).where(ContentInterview.recording_id == row.id)
    )).first()


async def _detail(session: AsyncSession, row: MeetingRecording) -> MeetingDetailOut:
    try:
        gaps = json.loads(row.gaps_json or "[]")
    except ValueError:
        gaps = []
    holds = await meeting_pipeline.interview_holds(session, [row.id])
    held = row.id in holds
    delete_after = None
    if _has_audio(row):
        delete_after = meeting_pipeline.audio_delete_after(
            row, held, holds.get(row.id), settings.meeting_audio_retention_days)
    return MeetingDetailOut(
        **await _out(session, row, {}),
        transcript=row.transcript,
        transcript_language=row.transcript_language,
        minutes_md=row.minutes_md,
        gaps=[GapOut(**g) for g in gaps],
        segment_count=row.segment_count,
        audio_bytes=row.audio_bytes,
        audio_deleted_at=row.audio_deleted_at,
        audio_delete_after=delete_after,
        stt_model=row.stt_model,
        stt_seconds=row.stt_seconds,
        minutes_model=row.minutes_model,
        analysis_seconds=row.analysis_seconds,
        mime_type=row.mime_type,
        expected_speakers=row.expected_speakers,
        speaker_count=row.speaker_count,
        speaker_names=meeting_pipeline.speaker_names(row),
        speaker_note=row.speaker_note,
        diarization_seconds=row.diarization_seconds,
        playable=_has_audio(row) and bool(row.segment_count) and all(
            p.exists() for p in meeting_storage.play_files(row.public_id, row.mime_type, row.segment_count or 0)
        ),
        stage_started_at=row.stage_started_at,
        estimated_ready_at=meeting_pipeline.estimated_ready_at(
            row, meeting_pipeline.busy_with() == row.id),
        off_record=await _off_record_out(session, row),
        article_item_id=await _article_link(session, row),
        audio_held_for_article=held and holds.get(row.id) is None and _has_audio(row),
    )


async def _chunks(session: AsyncSession, recording_id: int) -> list[MeetingChunk]:
    return list((await session.exec(
        select(MeetingChunk).where(MeetingChunk.recording_id == recording_id).order_by(MeetingChunk.seq)
    )).all())


def _confirmation(row: MeetingRecording) -> FinalizeOut:
    return FinalizeOut(
        confirmed=True,
        total_bytes=row.audio_bytes or 0,
        manifest_sha256=row.manifest_sha256 or "",
        segment_count=row.segment_count or 0,
        status=row.status,
    )


# ── Routes ───────────────────────────────────────────────────────────────────

@router.get("", response_model=list[MeetingOut])
async def list_meetings(
    target_type: Literal["person", "company"],
    target_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    rows = (await session.exec(
        select(MeetingRecording)
        .where(
            MeetingRecording.target_type == target_type,
            MeetingRecording.target_id == target_id,
            MeetingRecording.tenant_id.in_(perms.tenant_ids),  # type: ignore[attr-defined]
        )
        .order_by(MeetingRecording.created_at.desc())  # type: ignore[attr-defined]
    )).all()
    names: dict[int, str] = {}
    return [MeetingOut(**await _out(session, r, names)) for r in rows]


@router.post("", response_model=MeetingOut, status_code=201)
async def create_meeting(
    body: MeetingCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    try:
        public_id = str(uuid.UUID(body.public_id))
    except ValueError:
        raise HTTPException(422, "public_id must be a UUID")
    if meeting_storage.mime_base(body.mime_type) not in meeting_storage.EXTENSIONS:
        raise HTTPException(422, f"Unsupported audio format: {body.mime_type}")
    try:
        consent_text = meeting_consent.check(body.consent_text, interview=body.interview)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if body.interview and body.language not in ("en", "de"):
        # the operator, 2026-10-17: interviews in German or English. "Mixed" detects
        # per passage and can land on a third language; a quote check against a
        # transcript in the wrong language finds nothing.
        raise HTTPException(422, "An interview is in English or German. Pick one.")

    existing = (await session.exec(
        select(MeetingRecording).where(MeetingRecording.public_id == public_id)
    )).first()
    if existing is not None:
        # The create whose response was lost, sent again. Same recorder and the
        # same contact is that; anything else is a collision and refused.
        if (existing.recorded_by_user_id != user.id or existing.target_type != body.target_type
                or existing.target_id != body.target_id):
            raise HTTPException(409, "This recording id is already in use.")
        assert_tenant_allowed(existing.tenant_id, perms)
        return MeetingOut(**await _out(session, existing, {}))

    contact = await _contact(session, body.target_type, body.target_id)
    assert_tenant_allowed(contact.tenant_id, perms)
    row = MeetingRecording(
        public_id=public_id,
        tenant_id=contact.tenant_id,  # the contact's company, like a CRM note
        target_type=body.target_type,
        target_id=body.target_id,
        title=body.title.strip(),
        participants=body.participants.strip(),
        consent_confirmed_at=_naive_utc(body.consent_confirmed_at),
        consent_user_id=user.id,
        recorded_by_user_id=user.id,
        started_at=_naive_utc(body.started_at) if body.started_at else None,
        mime_type=body.mime_type,
        language=body.language,
        private_minutes=body.private,
        expected_speakers=body.expected_speakers,
        is_interview=body.interview,
        consent_text=consent_text,
        status="recorded",
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        # Two creates racing on the same public_id: the other one won.
        await session.rollback()
        raise HTTPException(409, "This recording was created twice at once; retry.")
    await session.refresh(row)
    return MeetingOut(**await _out(session, row, {}))


@router.get("/{meeting_id}", response_model=MeetingDetailOut)
async def get_meeting(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    return await _detail(session, await _load(session, meeting_id, perms))


@router.patch("/{meeting_id}", response_model=MeetingDetailOut)
async def update_meeting(
    meeting_id: int,
    body: MeetingUpdate,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    if body.title is not None:
        row.title = body.title.strip()
    if body.participants is not None:
        row.participants = body.participants.strip()
    if body.speaker_names is not None:
        if row.status == "separating":
            raise HTTPException(409, "The voices are being separated again; name them when that is done.")
        if not row.speaker_count:
            raise HTTPException(409, "This transcript has no speaker labels to name.")
        names = meeting_minutes.clean_speaker_names(body.speaker_names)
        unknown = [k for k in names if not 1 <= int(k) <= row.speaker_count]
        if unknown:
            raise HTTPException(422, f"No such speaker in this transcript: {', '.join(unknown)}")
        row.speaker_names_json = json.dumps(names, ensure_ascii=False)
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _detail(session, row)


@router.put("/{meeting_id}/off-record", response_model=MeetingDetailOut)
async def set_off_record(
    meeting_id: int,
    body: OffRecordSet,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """INTERVIEW-1, Baustein B: the stretches of an interview that are off the record.

    They never reach the article model and never an export. The internal
    minutes are NOT rewritten: they are internal, and the operator’s rule was that the
    marking protects what gets published, not what the company knows.

    ⚠️ **Allowed after an article exists, and that is not a loophole.** The
    article remembers the marking it was written under
    (`content_interviews.off_record_signature`); a change afterwards makes the
    article stale, and the reading copy, the export and the push refuse until it
    is written again. That is "only before the first draft, or with re-writing
    afterwards" from the prompt, held by the article rather than by forbidding
    the marking — forbidding it would leave a remembered "please don't write
    that" with nowhere to go.

    A range kept from before keeps who marked it and when; a new one is stamped
    now, with the caller.
    """
    row = await _load(session, meeting_id, perms)
    if not row.is_interview:
        raise HTTPException(409, "Only an interview has parts that are off the record.")
    if not row.transcript:
        raise HTTPException(409, "Mark parts off the record once the transcript is there.")
    limit = (row.audio_duration_seconds or MAX_DURATION_SECONDS) + 5
    previous = {
        (int(i.get("start_seconds", -1)), int(i.get("end_seconds", -1))): i
        for i in _off_record_items(row)
    }
    seen: set[tuple[int, int]] = set()
    stored: list[dict] = []
    for r in sorted(body.ranges, key=lambda r: (r.start_seconds, r.end_seconds)):
        if r.end_seconds <= r.start_seconds:
            raise HTTPException(422, "A part off the record has to end after it starts.")
        if r.end_seconds > limit:
            raise HTTPException(422, "A part off the record cannot end after the recording does.")
        key = (r.start_seconds, r.end_seconds)
        if key in seen:
            continue
        seen.add(key)
        old = previous.get(key)
        stored.append(old if old is not None else {
            "id": uuid.uuid4().hex[:12],
            "start_seconds": r.start_seconds,
            "end_seconds": r.end_seconds,
            "by_user_id": user.id,
            "at": datetime.utcnow().isoformat(timespec="seconds"),
        })
    row.off_record_json = json.dumps(stored)
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _detail(session, row)


@router.put("/{meeting_id}/chunks/{seq}", status_code=200)
async def put_chunk(
    meeting_id: int,
    seq: int,
    request: Request,
    segment: int = Query(default=0, ge=0, le=meeting_storage.MAX_CHUNKS),
    x_chunk_sha256: str = Header(..., min_length=64, max_length=64),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Store one piece. Sent twice = stored once; a different body for a held seq = 409."""
    if seq < 0 or seq >= meeting_storage.MAX_CHUNKS:
        raise HTTPException(400, "Chunk number out of range")
    row = await _load(session, meeting_id, perms)
    _require_recorder(row, user)

    data = await request.body()
    if not data:
        raise HTTPException(400, "Empty chunk")
    if len(data) > meeting_storage.MAX_CHUNK_BYTES:
        raise HTTPException(413, "Chunk too large")
    digest = meeting_storage.sha256_hex(data)
    if digest != x_chunk_sha256.lower():
        # Damaged in transit. The browser still has the original and resends.
        raise HTTPException(422, "Chunk hash does not match its body")

    held = (await session.exec(
        select(MeetingChunk).where(MeetingChunk.recording_id == row.id, MeetingChunk.seq == seq)
    )).first()
    if held is not None:
        if held.sha256 == digest and held.segment == segment:
            return {"seq": seq, "stored": False}
        raise HTTPException(409, "A different chunk is already stored under this number")
    if row.upload_confirmed_at is not None:
        raise HTTPException(409, "This recording is already complete")

    await run_in_threadpool(meeting_storage.write_chunk, row.public_id, seq, data)
    session.add(MeetingChunk(
        recording_id=row.id, seq=seq, segment=segment, size_bytes=len(data), sha256=digest,
    ))
    if row.status == "recorded":
        row.status = "uploading"
        row.updated_at = datetime.utcnow()
        session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        # The same seq arrived twice concurrently; whichever won is the receipt.
        await session.rollback()
        winner = (await session.exec(
            select(MeetingChunk).where(MeetingChunk.recording_id == meeting_id, MeetingChunk.seq == seq)
        )).first()
        if winner is not None and winner.sha256 == digest:
            return {"seq": seq, "stored": False}
        raise HTTPException(409, "A different chunk is already stored under this number")
    return {"seq": seq, "stored": True}


@router.get("/{meeting_id}/upload", response_model=UploadStatusOut)
async def upload_status(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    received = [c.seq for c in await _chunks(session, row.id)]
    return UploadStatusOut(
        status=row.status,
        received=received,
        confirmed=row.upload_confirmed_at is not None,
        total_bytes=row.audio_bytes,
        manifest_sha256=row.manifest_sha256,
    )


@router.post("/{meeting_id}/finalize", response_model=FinalizeOut)
async def finalize_upload(
    meeting_id: int,
    body: FinalizeIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Assemble, verify by reading back, confirm. 409 with `missing` on gaps."""
    row = await _load(session, meeting_id, perms)
    _require_recorder(row, user)

    if row.upload_confirmed_at is not None:
        # Asked again because the first answer was lost. Same manifest → the
        # same confirmation; a different one is a different recording.
        if row.manifest_sha256 == body.manifest_sha256 and row.audio_bytes == body.total_bytes:
            return _confirmation(row)
        raise HTTPException(409, "This recording was already confirmed with different audio.")

    chunks = await _chunks(session, row.id)
    held = {c.seq for c in chunks}
    missing = [s for s in range(body.chunk_count) if s not in held]
    extra = [s for s in held if s >= body.chunk_count]
    if missing or extra:
        raise HTTPException(409, {"message": "The upload is incomplete.", "missing": missing, "extra": extra})

    if sum(c.size_bytes for c in chunks) != body.total_bytes:
        raise HTTPException(409, {"message": "The total size does not match.", "missing": []})
    if meeting_storage.manifest_hash([c.sha256 for c in chunks]) != body.manifest_sha256:
        raise HTTPException(409, {"message": "The chunk hashes do not match.", "missing": []})

    try:
        assembled = await run_in_threadpool(meeting_storage.assemble, row.public_id, row.mime_type, chunks)
    except meeting_storage.AssemblyError as exc:
        logger.error("Meeting %s: assembly failed: %s", row.id, exc)
        raise HTTPException(409, {"message": str(exc), "missing": []})
    if assembled.manifest_sha256 != body.manifest_sha256 or assembled.total_bytes != body.total_bytes:
        raise HTTPException(409, {"message": "The assembled audio does not match.", "missing": []})

    now = datetime.utcnow()
    row.chunk_count = len(chunks)
    row.segment_count = assembled.segment_count
    row.audio_bytes = assembled.total_bytes
    row.manifest_sha256 = assembled.manifest_sha256
    row.upload_confirmed_at = now
    row.ended_at = _naive_utc(body.ended_at) if body.ended_at else None
    row.client_duration_seconds = body.client_duration_seconds
    row.gaps_json = json.dumps([g.model_dump() for g in body.gaps])
    row.status = "transcribing"
    row.attempts = 0
    row.updated_at = now
    session.add(row)
    await session.commit()
    await session.refresh(row)
    # The receipts stay (they are the record of what arrived); the chunk FILES
    # go, the segment files now hold the same bytes.
    await run_in_threadpool(meeting_storage.drop_chunks, row.public_id)
    logger.info("Meeting %s: upload confirmed, %s bytes in %s chunk(s)", row.id, row.audio_bytes, row.chunk_count)
    return _confirmation(row)


@router.get("/{meeting_id}/audio")
async def get_audio(
    meeting_id: int,
    part: int = Query(default=0, ge=0),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    if not _has_audio(row) or part >= (row.segment_count or 0):
        raise HTTPException(404, "No audio")
    # MEET-2: the seekable copy when there is one; the original otherwise
    # (it plays too, just without a length until it has played through).
    path = meeting_storage.play_path(row.public_id, part, row.mime_type)
    if not path.exists():
        path = meeting_storage.segment_path(row.public_id, part, row.mime_type)
    if not path.exists():
        raise HTTPException(404, "No audio")
    return FileResponse(
        path,
        media_type=meeting_storage.mime_base(row.mime_type),
        filename=f"meeting-{row.id}-{part}.{meeting_storage.extension_for(row.mime_type)}",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{meeting_id}/minutes.md")
async def get_minutes_markdown(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    if not row.minutes_md:
        raise HTTPException(404, "No minutes yet")
    date = (row.started_at or row.created_at).strftime("%Y-%m-%d")
    return PlainTextResponse(
        row.minutes_md,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="minutes-{date}-{row.id}.md"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{meeting_id}/retry", response_model=MeetingDetailOut)
async def retry_meeting(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    if row.status != "failed":
        raise HTTPException(409, "Only a failed recording can be retried.")
    if row.transcript:
        row.status = "analysing"
    elif _has_audio(row):
        row.status = "transcribing"
    else:
        raise HTTPException(409, "The audio is no longer on the server, so there is nothing to retry.")
    row.attempts = 0
    row.failure_reason = None
    row.finished_at = None
    row.notified_at = None
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _detail(session, row)


@router.post("/{meeting_id}/rewrite", response_model=MeetingDetailOut)
async def rewrite_minutes(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """MEET-2: write the minutes again from the stored transcript.

    After naming the speakers, so the names reach the minutes and action items
    get owners. No new transcription, no audio needed. The finished minutes
    stay readable until the new ones replace them; Telegram is NOT told again
    (`notified_at` is kept): a rewrite is something the user just asked for.
    `finished_at` is kept too, so a rewrite does not restart the 30-day clock
    of the audio (the operator: 30 days after the minutes, not after the last edit).
    """
    row = await _load(session, meeting_id, perms)
    if row.status != "done":
        raise HTTPException(409, "Only finished minutes can be rewritten; a failed recording has Retry.")
    if not row.transcript:
        raise HTTPException(409, "There is no transcript to write minutes from.")
    row.status = "analysing"
    row.attempts = 0
    row.failure_reason = None
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _detail(session, row)


class SeparateVoicesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: How many people spoke. Required: "Automatic" is what produced the
    #: transcript that is being corrected.
    count: int = Field(ge=1, le=MAX_SPEAKERS)


@router.post("/{meeting_id}/separate-voices", response_model=MeetingDetailOut)
async def separate_voices(
    meeting_id: int,
    body: SeparateVoicesIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """MEET-3: tell the voices apart again, with the count the user gives now.

    Only the separation runs again, on the stored audio (so only while it is
    on the server, 30 days after the minutes); the words of the transcript are
    kept. The names given so far are cleared when it succeeds, because the
    numbers then belong to different voices; the minutes stay as they are
    until "Rewrite minutes". Refused for an interview that already has an
    article: its quotes are attributed by speaker number.
    """
    from app.models.content_interview import ContentInterview

    row = await _load(session, meeting_id, perms)
    if row.status != "done":
        raise HTTPException(409, "Only finished minutes can have their voices separated again.")
    if not row.transcript:
        raise HTTPException(409, "There is no transcript to label.")
    if not _has_audio(row):
        raise HTTPException(409, "The audio is no longer on the server, so the voices cannot be separated again.")
    article = (await session.exec(
        select(ContentInterview.item_id).where(ContentInterview.recording_id == row.id)
    )).first()
    if article is not None:
        raise HTTPException(
            409, "An article was started from this interview. Its quotes are attributed by speaker, "
                 "so the voices cannot be separated again.",
        )
    row.expected_speakers = body.count
    row.status = "separating"
    row.attempts = 0
    row.failure_reason = None
    row.speaker_note = None
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _detail(session, row)


@router.delete("/{meeting_id}", status_code=204)
async def delete_meeting(
    meeting_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _load(session, meeting_id, perms)
    if meeting_pipeline.busy_with() == row.id:
        raise HTTPException(409, "This recording is being processed right now; try again when it is done.")
    await delete_recordings(session, [row])
    await session.commit()


async def delete_recordings(
    session: AsyncSession, rows: list[MeetingRecording], *, remove_audio: bool = True
) -> list[str]:
    """Rows, receipts and (unless told otherwise) audio. Returns the public ids.

    A contact's hard delete passes `remove_audio=False` and removes the files
    only after ITS commit succeeded: that commit can still fail on a real FK
    (409), and a rolled-back delete must not have taken the audio with it.

    Receipts are deleted explicitly before the parent: the test schema comes
    from the models, so an ON DELETE CASCADE that lives only in the migration
    would never be exercised (memory: testsuite-schema-kommt-aus-models).
    """
    public_ids = []
    for row in rows:
        await session.exec(sa_delete(MeetingChunk).where(MeetingChunk.recording_id == row.id))
        public_ids.append(row.public_id)
        if remove_audio:
            await run_in_threadpool(meeting_storage.delete_audio, row.public_id)
        await session.delete(row)
    await session.flush()
    return public_ids


async def delete_for_contact(session: AsyncSession, target_type: str, target_id: int) -> list[str]:
    rows = (await session.exec(
        select(MeetingRecording).where(
            MeetingRecording.target_type == target_type, MeetingRecording.target_id == target_id
        )
    )).all()
    return await delete_recordings(session, list(rows), remove_audio=False)


async def remove_audio_of(public_ids: list[str]) -> None:
    for public_id in public_ids:
        await run_in_threadpool(meeting_storage.delete_audio, public_id)


# ── Telegram: "Minutes ready" ───────────────────────────────────────────────

def _link_path(row: MeetingRecording) -> str:
    base = "persons" if row.target_type == "person" else "companies"
    return f"/contacts/{base}/{row.target_id}?meeting={row.id}"


@notices_router.get("", response_model=NoticesOut)
async def meeting_notices(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Finished recordings not yet announced, for the bot to send. A GET."""
    since = datetime.utcnow() - NOTICE_WINDOW
    rows = (await session.exec(
        select(MeetingRecording).where(
            MeetingRecording.status.in_(("done", "failed")),  # type: ignore[attr-defined]
            MeetingRecording.notified_at == None,  # noqa: E711
            MeetingRecording.finished_at != None,  # noqa: E711
            MeetingRecording.finished_at >= since,
            MeetingRecording.tenant_id.in_(perms.tenant_ids),  # type: ignore[attr-defined]
        ).order_by(MeetingRecording.finished_at)
    )).all()
    notices = []
    for row in rows:
        contact = await session.get(Person if row.target_type == "person" else Company, row.target_id)
        notices.append(NoticeOut(
            id=row.id,
            kind="ready" if row.status == "done" else "failed",
            contact_name=_contact_name(contact) if contact else "Unknown contact",
            title=row.title,
            duration_seconds=row.audio_duration_seconds or row.client_duration_seconds,
            failure_reason=row.failure_reason if row.status == "failed" else None,
            link_path=_link_path(row),
        ))
    return NoticesOut(notices=notices)


@notices_router.post("/ack")
async def ack_meeting_notices(
    body: NoticeAckIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What reached Telegram. Send first, ack second (the XE-1 order): a lost
    ack repeats a message, the other order would lose one."""
    if not body.ids:
        return {"acked": 0}
    rows = (await session.exec(
        select(MeetingRecording).where(
            MeetingRecording.id.in_(body.ids),  # type: ignore[union-attr]
            MeetingRecording.tenant_id.in_(perms.tenant_ids),  # type: ignore[attr-defined]
            MeetingRecording.notified_at == None,  # noqa: E711
        )
    )).all()
    now = datetime.utcnow()
    for row in rows:
        row.notified_at = now
        session.add(row)
    await session.commit()
    return {"acked": len(rows)}
