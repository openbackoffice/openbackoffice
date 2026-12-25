"""Free questions to the messenger assistant (BOT-1b, D199; blueprint E100).

    POST /bot/ask          start one ask; 202 with its id
    GET  /bot/ask/{id}     its state: the steps for a status line, then the answer
    GET  /bot/asks         the caller's traces (admins: everyone's with ?all=true)

Who may ask: any signed-in user, through the browser or with a personal token.
The messenger bot asks with the user's `bot` token, which is read-only, so this
POST is the one path `TOKEN_WRITE_PATHS` opens for that scope. What it writes is
the caller's own job row; everything the answer reads goes through the ERP's
routes with the same token (`bot_assistant/capabilities.py`), so the module and
company axes apply unchanged, and nothing anywhere is changed.

Tenant axis: an ask belongs to a USER, not to a company. The rows it reads are
filtered by each route's own tenant scope. An ask is visible to the user who
made it and to admins (the trace, operator 2026-11-25), never to another user:
someone else's ask id is a 404, so ids cannot be probed.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import AuthContext, auth_context, current_user
from app.core.database import get_session
from app.models.bot_ask import BotAsk
from app.models.user import User
from app.services.bot_assistant import pipeline

router = APIRouter(prefix="/bot", tags=["bot-assistant"])

MAX_QUESTION = 1000


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION)


class StepOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    state: str
    count: Optional[int] = None
    ms: Optional[int] = None


class AskOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    status: str
    question: str
    steps: list[StepOut]
    answer: Optional[str] = None
    error: Optional[str] = None
    created_at: datetime
    finished_at: Optional[datetime] = None


class TraceOut(BaseModel):
    """A trace without data: what was asked and how it was answered, not what was read."""

    model_config = ConfigDict(extra="forbid")

    id: int
    user_id: int
    via: str
    status: str
    question: str
    plan: Optional[list] = None
    steps: list[StepOut]
    models: list[dict]
    sources: list[str]
    error: Optional[str] = None
    created_at: datetime
    finished_at: Optional[datetime] = None
    duration_ms: Optional[int] = None


def _steps(ask: BotAsk) -> list[StepOut]:
    return [StepOut(**{k: s.get(k) for k in ("key", "label", "state", "count", "ms")}) for s in ask.steps]


def _out(ask: BotAsk) -> AskOut:
    return AskOut(id=ask.id, status=ask.status, question=ask.question, steps=_steps(ask),
                  answer=ask.answer, error=ask.error, created_at=ask.created_at,
                  finished_at=ask.finished_at)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


@router.post("/ask", response_model=AskOut, status_code=202)
async def ask(
    body: AskIn,
    request: Request,
    ctx: AuthContext = Depends(auth_context),
    session: AsyncSession = Depends(get_session),
):
    """Start an ask. One at a time per user: a second while one runs is a 409."""
    user = ctx.user
    busy = (await session.exec(
        select(BotAsk).where(BotAsk.user_id == user.id,
                             BotAsk.status.in_(("queued", "running")))  # type: ignore[attr-defined]
    )).first()
    if busy is not None and pipeline.running_task(busy.id) is not None:
        raise HTTPException(409, "I am still working on your last question.")
    token = _bearer(request)
    if not token:  # pragma: no cover - auth_context already needed one
        raise HTTPException(401, "Invalid credentials")
    row = BotAsk(
        user_id=user.id,
        via="messenger" if ctx.api_token is not None and ctx.api_token.scope == "bot" else "api",
        question=body.question.strip(),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    pipeline.start(row.id, user.id, token)
    return _out(row)


async def _own(session: AsyncSession, ask_id: int, user: User) -> BotAsk:
    row = await session.get(BotAsk, ask_id)
    if row is None or (row.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Not found")
    return row


@router.get("/ask/{ask_id}", response_model=AskOut)
async def get_ask(
    ask_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    row = await _own(session, ask_id, user)
    if row.user_id != user.id:
        # An admin may read the TRACE (GET /bot/asks), not another user's answer.
        raise HTTPException(404, "Not found")
    await session.refresh(row)
    return _out(row)


@router.get("/asks", response_model=list[TraceOut])
async def list_asks(
    all: bool = Query(default=False, description="admins: every user's traces"),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    query = select(BotAsk).order_by(BotAsk.created_at.desc()).limit(limit)  # type: ignore[union-attr]
    if not (all and user.role == "admin"):
        query = query.where(BotAsk.user_id == user.id)
    rows = (await session.exec(query)).all()
    return [TraceOut(id=r.id, user_id=r.user_id, via=r.via, status=r.status, question=r.question,
                     plan=r.plan, steps=_steps(r), models=r.models, sources=r.sources, error=r.error,
                     created_at=r.created_at, finished_at=r.finished_at, duration_ms=r.duration_ms)
            for r in rows]
