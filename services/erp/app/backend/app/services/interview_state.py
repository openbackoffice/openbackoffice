"""Where an interview article stands, computed in ONE place (INTERVIEW-1).

The reading copy, the WordPress push, the magazine export and the composer all
ask the same question — may this go out yet? — and four places answering it
would be four places to forget a condition. So they all call `blockers()` on a
state built by `load_state()`, and the composer shows the same sentences the
routes refuse with.

THE GATES, IN THE ORDER A PERSON MEETS THEM
-------------------------------------------
For the reading copy (the operator sends it to the interviewee):
  1. the article has been written (a generation happened);
  2. the off-the-record marking has not changed since (Baustein B);
  3. no quote is red (Baustein D) — a person must not be asked to approve a
     sentence put in their mouth.
For publishing (push, export) additionally:
  4. "Approved" is stamped AND the text still hashes to what was approved
     (Baustein H).

Every gate is a fact the backend holds; none depends on the model having
behaved (`ai-routing.md` §4b).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.content import ContentItem
from app.models.content_interview import ContentInterview, ContentInterviewQuote
from app.models.meeting_recording import MeetingRecording
from app.services import interview_article, interview_quotes, meeting_pipeline


@dataclass
class InterviewState:
    item: ContentItem
    interview: ContentInterview
    recording: Optional[MeetingRecording]
    spoken_language: str
    ranges: list[interview_quotes.OffRecordRange]
    reports: list[interview_quotes.QuoteReport]
    rows: dict[str, ContentInterviewQuote]
    #: The marking changed after the article was written.
    stale: bool
    #: sha256 of what would be published right now.
    current_hash: str
    approval_valid: bool
    magazine: dict = field(default_factory=dict)

    @property
    def red_quotes(self) -> list[interview_quotes.QuoteReport]:
        return [r for r in self.reports if r.red]


def magazine_fields(interview: ContentInterview) -> dict:
    import json

    try:
        data = json.loads(interview.magazine_json or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def publish_hash(item: ContentItem, magazine: dict) -> str:
    return interview_article.approval_hash(
        title=item.title or "",
        body=item.body or "",
        dek=str(magazine.get("dek") or ""),
        meta=str(magazine.get("meta") or ""),
    )


async def load_interview(session: AsyncSession, item: ContentItem) -> Optional[ContentInterview]:
    return (await session.exec(
        select(ContentInterview).where(
            ContentInterview.item_id == item.id,
            ContentInterview.tenant_id == item.tenant_id,
        )
    )).first()


async def load_state(
    session: AsyncSession, item: ContentItem, interview: ContentInterview
) -> InterviewState:
    recording = await session.get(MeetingRecording, interview.recording_id)
    rows = {
        row.article_key: row
        for row in (await session.exec(
            select(ContentInterviewQuote).where(ContentInterviewQuote.interview_id == interview.id)
        )).all()
    }
    if recording is not None and recording.transcript:
        segments = meeting_pipeline.segments_from_transcript(
            recording.transcript, labelled=bool(recording.speaker_count))
        ranges = interview_quotes.parse_off_record(recording.off_record_json)
        stream = interview_quotes.token_stream(segments, ranges)
        spoken = recording.language if recording.language in ("en", "de") else "en"
    else:
        ranges, stream, spoken = [], [], "en"
    reports = interview_quotes.report(
        item.body or "",
        form=interview.form,
        interviewee_name=interview.interviewee_name,
        interviewee_speaker=interview.interviewee_speaker,
        spoken_language=spoken,
        stream=stream,
        rows={
            key: interview_quotes.QuoteRow(
                article_text=row.article_text,
                original_text=row.original_text,
                hint_seconds=row.hint_seconds,
                confirmed_kind=row.confirmed_kind,
                confirmed_hash=row.confirmed_hash,
                confirmed_by_user_id=row.confirmed_by_user_id,
                confirmed_at=row.confirmed_at,
            )
            for key, row in rows.items()
        },
    )
    stale = (
        recording is not None
        and interview.generated_at is not None
        and interview.off_record_signature is not None
        and interview_quotes.off_record_signature(ranges) != interview.off_record_signature
    )
    magazine = magazine_fields(interview)
    current = publish_hash(item, magazine)
    return InterviewState(
        item=item,
        interview=interview,
        recording=recording,
        spoken_language=spoken,
        ranges=ranges,
        reports=reports,
        rows=rows,
        stale=stale,
        current_hash=current,
        approval_valid=(
            interview.approved_at is not None and interview.approved_hash == current
        ),
        magazine=magazine,
    )


def blockers(state: InterviewState, *, purpose: str) -> list[str]:
    """Why this cannot go out yet, in sentences. Empty = it can.

    `purpose`: "review" (the reading copy) or "publish" (push and export).
    """
    reasons: list[str] = []
    if state.interview.generated_at is None:
        reasons.append("The article has not been written from the interview yet.")
    if state.stale:
        reasons.append(
            "Parts of the interview were marked off the record after the article was written. "
            "Write it again, so nothing from those parts stays in it."
        )
    # A Q&A whose answers the code cannot find is not "all quotes checked" — it
    # is "nothing checked", and must not look like the former. The usual cause
    # is a model that marked the questions and left the answers unlabelled.
    if (
        state.interview.form == "qa"
        and state.interview.generated_at is not None
        and (state.item.body or "").strip()
        and not any(r.unit.kind == "answer" for r in state.reports)
    ):
        reasons.append(
            f"This Q&A has no answer starting with **{state.interview.interviewee_name}:**, so "
            "the code cannot check the answers. Label each answer with the name in bold."
        )
    reds = state.red_quotes
    if reds:
        unconfirmable = [r for r in reds if r.status in interview_quotes.UNCONFIRMABLE]
        if unconfirmable:
            reasons.append(
                "One quote comes from a part that is off the record. Take it out of the text."
                if len(unconfirmable) == 1 else
                f"{len(unconfirmable)} quotes come from a part that is off the record. Take them "
                "out of the text."
            )
        others = len(reds) - len(unconfirmable)
        if others:
            reasons.append(
                "One quote could not be found in the transcript as written. Listen and confirm "
                "it, or correct it."
                if others == 1 else
                f"{others} quotes could not be found in the transcript as written. Listen and "
                "confirm each one, or correct it."
            )
    if not (state.item.title or "").strip():
        reasons.append("The article needs a title.")
    if purpose == "publish":
        if state.interview.approved_at is None:
            reasons.append("The interviewee has not approved the draft yet.")
        elif not state.approval_valid:
            reasons.append(
                "The text changed after the interviewee approved it. Send the new version and "
                "record the approval again."
            )
    return reasons
