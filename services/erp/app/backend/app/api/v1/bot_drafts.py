"""Voice message to CRM draft, approved by a tap in the chat (BOT-1c, D200).

    POST /bot/drafts                 the bot uploads a voice message: 202 + id
    GET  /bot/drafts/{id}            status, steps, the draft, and for the bot
                                     of its binding the button nonce
                                     (status `question`: no draft, the bot
                                     asks `heard` through `/bot/ask`)
    POST /bot/drafts/{id}/shown      the bot reports the message id of the card
    POST /bot/drafts/{id}/decision   save (with the contact chosen) or discard

**D200 changes one rule for exactly this path, and the reason is written here
so that nobody widens it by analogy.** The rule of Session 27
(`suggestions.py`) is that accepting is never a token's path: the bot is an
LLM that reads mail, and what it SHOWS a reader and what it SENDS are two
strings, so only a browser session (a credential the bot does not hold) binds
the decision to a person. Here the three things that rule protects against
are absent or bound in code:

  1. The draft is the ERP's, not the bot's. The bot sends audio; the ERP
     transcribes, drafts and stores the text. The decision carries no text, so
     what is saved is the stored draft, character for character.
  2. The messenger bot is not a model. It is the stack's own deterministic
     code (blueprint E99: "the bot makes no model call"); it reads no mail,
     so no foreign text can steer it to tap.
  3. The tap is bound to its message, chat and account (F59): the card's
     message id, the binding's chat and account, a nonce derived per draft,
     a day to live, and one use, asked in the UPDATE.

What stays true: the bot writes nothing the user could not write in the
browser (`contacts: manage` and the contact's company, checked with the
user's rights uncapped; tasks only with `dashboard: manage`), and no other
token path accepts anything. A stolen bot token can save drafts of voice
messages it sends itself; that is the residual risk the operator accepted
(scope sync 2026-11-26), and revoking the binding ends it.
"""
from __future__ import annotations

import hashlib
import hmac
import base64
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import AuthContext, assert_tenant_allowed, auth_context
from app.api.v1.history import FOLLOW_UP_DUE_TIME, NoteCreate, _create_note
from app.core.config import settings
from app.core.database import get_session
from app.models.bot_draft import BotDraft, OPEN_STATUSES
from app.models.company import Company
from app.models.messenger import MessengerBinding
from app.models.person import Person
from app.models.task import Task
from app.services import kb_export
from app.services.bot_assistant import voice
from app.services.permission_loading import load_permissions

router = APIRouter(prefix="/bot/drafts", tags=["bot"])

NONCE_CHARS = 16


class StepOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    state: str
    count: Optional[int] = None
    ms: Optional[int] = None


class TaskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    due: Optional[str] = None
    said: str = ""


class CandidateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str
    company: Optional[str] = None
    #: "person", or "company" when the message named no person and the note
    #: goes on the company it named (BOT-1e, the operator 2026-11-30).
    kind: str = "person"


class DraftOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    status: str
    steps: list[StepOut]
    #: "voice" or "text": the card says "Heard" for one, "You wrote" for the other.
    source: str = "voice"
    heard: Optional[str] = None
    contact: Optional[str] = None
    note: Optional[str] = None
    tasks: list[TaskOut] = []
    candidates: list[CandidateOut] = []
    #: Only for the bot of the binding the draft came through, only while ready.
    nonce: Optional[str] = None
    expires_at: Optional[datetime] = None
    error: Optional[str] = None
    person_id: Optional[int] = None
    person_url: Optional[str] = None
    note_ids: list[int] = []
    task_ids: list[int] = []


class ShownIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_id: str = Field(min_length=1, max_length=64)
    message_id: str = Field(min_length=1, max_length=64)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "discard"]
    #: Which of the matched contacts the note goes to (the button pressed).
    choice: int = Field(default=0, ge=0, le=voice.MAX_CANDIDATES - 1)
    nonce: str = Field(min_length=1, max_length=64)
    chat_id: str = Field(min_length=1, max_length=64)
    account_id: str = Field(min_length=1, max_length=64)
    message_id: str = Field(min_length=1, max_length=64)


def nonce_for(draft: BotDraft) -> str:
    """The button's nonce: derived, so it is stored nowhere and a copy of the
    table (a snapshot, a restore drill) holds no live approvals."""
    mac = hmac.new(settings.secret_key.encode(), f"bot-draft:{draft.id}:{draft.user_id}:"
                   f"{draft.binding_id}:{draft.created_at.isoformat()}".encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest()).decode()[:NONCE_CHARS]


async def _binding(ctx: AuthContext, session: AsyncSession) -> MessengerBinding:
    """The live binding of the bot token that called. Voice drafts come from
    the messenger, nowhere else: a browser session or another token is 403."""
    if ctx.api_token is None or ctx.api_token.scope != "bot":
        raise HTTPException(403, "Voice drafts are made and approved in the messenger.")
    row = (await session.exec(select(MessengerBinding).where(
        MessengerBinding.api_token_id == ctx.api_token.id,
        MessengerBinding.revoked_at.is_(None),  # type: ignore[union-attr]
    ))).first()
    if row is None:
        raise HTTPException(403, "This messenger account is no longer linked.")
    return row


async def _own(session: AsyncSession, draft_id: int, ctx: AuthContext) -> BotDraft:
    row = await session.get(BotDraft, draft_id)
    if row is None or row.user_id != ctx.user.id:
        raise HTTPException(404, "Not found")
    await session.refresh(row)
    return row


def _expired(row: BotDraft, now: Optional[datetime] = None) -> bool:
    return row.status == "ready" and row.expires_at is not None and row.expires_at <= (now or datetime.utcnow())


def _out(row: BotDraft, binding: Optional[MessengerBinding]) -> DraftOut:
    d = row.draft or {}
    status = "expired" if _expired(row) else row.status
    return DraftOut(
        id=row.id, status=status, source=row.source,
        steps=[StepOut(**{k: s.get(k) for k in ("key", "label", "state", "count", "ms")}) for s in row.steps],
        heard=row.transcript if status in ("ready", "question") else None,
        contact=d.get("contact") or None, note=d.get("note"),
        tasks=[TaskOut(**t) for t in d.get("tasks") or []],
        candidates=[CandidateOut(id=c["id"], name=c["name"], company=c.get("company"),
                                 kind=c.get("kind") or "person") for c in row.candidates],
        nonce=nonce_for(row) if status == "ready" and binding is not None and binding.id == row.binding_id else None,
        expires_at=row.expires_at, error=row.error, person_id=row.person_id,
        person_url=f"{settings.frontend_base_url}/contacts/persons/{row.person_id}" if row.person_id else None,
        note_ids=row.note_ids, task_ids=row.task_ids,
    )


@router.post("", response_model=DraftOut, status_code=202)
async def create_draft(
    request: Request,
    audio: Optional[UploadFile] = File(default=None),
    text: Optional[str] = Form(default=None, max_length=voice.MAX_TEXT_CHARS),
    seconds: int = Form(default=0, ge=0),
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
):
    """A voice message (`audio`) or, since the second run-through, a typed
    message (`text`): exactly one. Typed text goes the same way from the draft
    on, so a typed question is answered `question` like a spoken one."""
    binding = await _binding(ctx, session)
    full = await load_permissions(session, ctx.user, is_read_only=False)
    if not full.has("contacts", "manage"):
        raise HTTPException(403, "Your ERP account may not write CRM entries, so I cannot draft one.")
    typed = " ".join((text or "").split())
    if (audio is None) == (not typed):
        raise HTTPException(400, "Send a voice message or a text, one of the two.")
    if seconds > voice.MAX_AUDIO_SECONDS:
        raise HTTPException(413, "That voice message is longer than 15 minutes. Please send a shorter one.")
    busy = (await session.exec(select(BotDraft).where(
        BotDraft.user_id == ctx.user.id,
        BotDraft.status.in_(("queued", "transcribing", "drafting")),  # type: ignore[attr-defined]
    ))).first()
    if busy is not None and voice.running_task(busy.id) is not None:
        raise HTTPException(409, "I am still working on your last message.")
    data = b""
    if audio is not None:
        data = await audio.read(voice.MAX_AUDIO_BYTES + 1)
        if not data:
            raise HTTPException(400, "The voice message was empty.")
        if len(data) > voice.MAX_AUDIO_BYTES:
            raise HTTPException(413, "That voice message is too large.")

    row = BotDraft(user_id=ctx.user.id, binding_id=binding.id, chat_id=binding.chat_id,
                   audio_seconds=seconds or None, source="voice" if audio is not None else "text",
                   transcript=typed or None)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    if data:
        voice.VOICE_DIR.mkdir(parents=True, exist_ok=True)
        voice.audio_path(row.id).write_bytes(data)
    header = request.headers.get("authorization", "")
    voice.start(row.id, ctx.user.id, header[7:].strip())
    return _out(row, binding)


@router.get("/{draft_id}", response_model=DraftOut)
async def get_draft(
    draft_id: int,
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
):
    row = await _own(session, draft_id, ctx)
    binding = None
    if ctx.api_token is not None and ctx.api_token.scope == "bot":
        binding = await _binding(ctx, session)
    return _out(row, binding)


@router.post("/{draft_id}/shown", response_model=DraftOut)
async def draft_shown(
    draft_id: int,
    body: ShownIn,
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
):
    """The card went out as this message. Recorded once: a second report (or a
    report from another chat) cannot move the binding to another message."""
    binding = await _binding(ctx, session)
    row = await _own(session, draft_id, ctx)
    if row.binding_id != binding.id or body.chat_id != row.chat_id:
        raise HTTPException(403, "This draft belongs to another chat.")
    if row.status != "ready" or _expired(row):
        raise HTTPException(409, "This draft is not waiting for approval.")
    if row.message_id is None:
        result = await session.execute(
            BotDraft.__table__.update()
            .where(BotDraft.__table__.c.id == row.id, BotDraft.__table__.c.message_id.is_(None))
            .values(message_id=body.message_id))
        await session.commit()
        if result.rowcount != 1:
            await session.refresh(row)
    elif row.message_id != body.message_id:
        raise HTTPException(409, "This draft was already shown in another message.")
    row = await _own(session, draft_id, ctx)
    return _out(row, binding)


async def _claim(session: AsyncSession, row: BotDraft, action: str, now: datetime) -> bool:
    """Close the draft if it is still open. The condition is in the UPDATE, so
    two taps in the same second cannot both save (D80/D135 shape)."""
    result = await session.execute(
        BotDraft.__table__.update()
        .where(BotDraft.__table__.c.id == row.id,
               BotDraft.__table__.c.resolved_at.is_(None),
               BotDraft.__table__.c.status == "ready",
               BotDraft.__table__.c.expires_at > now)
        .values(resolved_at=now, resolved_action=action,
                status="saved" if action == "save" else "discarded"))
    return result.rowcount == 1


@router.post("/{draft_id}/decision", response_model=DraftOut)
async def decide(
    draft_id: int,
    body: DecisionIn,
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
):
    binding = await _binding(ctx, session)
    row = await _own(session, draft_id, ctx)
    # Every binding of F59, each refused on its own so a test can hold each.
    if row.binding_id != binding.id:
        raise HTTPException(403, "This draft was made in another chat.")
    if body.account_id != binding.account_id or body.chat_id != binding.chat_id or body.chat_id != row.chat_id:
        raise HTTPException(403, "This draft can only be approved from the chat it was sent to.")
    if row.message_id is None or body.message_id != row.message_id:
        raise HTTPException(403, "This button does not belong to this draft.")
    if not hmac.compare_digest(body.nonce, nonce_for(row)):
        raise HTTPException(403, "This button does not belong to this draft.")
    now = datetime.utcnow()
    if row.resolved_at is not None or row.status in ("saved", "discarded"):
        done = {"save": "saved", "discard": "discarded", "expired": "closed"}.get(
            row.resolved_action or "", row.status)
        raise HTTPException(409, f"This draft was already {done}, so nothing more was saved.")
    if row.status != "ready":
        raise HTTPException(409, "This draft is not waiting for approval.")
    if _expired(row, now):
        raise HTTPException(410, "This draft has expired, so nothing was saved. Please send the voice message again.")

    if body.action == "discard":
        if not await _claim(session, row, "discard", now):
            raise HTTPException(409, "This draft was just closed.")
        await session.commit()
        return await _forget(session, row, binding, ctx)

    if body.choice >= len(row.candidates):
        raise HTTPException(409, "There is no contact to save this to. Add the contact in the ERP, "
                                 "then send the voice message again.")
    cand = row.candidates[body.choice]
    if cand.get("kind") == "company":
        return await _save_on_company(session, row, binding, ctx, cand, now)
    person = await session.get(Person, cand["id"])
    if person is None or person.is_archived:
        raise HTTPException(409, "That contact no longer exists.")
    # The user's rights as in the browser, uncapped: the token's cap at "view"
    # is what a token may do by itself, this is what the PERSON may write.
    full = await load_permissions(session, ctx.user, is_read_only=False)
    if not full.has("contacts", "manage"):
        raise HTTPException(403, "Your ERP account may not write CRM entries.")
    assert_tenant_allowed(person.tenant_id, full)
    company = await session.get(Company, cand["company_id"]) if cand.get("company_id") else None
    if company is not None and not full.may_use_tenant(company.tenant_id):
        company = None  # the note stays on the person; the company is not this user's to write
    draft = dict(row.draft or {})
    tasks = draft.get("tasks") or []
    may_tasks = full.has("dashboard", "manage")

    # Claim FIRST, write second (the suggestions rule): a note once written is
    # not undone by a lost race.
    if not await _claim(session, row, "save", now):
        raise HTTPException(409, "This draft was just closed.")
    name = f"{person.first_name} {person.last_name}".strip()
    content = draft["note"]
    if tasks and not may_tasks:
        content += "\n\nNext steps:\n" + "\n".join(f"- {t['title']}" for t in tasks)
    note = await _create_note("person", person.id, person.tenant_id, name,
                              NoteCreate(content=content), ctx.user, session)
    note_ids = [note.id]
    if company is not None:
        cnote = await _create_note("company", company.id, company.tenant_id, company.name,
                                   NoteCreate(content=f"{name}: {content}"), ctx.user, session)
        note_ids.append(cnote.id)
    task_ids: list[int] = []
    if may_tasks:
        for t in tasks:
            due = datetime.combine(datetime.fromisoformat(t["due"]).date(), FOLLOW_UP_DUE_TIME) if t.get("due") else None
            task = Task(tenant_id=person.tenant_id, owner_user_id=ctx.user.id, title=t["title"],
                        due_date=due, contact_id=person.id, contact_type="person", crm_note_id=note.id)
            session.add(task)
            await session.flush()
            task_ids.append(task.id)
    row = await session.get(BotDraft, row.id)
    row.person_id = person.id
    row.note_ids = note_ids
    row.task_ids = task_ids
    session.add(row)
    await session.commit()
    if task_ids:
        await kb_export.export_contact_safe(session, "person", person.id)
    return await _forget(session, row, binding, ctx)


async def _save_on_company(session: AsyncSession, row: BotDraft, binding: MessengerBinding, ctx: AuthContext,
                           cand: dict, now: datetime) -> DraftOut:
    """The note on a company, when the message named no person (BOT-1e,
    the operator 2026-11-30, extends D200 for this case). Every check of the person
    path holds here too: the binding checks above, the person's rights
    uncapped, the company's firm, claim first. Tasks link to the company."""
    company = await session.get(Company, cand["id"])
    if company is None or company.status != "active":
        raise HTTPException(409, "That company no longer exists.")
    full = await load_permissions(session, ctx.user, is_read_only=False)
    if not full.has("contacts", "manage"):
        raise HTTPException(403, "Your ERP account may not write CRM entries.")
    assert_tenant_allowed(company.tenant_id, full)
    draft = dict(row.draft or {})
    tasks = draft.get("tasks") or []
    may_tasks = full.has("dashboard", "manage")
    if not await _claim(session, row, "save", now):
        raise HTTPException(409, "This draft was just closed.")
    content = draft["note"]
    if tasks and not may_tasks:
        content += "\n\nNext steps:\n" + "\n".join(f"- {t['title']}" for t in tasks)
    note = await _create_note("company", company.id, company.tenant_id, company.name,
                              NoteCreate(content=content), ctx.user, session)
    task_ids: list[int] = []
    if may_tasks:
        for t in tasks:
            due = datetime.combine(datetime.fromisoformat(t["due"]).date(), FOLLOW_UP_DUE_TIME) if t.get("due") else None
            task = Task(tenant_id=company.tenant_id, owner_user_id=ctx.user.id, title=t["title"],
                        due_date=due, contact_id=company.id, contact_type="company", crm_note_id=note.id)
            session.add(task)
            await session.flush()
            task_ids.append(task.id)
    row = await session.get(BotDraft, row.id)
    row.note_ids = [note.id]
    row.task_ids = task_ids
    session.add(row)
    await session.commit()
    if task_ids:
        await kb_export.export_contact_safe(session, "company", company.id)
    out = await _forget(session, row, binding, ctx)
    # The link under "Saved" opens what the note went to; the bot reads it
    # from `person_url`, so a bot from before this change shows it too.
    out.person_url = f"{settings.frontend_base_url}/contacts/companies/{company.id}"
    return out


async def _forget(session: AsyncSession, row: BotDraft, binding: MessengerBinding, ctx: AuthContext) -> DraftOut:
    """A resolved draft keeps no text: what was saved is in the CRM."""
    row = await session.get(BotDraft, row.id)
    row.transcript = None
    row.draft = None
    row.candidates = []
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _out(row, binding)

