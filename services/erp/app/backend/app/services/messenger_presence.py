"""What the instance's messenger bot last said about itself (BOT-1a, D198).

The bot container calls `POST /messenger/heartbeat` every 30 seconds. That call
is how it learns whether the `messenger` channel is armed, and it is the only
way the ERP learns anything about the bot: the Telegram token lives in the
bot's environment, never in this backend's (blueprint E90, "the messenger
token only in the instance's .env", read for the bot container alone).

Kept in memory on purpose. The backend runs one worker, the bot reports again
within 30 seconds of a backend restart, and a table that is rewritten twice a
minute would be noise in every backup and every change log for a fact that is
stale the moment it is written. A restart therefore shows "not seen yet" for up
to half a minute, which is the truth.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

#: A heartbeat older than this counts as "the bot is not running".
STALE_SECONDS = 120


@dataclass
class Presence:
    seen_at: datetime
    messenger: str
    token_present: bool
    #: True only while the bot holds a live connection to the messenger, which
    #: it may only open when the channel is armed.
    connected: bool
    username: str = ""
    last_error: str = ""


_last: Optional[Presence] = None


def record(p: Presence) -> None:
    global _last
    _last = p


def last() -> Optional[Presence]:
    return _last


def reset() -> None:
    global _last
    _last = None


def age_seconds(now: Optional[datetime] = None) -> Optional[float]:
    if _last is None:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - _last.seen_at).total_seconds()


def fresh(now: Optional[datetime] = None) -> bool:
    age = age_seconds(now)
    return age is not None and age <= STALE_SECONDS
