"""Personal API tokens (Session 20) — the authenticated management side.

An admin mints a long-lived bearer token for a user here, pastes it into
`~/.the bot-secrets`, and the Telegram bot then reads the ERP AS
that person. The plaintext exists exactly once, in the creation response; only
its sha256 lands in the DB (the 4f magic-link pattern).

Admin-only, like the rest of Settings -> Integrations. That is a real privilege
and worth naming rather than assuming: a token issued for the operator can read
everything the operator can read, private tasks included. Among three directors who
already hold `full_access` on every module that is not a new exposure, but the
screen says so out loud so nobody discovers it later.

Not gated by a module (same group as users/tenants in router.py): rights
management is an admin verb, not a module.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import admin_user
from app.core.database import get_session
from app.core.security import generate_reset_token, hash_reset_token
from app.models.api_token import FLOW_ONLY_SCOPES, TOKEN_SCOPES, ApiToken
from app.models.messenger import MessengerBinding
from app.models.user import User

router = APIRouter(prefix="/api-tokens", tags=["api-tokens"])


class ApiTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    label: str = PydField(min_length=1, max_length=120)
    # Validated against `TOKEN_SCOPES` below, never against a literal here. The
    # default stays the narrowest value: a write scope is a separate decision
    # with its own scope-sync, not a parameter someone can talk themselves into.
    #
    # (This comment used to say "there is exactly one legal value today". It was
    # already false when Session 27 added `propose`, and SO-2 Teil C makes three
    # — a count in a comment is a fact that rots, so it now names the list.)
    scope: str = "read"


class ApiTokenCreatedOut(BaseModel):
    """The ONLY response that ever contains the usable token."""

    model_config = ConfigDict(extra="forbid")
    id: int
    label: str
    scope: str
    token: str
    user_id: int
    user_name: str


class ApiTokenOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    label: str
    scope: str
    state: str  # active | revoked
    user_id: int
    user_name: str
    user_email: str
    last_used_at: Optional[datetime]
    revoked_at: Optional[datetime]
    created_at: datetime


def _token_out(token: ApiToken, user: Optional[User]) -> ApiTokenOut:
    return ApiTokenOut(
        id=token.id,
        label=token.label,
        scope=token.scope,
        state="revoked" if token.revoked_at else "active",
        user_id=token.user_id,
        user_name=user.name if user else "(deleted user)",
        user_email=user.email if user else "",
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
        created_at=token.created_at,
    )


@router.get("", response_model=list[ApiTokenOut])
async def list_api_tokens(
    include_revoked: bool = False,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    query = select(ApiToken)
    if not include_revoked:
        query = query.where(ApiToken.revoked_at == None)  # noqa: E711
    tokens = (await session.exec(query.order_by(ApiToken.created_at.desc()))).all()
    out: list[ApiTokenOut] = []
    for token in tokens:
        out.append(_token_out(token, await session.get(User, token.user_id)))
    return out


@router.post("", response_model=ApiTokenCreatedOut, status_code=201)
async def create_api_token(
    body: ApiTokenCreate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    if body.scope not in TOKEN_SCOPES:
        raise HTTPException(400, f"Invalid scope. Allowed: {TOKEN_SCOPES}")
    if body.scope in FLOW_ONLY_SCOPES:
        # BOT-1a (D198): a bot token belongs to a messenger binding, and only
        # the pairing flow creates both together. One minted here would be a
        # bot credential that no binding names and no user can see or revoke.
        raise HTTPException(
            400, "Messenger tokens are created by pairing, in Settings -> Profile -> Messenger."
        )
    user = await session.get(User, body.user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if not user.is_active:
        # A token for a deactivated account would authenticate to nothing (see
        # auth_context), so refuse it here where the message can explain why.
        raise HTTPException(400, "This account is deactivated, so a token would not work")

    raw = generate_reset_token()  # 256-bit urlsafe, same generator as the magic links
    token = ApiToken(
        user_id=user.id,
        label=body.label.strip(),
        token_hash=hash_reset_token(raw),
        scope=body.scope,
        created_by_user_id=admin.id,
    )
    session.add(token)
    await session.commit()
    await session.refresh(token)
    return ApiTokenCreatedOut(
        id=token.id,
        label=token.label,
        scope=token.scope,
        token=raw,
        user_id=user.id,
        user_name=user.name,
    )


@router.post("/{token_id}/revoke", response_model=ApiTokenOut)
async def revoke_api_token(
    token_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    token = await session.get(ApiToken, token_id)
    if not token:
        raise HTTPException(404, "Token not found")
    if not token.revoked_at:
        # Revoked, not deleted: the row is the record that this credential once
        # existed and when it was last used. Deleting it would erase exactly the
        # evidence you want after a leak.
        token.revoked_at = datetime.utcnow()
        session.add(token)
        # BOT-1a: a messenger token ends its binding with it, so the user's
        # own list in Settings -> Profile does not keep showing a dead phone.
        for binding in (
            await session.exec(
                select(MessengerBinding).where(
                    MessengerBinding.api_token_id == token.id,
                    MessengerBinding.revoked_at == None,  # noqa: E711
                )
            )
        ).all():
            binding.revoked_at = token.revoked_at
            binding.revoked_reason = "admin"
            session.add(binding)
        await session.commit()
        await session.refresh(token)
    return _token_out(token, await session.get(User, token.user_id))
