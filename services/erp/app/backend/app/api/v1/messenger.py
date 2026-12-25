"""Messenger pairing (BOT-1a, D198): the ERP side of the instance's messenger bot.

The bot acts AS the user it talks to (blueprint E90, rule 1). This router does
not give it a way to do that; the existing token path does. What lives here is
how a messenger account comes to hold such a token, and how it loses it again.

THREE KINDS OF CALLER, kept apart on purpose
--------------------------------------------
1. **The bot process** (`/messenger/heartbeat`, `/pair`, `/unpair`). It proves
   itself with the shared secret the installer generated (header
   `X-Messenger-Secret`). That secret reads NO data: it can learn whether the
   channel is armed, trade a one-time pairing code for a token, and end a
   binding its account asks to end. Everything it then reads, it reads with the
   token of the user it is talking to, through `auth_context`, capped at view
   like every token (`user_permissions` with `is_read_only`).
2. **A signed-in person in a browser** (`/messenger/status`, `/pairing-codes`,
   `/bindings`, `/bindings/{id}/revoke`). Browser session only: a token of any
   scope is refused here, so a lost phone's token cannot mint a code for
   another phone or hide its own binding from its owner.
3. **An admin**, the same browser routes with `?all=true`, and the existing
   revoke in Settings -> API access, which ends the binding with its token.

TWO RULES THIS FILE MUST KEEP
-----------------------------
- **Unarmed means silent.** Pairing is refused unless the `messenger` channel is
  armed on THIS machine (`instance_arming.armed`, strict: observe mode does not
  loosen it). The bot asks the same question on every heartbeat and opens no
  messenger connection while the answer is no.
- **A code is claimed by the database, not by Python.** The UPDATE that marks
  it used still carries `used_at IS NULL` and the expiry, so two bots with the
  same code cannot both get a token (the D80/D135 shape, see suggestions.py).
"""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import AuthContext, auth_context
from app.core.config import settings
from app.core.database import get_session
from app.core.security import generate_reset_token, hash_reset_token
from app.core.timezone import business_tz
from app.models.api_token import ApiToken
from app.models.messenger import (
    MESSENGERS,
    PAIRING_CODE_MINUTES,
    MessengerBinding,
    MessengerPairingCode,
)
from app.models.user import User
from app.services import instance_arming, messenger_presence
from app.services.permission_loading import load_permissions
from app.services.totp import qr_svg

router = APIRouter(prefix="/messenger", tags=["messenger"])

NOT_ARMED = (
    "The messenger bot is not armed on this instance. An admin arms it in "
    "Settings -> Instance (Test & arm)."
)


# ── Who is calling ───────────────────────────────────────────────────────────

def bot_process(x_messenger_secret: Optional[str] = Header(default=None)) -> None:
    """The bot container, by the shared secret. 404 on an installation without
    a bot, so the routes do not advertise themselves there."""
    if not settings.messenger_configured:
        raise HTTPException(404, "Not found")
    if not x_messenger_secret or not hmac.compare_digest(
        x_messenger_secret.encode(), settings.messenger_bot_secret.encode()
    ):
        raise HTTPException(401, "Invalid bot credentials")


async def browser_user(ctx: AuthContext = Depends(auth_context)) -> User:
    if ctx.api_token is not None:
        raise HTTPException(403, "Messenger pairing is managed in the browser, not with an API token.")
    return ctx.user


# ── The bot process ──────────────────────────────────────────────────────────

class HeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messenger: str
    token_present: bool
    connected: bool = False
    username: str = PydField(default="", max_length=64)
    last_error: str = PydField(default="", max_length=300)


class HeartbeatOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The only switch the bot obeys: false -> no messenger connection at all.
    armed: bool
    #: The installation's time zone, for reminders at a local hour.
    timezone: str


@router.post("/heartbeat", response_model=HeartbeatOut, dependencies=[Depends(bot_process)])
async def heartbeat(body: HeartbeatIn):
    if body.messenger not in MESSENGERS:
        raise HTTPException(400, f"Unknown messenger. Allowed: {list(MESSENGERS)}")
    messenger_presence.record(messenger_presence.Presence(
        seen_at=datetime.now(timezone.utc),
        messenger=body.messenger,
        token_present=body.token_present,
        connected=body.connected,
        username=body.username.lstrip("@"),
        last_error=body.last_error,
    ))
    return HeartbeatOut(armed=instance_arming.armed("messenger"), timezone=business_tz().key)


class PairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = PydField(min_length=20, max_length=64)
    messenger: str
    account_id: str = PydField(min_length=1, max_length=64)
    chat_id: str = PydField(min_length=1, max_length=64)
    display: str = PydField(default="", max_length=120)


class PairOut(BaseModel):
    """The ONLY response that ever contains the binding's token."""

    model_config = ConfigDict(extra="forbid")
    binding_id: int
    token: str
    user_name: str


async def _revoke(session: AsyncSession, binding: MessengerBinding, reason: str) -> None:
    now = datetime.utcnow()
    binding.revoked_at = now
    binding.revoked_reason = reason
    session.add(binding)
    token = await session.get(ApiToken, binding.api_token_id)
    if token is not None and token.revoked_at is None:
        token.revoked_at = now
        session.add(token)


async def _binding_is_live(session: AsyncSession, binding: MessengerBinding) -> bool:
    token = await session.get(ApiToken, binding.api_token_id)
    user = await session.get(User, binding.user_id)
    return (
        binding.revoked_at is None
        and token is not None and token.revoked_at is None
        and user is not None and user.is_active
    )


@router.post("/pair", response_model=PairOut, dependencies=[Depends(bot_process)])
async def pair(body: PairIn, session: AsyncSession = Depends(get_session)):
    if body.messenger not in MESSENGERS:
        raise HTTPException(400, f"Unknown messenger. Allowed: {list(MESSENGERS)}")
    if not instance_arming.armed("messenger"):
        raise HTTPException(409, NOT_ARMED)

    now = datetime.utcnow()
    table = MessengerPairingCode.__table__
    # `session.execute`, not `exec`: the payload is the RETURNING row of a
    # conditional UPDATE (see suggestions.py, `_claim`, for why that matters).
    claimed = (
        await session.execute(
            table.update()
            .where(
                table.c.code_hash == hash_reset_token(body.code),
                table.c.messenger == body.messenger,
                table.c.used_at.is_(None),
                table.c.expires_at > now,
            )
            .values(used_at=now)
            .returning(table.c.user_id)
        )
    ).first()
    if claimed is None:
        await session.rollback()
        raise HTTPException(
            400,
            "This link is not valid any more. Create a new one in Settings -> Profile -> Messenger.",
        )
    user = await session.get(User, claimed.user_id)
    if user is None or not user.is_active or user.role == "service":
        await session.rollback()
        raise HTTPException(400, "This account cannot be linked to a messenger.")

    existing = (
        await session.exec(
            select(MessengerBinding).where(
                MessengerBinding.messenger == body.messenger,
                MessengerBinding.account_id == body.account_id,
                MessengerBinding.revoked_at == None,  # noqa: E711
            )
        )
    ).first()
    if existing is not None:
        if existing.user_id != user.id and await _binding_is_live(session, existing):
            await session.rollback()
            raise HTTPException(
                409,
                "This messenger account is already linked to another user. "
                "That user unlinks it first, in Settings -> Profile -> Messenger.",
            )
        await _revoke(
            session, existing,
            "repaired" if existing.user_id == user.id else "account_deactivated",
        )

    raw = generate_reset_token()
    label = f"Messenger: {body.messenger}" + (f" {body.display}" if body.display else "")
    token = ApiToken(
        user_id=user.id,
        label=label[:120],
        token_hash=hash_reset_token(raw),
        scope="bot",
        # Minted by the user's own act (the pairing code), not by an admin.
        created_by_user_id=user.id,
    )
    session.add(token)
    await session.flush()
    binding = MessengerBinding(
        user_id=user.id,
        messenger=body.messenger,
        account_id=body.account_id,
        chat_id=body.chat_id,
        display=body.display,
        api_token_id=token.id,
    )
    session.add(binding)
    await session.commit()
    await session.refresh(binding)
    return PairOut(binding_id=binding.id, token=raw, user_name=user.name)


class UnpairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messenger: str
    account_id: str = PydField(min_length=1, max_length=64)


class UnpairOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revoked: int


@router.post("/unpair", response_model=UnpairOut, dependencies=[Depends(bot_process)])
async def unpair(body: UnpairIn, session: AsyncSession = Depends(get_session)):
    """The account asked the bot to forget it. Revoking only ever narrows, so
    the bot's word is enough here, unlike for anything that widens."""
    rows = (
        await session.exec(
            select(MessengerBinding).where(
                MessengerBinding.messenger == body.messenger,
                MessengerBinding.account_id == body.account_id,
                MessengerBinding.revoked_at == None,  # noqa: E711
            )
        )
    ).all()
    for row in rows:
        await _revoke(session, row, "user")
    await session.commit()
    return UnpairOut(revoked=len(rows))


# ── A person in the browser ──────────────────────────────────────────────────

class StatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: This installation has a bot (shared secret set).
    installed: bool
    armed: bool
    #: The bot reported within the last two minutes.
    running: bool
    token_present: bool
    connected: bool
    username: str
    last_error: str


@router.get("/status", response_model=StatusOut)
async def status(user: User = Depends(browser_user)):
    seen = messenger_presence.last()
    return StatusOut(
        installed=settings.messenger_configured,
        armed=instance_arming.armed("messenger"),
        running=messenger_presence.fresh(),
        token_present=bool(seen and seen.token_present),
        connected=bool(seen and seen.connected and messenger_presence.fresh()),
        username=seen.username if seen else "",
        last_error=seen.last_error if seen else "",
    )


class PairingCodeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    expires_at: datetime
    #: `https://t.me/<bot>?start=<code>`; empty while the bot has not said its name.
    link: str
    #: The same link as a QR code, for a phone next to a desktop browser.
    qr_svg: str


@router.post("/pairing-codes", response_model=PairingCodeOut, status_code=201)
async def create_pairing_code(
    user: User = Depends(browser_user),
    session: AsyncSession = Depends(get_session),
):
    if not settings.messenger_configured:
        raise HTTPException(409, "This installation has no messenger bot.")
    if not instance_arming.armed("messenger"):
        raise HTTPException(409, NOT_ARMED)
    if user.role == "service":
        raise HTTPException(403, "A service account cannot be linked to a messenger.")
    # A permission check of its own, in words: a user with no module at all
    # would pair a bot that can answer nothing. Refusing here says so once,
    # rather than letting every question come back "no access".
    perms = await load_permissions(session, user, is_read_only=True)
    if not perms.modules:
        raise HTTPException(409, "Your account holds no module yet, so the bot would have nothing to show.")

    now = datetime.utcnow()
    # Only the newest code works: an older one left on a screen is dead.
    table = MessengerPairingCode.__table__
    await session.execute(
        table.update()
        .where(table.c.user_id == user.id, table.c.used_at.is_(None))
        .values(used_at=now)
    )
    raw = generate_reset_token()
    row = MessengerPairingCode(
        user_id=user.id,
        code_hash=hash_reset_token(raw),
        messenger="telegram",
        expires_at=now + timedelta(minutes=PAIRING_CODE_MINUTES),
    )
    session.add(row)
    await session.commit()
    seen = messenger_presence.last()
    link = f"https://t.me/{seen.username}?start={raw}" if seen and seen.username else ""
    return PairingCodeOut(
        code=raw,
        expires_at=row.expires_at,
        link=link,
        qr_svg=qr_svg(link) if link else "",
    )


class BindingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    messenger: str
    display: str
    user_id: int
    user_name: str
    created_at: datetime
    last_used_at: Optional[datetime]


@router.get("/bindings", response_model=list[BindingOut])
async def list_bindings(
    all: bool = Query(default=False, description="admins: every user's bindings"),
    user: User = Depends(browser_user),
    session: AsyncSession = Depends(get_session),
):
    if all and user.role != "admin":
        raise HTTPException(403, "Admin only")
    query = select(MessengerBinding).where(MessengerBinding.revoked_at == None)  # noqa: E711
    if not all:
        query = query.where(MessengerBinding.user_id == user.id)
    out: list[BindingOut] = []
    for row in (await session.exec(query.order_by(MessengerBinding.created_at.desc()))).all():
        if not await _binding_is_live(session, row):
            continue
        owner = await session.get(User, row.user_id)
        token = await session.get(ApiToken, row.api_token_id)
        out.append(BindingOut(
            id=row.id,
            messenger=row.messenger,
            display=row.display,
            user_id=row.user_id,
            user_name=owner.name if owner else "",
            created_at=row.created_at,
            last_used_at=token.last_used_at if token else None,
        ))
    return out


@router.post("/bindings/{binding_id}/revoke", status_code=204)
async def revoke_binding(
    binding_id: int,
    user: User = Depends(browser_user),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(MessengerBinding, binding_id)
    # Someone else's binding answers 404, not 403, for a non-admin: whether
    # another user has paired a phone is not this caller's business.
    if row is None or (row.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Binding not found")
    if row.revoked_at is None:
        await _revoke(session, row, "user" if row.user_id == user.id else "admin")
        await session.commit()
