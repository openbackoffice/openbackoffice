"""The loop: ask the ERP whether the bot may speak, then speak or stay silent.

Unarmed means silent, completely: no connection to the messenger at all, not
even to learn the bot's own name. A restored snapshot carries the messenger
token in its .env; a copy that polled would answer real people from old data
and take their messages away from the real bot. Every channel of a restored or
new instance starts unarmed, so this is the state a copy wakes up in.

If the ERP cannot be asked, the answer is "not armed" too.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from bot import telegram
from bot.core import DEFAULT_REMINDER, Core, Outgoing
from bot.erp import Erp, ErpError, Forbidden, Unauthorized, Unreachable
from bot.store import Store

log = logging.getLogger("bot")

HEARTBEAT_SECONDS = 30
#: After the messenger refused the token (401) or another program polls it
#: (409): the next attempt only after this long. A new token from
#: `install.sh bot token` recreates the container and so starts at once.
REFUSED_RETRY_SECONDS = 600
#: A typed message older than this when the bot gets it is dropped unanswered:
#: the messenger keeps messages while the bot is off or unarmed, and an answer
#: from now to a question from then misleads (run-through 2026-11-23). Button
#: taps carry no time of their own and are always answered.
STALE_SECONDS = 600
#: While a free question is open, the long poll is this short, so the status
#: message follows the ERP's steps (BOT-1b).
ASK_POLL_SECONDS = 4


@dataclass
class State:
    armed: bool = False
    connected: bool = False
    username: str = ""
    last_error: str = ""
    tz: Optional[ZoneInfo] = None
    last_heartbeat: float = -1e9
    retry_at: float = -1e9


class Runner:
    def __init__(self, erp: Erp, store: Store, tg: Optional[telegram.Telegram],
                 reminder_at: tuple[int, int] = DEFAULT_REMINDER,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[Optional[ZoneInfo]], datetime] = lambda tz: datetime.now(tz),
                 wall: Callable[[], float] = time.time):
        self.wall = wall
        self.erp = erp
        self.store = store
        self.tg = tg
        self.reminder_at = reminder_at
        self.clock = clock
        self.sleep = sleep
        self.now = now
        self.state = State()
        self.core = Core(erp, store, telegram.MESSENGER, clock=clock,
                         today=lambda: self.now(self.state.tz).date())
        # BOT-1c: a voice message is fetched from the messenger only when a
        # linked account sent one; the core never sees the messenger's URL.
        self.core.fetch_voice = getattr(tg, "download", None)

    def heartbeat(self) -> None:
        s = self.state
        try:
            out = self.erp.heartbeat(messenger=telegram.MESSENGER, token_present=self.tg is not None,
                                     connected=s.connected, username=s.username, last_error=s.last_error)
            s.armed = bool(out.get("armed"))
            try:
                s.tz = ZoneInfo(out.get("timezone") or "UTC")
            except (KeyError, ValueError):
                s.tz = None
        except (Unreachable, ErpError, Unauthorized, Forbidden) as exc:
            if s.armed:
                log.warning("ERP not reachable (%s): staying silent until it answers", type(exc).__name__)
            s.armed = False
        s.last_heartbeat = self.clock()

    def tick(self) -> None:
        """One round. Long-polls up to 25 s while armed, sleeps otherwise."""
        s = self.state
        if self.clock() - s.last_heartbeat >= HEARTBEAT_SECONDS or not s.armed:
            self.heartbeat()
        if not s.armed or self.tg is None:
            if s.connected:
                log.log(logging.INFO, "not armed: messenger connection closed")
            s.connected = False
            self.sleep(HEARTBEAT_SECONDS)
            return
        if self.clock() < s.retry_at:
            self.sleep(HEARTBEAT_SECONDS)
            return
        try:
            if not s.connected:
                s.username = self.tg.get_me()
                s.connected, s.last_error = True, ""
                log.log(logging.INFO, "armed: connected to the messenger")
                self.heartbeat()  # tell the ERP the name now, so pairing links work at once
            self._reminders()
            offset = int(self.store.meta_get("telegram_offset", "0") or 0)
            wait = ASK_POLL_SECONDS if self.core.has_pending() else 25
            for update in self.tg.get_updates(offset, timeout=wait):
                self.store.meta_set("telegram_offset", str(int(update["update_id"]) + 1))
                incoming, callback_id = telegram.parse(update)
                if callback_id:
                    self.tg.answer_button(callback_id)
                if incoming is None:
                    continue
                if incoming.sent_at and self.wall() - incoming.sent_at > STALE_SECONDS:
                    log.log(logging.INFO, "dropped a message older than %d minutes", STALE_SECONDS // 60)
                    continue
                for out in self.core.handle(incoming):
                    self._send(out)
            if self.core.has_pending():
                for out in self.core.poll_asks():
                    self._send(out)
        except telegram.TelegramError as exc:
            s.connected, s.last_error = False, str(exc)
            log.warning("messenger: %s", exc)
            if exc.status in (401, 409):
                # A refused token does not become right by asking again, and a
                # second poller does not go away by itself: wait long, keep the
                # heartbeat (so disarming and the profile page still work).
                s.retry_at = self.clock() + REFUSED_RETRY_SECONDS
            self.sleep(HEARTBEAT_SECONDS)

    def _send(self, out: Outgoing) -> None:
        message_id = self.tg.send(out)  # type: ignore[union-attr]
        if out.track:
            self.core.track(out.track, message_id or "")

    def _reminders(self) -> None:
        for out in self.core.reminders(self.now(self.state.tz), self.reminder_at):
            self._send(out)
