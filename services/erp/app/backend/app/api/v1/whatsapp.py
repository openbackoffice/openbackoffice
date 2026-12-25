"""WA-FWD-1: WhatsApp Business notifications from the tenant B phone.

    phone (Message487)  ──POST /whatsapp/inbound──▶  ERP  ◀──GET /whatsapp/notices──  the bot
                         `whatsapp` token                   `publish` token  ──▶ Telegram (the operator)
                                                    │
                                                    └── CRM card: GET /whatsapp/messages?person_id=

Why the ERP sits in the middle rather than the phone talking to Telegram: the
ERP is reachable from the phone through the Cloudflare tunnel and the bot is
not, and the phone then holds a token that can deliver and nothing else —
not the bot token, which could read and write as the bot. Revoking it is one
click in Settings → Integrations.

The inbound route speaks Message487's webhook contract exactly (schema
version 1, documented in the app's `docs/en/n8n-self-hosted.md`): a JSON event
with an `event_id` kept across retries, answered with
`{"status": "accepted", "event_id": <same>}`. Anything the app must NOT retry
(wrong app ticked, SMS switched on) is a 422, which the app shows in its
journal instead of retrying for a day.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    AuthContext,
    Permissions,
    assert_tenant_allowed,
    auth_context,
    current_user,
    user_permissions,
)
from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.person import Person
from app.models.tenant import Tenant
from app.models.user import User
from app.models.whatsapp_message import WHATSAPP_INBOUND_TYPES, WhatsAppMessage
from app.services import whatsapp_inbox

logger = logging.getLogger(__name__)

#: The phone and the bot. Both arrive on tokens capped at "view" on the module
#: axis, so this router is gated at view in router.py (the meetings pattern).
bot_router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])
#: The CRM card. Method-derived gate: linking needs Contacts "manage".
router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])

#: A busy guest sends a burst; a phone that reconnects after a dead zone sends
#: its whole queue at once. 60 a minute is far above both and still a lid on a
#: leaked token.
inbound_rate_limit = FixedWindowRateLimiter(max_requests=60, window_seconds=60)

#: How long a message may wait for the bot. Longer than a weekend with the box
#: down — a late "you missed this" is still worth having — and short enough
#: that switching the bot on after months does not flood the chat.
NOTICE_WINDOW = timedelta(hours=72)
#: The same text from the same sender within this window is one message seen
#: twice: WhatsApp re-posts the notification when the chat updates, and the
#: app's retry carries the SAME event_id, which the unique column catches.
DUPLICATE_WINDOW = timedelta(minutes=5)
#: Telegram's limit is 4096 characters, and the CRM card is not a novel.
BODY_MAX = 4000


# ── Schemas ──────────────────────────────────────────────────────────────────

class InboundImage(BaseModel):
    """Accepted so a photo message does not bounce, and then thrown away."""

    model_config = ConfigDict(extra="forbid")
    mime_type: str = Field(max_length=40)
    width: Optional[int] = None
    height: Optional[int] = None
    data_base64: str = Field(max_length=1_000_000)
    kind: str = Field(max_length=20)
    presentation: Optional[str] = Field(default=None, max_length=20)


class InboundIn(BaseModel):
    """Message487 schema version 1. Every documented field, nothing else."""

    model_config = ConfigDict(extra="forbid")
    schema_version: int = 1
    event_id: str = Field(min_length=1, max_length=64)
    device_id: Optional[str] = Field(default=None, max_length=80)
    device_code: Optional[str] = Field(default=None, max_length=80)
    message_type: Literal["notification", "test", "sms"]
    channel_id: Optional[str] = Field(default=None, max_length=200)
    occurred_at: datetime
    source: Optional[str] = Field(default=None, max_length=200)
    source_name: Optional[str] = Field(default=None, max_length=200)
    title: Optional[str] = Field(default=None, max_length=500)
    sender: Optional[str] = Field(default=None, max_length=200)
    text: Optional[str] = Field(default=None, max_length=20_000)
    images: Optional[list[InboundImage]] = Field(default=None, max_length=10)


class InboundOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["accepted"] = "accepted"
    event_id: str


class NoticeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str  # notification | test
    tenant_name: str
    sender_label: str
    sender_phone: Optional[str]
    body: str
    had_images: bool
    occurred_at: datetime
    person_id: Optional[int]
    person_name: Optional[str]
    match_type: Optional[str]
    link_path: Optional[str]


class NoticesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notices: list[NoticeOut]


class NoticeAckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(max_length=200)


class MessageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    #: `notification` (came in) or `reply` (our pasted answer).
    message_type: str
    #: For a reply: the message it answers. The card nests it there.
    reply_to_id: Optional[int]
    sender_label: str
    sender_phone: Optional[str]
    body: str
    had_images: bool
    occurred_at: datetime
    person_id: Optional[int]
    match_type: Optional[str]
    #: Who linked it; for a reply, who pasted it.
    linked_by_name: Optional[str]


#: A WhatsApp message is 65,536 characters at most; a pasted answer that long
#: is a paste gone wrong, not an answer.
REPLY_MAX_CHARS = 4_000


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: int
    #: Optional: our answer, pasted at the moment of linking (2026-10-25).
    reply: Optional[str] = Field(default=None, max_length=REPLY_MAX_CHARS)


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=REPLY_MAX_CHARS)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _person_name(person: Optional[Person]) -> Optional[str]:
    if person is None:
        return None
    return f"{person.first_name} {person.last_name}".strip()


async def _message_out(session: AsyncSession, row: WhatsAppMessage) -> MessageOut:
    linked_by = await session.get(User, row.linked_by_user_id) if row.linked_by_user_id else None
    return MessageOut(
        id=row.id,
        tenant_id=row.tenant_id,
        message_type=row.message_type,
        reply_to_id=row.reply_to_id,
        sender_label=row.sender_label,
        sender_phone=row.sender_phone,
        body=row.body,
        had_images=row.had_images,
        occurred_at=row.occurred_at,
        person_id=row.person_id,
        match_type=row.match_type,
        linked_by_name=linked_by.name if linked_by else None,
    )


async def _load_message(session: AsyncSession, message_id: int, perms: Permissions) -> WhatsAppMessage:
    row = await session.get(WhatsAppMessage, message_id)
    if row is None or row.message_type != "notification":
        raise HTTPException(404, "Message not found")
    assert_tenant_allowed(row.tenant_id, perms)
    return row


# ── The phone ────────────────────────────────────────────────────────────────

@bot_router.post("/inbound", response_model=InboundOut, dependencies=[Depends(inbound_rate_limit)])
async def receive_whatsapp(
    body: InboundIn,
    tenant: str = Query(min_length=1, max_length=64, description="Slug of the company whose phone this is"),
    ctx: AuthContext = Depends(auth_context),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """One notification from the phone. Idempotent on `event_id`."""
    # Only the phone's own credential, not any session that happens to be
    # allowed to POST: `api_token_id` on every row must name the phone.
    if ctx.api_token is None or ctx.api_token.scope != "whatsapp":
        raise HTTPException(403, "Only a WhatsApp forwarding token may deliver here.")

    company = (await session.exec(select(Tenant).where(Tenant.name == tenant))).first()
    if company is None or company.id not in perms.tenant_ids:
        raise HTTPException(404, "Unknown company")

    if body.message_type == "sms":
        raise HTTPException(422, "SMS forwarding is not accepted here. Switch the SMS source off in the app.")
    if body.message_type == "notification" and body.source != whatsapp_inbox.WHATSAPP_BUSINESS_PACKAGE:
        raise HTTPException(
            422,
            "Only WhatsApp Business notifications are accepted here. Untick every other app in the forwarder.",
        )

    accepted = InboundOut(event_id=body.event_id)
    if (await session.exec(select(WhatsAppMessage.id).where(WhatsAppMessage.event_id == body.event_id))).first():
        return accepted  # a retry after a lost acknowledgement

    occurred_at = _naive_utc(body.occurred_at)
    text = (body.text or "").strip()[:BODY_MAX]

    if body.message_type == "test":
        label = (body.device_code or "Forwarding app")[:200]
        phone, person_id, match_type = None, None, None
    else:
        title = body.title or ""
        if whatsapp_inbox.is_summary(title, body.source_name):
            logger.info("WhatsApp summary notification dropped (event %s)", body.event_id)
            return accepted
        label = whatsapp_inbox.clean_sender_label(title)[:200]
        phone = whatsapp_inbox.sender_phone_from_label(label)
        seen = (await session.exec(
            select(WhatsAppMessage.id).where(
                WhatsAppMessage.tenant_id == company.id,
                WhatsAppMessage.sender_label == label,
                WhatsAppMessage.body == text,
                WhatsAppMessage.occurred_at >= occurred_at - DUPLICATE_WINDOW,
                WhatsAppMessage.occurred_at <= occurred_at + DUPLICATE_WINDOW,
            )
        )).first()
        if seen:
            return accepted
        person_id, match_type = await whatsapp_inbox.match_person(session, company.id, label, phone)

    session.add(WhatsAppMessage(
        tenant_id=company.id,
        event_id=body.event_id,
        device_code=body.device_code,
        message_type=body.message_type,
        sender_label=label,
        sender_phone=phone,
        body=text,
        had_images=bool(body.images),
        occurred_at=occurred_at,
        api_token_id=ctx.api_token.id,
        person_id=person_id,
        match_type=match_type,
    ))
    try:
        await session.commit()
    except IntegrityError:
        # Two deliveries of the same event racing each other. The other one won.
        await session.rollback()
    return accepted


# ── the bot ──────────────────────────────────────────────────────────────────

@bot_router.get("/notices", response_model=NoticesOut)
async def whatsapp_notices(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Messages not yet on Telegram, oldest first. A GET; the ack is separate."""
    since = datetime.utcnow() - NOTICE_WINDOW
    rows = (await session.exec(
        select(WhatsAppMessage).where(
            WhatsAppMessage.notified_at == None,  # noqa: E711
            # A pasted reply is ours, not news from the phone. It is born
            # notified; this is the second lock on the same door.
            WhatsAppMessage.message_type.in_(WHATSAPP_INBOUND_TYPES),  # type: ignore[attr-defined]
            WhatsAppMessage.received_at >= since,
            WhatsAppMessage.tenant_id.in_(perms.tenant_ids or {-1}),  # type: ignore[attr-defined]
        ).order_by(WhatsAppMessage.occurred_at, WhatsAppMessage.id)
    )).all()
    notices = []
    for row in rows:
        company = await session.get(Tenant, row.tenant_id)
        person = await session.get(Person, row.person_id) if row.person_id else None
        notices.append(NoticeOut(
            id=row.id,
            kind=row.message_type,
            tenant_name=company.display_name if company else "",
            sender_label=row.sender_label,
            sender_phone=row.sender_phone,
            body=row.body,
            had_images=row.had_images,
            occurred_at=row.occurred_at,
            person_id=row.person_id,
            person_name=_person_name(person),
            match_type=row.match_type,
            link_path=f"/contacts/persons/{row.person_id}" if row.person_id else None,
        ))
    return NoticesOut(notices=notices)


@bot_router.post("/notices/ack")
async def ack_whatsapp_notices(
    body: NoticeAckIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What reached Telegram. Send first, ack second (the XE-1 order)."""
    if not body.ids:
        return {"acked": 0}
    rows = (await session.exec(
        select(WhatsAppMessage).where(
            WhatsAppMessage.id.in_(body.ids),  # type: ignore[union-attr]
            WhatsAppMessage.tenant_id.in_(perms.tenant_ids or {-1}),  # type: ignore[attr-defined]
            WhatsAppMessage.notified_at == None,  # noqa: E711
        )
    )).all()
    now = datetime.utcnow()
    for row in rows:
        row.notified_at = now
        session.add(row)
    await session.commit()
    return {"acked": len(rows)}


# ── The CRM card ─────────────────────────────────────────────────────────────

@router.get("/messages", response_model=list[MessageOut])
async def list_whatsapp_messages(
    person_id: Optional[int] = None,
    unassigned: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """A contact's messages (`person_id`), or the ones nobody is linked to yet."""
    if (person_id is None) == (not unassigned):
        raise HTTPException(400, "Pass either person_id or unassigned=true")
    query = select(WhatsAppMessage).where(
        WhatsAppMessage.message_type == "notification",
        WhatsAppMessage.tenant_id.in_(perms.tenant_ids or {-1}),  # type: ignore[attr-defined]
    )
    if person_id is not None:
        person = await session.get(Person, person_id)
        if person is None:
            raise HTTPException(404, "Person not found")
        assert_tenant_allowed(person.tenant_id, perms)
        query = query.where(WhatsAppMessage.person_id == person_id)
    else:
        query = query.where(WhatsAppMessage.person_id == None)  # noqa: E711
    rows = list((await session.exec(
        query.order_by(WhatsAppMessage.occurred_at.desc(), WhatsAppMessage.id.desc()).limit(limit)  # type: ignore[attr-defined]
    )).all())
    # A contact's card also carries our pasted answers, found through the
    # messages they answer — so they follow every link and unlink. The
    # unassigned list stays incoming-only: a reply is never "to be linked".
    if person_id is not None and rows:
        rows += (await session.exec(
            select(WhatsAppMessage).where(
                WhatsAppMessage.message_type == "reply",
                WhatsAppMessage.reply_to_id.in_([r.id for r in rows]),  # type: ignore[union-attr]
            ).order_by(WhatsAppMessage.occurred_at, WhatsAppMessage.id)
        )).all()
    return [await _message_out(session, row) for row in rows]


async def _add_reply(
    session: AsyncSession, parent: WhatsAppMessage, text: str, user: User
) -> WhatsAppMessage:
    """Our answer as a record on the card. Sends nothing, anywhere."""
    now = datetime.utcnow()
    reply = WhatsAppMessage(
        tenant_id=parent.tenant_id,
        event_id=f"reply-{uuid.uuid4().hex}",
        message_type="reply",
        reply_to_id=parent.id,
        sender_label=user.name or user.email,
        body=text.strip(),
        occurred_at=now,
        linked_by_user_id=user.id,
        # Born delivered: it must never surface in the Telegram outbox.
        notified_at=now,
    )
    session.add(reply)
    return reply


@router.put("/messages/{message_id}/link", response_model=MessageOut)
async def link_whatsapp_message(
    message_id: int,
    body: LinkIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Put a message on a contact's card by hand. Overrides an automatic link.

    `reply`, when given, is our answer pasted at the same moment: one action
    on the card for "this is who wrote, and this is what we said".
    """
    row = await _load_message(session, message_id, perms)
    person = await session.get(Person, body.person_id)
    if person is None:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(person.tenant_id, perms)
    row.person_id = person.id
    row.match_type = "manual"
    row.linked_by_user_id = user.id
    session.add(row)
    if body.reply and body.reply.strip():
        await _add_reply(session, row, body.reply, user)
    await session.commit()
    await session.refresh(row)
    return await _message_out(session, row)


@router.post("/messages/{message_id}/replies", response_model=MessageOut, status_code=201)
async def add_whatsapp_reply(
    message_id: int,
    body: ReplyIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Paste our answer under a message that is already on a contact's card."""
    parent = await _load_message(session, message_id, perms)
    if parent.person_id is None:
        raise HTTPException(409, "Link the message to a contact first; the answer goes on that card.")
    reply = await _add_reply(session, parent, body.body, user)
    await session.commit()
    await session.refresh(reply)
    return await _message_out(session, reply)


@router.delete("/replies/{reply_id}", status_code=204)
async def delete_whatsapp_reply(
    reply_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Remove a pasted answer (a typo, the wrong text). Incoming messages
    cannot be deleted here: they are what the phone received."""
    row = await session.get(WhatsAppMessage, reply_id)
    if row is None or row.message_type != "reply":
        raise HTTPException(404, "Reply not found")
    assert_tenant_allowed(row.tenant_id, perms)
    await session.delete(row)
    await session.commit()


@router.delete("/messages/{message_id}/link", response_model=MessageOut)
async def unlink_whatsapp_message(
    message_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Take a message off a card (a wrong automatic link). It stays unassigned."""
    row = await _load_message(session, message_id, perms)
    row.person_id = None
    row.match_type = None
    row.linked_by_user_id = None
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _message_out(session, row)
