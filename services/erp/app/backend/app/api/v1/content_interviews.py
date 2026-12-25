"""From a recorded interview to an article (INTERVIEW-1).

the operator, 2026-10-17: *"interviews mit spannenden personen recorden, ein paar
bilder oder videos hinzufügen, dann in einen artikel verwandeln und als
blogbeitrag auf tenant B blog oder ecoresort-the town magazin veröffentlichen.
wir müssen dafür eigentlich nur bestehende funktionen aus marketing und
crm-minutes verbinden."*

For the blog that is nearly true; this module is the part that is not — what
appears only once the two are connected (the session prompt names five things:
the Grav magazine, the transcript instead of the minutes, quotes under a real
name, off the record, and a consent that says what it covers).

    POST  /content/interviews                         the bridge, at the recording
    GET   /content/items/{id}/interview               where the article stands
    PATCH /content/items/{id}/interview               form, target, notes, magazine fields
    POST  /content/items/{id}/interview/generate      write it from the transcript
    PUT   /content/items/{id}/interview/quotes        the original wording of one quote
    POST  /content/items/{id}/interview/quotes/confirm    "I listened" / "not spoken"
    POST  /content/items/{id}/interview/quotes/unconfirm
    POST  /content/items/{id}/interview/stamp         "Sent to interviewee" / "Approved"
    POST  /content/items/{id}/interview/unstamp
    GET   /content/items/{id}/interview/review.pdf    the reading copy
    GET   /content/items/{id}/interview/magazine.zip  the Grav export
    POST  /content/items/{id}/interview/published     "Mark as published" (magazine)
    POST  /content/youtube                            URL → video ID, strictly

RIGHTS (Baustein J)
-------------------
The router hangs on `marketing` like `content.router` (level from the method).
The bridge needs a SECOND right, read on `contacts`, because that is where the
recording lives: it is checked here, in the route, and a caller holding only
one of the two gets 403 — the button is hidden as well, but a hidden button is
not a permission (CLAUDE.md §4, trap 1).

TENANT
------
The article belongs to the company that holds the content catalogue (tenant B),
whatever company the recording ran under (scope sync: both targets are
tenant B's). The caller must be allowed BOTH: the recording's company to read it,
the catalogue's company to write into it. Everything by id is loaded through
`content._load_item`, which filters by `tenant_scope` and answers 404 outside.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response as RawResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.content import (
    _assert_still_a_draft,
    _assert_writable,
    _current_voice_spec,
    _fresh,
    _load_item,
    _style_anchors,
    naive_utc_now,
)
from app.api.v1.deps import Permissions, assert_tenant_allowed, current_user, user_permissions
from app.core.config import settings
from app.core.database import get_session
from app.models.content import ContentAsset, ContentItem, ContentItemAsset, ContentPublication
from app.models.content_interview import (
    INTERVIEW_FORMS,
    INTERVIEW_TARGETS,
    QUOTE_CONFIRM_KINDS,
    ContentInterview,
    ContentInterviewQuote,
)
from app.models.meeting_recording import MeetingRecording
from app.models.user import User
from app.services import (
    ai_client,
    ai_provider,
    content_assets,
    content_embeds,
    content_import,
    content_sections,
    grav_export,
    company_website,
    instance_arming,
    instance_values,
    interview_article,
    interview_quotes,
    interview_review,
    interview_state,
    meeting_clips,
    meeting_minutes,
    meeting_pipeline,
    meeting_storage,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/content", tags=["content"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class InterviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recording_id: int
    #: The speaker number of the interviewee in the transcript. It must have a
    #: name: without a named interviewee there is no one to attribute quotes to.
    interviewee_speaker: int = Field(ge=1, le=20)
    form: Literal["portrait", "qa"] = "portrait"
    target: Literal["blog", "magazine"] = "blog"


class MagazineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: Optional[str] = Field(default=None, max_length=80)
    folder_number: Optional[int] = Field(default=None, ge=1, le=99)
    #: The site's category, in both languages; the slug is derived from the
    #: English label (`grav_export`). Free text because the categories are the
    #: site's, not the code's (NI-1).
    category_en: Optional[str] = Field(default=None, max_length=60)
    category_de: Optional[str] = Field(default=None, max_length=60)
    dek: Optional[str] = Field(default=None, max_length=400)
    meta: Optional[str] = Field(default=None, max_length=300)
    hero_credit: Optional[str] = Field(default=None, max_length=200)


class InterviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    form: Optional[Literal["portrait", "qa"]] = None
    target: Optional[Literal["blog", "magazine"]] = None
    notes: Optional[str] = Field(default=None, max_length=8_000)
    magazine: Optional[MagazineIn] = None


class QuoteOriginalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    article_text: str = Field(min_length=1, max_length=4_000)
    original_text: str = Field(default="", max_length=4_000)


class QuoteConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    article_text: str = Field(min_length=1, max_length=4_000)
    kind: Literal["listened", "not_spoken"] = "listened"


class QuoteKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    article_text: str = Field(min_length=1, max_length=4_000)


class StampIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stamp: Literal["sent", "approved"]


class PublishedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permalink: str = Field(min_length=8, max_length=1000)


class YouTubeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=500)


class YouTubeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: str
    marker: str
    watch_url: str


class SpeakerOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    number: int
    name: str


class QuoteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    article_key: str
    article_text: str
    #: "quoted" or "answer".
    kind: str
    original_text: str
    #: What was actually looked for in the transcript.
    checked_text: str
    status: str
    #: The check's own verdict before a confirmation was applied.
    raw_status: str
    red: bool
    confirmable: bool
    at_seconds: Optional[int]
    detail: str
    #: The transcript sentence(s) around the match: a substring check cannot
    #: see a quote taken out of context, a reader of this line can.
    context: str = ""
    speaker_names: list[str]
    confirmed_kind: Optional[str]
    confirmed_by_name: Optional[str]
    confirmed_at: Optional[datetime]


class MagazineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str
    #: No default: the folder number orders the magazine, and only the site
    #: knows which numbers are taken.
    folder_number: Optional[int]
    category_en: str
    category_de: str
    #: What `category_en` becomes in the page's `cat_slug`.
    cat_slug: str
    dek: str
    meta: str
    hero_credit: str


class PublishedOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: str
    status: str
    permalink: Optional[str]
    published_at: Optional[datetime]


class InterviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: int
    recording_id: int
    #: False when the recording was deleted. The quotes can then not be checked.
    recording_exists: bool
    #: True only if the caller may read the recording (contacts). The player in
    #: the composer is offered only then — the audio route would refuse anyway.
    recording_readable: bool
    recording_title: str
    recording_target_type: Optional[str]
    recording_target_id: Optional[int]
    recording_has_audio: bool
    audio_delete_after: Optional[datetime]
    private: bool
    spoken_language: str
    form: str
    target: str
    #: The configured site of the target (WordPress URL or guest site), for the
    #: screen to name; empty when not configured.
    site: str = ""
    interviewee_speaker: int
    interviewee_name: str
    speakers: list[SpeakerOut]
    notes: str
    off_record_count: int
    generated_at: Optional[datetime]
    generated_model: Optional[str]
    stale: bool
    quotes: list[QuoteOut]
    sent_at: Optional[datetime]
    sent_by_name: Optional[str]
    approved_at: Optional[datetime]
    approved_by_name: Optional[str]
    approval_valid: bool
    review_blockers: list[str]
    publish_blockers: list[str]
    magazine: MagazineOut
    publication: Optional[PublishedOut]


class GenerateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interview: InterviewOut
    model: str
    quotes_listed: int
    unreadable_quotes: int
    had_quote_list: bool
    dropped_anchors: list[str]
    missing_images: list[int]
    style_corpus: str


# ── Helpers ──────────────────────────────────────────────────────────────────

PLACEHOLDER_TITLE = "Interview with {name}"


async def _site_for(session: AsyncSession, target: str) -> str:
    """The configured site of a target — never a literal (NI-1).

    Blog: the company website (tenant B-WEB-1, `company_website`). Magazine: the guest site the
    magazine lives on (`guest_site_base_url`).
    """
    if target == "magazine":
        return await instance_values.get(session, instance_values.GUEST_SITE_BASE_URL)
    return (await company_website.resolve(session)).base_url


async def _names(session: AsyncSession, ids: set[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for user_id in ids:
        user = await session.get(User, user_id)
        out[user_id] = user.name if user else "Unknown"
    return out


async def _catalogue_tenant(session: AsyncSession, perms: Permissions) -> int:
    tenant_id = await content_import.resolve_tenant_id(session)
    if tenant_id is None:
        raise HTTPException(
            409, "No company holds the content catalogue, so there is nowhere for the "
            "article to go. Set the content company first.",
        )
    assert_tenant_allowed(tenant_id, perms)
    return tenant_id


async def _load_interview(
    session: AsyncSession, item_id: int, perms: Permissions
) -> tuple[ContentItem, ContentInterview]:
    item = await _load_item(session, item_id, perms)
    if item.kind != "interview":
        raise HTTPException(409, "This entry is not an interview article.")
    interview = await interview_state.load_interview(session, item)
    if interview is None:
        raise HTTPException(409, "This interview article has lost its interview record.")
    return item, interview


def _magazine_out(interview: ContentInterview, item: ContentItem, magazine: dict) -> MagazineOut:
    category_en = str(magazine.get("category_en") or "")
    number = magazine.get("folder_number")
    return MagazineOut(
        slug=str(magazine.get("slug") or grav_export.slugify(item.title or interview.interviewee_name)),
        folder_number=int(number) if number else None,
        category_en=category_en,
        category_de=str(magazine.get("category_de") or ""),
        cat_slug=grav_export.slugify(category_en) if category_en.strip() else "",
        dek=str(magazine.get("dek") or ""),
        meta=str(magazine.get("meta") or ""),
        hero_credit=str(magazine.get("hero_credit") or ""),
    )


def _speakers(recording: Optional[MeetingRecording]) -> list[SpeakerOut]:
    if recording is None or not recording.speaker_count:
        return []
    names = meeting_pipeline.speaker_names(recording)
    return [
        SpeakerOut(number=n, name=meeting_minutes.speaker_label(n, names))
        for n in range(1, recording.speaker_count + 1)
    ]


async def _interview_out(
    session: AsyncSession, state: interview_state.InterviewState, perms: Permissions
) -> InterviewOut:
    item, interview, recording = state.item, state.interview, state.recording
    user_ids = {i for i in (interview.sent_by_user_id, interview.approved_by_user_id) if i}
    user_ids |= {r.confirmed_by_user_id for r in state.reports if r.confirmed_by_user_id}
    names = await _names(session, user_ids)
    speaker_names = meeting_pipeline.speaker_names(recording) if recording else {}

    held_until = None
    has_audio = bool(recording and recording.upload_confirmed_at and not recording.audio_deleted_at)
    if recording is not None and has_audio:
        holds = await meeting_pipeline.interview_holds(session, [recording.id])
        held_until = meeting_pipeline.audio_delete_after(
            recording, recording.id in holds, holds.get(recording.id),
            settings.meeting_audio_retention_days)

    publication = (await session.exec(
        select(ContentPublication)
        .where(ContentPublication.item_id == item.id,
               ContentPublication.channel.in_(("website", "magazine")))  # type: ignore[attr-defined]
        .order_by(ContentPublication.id.desc())
    )).first()

    return InterviewOut(
        item_id=item.id,
        recording_id=interview.recording_id,
        recording_exists=recording is not None,
        recording_readable=bool(
            recording is not None and perms.has("contacts", "view")
            and perms.may_use_tenant(recording.tenant_id)
        ),
        recording_title=(recording.title if recording else "") or "",
        recording_target_type=recording.target_type if recording else None,
        recording_target_id=recording.target_id if recording else None,
        recording_has_audio=has_audio,
        audio_delete_after=held_until,
        private=bool(recording and recording.private_minutes),
        spoken_language=state.spoken_language,
        form=interview.form,
        target=interview.target,
        site=await _site_for(session, interview.target),
        interviewee_speaker=interview.interviewee_speaker,
        interviewee_name=interview.interviewee_name,
        speakers=_speakers(recording),
        notes=interview.notes,
        off_record_count=len(state.ranges),
        generated_at=interview.generated_at,
        generated_model=interview.generated_model,
        stale=state.stale,
        quotes=[
            QuoteOut(
                article_key=r.article_key,
                article_text=r.unit.text,
                kind=r.unit.kind,
                original_text=r.original_text,
                checked_text=r.checked_text,
                status=r.status,
                raw_status=r.raw_status,
                red=r.red,
                confirmable=r.raw_status in interview_quotes.REDS
                and r.raw_status not in interview_quotes.UNCONFIRMABLE,
                at_seconds=r.check.at_seconds,
                detail=r.check.detail,
                context=r.check.context,
                speaker_names=[meeting_minutes.speaker_label(s, speaker_names) for s in r.check.speakers],
                confirmed_kind=r.confirmed_kind,
                confirmed_by_name=names.get(r.confirmed_by_user_id) if r.confirmed_by_user_id else None,
                confirmed_at=r.confirmed_at,  # type: ignore[arg-type]
            )
            for r in state.reports
        ],
        sent_at=interview.sent_at,
        sent_by_name=names.get(interview.sent_by_user_id) if interview.sent_by_user_id else None,
        approved_at=interview.approved_at,
        approved_by_name=(
            names.get(interview.approved_by_user_id) if interview.approved_by_user_id else None
        ),
        approval_valid=state.approval_valid,
        review_blockers=interview_state.blockers(state, purpose="review"),
        publish_blockers=interview_state.blockers(state, purpose="publish"),
        magazine=_magazine_out(interview, item, state.magazine),
        publication=(
            PublishedOut(channel=publication.channel, status=publication.status,
                         permalink=publication.permalink, published_at=publication.published_at)
            if publication else None
        ),
    )


async def _state_out(
    session: AsyncSession, item: ContentItem, interview: ContentInterview, perms: Permissions
) -> InterviewOut:
    state = await interview_state.load_state(session, item, interview)
    return await _interview_out(session, state, perms)


def _touch(item: ContentItem, interview: ContentInterview) -> None:
    now = naive_utc_now()
    item.updated_at = now
    interview.updated_at = now


# ── The bridge ───────────────────────────────────────────────────────────────

@router.post("/interviews", response_model=InterviewOut, status_code=201)
async def create_from_recording(
    body: InterviewCreate,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """"Create article from interview" — one recording, one article.

    ⚠️ **Idempotent through the constraint that already exists**:
    `uq_content_item_source` is `(tenant_id, kind, source_key)`, and the bridge
    writes `('interview', recording.public_id)`. A second press returns the
    article the first one made (200) instead of a second article.
    """
    # Baustein J: the recording is a CRM row. Marketing `manage` is the router's
    # gate; this is the second right.
    if not perms.has("contacts", "view"):
        raise HTTPException(403, "Creating an article from an interview needs access to Contacts too.")
    recording = await session.get(MeetingRecording, body.recording_id)
    if recording is None:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(recording.tenant_id, perms)
    if not recording.is_interview:
        raise HTTPException(
            409, "This recording was not started as an interview, so its consent does not cover "
            "publication. Only recordings with “This is an interview” ticked can become articles.",
        )
    if not recording.transcript:
        raise HTTPException(409, "The transcript is not ready yet.")
    if not recording.speaker_count:
        raise HTTPException(
            409, "This transcript has no speaker labels, so the interviewee's words cannot be told "
            "apart from the questions.",
        )
    if body.interviewee_speaker > recording.speaker_count:
        raise HTTPException(422, "No such speaker in this transcript.")
    names = meeting_pipeline.speaker_names(recording)
    interviewee = names.get(str(body.interviewee_speaker))
    if not interviewee:
        raise HTTPException(
            409, "Name the interviewee in the transcript first: quotes appear under a real name, "
            "and “Speaker 2” is not one.",
        )

    tenant_id = await _catalogue_tenant(session, perms)
    existing = (await session.exec(
        select(ContentItem).where(
            ContentItem.tenant_id == tenant_id,
            ContentItem.kind == "interview",
            ContentItem.source_key == recording.public_id,
        )
    )).first()
    if existing is not None:
        interview = await interview_state.load_interview(session, existing)
        if interview is None:
            raise HTTPException(409, "This interview already has an article without its record.")
        response.status_code = 200
        return await _state_out(session, existing, interview, perms)

    now = naive_utc_now()
    item = ContentItem(
        tenant_id=tenant_id,
        kind="interview",
        status="draft",
        source="meeting",
        source_key=recording.public_id,
        title=PLACEHOLDER_TITLE.format(name=interviewee),
        body="",
        occurred_at=now,
        created_at=now,
        updated_at=now,
    )
    session.add(item)
    await session.flush()
    interview = ContentInterview(
        tenant_id=tenant_id,
        item_id=item.id,
        recording_id=recording.id,
        form=body.form,
        target=body.target,
        interviewee_speaker=body.interviewee_speaker,
        interviewee_name=interviewee,
        created_at=now,
        updated_at=now,
    )
    session.add(interview)
    await session.commit()
    await session.refresh(item)
    await session.refresh(interview)
    return await _state_out(session, item, interview, perms)


@router.get("/items/{item_id}/interview", response_model=InterviewOut)
async def get_interview(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    item, interview = await _load_interview(session, item_id, perms)
    return await _state_out(session, item, interview, perms)


@router.patch("/items/{item_id}/interview", response_model=InterviewOut)
async def update_interview(
    item_id: int,
    body: InterviewUpdate,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    """Form, target, notes and the magazine fields. Text is edited via the item."""
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if body.form is not None:
        interview.form = body.form
    if body.target is not None:
        interview.target = body.target
    if body.notes is not None:
        interview.notes = body.notes
    if body.magazine is not None:
        magazine = interview_state.magazine_fields(interview)
        incoming = body.magazine.model_dump(exclude_unset=True)
        if "slug" in incoming and incoming["slug"] is not None:
            slug = incoming["slug"].strip()
            if slug and not grav_export.valid_slug(slug):
                raise HTTPException(
                    422, "The page address may hold lowercase letters, digits and single hyphens.")
            incoming["slug"] = slug
        for key, value in incoming.items():
            magazine[key] = value.strip() if isinstance(value, str) else value
        interview.magazine_json = json.dumps(magazine, ensure_ascii=False)
        # The German version was made from the old standfirst and description.
        interview.german_json = None
    _touch(item, interview)
    session.add(item)
    session.add(interview)
    await session.commit()
    return await _state_out(session, item, interview, perms)


# ── Writing it ───────────────────────────────────────────────────────────────

def _interviewer_label(recording: MeetingRecording, interviewee_speaker: int,
                       names: dict[str, str], segments: list[dict]) -> str:
    """The voice that asked the questions: the other speaker who talked most."""
    counts: dict[int, int] = {}
    for seg in segments:
        speaker = seg.get("speaker")
        if speaker and speaker != interviewee_speaker:
            counts[speaker] = counts.get(speaker, 0) + 1
    if not counts:
        return "Interviewer"
    top = max(counts, key=lambda s: counts[s])
    return names.get(str(top)) or "Interviewer"


@router.post("/items/{item_id}/interview/generate", response_model=GenerateOut)
async def generate_article(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Write (or write again) the article from the transcript.

    ⚠️ **This REPLACES the text and the quote list**, unlike `/suggest`, which
    only hands a draft back. The difference is deliberate: an article's
    material here is the transcript, not `body`, so nothing irreplaceable is
    overwritten — and the quote list must be stored together with the text it
    belongs to, or the two drift. The composer asks before pressing it on an
    article that has text. The stamps go too: a new text is a new review.
    """
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    recording = await session.get(MeetingRecording, interview.recording_id)
    if recording is None or not recording.transcript:
        raise HTTPException(409, "The recording or its transcript is gone, so there is nothing to write from.")

    task = interview_article.resolve_lane(recording.private_minutes)
    config = await ai_provider.resolve(session, task)
    if not config.configured:
        if recording.private_minutes:
            raise HTTPException(
                409,
                "This interview was recorded as sensitive, and the private model is not set up "
                f"for the ERP on this machine ({config.status_detail or 'no model'}). Nothing was "
                "sent anywhere; the ordinary model is never used instead.",
            )
        raise HTTPException(
            400, "Interview articles are not configured. Set the task under Settings → AI."
        )
    # The minutes' rule (no silent switch), for the same transcript.
    if not config.local and not instance_arming.armed("ai_cloud"):
        raise HTTPException(
            409, "Cloud AI is not armed on this machine, so the article was not written. Arm "
            "'AI (cloud)' under Settings → Instance.",
        )

    spec = await _current_voice_spec(session, item.tenant_id, interview.target)
    if spec is None:
        where = "the magazine" if interview.target == "magazine" else "the blog"
        raise HTTPException(
            409, f"There is no voice for {where} yet. Write one under Marketing → Voice before "
            "the article, so it sounds like the publication rather than like a model.",
        )
    if interview.target == "blog":
        anchors, corpus = await _style_anchors(session, item.tenant_id)
    else:
        # The magazine's 21 pages are guides; anchoring an interview on them
        # would carry the guide's shape. Its voice specification alone.
        anchors, corpus = [], "none for the magazine (its voice specification only)"

    segments = meeting_pipeline.segments_from_transcript(
        recording.transcript, labelled=bool(recording.speaker_count))
    ranges = interview_quotes.parse_off_record(recording.off_record_json)
    names = meeting_pipeline.speaker_names(recording)
    runs = interview_quotes.on_record_segments(segments, ranges)
    transcript = interview_article.transcript_for_prompt(runs, names)
    if not transcript.strip():
        raise HTTPException(409, "Everything in this interview is marked off the record.")

    links = (await session.exec(
        select(ContentItemAsset, ContentAsset)
        .join(ContentAsset, ContentAsset.id == ContentItemAsset.asset_id)
        .where(ContentItemAsset.item_id == item.id)
        .order_by(ContentItemAsset.position)
    )).all()
    # Position 0 is the cover (hero / featured image) and is shown above the
    # article anyway; only the others are offered for placing in the text.
    pictures = [
        (asset.id, (asset.alt_text or "").strip())
        for index, (_link, asset) in enumerate(links)
        if index > 0 and asset.kind == "image"
    ]
    recorded_at = recording.started_at or recording.created_at
    try:
        generated = await interview_article.generate(
            voice_spec=spec.body,
            form=interview.form,
            interviewee=interview.interviewee_name,
            interviewer=_interviewer_label(recording, interview.interviewee_speaker, names, segments),
            recorded=recorded_at.strftime("%d %B %Y"),
            duration=meeting_minutes.format_duration(recording.audio_duration_seconds),
            spoken_language=recording.language if recording.language in ("en", "de") else "en",
            target=interview.target,
            notes=interview.notes,
            pictures=pictures,
            anchors=anchors,
            transcript=transcript,
            config=config,
            user_id=user.id,
            site=await _site_for(session, interview.target),
            # The videos of the CURRENT text: they live only as markers in it,
            # so a rewrite has to carry them across (Durchspiel, 2026-10-18).
            videos=tuple(content_sections.youtube_ids_in(item.body or "")),
        )
    except ai_client.AiInputTooLarge as exc:
        raise HTTPException(
            422, f"This interview is too long for one article call ({exc}). Nothing was cut and "
            "nothing was sent. Mark the parts you do not need off the record, then try again.",
        )
    except ai_client.AiNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except (ai_client.AiProviderError, instance_arming.InstanceNotArmed) as exc:
        logger.warning("interview article failed for item %s: %s", item.id, exc)
        raise HTTPException(502, str(exc) or type(exc).__name__)

    parsed = generated.parsed
    if not parsed.body.strip():
        raise HTTPException(502, "The model answered without an article. Nothing was changed.")

    now = naive_utc_now()
    placeholder = PLACEHOLDER_TITLE.format(name=interview.interviewee_name)
    if parsed.title and (not (item.title or "").strip() or item.title == placeholder):
        item.title = parsed.title[:500]
    item.body = parsed.body
    await session.exec(
        sa_delete(ContentInterviewQuote).where(ContentInterviewQuote.interview_id == interview.id)
    )
    seen: set[str] = set()
    for quote in parsed.quotes:
        key = interview_quotes.article_key(quote.article)
        if key in seen or not interview_quotes.normalise(quote.article):
            continue
        seen.add(key)
        session.add(ContentInterviewQuote(
            interview_id=interview.id,
            article_key=key,
            article_text=quote.article,
            original_text=quote.original,
            hint_seconds=quote.at_seconds,
            created_at=now,
            updated_at=now,
        ))
    interview.generated_at = now
    interview.generated_by_user_id = user.id
    interview.generated_model = generated.model
    interview.off_record_signature = interview_quotes.off_record_signature(ranges)
    interview.sent_at = interview.sent_by_user_id = None
    interview.approved_at = interview.approved_by_user_id = interview.approved_hash = None
    interview.german_json = None
    _touch(item, interview)
    session.add(item)
    session.add(interview)
    await session.commit()
    await session.refresh(item)
    await session.refresh(interview)
    return GenerateOut(
        interview=await _state_out(session, item, interview, perms),
        model=generated.model,
        quotes_listed=len(parsed.quotes),
        unreadable_quotes=parsed.unreadable_quotes,
        had_quote_list=parsed.had_quote_list,
        dropped_anchors=list(generated.dropped_anchors),
        missing_images=list(generated.missing_images),
        style_corpus=corpus,
    )


# ── The quotes ───────────────────────────────────────────────────────────────

async def _quote_row(session: AsyncSession, interview: ContentInterview, article_text: str
                     ) -> Optional[ContentInterviewQuote]:
    return (await session.exec(
        select(ContentInterviewQuote).where(
            ContentInterviewQuote.interview_id == interview.id,
            ContentInterviewQuote.article_key == interview_quotes.article_key(article_text),
        )
    )).first()


def _in_article(state: interview_state.InterviewState, article_text: str
                ) -> interview_quotes.QuoteReport:
    key = interview_quotes.article_key(article_text)
    for rep in state.reports:
        if rep.article_key == key:
            return rep
    raise HTTPException(409, "That quote is not in the article any more. Save the text first.")


@router.put("/items/{item_id}/interview/quotes", response_model=InterviewOut)
async def set_quote_original(
    item_id: int,
    body: QuoteOriginalIn,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    """Give a quote its original wording (German interview), and have it checked.

    A changed original voids an earlier confirmation of that quote: the
    confirmation hash covers both wordings.
    """
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    state = await interview_state.load_state(session, item, interview)
    _in_article(state, body.article_text)
    row = await _quote_row(session, interview, body.article_text)
    now = naive_utc_now()
    if row is None:
        row = ContentInterviewQuote(
            interview_id=interview.id,
            article_key=interview_quotes.article_key(body.article_text),
            article_text=body.article_text.strip(),
            created_at=now,
        )
    row.original_text = body.original_text.strip()
    row.updated_at = now
    session.add(row)
    _touch(item, interview)
    session.add(interview)
    await session.commit()
    return await _state_out(session, item, interview, perms)


@router.post("/items/{item_id}/interview/quotes/confirm", response_model=InterviewOut)
async def confirm_quote(
    item_id: int,
    body: QuoteConfirmIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """A person clears a red quote: "I listened" or "this is not a spoken quote".

    ⚠️ **Not for a quote from an off-the-record part.** Confirming means "this
    was said"; for those, being said is exactly the problem.
    """
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if body.kind not in QUOTE_CONFIRM_KINDS:
        raise HTTPException(422, "Unknown confirmation.")
    state = await interview_state.load_state(session, item, interview)
    rep = _in_article(state, body.article_text)
    if rep.raw_status in interview_quotes.UNCONFIRMABLE:
        raise HTTPException(
            409, "This was said off the record. It cannot be confirmed; take it out of the text.")
    if rep.raw_status not in interview_quotes.REDS:
        raise HTTPException(409, "This quote was found in the transcript; it needs no confirmation.")
    row = await _quote_row(session, interview, body.article_text)
    now = naive_utc_now()
    if row is None:
        row = ContentInterviewQuote(
            interview_id=interview.id,
            article_key=rep.article_key,
            article_text=rep.unit.text,
            original_text="",
            created_at=now,
        )
    row.confirmed_kind = body.kind
    row.confirmed_by_user_id = user.id
    row.confirmed_at = now
    row.confirmed_hash = interview_quotes.confirmation_hash(rep.unit.text, row.original_text)
    row.updated_at = now
    session.add(row)
    _touch(item, interview)
    session.add(interview)
    await session.commit()
    return await _state_out(session, item, interview, perms)


@router.post("/items/{item_id}/interview/quotes/unconfirm", response_model=InterviewOut)
async def unconfirm_quote(
    item_id: int,
    body: QuoteKeyIn,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    row = await _quote_row(session, interview, body.article_text)
    if row is not None:
        row.confirmed_kind = row.confirmed_by_user_id = None
        row.confirmed_at = None
        row.confirmed_hash = None
        row.updated_at = naive_utc_now()
        session.add(row)
        await session.commit()
    return await _state_out(session, item, interview, perms)


# ── The review by the interviewee (Baustein H) ───────────────────────────────

@router.post("/items/{item_id}/interview/stamp", response_model=InterviewOut)
async def stamp(
    item_id: int,
    body: StampIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """"Sent to interviewee" or "Approved", with who and when.

    "Approved" stores a hash of the published text; any later change to it
    voids the approval visibly (`interview_state.blockers`). Both stamps need the
    review gates clear: a reading copy cannot have been sent of a text the
    reading copy route refuses, and an approval of a text with an unchecked
    quote is an approval of something nobody verified.
    """
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    state = await interview_state.load_state(session, item, interview)
    reasons = interview_state.blockers(state, purpose="review")
    if reasons:
        raise HTTPException(409, " ".join(reasons))
    now = naive_utc_now()
    if body.stamp == "sent":
        interview.sent_at = now
        interview.sent_by_user_id = user.id
    else:
        interview.approved_at = now
        interview.approved_by_user_id = user.id
        interview.approved_hash = state.current_hash
    interview.updated_at = now
    session.add(interview)
    await session.commit()
    return await _state_out(session, item, interview, perms)


@router.post("/items/{item_id}/interview/unstamp", response_model=InterviewOut)
async def unstamp(
    item_id: int,
    body: StampIn,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if body.stamp == "sent":
        interview.sent_at = interview.sent_by_user_id = None
    else:
        interview.approved_at = interview.approved_by_user_id = interview.approved_hash = None
    interview.updated_at = naive_utc_now()
    session.add(interview)
    await session.commit()
    return await _state_out(session, item, interview, perms)


async def _pictures(session: AsyncSession, item: ContentItem) -> list[ContentAsset]:
    return [
        asset for _link, asset in (await session.exec(
            select(ContentItemAsset, ContentAsset)
            .join(ContentAsset, ContentAsset.id == ContentItemAsset.asset_id)
            .where(ContentItemAsset.item_id == item.id)
            .order_by(ContentItemAsset.position)
        )).all()
    ]


def _read_bytes(asset: ContentAsset) -> Optional[bytes]:
    path = content_assets.path_for(asset.ref)
    return path.read_bytes() if path.is_file() else None


async def _german(
    session: AsyncSession, state: interview_state.InterviewState, user_id: int
) -> interview_article.GermanVersion:
    """The German version, from the cache when the English text is unchanged."""
    interview, item = state.interview, state.item
    try:
        cached = json.loads(interview.german_json or "null")
    except ValueError:
        cached = None
    if isinstance(cached, dict) and cached.get("source_hash") == state.current_hash:
        return interview_article.GermanVersion(
            title=str(cached.get("title") or ""), dek=str(cached.get("dek") or ""),
            meta=str(cached.get("meta") or ""), body=str(cached.get("body") or ""),
        )
    private = bool(state.recording and state.recording.private_minutes)
    config = await ai_provider.resolve(session, interview_article.translate_lane(private))
    if not config.configured:
        raise HTTPException(
            409, "The German version cannot be made: the translation model is not set up"
            + (" on the private lane (this interview was recorded as sensitive)." if private else "."),
        )
    try:
        german = await interview_article.translate_to_german(
            title=item.title or "", dek=str(state.magazine.get("dek") or ""),
            meta=str(state.magazine.get("meta") or ""), body=item.body or "",
            reports=state.reports, spoken_language=state.spoken_language,
            config=config, user_id=user_id,
        )
    except interview_article.GermanVersionBroken as exc:
        raise HTTPException(502, str(exc))
    except (ai_client.AiProviderError, ai_client.AiNotConfigured,
            instance_arming.InstanceNotArmed) as exc:
        raise HTTPException(502, f"The German version could not be made: {exc}")
    interview.german_json = json.dumps({
        "source_hash": state.current_hash, "title": german.title, "dek": german.dek,
        "meta": german.meta, "body": german.body,
    }, ensure_ascii=False)
    session.add(interview)
    await session.commit()
    return german


@router.get("/items/{item_id}/interview/review.pdf")
async def review_pdf(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The reading copy for the interviewee. the operator sends it himself."""
    item, interview = await _load_interview(session, item_id, perms)
    state = await interview_state.load_state(session, item, interview)
    reasons = interview_state.blockers(state, purpose="review")
    if reasons:
        raise HTTPException(409, " ".join(reasons))
    german = None
    if interview.target == "magazine":
        version = await _german(session, state, user.id)
        german = (version.title, version.dek, version.body)
    assets = await _pictures(session, item)
    pictures = [
        interview_review.ReviewPicture(asset.id, data, asset.mime, asset.alt_text or "")
        for asset in assets if asset.kind == "image"
        for data in [_read_bytes(asset)] if data is not None
    ]
    pdf = interview_review.build_pdf(
        title=item.title or "",
        dek=str(state.magazine.get("dek") or "") if interview.target == "magazine" else "",
        body=item.body or "",
        pictures=pictures,
        interviewee=interview.interviewee_name,
        target_label=interview_article.target_label(
            interview.target, await _site_for(session, interview.target)),
        created=datetime.utcnow(),
        german=german,
    )
    slug = grav_export.slugify(interview.interviewee_name)
    return RawResponse(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="draft-for-review-{slug}.pdf"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/items/{item_id}/interview/clip")
async def quote_clip(
    item_id: int,
    at: float = Query(ge=0, le=6 * 60 * 60),
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    """Half a minute of the recording around a quote, to listen to in place.

    Durchspiel 2026-10-19: the full-recording player took minutes to load and
    sat at the top of the page. This cuts `meeting_clips.CLIP_LENGTH` seconds
    on the server and answers AAC/MP4 (~250 KB), which every browser plays.

    ⚠️ **The audio is a CRM row's**, so this needs Contacts `view` and the
    recording's company, exactly like `GET /meetings/{id}/audio` — holding
    Marketing is not enough to listen to a recording.
    """
    item, interview = await _load_interview(session, item_id, perms)
    if not perms.has("contacts", "view"):
        raise HTTPException(403, "Listening to the recording needs access to Contacts.")
    recording = await session.get(MeetingRecording, interview.recording_id)
    if recording is None:
        raise HTTPException(404, "The recording was deleted.")
    assert_tenant_allowed(recording.tenant_id, perms)
    if not recording.upload_confirmed_at or recording.audio_deleted_at or not recording.segment_count:
        raise HTTPException(404, "The audio of this recording is no longer on the server.")
    parts = []
    for segment in range(recording.segment_count):
        copy = meeting_storage.play_path(recording.public_id, segment, recording.mime_type)
        parts.append(copy if copy.exists() else
                     meeting_storage.segment_path(recording.public_id, segment, recording.mime_type))
    try:
        data = await run_in_threadpool(meeting_clips.cut, parts, at)
    except meeting_clips.ClipUnavailable as exc:
        raise HTTPException(404, str(exc))
    return RawResponse(
        content=data,
        media_type="audio/mp4",
        headers={"Cache-Control": "private, max-age=600"},
    )


# ── The magazine (Baustein F) ────────────────────────────────────────────────

@router.get("/items/{item_id}/interview/magazine.zip")
async def magazine_zip(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The Grav page folder, both languages, pictures beside them.

    ⚠️ **Not a publication.** Nothing is recorded by downloading this; the operator
    uploads it by hand and then presses "Mark as published" with the address.
    Gated like the push: quotes clear, marking unchanged, approval matching.
    """
    item, interview = await _load_interview(session, item_id, perms)
    if interview.target != "magazine":
        raise HTTPException(409, "This interview article is meant for the blog. Switch its target to the magazine first.")
    state = await interview_state.load_state(session, item, interview)
    reasons = interview_state.blockers(state, purpose="publish")
    magazine = _magazine_out(interview, item, state.magazine)
    if not magazine.category_en.strip():
        reasons.append("Enter the magazine category.")
    if not magazine.folder_number:
        reasons.append("Enter the folder number: the next free one on the magazine.")
    if not magazine.dek.strip() or not magazine.meta.strip():
        reasons.append("Write the standfirst and the description for the magazine.")
    assets = await _pictures(session, item)
    images = [a for a in assets if a.kind == "image"]
    if not images:
        reasons.append("The magazine needs a cover picture: attach one (the first picture is the cover).")
    if reasons:
        raise HTTPException(409, " ".join(reasons))

    attached = {a.id for a in images}
    stray = sorted({i for i in content_sections.image_markers_in(item.body) if i not in attached})
    if stray:
        raise HTTPException(422, "The text points at pictures this article does not hold.")
    pictures: list[grav_export.Picture] = []
    for asset in images:
        data = _read_bytes(asset)
        if data is None:
            raise HTTPException(502, f"The stored file for picture {asset.id} is missing.")
        pictures.append(grav_export.Picture(
            asset_id=asset.id, file_name=grav_export.picture_file_name(asset.id, asset.ref),
            data=data, alt=asset.alt_text or "",
        ))
    german = await _german(session, state, user.id)
    name, data = grav_export.build_zip(
        slug=magazine.slug,
        folder_number=magazine.folder_number,
        category_en=magazine.category_en,
        category_de=magazine.category_de,
        keyword=interview.interviewee_name,
        english=grav_export.LanguageVersion(
            title=item.title or "", dek=magazine.dek, meta=magazine.meta, body=item.body or ""),
        german=grav_export.LanguageVersion(
            title=german.title, dek=german.dek or magazine.dek, meta=german.meta or magazine.meta,
            body=german.body),
        hero=pictures[0],
        pictures=pictures,
        hero_credit=magazine.hero_credit,
        updated=naive_utc_now().date(),
    )
    return RawResponse(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.post("/items/{item_id}/interview/published", response_model=InterviewOut)
async def mark_published(
    item_id: int,
    body: PublishedIn,
    session: AsyncSession = Depends(get_session),
    perms: Permissions = Depends(user_permissions),
):
    """"Mark as published": the article is out, here is where.

    Magazine: the export went up by hand. Blog (Durchspiel 2026-10-19): the operator
    merges the pull request (tenant B-WEB-1; until then: published the WordPress
    draft); the hourly feed
    import would notice, but the article should leave "Drafts" for "What went
    out" when HE says so, not an hour later. The website row the publish wrote is
    updated rather than a second one added — one row per channel per entry.

    This is the moment the catalogue records it (`content_publications`) and
    the moment the audio's last 30 days start (Baustein I).
    """
    item, interview = await _load_interview(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    permalink = body.permalink.strip()
    if not permalink.startswith("https://"):
        raise HTTPException(422, "Paste the article's address, starting with https://.")
    state = await interview_state.load_state(session, item, interview)
    reasons = interview_state.blockers(state, purpose="publish")
    if reasons:
        raise HTTPException(409, " ".join(reasons))
    now = naive_utc_now()
    if interview.target == "blog":
        pushed = (await session.exec(
            select(ContentPublication).where(
                ContentPublication.item_id == item.id,
                ContentPublication.channel == "website",
            )
        )).first()
        if pushed is None:
            raise HTTPException(
                409, "This article has no pull request on the company website yet. Open one first, "
                "merge it, then mark it here.")
        pushed.status = "published"
        pushed.permalink = permalink
        pushed.published_at = pushed.published_at or now
        pushed.checked_at = now
        session.add(pushed)
    else:
        session.add(ContentPublication(
            item_id=item.id,
            channel="magazine",
            status="published",
            external_id=None,
            permalink=permalink,
            text=content_sections.strip_markers(item.body),
            published_at=now,
            checked_at=now,
            created_at=now,
        ))
    item.status = "published"
    # "When this happened" for anything that went out is its publication
    # (`models/content.py`), and the timeline sorts on it.
    item.occurred_at = now
    item.updated_at = now
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return await _state_out(session, item, interview, perms)


# ── YouTube (Baustein G) ─────────────────────────────────────────────────────

@router.post("/youtube", response_model=YouTubeOut)
async def parse_youtube(body: YouTubeIn):
    """URL → video ID, under the strict rule of `content_embeds`.

    A POST although it reads nothing: the composer sends what was typed and
    gets back the one thing that may be stored — the marker with the ID.
    """
    try:
        video_id = content_embeds.video_id_from_url(body.url)
    except content_embeds.NotAYouTubeUrl as exc:
        raise HTTPException(422, str(exc))
    return YouTubeOut(
        video_id=video_id,
        marker=content_sections.youtube_marker_for(video_id),
        watch_url=content_embeds.watch_url(video_id),
    )
