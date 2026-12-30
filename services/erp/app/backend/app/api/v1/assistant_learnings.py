"""What the assistant was taught, and what it could not answer (LEARN-1, D201).

    GET    /kb/learned                 what the reader may see of it
    POST   /kb/learned                 teach it here instead of in the messenger
    PATCH  /kb/learned/{id}            correct the text, or who may see it
    DELETE /kb/learned/{id}
    GET    /kb/gaps                    questions that found nothing or got a wrong answer
    POST   /kb/gaps/{ask_id}/dismiss

A learning is a sentence the whole team gets as fact, so this page is where it
can be looked at and taken back: there is no approval step (the operator, 2026-12-26).

Rights. The router asks for `knowledge` (view to read, manage to write). Each
row then decides for itself, through `learning.readable`, and a row the reader
may not see is a 404, never a 403: its existence would already say something.
Nobody can widen a row to people while they cannot see it themselves.

A gap is somebody's QUESTION. Everyone sees their own; admins see all of them,
as they already do in the trace (`GET /bot/asks?all=true`).
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, current_user, user_permissions
from app.api.v1.kb import tenant_context
from app.core.database import get_session
from app.core.permissions import MODULES
from app.models.assistant_learning import MAX_TEXT, AssistantLearning
from app.models.bot_ask import BotAsk
from app.models.tenant import Tenant
from app.models.user import User
from app.services.bot_assistant import learning, teaching
from app.services.knowledge import knowledge_service
from app.services.question_words import content_words, fold

router = APIRouter(prefix="/kb", tags=["knowledge"])


class LearnedOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str
    text: str
    questions: list[str]
    names: list[str]
    target_ref: Optional[str]
    tenant_id: int
    tenant_name: str
    modules: list[str]
    personal: bool
    taught_by: Optional[str]
    mine: bool
    used_count: int
    last_used_at: Optional[datetime]
    updated_at: datetime


class _Modules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("modules", check_fields=False)
    @classmethod
    def _known(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        unknown = [m for m in value or [] if m not in MODULES]
        if unknown:
            raise ValueError(f"Unknown module: {', '.join(unknown)}")
        return sorted(set(value)) if value is not None else None


class LearnedIn(_Modules):
    #: The sentence, or for a document its title (then `document` is set).
    text: str = Field(default="", max_length=MAX_TEXT)
    #: A knowledge base file that answers `ask_id`.
    document: Optional[str] = Field(default=None, max_length=490)
    #: The gap this answers. Its question is kept with the learning.
    ask_id: Optional[int] = None
    #: Who may see it. Left out: decided by its words, as in the messenger.
    modules: Optional[list[str]] = None
    personal: bool = False


class LearnedPatch(_Modules):
    text: Optional[str] = Field(default=None, max_length=MAX_TEXT)
    modules: Optional[list[str]] = None
    personal: Optional[bool] = None


class GapOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ask_id: int
    question: str
    reason: Literal["not_found", "wrong"]
    asked_by: Optional[str]
    times: int
    last_asked_at: datetime


async def _outs(session: AsyncSession, rows: list[AssistantLearning], user: User) -> list[LearnedOut]:
    names = {t.id: t.display_name for t in (await session.exec(select(Tenant))).all()}
    people = {u.id: u.name for u in (await session.exec(
        select(User).where(User.id.in_({r.user_id for r in rows if r.user_id} or {-1})))).all()}  # type: ignore[union-attr]
    return [LearnedOut(
        id=r.id, kind=r.kind, text=r.text, questions=r.questions, names=r.names, target_ref=r.target_ref,
        tenant_id=r.tenant_id, tenant_name=names.get(r.tenant_id, ""), modules=r.modules, personal=r.personal,
        taught_by=people.get(r.user_id), mine=r.user_id == user.id, used_count=r.used_count,
        last_used_at=r.last_used_at, updated_at=r.updated_at) for r in rows]


async def _get(session: AsyncSession, learning_id: int, perms: Permissions) -> AssistantLearning:
    row = await session.get(AssistantLearning, learning_id)
    if row is None or not learning.readable(row, perms):
        raise HTTPException(404, "Not found")
    return row


@router.get("/learned", response_model=list[LearnedOut])
async def list_learned(
    search: str = Query(default="", max_length=200),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    rows = await teaching.readable_learnings(session, perms)
    want = fold(search).split()
    rows = [r for r in rows if all(w in fold(" ".join([r.text, *r.questions])) for w in want)]
    rows.sort(key=lambda r: (r.updated_at, r.id), reverse=True)
    return await _outs(session, rows, user)


def _check_modules(modules: Optional[list[str]], perms: Permissions) -> None:
    """A row its own author could not see again would be a dead end."""
    lacking = [MODULES[m] for m in modules or [] if not perms.has(m)]
    if lacking:
        raise HTTPException(400, f"You have no access to {', '.join(lacking)}, so you cannot file it there.")


@router.post("/learned", response_model=LearnedOut, status_code=201)
async def add_learned(
    body: LearnedIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    ask = None
    if body.ask_id is not None:
        ask = await _gap(session, body.ask_id, user)
    _check_modules(body.modules, perms)
    company = teaching.own_company(user.default_tenant_id, perms)
    if company is None:
        raise HTTPException(400, "Your account belongs to no company.")
    question = ask.question if ask is not None else ""
    if body.document:
        if ask is None:
            raise HTTPException(400, "A document answers a question. Pick the question first.")
        allowed, _active = await tenant_context(session, user, perms)
        # The same list the page shows this user: a path that is not on it is
        # outside the published folders, gone, or another company's.
        files = await run_in_threadpool(knowledge_service.list_files, allowed_tenants=allowed)
        ref = next((f for f in files if f.path == body.document), None)
        if ref is None:
            raise HTTPException(404, "KB file not found")
        owner = (await session.exec(select(Tenant).where(Tenant.name == ref.tenant))).first() if ref.tenant else None
        row = await teaching.store(
            session, perms, tenant_id=owner.id if owner is not None else company, kind="source",
            text=ref.title, question=ask, target_ref=f"kb:{ref.path}", personal=body.personal,
            modules=sorted({"knowledge", *(body.modules if body.modules is not None
                                           else learning.modules_for(question))}))
    else:
        text = " ".join(body.text.split())
        if not content_words(text) and not (ask is not None and text):
            raise HTTPException(400, "Write a sentence the assistant can remember.")
        kind = "alias" if ask is None and learning.alias_names(text) else "fact"
        modules = body.modules if body.modules is not None else sorted({
            *learning.modules_for(f"{question} {text}"), *(learning.plan_modules(ask.plan) if ask is not None else [])})
        row = await teaching.store(session, perms, tenant_id=company, kind=kind, text=text, modules=modules,
                                   question=ask, personal=body.personal)
    if ask is not None and user.role == "admin":
        await teaching.close_gap(session, ask, everyones=True)
        await session.commit()
    return (await _outs(session, [row], user))[0]


@router.patch("/learned/{learning_id}", response_model=LearnedOut)
async def patch_learned(
    learning_id: int,
    body: LearnedPatch,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    row = await _get(session, learning_id, perms)
    sent = body.model_dump(exclude_unset=True)
    if sent.get("text") is not None:
        text = " ".join(sent["text"].split())
        if not text:
            raise HTTPException(400, "Write a sentence the assistant can remember.")
        if row.kind == "source":
            raise HTTPException(400, "This entry points to a place. Delete it and teach the right one.")
        row.text = text
        if row.kind == "alias" or not row.questions:
            row.names = learning.alias_names(text)
            row.kind = "alias" if row.names else "fact"
    if sent.get("modules") is not None:
        _check_modules(sent["modules"], perms)
        needed = {learning.TARGET_MODULES[row.target_ref.split(":", 1)[0]]} if row.target_ref else set()
        row.modules = sorted({*sent["modules"], *needed})
    if sent.get("personal") is not None and sent["personal"] != row.personal:
        if row.user_id != user.id:
            raise HTTPException(400, "Only the person who taught it can keep it for themselves.")
        if (row.target_ref or "").startswith("mail:"):
            raise HTTPException(400, "An entry about a mail is seen by whoever may open its mailbox.")
        row.personal = sent["personal"]
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return (await _outs(session, [row], user))[0]


@router.delete("/learned/{learning_id}", status_code=204)
async def delete_learned(
    learning_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await session.delete(await _get(session, learning_id, perms))
    await session.commit()


# ── gaps ───────────────────────────────────────────────────────────────────

async def _gap(session: AsyncSession, ask_id: int, user: User) -> BotAsk:
    ask = await session.get(BotAsk, ask_id)
    if ask is None or ask.gap is None or (ask.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Not found")
    return ask


@router.get("/gaps", response_model=list[GapOut])
async def list_gaps(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    query = select(BotAsk, User.name).join(User, User.id == BotAsk.user_id).where(  # type: ignore[arg-type]
        BotAsk.gap.isnot(None)).order_by(BotAsk.created_at.desc())  # type: ignore[union-attr]
    if user.role != "admin":
        query = query.where(BotAsk.user_id == user.id)
    out: dict[str, GapOut] = {}
    for ask, name in (await session.exec(query)).all():
        seen = out.get(fold(ask.question))
        if seen is None:
            out[fold(ask.question)] = GapOut(ask_id=ask.id, question=ask.question, reason=ask.gap, asked_by=name,
                                             times=1, last_asked_at=ask.created_at)
        else:
            seen.times += 1
    return list(out.values())


@router.post("/gaps/{ask_id}/dismiss", status_code=204)
async def dismiss_gap(
    ask_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    ask = await _gap(session, ask_id, user)
    await teaching.close_gap(session, ask, everyones=user.role == "admin")
    await session.commit()
