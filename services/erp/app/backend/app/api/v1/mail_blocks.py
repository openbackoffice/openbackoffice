"""
Blocked senders (MAIL-BLOCK): stop a sender who ignores the unsubscribe click.

A block covers every mailbox the caller may read, one row each. The ERP hides
the mail at once (Trash, so it can be restored); the rule at the mail host does
the same for Outlook and phones and may fail on its own, which the row says.

A personal mailbox stays its owner's business: somebody else's block never
reaches it, even when the same newsletter is forwarded there.
"""
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import Permissions, current_user, user_permissions
from app.api.v1.mail import _get_mail, _visibility
from app.core.database import get_session
from app.models.mail import Mail
from app.models.mail_block import (
    KIND_ADDRESS,
    KIND_DOMAIN,
    SERVER_ACTIVE,
    SERVER_FAILED,
    BlockedSender,
)
from app.models.user import User
from app.services import mail_blocks, mail_filter_host, mail_health
from app.services.mail_accounts import MailAccount, visible_accounts
from app.services.mail_transport import MailOutboundDisabled

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mail/blocked-senders", tags=["mail"])

SAMPLE_SUBJECTS = 5


class BlockOptionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    value: str
    #: Set = this option is not available, and why.
    refusal: Optional[str]
    mail_count: int
    #: Every address the option would silence, so a receipt sender shows up
    #: before the click and not after it.
    senders: list[str]
    subjects: list[str]


class BlockPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: list[BlockOptionOut]
    mailboxes: list[str]


class BlockIn(BaseModel):
    """The sender comes from the mail, never from the client."""
    model_config = ConfigDict(extra="forbid")
    mail_id: int
    kind: Literal["address", "domain"]


class BlockedSenderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    mailbox: str
    kind: str
    value: str
    server_state: str
    server_error: Optional[str]
    created_at: datetime


class BlockResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hidden_count: int
    blocks: list[BlockedSenderOut]


async def _mailboxes(session: AsyncSession, user: User, perms: Permissions) -> dict[int, MailAccount]:
    """Mailboxes a block covers. Machine mailboxes (hidden from the Mail module)
    are left out: jobs read those, people do not."""
    return {
        a.config_id: a for a in await visible_accounts(session, user, perms)
        if a.config_id is not None and a.imap_configured and not a.hidden_in_mail_module
    }


def _matching(user: User, perms: Permissions, boxes: dict[int, MailAccount], kind: str, value: str):
    return (
        _visibility(user, perms),
        Mail.account_key.in_([a.key for a in boxes.values()]),  # type: ignore[attr-defined]
        Mail.imap_folder == "INBOX",
        mail_blocks.matches(kind, value),
    )


def _out(block: BlockedSender, account: MailAccount) -> BlockedSenderOut:
    return BlockedSenderOut(
        id=block.id, tenant_id=block.tenant_id, mailbox=account.address, kind=block.kind,
        value=block.value, server_state=block.server_state, server_error=block.server_error,
        created_at=block.created_at,
    )


async def _at_host(session: AsyncSession, account: MailAccount, work, *args) -> Optional[str]:
    """Run one mail host call. None = done, otherwise the reason to show.

    A refused password counts towards the mailbox's circuit breaker, exactly
    like one refused during the poll: it is the same login at the same server.
    """
    if account.retry_after and account.retry_after > datetime.utcnow():
        return "The mail server is not reachable at the moment. Try again later."
    try:
        await run_in_threadpool(work, account, *args)
        return None
    except MailOutboundDisabled:
        return "Mail connections are switched off on this installation."
    except mail_filter_host.FilterHostError as exc:
        if isinstance(exc, mail_filter_host.FilterHostAuthError):
            await mail_health.record_failure(session, account.key, exc)
        return str(exc)
    except Exception as exc:
        logger.exception("Mail %s: blocking at the mail host failed", account.key)
        if mail_health.is_auth_error(exc):
            await mail_health.record_failure(session, account.key, exc)
            return "The mail server refused the mailbox password."
        return "The mail server could not be reached."


async def _install(session: AsyncSession, block: BlockedSender, account: MailAccount) -> None:
    error = await _at_host(
        session, account, mail_filter_host.install_rule, block.kind, block.value
    )
    block.server_state = SERVER_FAILED if error else SERVER_ACTIVE
    block.server_error = error
    session.add(block)
    await session.commit()
    await session.refresh(block)


async def _get_block(
    session: AsyncSession, block_id: int, user: User, perms: Permissions
) -> tuple[BlockedSender, MailAccount]:
    block = await session.get(BlockedSender, block_id)
    account = (await _mailboxes(session, user, perms)).get(block.mail_account_id) if block else None
    if block is None or account is None:
        raise HTTPException(404, "Blocked sender not found")
    return block, account


@router.get("", response_model=list[BlockedSenderOut])
async def list_blocked(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    boxes = await _mailboxes(session, user, perms)
    rows = (await session.exec(
        select(BlockedSender)
        .where(BlockedSender.mail_account_id.in_(list(boxes)))  # type: ignore[attr-defined]
        .order_by(BlockedSender.value, BlockedSender.id)
    )).all()
    return [_out(b, boxes[b.mail_account_id]) for b in rows]


@router.get("/preview", response_model=BlockPreviewOut)
async def preview_block(
    mail_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    mail = await _get_mail(session, mail_id, user, perms)
    boxes = await _mailboxes(session, user, perms)
    address, domain = mail_blocks.split_sender(mail.from_addr)
    options = []
    for kind, value in ((KIND_ADDRESS, address), (KIND_DOMAIN, domain)):
        where = _matching(user, perms, boxes, kind, value)
        senders = (await session.exec(
            select(func.lower(Mail.from_addr), func.count()).where(*where)
            .group_by(func.lower(Mail.from_addr)).order_by(func.lower(Mail.from_addr))
        )).all() if value else []
        subjects = (await session.exec(
            select(Mail.subject).where(*where)
            .group_by(Mail.subject).order_by(func.max(Mail.received_at).desc())
            .limit(SAMPLE_SUBJECTS)
        )).all() if value else []
        options.append(BlockOptionOut(
            kind=kind, value=value,
            refusal=await mail_blocks.refusal(session, kind, address, domain),
            mail_count=sum(n for _, n in senders), senders=[s for s, _ in senders],
            subjects=[s or "(no subject)" for s in subjects],
        ))
    return BlockPreviewOut(options=options, mailboxes=[a.address for a in boxes.values()])


@router.post("", response_model=BlockResultOut, status_code=201)
async def block_sender(
    payload: BlockIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    mail = await _get_mail(session, payload.mail_id, user, perms)
    if mail.imap_folder != "INBOX":
        raise HTTPException(422, "Only the sender of a received mail can be blocked")
    address, domain = mail_blocks.split_sender(mail.from_addr)
    reason = await mail_blocks.refusal(session, payload.kind, address, domain)
    if reason:
        raise HTTPException(422, reason)
    value = address if payload.kind == KIND_ADDRESS else domain
    boxes = await _mailboxes(session, user, perms)
    if not boxes:
        raise HTTPException(422, "No mailbox to block this sender in")

    existing = {b.mail_account_id: b for b in (await session.exec(
        select(BlockedSender).where(
            BlockedSender.mail_account_id.in_(list(boxes)),  # type: ignore[attr-defined]
            BlockedSender.kind == payload.kind,
            BlockedSender.value == value,
        )
    )).all()}
    for config_id, account in boxes.items():
        if config_id not in existing:
            existing[config_id] = BlockedSender(
                tenant_id=account.tenant_id, mail_account_id=config_id,
                kind=payload.kind, value=value, created_by_user_id=user.id,
            )
            session.add(existing[config_id])
    hidden = await session.exec(
        update(Mail).where(
            *_matching(user, perms, boxes, payload.kind, value),
            Mail.soft_deleted == False,  # noqa: E712
        ).values(soft_deleted=True).execution_options(synchronize_session=False)
    )
    hidden_count = hidden.rowcount
    # Committed before the first network call: the ERP side holds whatever the
    # mail host answers.
    await session.commit()

    out = []
    for config_id, account in boxes.items():
        block = existing[config_id]
        await session.refresh(block)
        if block.server_state != SERVER_ACTIVE:
            await _install(session, block, account)
        out.append(_out(block, account))
    return BlockResultOut(hidden_count=hidden_count, blocks=out)


@router.post("/{block_id}/retry", response_model=BlockedSenderOut)
async def retry_block(
    block_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    block, account = await _get_block(session, block_id, user, perms)
    if block.server_state != SERVER_ACTIVE:
        await _install(session, block, account)
    return _out(block, account)


@router.delete("/{block_id}", status_code=204)
async def unblock_sender(
    block_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The rule goes first. If the host refuses, the row stays: a rule nobody
    can see any more would keep swallowing mail."""
    block, account = await _get_block(session, block_id, user, perms)
    was_active = block.server_state == SERVER_ACTIVE
    error = await _at_host(session, account, mail_filter_host.remove_rule, block.value)
    if error and was_active:
        raise HTTPException(502, f"Still blocked. {error}")
    if error:
        # The rule never took hold as far as we know, so a host that offers no
        # rules at all must not make the block permanent.
        logger.warning("Mail %s: unblocked, rule cleanup failed: %s", account.key, error)
    await session.delete(block)
    await session.commit()
