"""The notification centre (Session 23-A).

**Not gated on a module, deliberately.** Every other business router names one
module in `router.py`; this one names none, and that is not an oversight. The
bell sits in the app header of every screen, so an account with zero modules —
an employee login whose whole world is `/me` (D47) — still loads it. Gating the
router would make the header error for exactly the people who have the least
reason to see an error.

Nothing leaks by doing so, because the gate moved one level in: `build_feed`
checks `perms.has(<backing module>)` per source and returns `available=False`
with no items for the ones the caller may not open. That is the same shape as
the the bot bridge (Session 20, D118) and for the same reason — "you may not see
this" and "there is nothing here" must arrive as different answers.

The settings endpoints are self-service on the caller's own account, like
`PATCH /users/me/appearance`. There is no admin path to another user's
notification preferences, and there should not be: it is the same class of
setting as `theme`, which Session 14-D already decided belongs to the person.
"""
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, field_validator
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import current_user, user_permissions
from app.core.database import get_session
from app.core.permissions import Permissions
from app.core.timezone import business_now
from app.models.user import User
from app.services.notifications_feed import (
    DIGEST_CHOICES,
    SOURCES,
    build_feed,
    capped,
    enabled_sources,
    source_allowed,
    source_offered,
    unread_count,
)

#: "07:30", "7:05" is refused: the bot compares strings of one shape.
REMINDER_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    source: str
    title: str
    detail: Optional[str]
    url: str
    since: datetime
    severity: str
    tenant_id: Optional[int]
    tenant_name: Optional[str]
    #: Newer than the reader's last visit. Computed here rather than in the
    #: frontend so "unread" means one thing on the badge and in the list.
    unread: bool


class SourceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    module: str
    available: bool
    items: list[NotificationOut]
    #: How many this source actually has. Larger than `len(items)` when the
    #: display cap kicked in — the panel says so rather than truncating in
    #: silence, which would read as "that is all there is".
    total: int


class FeedOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generated_at: datetime
    unread: int
    seen_at: Optional[datetime]
    sources: list[SourceOut]


class SourceChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    module: str
    #: Whether this account may open the module behind the source at all. The
    #: settings screen shows it disabled rather than hiding it, so a user can
    #: see that Rentals notifications exist and ask for the module.
    allowed: bool
    enabled: bool


class SettingsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[SourceChoice]
    digest: str
    digest_choices: list[str]
    #: BOT-1b (blueprint E101): when the messenger bot sends the morning list,
    #: "HH:MM" in the installation's time zone, or "off".
    messenger_reminder: str = "07:30"


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The full list of wanted source keys. An empty list is legitimate — it
    #: means "no bell, thank you" — which is why this is not Optional and why
    #: NULL in the column can keep meaning "never chosen, show everything".
    sources: list[str]
    digest: str
    #: Optional so a client that does not know it yet keeps the stored value.
    messenger_reminder: Optional[str] = None

    @field_validator("sources")
    @classmethod
    def known_sources(cls, value: list[str]) -> list[str]:
        unknown = [key for key in value if key not in SOURCES]
        if unknown:
            raise ValueError(f"unknown notification source(s): {', '.join(unknown)}")
        # De-duplicate while keeping registry order, so the stored list is
        # canonical and two clients cannot write the same choice two ways.
        return [key for key in SOURCES if key in set(value)]

    @field_validator("digest")
    @classmethod
    def known_digest(cls, value: str) -> str:
        if value not in DIGEST_CHOICES:
            raise ValueError(f"digest must be one of: {', '.join(DIGEST_CHOICES)}")
        return value

    @field_validator("messenger_reminder")
    @classmethod
    def known_reminder(cls, value: Optional[str]) -> Optional[str]:
        if value is None or value == "off":
            return value
        if not REMINDER_TIME.fullmatch(value):
            raise ValueError("messenger_reminder must be HH:MM (00:00 to 23:59) or off")
        return value


@router.get("", response_model=FeedOut)
async def get_feed(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Everything the bell shows, derived fresh on every read."""
    feeds = await build_feed(session, user, perms)
    seen_at = user.notifications_seen_at
    # Count BEFORE capping, show AFTER: a badge that only counted what fits on
    # screen would go quiet while items were still piling up behind the cap.
    unread = unread_count(feeds, seen_at)
    return FeedOut(
        generated_at=business_now(),
        unread=unread,
        seen_at=seen_at,
        sources=[
            SourceOut(
                key=feed.key,
                label=feed.label,
                module=feed.module,
                available=feed.available,
                total=feed.total,
                items=[
                    NotificationOut(
                        key=item.key,
                        source=item.source,
                        title=item.title,
                        detail=item.detail,
                        url=item.url,
                        since=item.since,
                        severity=item.severity,
                        tenant_id=item.tenant_id,
                        tenant_name=item.tenant_name,
                        unread=seen_at is None or item.since > seen_at,
                    )
                    for item in feed.items
                ],
            )
            for feed in capped(feeds)
        ],
    )


@router.post("/seen", response_model=FeedOut)
async def mark_seen(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Stamp "I have looked", then answer with the feed the caller now has.

    Returning the fresh feed rather than 204 is what keeps the badge honest
    without a second round trip: the client gets `unread: 0` and the same items,
    each already flagged read.

    `utcnow()` and not business time: this value is COMPARED against stored
    timestamps and derived `since` values, all of which are naive UTC. Stamping
    it in SAST would put the marker two hours in the future and silently swallow
    every notification raised in those two hours.
    """
    user.notifications_seen_at = datetime.utcnow()
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return await get_feed(user=user, perms=perms, session=session)


@router.get("/settings", response_model=SettingsOut)
async def get_settings(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    wanted = set(enabled_sources(user))
    return SettingsOut(
        sources=[
            SourceChoice(
                key=key,
                label=label,
                module=module,
                allowed=source_allowed(key, user, perms),
                enabled=key in wanted,
            )
            for key, (label, module) in SOURCES.items()
            if source_offered(key, user)
        ],
        digest=user.notification_digest,
        digest_choices=list(DIGEST_CHOICES),
        messenger_reminder=user.messenger_reminder,
    )


@router.put("/settings", response_model=SettingsOut)
async def put_settings(
    payload: SettingsUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Store the caller's own choice.

    A source the caller may not open is accepted and stored rather than
    rejected: rights change, and a stored preference that survives losing and
    regaining a module is kinder than one that had to be silently dropped. The
    feed filters on rights at READ time anyway, which is the only place it can
    be enforced correctly.
    """
    if user.id is None:  # pragma: no cover - defensive
        raise HTTPException(status_code=400, detail="No account")
    # Switching the digest ON stamps "this week is dealt with", so the first one
    # arrives on the NEXT Monday rather than within the hour. Without it, a
    # Wednesday opt-in would be immediately owed this week's digest — the job
    # catches up on purpose (the box sleeps through the small hours), and
    # catching up on a week the subscriber was not subscribed for is the one
    # case where that is wrong.
    if payload.digest != "off" and user.notification_digest == "off":
        user.notification_digest_last_sent_at = datetime.utcnow()
    # Inverted ONCE, here, against the registry as it stands right now (FB9-1).
    # The payload is the complete set of checked boxes the screen just showed,
    # so "everything else" is a well-defined answer at this instant — and it is
    # the only instant at which it is well defined, which is why the inversion
    # happens on the way IN rather than on the way out.
    #
    # A key the caller sent that is not in `SOURCES` cannot end up in the
    # off-set, and that is the right direction: an unknown key is dropped from
    # "on", never promoted to "off".
    #
    # Only over the sources this account was SHOWN (UPD-1): an admin-only source
    # is absent from a non-admin's screen, so it is absent from their payload
    # too, and inverting over all of SOURCES would store it as "off". Promoted to
    # admin later, they would then find it silently muted — the FB9-1 trap again.
    user.notification_sources_off = [
        key for key in SOURCES
        if source_offered(key, user) and key not in set(payload.sources)
    ]
    user.notification_digest = payload.digest
    if payload.messenger_reminder is not None:
        user.messenger_reminder = payload.messenger_reminder
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return await get_settings(user=user, perms=perms)
