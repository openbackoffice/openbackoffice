"""The bot's core: messenger-neutral. An adapter turns its messenger's updates
into `Incoming` and sends what comes back as `Outgoing`.

Rules this file keeps:
  - **As the user, never more.** Every read goes out with the token of the
    account that asked. A module the user does not hold gets a refusal, both
    when the menu already knows it and when the ERP says 403.
  - **Delivering is code.** A button or a command runs one capability
    (capabilities.py). A free question goes to the ERP (`POST /bot/ask`,
    BOT-1b), which plans, reads with the same token and answers; the bot
    shows its steps and the answer and calls no model itself.
  - **Nothing is written without a tap.** Besides asking that question, the
    token's writes are a voice draft's (BOT-1c, ERP D200): the bot uploads a
    voice message, the ERP transcribes and drafts it, and only a tap on
    *Save* under the draft card saves it. The bot sends the tap with the
    chat, account and message it came from and the draft's nonce; the ERP
    checks all four. No text travels with the tap: what is saved is the
    draft the ERP stored, so the bot cannot change it.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Optional

from bot import capabilities as caps
from bot.erp import Erp, ErpError, Forbidden, Unauthorized, Unreachable
from bot.store import Binding, Store

log = logging.getLogger("bot")

MODULE_TTL = 300  # seconds a user's module list is reused before asking again
#: The morning round is made up until this time (site time), not later; for a
#: time the user set at or after 11:00, for one hour after it.
REMINDER_CATCH_UP_UNTIL = (12, 0)
#: When the ERP names no time (an ERP from before the per-user setting, E101).
DEFAULT_REMINDER = (7, 30)
#: An ask the ERP has not finished after this long is given up on here.
ASK_GIVE_UP_SECONDS = 30 * 60

NOT_LINKED = (
    "This bot answers people who use the ERP of this installation. To link your "
    "account, open the ERP, go to Settings, Profile, Messenger, and tap Connect Telegram."
)
UNLINKED_NOW = (
    "This account is no longer linked to the ERP, so I cannot answer. You can link it "
    "again in the ERP: Settings, Profile, Messenger."
)
ERP_DOWN = "The ERP did not answer just now. Please try again in a moment."
HELP_TAIL = ("You can also just ask in your own words. /unlink removes the link to your ERP account. "
             "I show what you can see in the ERP and change nothing on my own.")
#: Said in the help only to an account that holds Contacts.
HELP_VOICE = ("After a meeting, send me a voice message or type what happened: I draft a CRM entry with "
              "its next steps, and nothing is saved until you tap Save. A question ends with \"?\".")
#: BOT-1c: the prefix of a draft card's buttons, "dr:<id>:<s0|s1|s2|d|q>:<nonce>"
#: (q: discard the draft and ask what was heard as a question).
DRAFT_BUTTON = "dr:"
#: A typed message sent to the ERP as a draft (second run-through); the ERP's cap.
TEXT_DRAFT_CHARS = 4000
ASKED_INSTEAD = "– Asked as a question instead. Nothing was saved."
MAX_VOICE_SECONDS = 15 * 60
NO_CONTACTS = "Your ERP account has no access to Contacts, so I cannot make a CRM entry from a voice message."
NO_DRAFTS_HERE = "The ERP of this installation does not make CRM entries from voice messages yet."
DRAFT_BUSY = "I am still working on your last voice message."
VOICE_TOO_LONG = "That voice message is longer than 15 minutes. Please send a shorter one."
VOICE_UNREADABLE = "I could not fetch that voice message. Please send it again."
DRAFT_LOST = "I lost track of that voice message. Please send it again."
BAD_BUTTON = "That button does not belong to a draft I know, so nothing was saved."
DRAFT_CLOSED = "That draft is closed, so nothing more was saved."
NOT_UNDERSTOOD = "The ERP of this installation does not answer free questions yet; the buttons below work."
BUSY = "I am still working on your last question."
QUEUED = "Got it. I will look at that as soon as the question before it is answered."
QUEUE_FULL = "I already have a few questions waiting. Please ask again once they are answered."
ASK_LOST = "I lost track of that question. Please ask again."
WELCOME = "You're welcome."
HELLO = "Hello. Ask me in your own words, or tap a button."
#: Questions held while one is answered, per account (run-through 2026-11-25:
#: everything typed meanwhile got "still working" and was lost).
MAX_QUEUED = 3

#: Small talk answered at once, without the ERP and without a model (run-through
#: 2026-11-25: "Danke" took two minutes and came back as "I have received your
#: answer"). Matched on the whole message, so "thanks, and what is due?" is a
#: question. Several languages, because people thank in their own.
_THANKS = {"danke", "danke schön", "danke schon", "dankeschön", "danke dir", "vielen dank", "merci",
           "merci vielmal", "thanks", "thank you", "thx", "ty", "cheers", "ok danke", "okay danke",
           "super danke", "perfekt danke", "gracias", "dankie", "baie dankie", "ok, danke", "ok thanks"}
_HELLO = {"hallo", "hi", "hey", "hello", "moin", "servus", "grüezi", "gruezi", "sali", "hoi",
          "guten morgen", "guten tag", "good morning", "good afternoon", "howzit"}


def small_talk(text: str) -> str:
    """WELCOME or HELLO for a message that is only a thank-you or a greeting, else ""."""
    t = " ".join(text.lower().replace("!", " ").replace(".", " ").replace("🙏", " ").replace("👍", " ").split())
    if t in _THANKS:
        return WELCOME
    if t in _HELLO:
        return HELLO
    return ""


@dataclass
class Incoming:
    messenger: str
    account_id: str
    chat_id: str
    text: str = ""
    #: The data of a tapped button; empty for a typed message.
    button: str = ""
    display: str = ""
    private: bool = True
    #: When the messenger received it (unix seconds); 0 when unknown.
    sent_at: float = 0.0
    #: BOT-1c: the messenger's reference of a voice message (fetched through
    #: `Core.fetch_voice`), its length and type. Empty for anything else.
    voice: str = ""
    voice_seconds: int = 0
    voice_type: str = ""
    #: The messenger's id of this message, or for a tapped button, of the
    #: message the button sits on (a draft card's buttons are bound to it).
    message_id: str = ""


@dataclass
class Outgoing:
    chat_id: str
    text: str
    #: Rows of (label, button data).
    buttons: list[list[tuple[str, str]]] = field(default_factory=list)
    #: Replace the text of this earlier message instead of sending a new one.
    edit_id: str = ""
    #: Hand the new message's id back to the core (`Core.track`) under this key.
    track: str = ""
    #: With `edit_id`: take the buttons off that message (a decided draft card).
    drop_buttons: bool = False


@dataclass
class Pending:
    """A question the ERP is working on, and the status message showing it."""
    ask_id: int
    chat_id: str
    started: float
    message_id: str = ""
    shown: str = ""


class Core:
    def __init__(self, erp: Erp, store: Store, messenger: str, clock=time.monotonic, today=date.today):
        self.erp = erp
        self.store = store
        self.messenger = messenger
        self.clock = clock
        #: The site's date, not the container's: the runner sets it from the ERP's zone.
        self.today = today
        self._seen_users: dict[str, tuple[float, dict]] = {}
        self._awaiting: dict[str, str] = {}
        self._asks: dict[str, Pending] = {}
        self._queued: dict[str, list[tuple[str, str]]] = {}
        #: BOT-1c: voice drafts the ERP is working on, by account.
        self._drafts: dict[str, Pending] = {}
        #: The text of each card sent, so a decision can keep it above the result.
        self._card_text: dict[int, str] = {}
        #: What each card's draft was made from, for its "Ask as a question" button.
        self._card_heard: dict[int, str] = {}
        #: Fetches a voice message's bytes by its reference; the adapter sets it.
        self.fetch_voice: Optional[Callable[[str], bytes]] = None

    # ── the user, as the ERP sees them ──
    def _whoami(self, b: Binding, fresh: bool = False) -> dict:
        hit = self._seen_users.get(b.account_id)
        if hit and not fresh and self.clock() - hit[0] < MODULE_TTL:
            return hit[1]
        me = self.erp.get(b.token, "/api/v1/auth/me")
        self._seen_users[b.account_id] = (self.clock(), me)
        return me

    def modules(self, b: Binding, fresh: bool = False) -> dict:
        return dict(self._whoami(b, fresh).get("modules") or {})

    def reminder_time(self, b: Binding, default: tuple[int, int] = DEFAULT_REMINDER) -> Optional[tuple[int, int]]:
        """The user's morning-list time from the ERP, None for "off",
        `default` when the ERP names none or something unreadable."""
        value = self._whoami(b).get("messenger_reminder")
        if value == "off":
            return None
        try:
            h, m = str(value).split(":")
            if 0 <= int(h) < 24 and 0 <= int(m) < 60:
                return (int(h), int(m))
        except ValueError:
            pass
        return default

    @staticmethod
    def _buttons(mods: dict) -> list[list[tuple[str, str]]]:
        row: list[tuple[str, str]] = []
        rows: list[list[tuple[str, str]]] = []
        for c in caps.CAPABILITIES:
            if c.module in mods:
                row.append((c.label, f"cap:{c.key}"))
                if len(row) == 2:
                    rows.append(row)
                    row = []
        if row:
            rows.append(row)
        return rows

    @staticmethod
    def _help(mods: dict) -> str:
        """Only the commands this account can use: a command for a module it
        does not hold would only earn a refusal (run-through 2026-11-23)."""
        cmds = [f"/{c.command}" + (" NAME" if c.needs_query else "")
                for c in caps.CAPABILITIES if c.module in mods]
        lead = f"Tap a button, or send a command: {' '.join(cmds)}. " if cmds else ""
        return lead + HELP_TAIL + (f" {HELP_VOICE}" if "contacts" in mods else "")

    def _menu(self, b: Binding, chat_id: str, text: str, with_help: bool = False) -> Outgoing:
        mods = self.modules(b)
        rows = self._buttons(mods)
        if with_help:
            text = f"{text} {self._help(mods)}".strip()
        if not rows:
            return Outgoing(chat_id, text + "\n\nYour ERP account holds no module I can show.")
        return Outgoing(chat_id, text, rows)

    def _answer(self, b: Binding, chat_id: str, text: str) -> Outgoing:
        """An answer with the menu under it, so the next question is one tap
        away instead of a scroll up (run-through 2026-11-23)."""
        return Outgoing(chat_id, text, self._buttons(self.modules(b)))

    def _forget(self, b: Binding) -> None:
        self.store.drop(b.messenger, b.account_id)
        self._seen_users.pop(b.account_id, None)
        self._asks.pop(b.account_id, None)
        self._queued.pop(b.account_id, None)
        self._awaiting.pop(b.account_id, None)
        self._drafts.pop(b.account_id, None)

    # ── messages ──
    def handle(self, m: Incoming) -> list[Outgoing]:
        if not m.private:
            return []  # groups and channels: never answer, never leak an answer to others
        text = m.text.strip()
        if text.startswith("/start ") and len(text) > 7:
            return [self._pair(m, text[7:].strip())]
        b = self.store.get(self.messenger, m.account_id)
        if b is None:
            return [Outgoing(m.chat_id, NOT_LINKED)]
        try:
            out = self._linked(m, b, text)
            return out if isinstance(out, list) else [out]
        except Unauthorized:
            self._forget(b)
            return [Outgoing(m.chat_id, UNLINKED_NOW)]
        except (Unreachable, ErpError) as exc:
            log.warning("ERP call failed: %s", type(exc).__name__)
            return [Outgoing(m.chat_id, ERP_DOWN)]

    def _pair(self, m: Incoming, code: str) -> Outgoing:
        try:
            out = self.erp.pair(messenger=self.messenger, code=code, account_id=m.account_id,
                                chat_id=m.chat_id, display=m.display)
        except ErpError as exc:
            return Outgoing(m.chat_id, exc.detail or "The ERP refused the link.")
        except (Unreachable, Unauthorized, Forbidden):
            return Outgoing(m.chat_id, ERP_DOWN)
        b = Binding(self.messenger, m.account_id, m.chat_id, out["token"], out.get("user_name", ""))
        self.store.put(b)
        self._seen_users.pop(m.account_id, None)
        try:
            return self._menu(b, m.chat_id, f"Linked to the ERP account of {b.user_name}.", with_help=True)
        except (Unreachable, ErpError, Unauthorized):
            return Outgoing(m.chat_id, f"Linked to the ERP account of {b.user_name}.")

    def _linked(self, m: Incoming, b: Binding, text: str) -> "Outgoing | list[Outgoing]":
        if m.voice:
            self._awaiting.pop(b.account_id, None)
            return self._voice(b, m)
        if m.button.startswith(DRAFT_BUTTON):
            return self._decide(b, m)
        if m.button.startswith("cap:"):
            self._awaiting.pop(b.account_id, None)
            cap = caps.BY_KEY.get(m.button[4:])
            if cap is None:
                return self._menu(b, m.chat_id, NOT_UNDERSTOOD)
            return self._run(b, m.chat_id, cap, "")
        if text.startswith("/"):
            self._awaiting.pop(b.account_id, None)
            cmd, _, arg = text[1:].partition(" ")
            cmd = cmd.split("@", 1)[0].lower()
            if cmd in ("start", "menu", "help"):
                return self._menu(b, m.chat_id, "", with_help=True)
            if cmd == "unlink":
                try:
                    self.erp.unpair(messenger=self.messenger, account_id=b.account_id)
                except (Unreachable, ErpError):
                    return Outgoing(m.chat_id, ERP_DOWN)
                self._forget(b)
                return Outgoing(m.chat_id, "Unlinked. I no longer answer for your ERP account.")
            cap = caps.BY_COMMAND.get(cmd)
            if cap is None:
                return self._menu(b, m.chat_id, NOT_UNDERSTOOD)
            return self._run(b, m.chat_id, cap, arg.strip())
        chat = small_talk(text)
        if chat:
            self._awaiting.pop(b.account_id, None)
            return self._safe_answer(b, m.chat_id, chat)
        if self._awaiting.get(b.account_id) == "find" and text:
            self._awaiting.pop(b.account_id, None)
            return self._run(b, m.chat_id, caps.BY_KEY["find"], text)
        if text:
            if self._draftable(b, text):
                return self._typed(b, m.chat_id, text)
            return self._ask(b, m.chat_id, text)
        return self._menu(b, m.chat_id, NOT_UNDERSTOOD)

    def _draftable(self, b: Binding, text: str) -> bool:
        """A typed message goes to the ERP as a draft unless it is a question by
        its "?", the account lacks Contacts, or a draft is already running (a
        question typed meanwhile is still answered)."""
        return (not text.rstrip().endswith("?") and "contacts" in self.modules(b)
                and b.account_id not in self._drafts)

    def _typed(self, b: Binding, chat_id: str, text: str) -> Outgoing:
        """Second run-through: a meeting note typed into the chat was asked as a
        question and read leave days. Typed text is drafted like a voice
        message; the ERP answers `question` when it is one, and `poll_drafts`
        then asks it. An ERP that takes no typed drafts (before v1.9.2), an
        account that may only view Contacts, or a busy draft: asked as before."""
        try:
            out = self.erp.post_form(b.token, "/api/v1/bot/drafts", {"text": text[:TEXT_DRAFT_CHARS]})
        except Forbidden:
            return self._ask(b, chat_id, text)
        except ErpError as exc:
            if exc.status in (400, 404, 405, 409, 422):
                return self._ask(b, chat_id, text)
            raise
        status = draft_status_text(out)
        self._drafts[b.account_id] = Pending(int(out["id"]), chat_id, self.clock(), shown=status)
        return Outgoing(chat_id, status, track=f"draft:{b.account_id}")

    def _refusal(self, cap: caps.Capability) -> str:
        module = caps.MODULE_LABEL.get(cap.module, cap.module)
        return f"Your ERP account has no access to {module}, so I cannot show {cap.label.lower()}."

    def _run(self, b: Binding, chat_id: str, cap: caps.Capability, query: str) -> Outgoing:
        if cap.module not in self.modules(b):
            return self._answer(b, chat_id, self._refusal(cap))
        if cap.needs_query and not query:
            self._awaiting[b.account_id] = cap.key
            return Outgoing(chat_id, "Send me a name, or part of one.")
        try:
            day = self.today()
            data = self.erp.get(b.token, cap.path(day, query))
            if cap.key == "find" and isinstance(data, list) and len(data) == 1 and "id" in data[0]:
                return self._answer(b, chat_id, self._person(b, data[0], day))
            return self._answer(b, chat_id, cap.render(data, day))
        except (Forbidden, caps.NotAvailable):
            self._seen_users.pop(b.account_id, None)
            return self._answer(b, chat_id, self._refusal(cap))

    def _person(self, b: Binding, row: dict, day: date) -> str:
        """One match: the card in full. CRM entries need Contacts (held, or the
        search would have been refused), invoices need Finance; a refusal there
        leaves that part out instead of refusing the contact."""
        entries: list[dict] = []
        invoices: list[dict] = []
        try:
            entries = (self.erp.get(b.token, f"/api/v1/persons/{int(row['id'])}/history") or {}).get("entries") or []
        except (Forbidden, ErpError):
            pass
        if "finance" in self.modules(b):
            try:
                invoices = self.erp.get(b.token, f"/api/v1/persons/{int(row['id'])}/invoices") or []
            except (Forbidden, ErpError):
                pass
        return caps.render_person(row, entries, invoices, day)

    # ── free questions (BOT-1b) ──
    def _ask(self, b: Binding, chat_id: str, question: str) -> Outgoing:
        """Hand a free question to the ERP; the answer comes from `poll_asks`.
        While one is being answered, the next ones wait here, in order."""
        if b.account_id in self._asks:
            return self._enqueue(b, chat_id, question)
        try:
            out = self.erp.post(b.token, "/api/v1/bot/ask", {"question": question[:1000]})
        except Forbidden:
            return self._menu(b, chat_id, NOT_UNDERSTOOD)  # a token scope from before free questions
        except ErpError as exc:
            if exc.status == 409:  # one from before a restart of the bot is still running
                return Outgoing(chat_id, BUSY)
            if exc.status in (404, 405):
                return self._menu(b, chat_id, NOT_UNDERSTOOD)  # an ERP from before BOT-1b
            raise
        text = status_text(out)
        self._asks[b.account_id] = Pending(int(out["id"]), chat_id, self.clock(), shown=text)
        return Outgoing(chat_id, text, track=f"ask:{b.account_id}")

    def _enqueue(self, b: Binding, chat_id: str, question: str) -> Outgoing:
        waiting = self._queued.setdefault(b.account_id, [])
        if len(waiting) >= MAX_QUEUED:
            return Outgoing(chat_id, QUEUE_FULL)
        waiting.append((chat_id, question))
        return Outgoing(chat_id, QUEUED)

    def _next(self, b: Binding, out: list[Outgoing]) -> None:
        """After a question is answered: start the next one that waited."""
        waiting = self._queued.get(b.account_id) or []
        while waiting and b.account_id not in self._asks:
            chat_id, question = waiting.pop(0)
            try:
                out.append(self._ask(b, chat_id, question))
            except (Unreachable, ErpError, Unauthorized, Forbidden):
                out.append(Outgoing(chat_id, ERP_DOWN))
        if not waiting:
            self._queued.pop(b.account_id, None)

    def track(self, key: str, message_id: str) -> None:
        """The messenger's id of a message the core asked to track."""
        if key.startswith("ask:") and key[4:] in self._asks:
            self._asks[key[4:]].message_id = message_id
        elif key.startswith("draft:") and key[6:] in self._drafts:
            self._drafts[key[6:]].message_id = message_id
        elif key.startswith("card:"):
            self._card_shown(key, message_id)

    def has_pending(self) -> bool:
        return bool(self._asks or self._drafts)

    def poll_asks(self) -> list[Outgoing]:
        """One look at every open question: a changed status is edited into
        the status message; a finished question gets its answer as a new
        message with the menu under it."""
        out: list[Outgoing] = []
        for account, p in list(self._asks.items()):
            b = self.store.get(self.messenger, account)
            if b is None:
                self._asks.pop(account, None)
                continue
            try:
                ask = self.erp.get(b.token, f"/api/v1/bot/ask/{p.ask_id}")
            except Unauthorized:
                self._forget(b)
                out.append(Outgoing(p.chat_id, UNLINKED_NOW))
                continue
            except (Unreachable, ErpError, Forbidden):
                if self.clock() - p.started > ASK_GIVE_UP_SECONDS:
                    self._asks.pop(account, None)
                    out.append(self._safe_answer(b, p.chat_id, ASK_LOST))
                    self._next(b, out)
                continue
            text = status_text(ask)
            if text != p.shown and p.message_id:
                out.append(Outgoing(p.chat_id, text, edit_id=p.message_id))
                p.shown = text
            status = ask.get("status")
            if status == "done":
                self._asks.pop(account, None)
                out.append(self._safe_answer(b, p.chat_id, ask.get("answer") or "I found nothing to say."))
            elif status in ("failed", "interrupted"):
                self._asks.pop(account, None)
                out.append(self._safe_answer(b, p.chat_id, ask.get("error") or ASK_LOST))
            elif self.clock() - p.started > ASK_GIVE_UP_SECONDS:
                self._asks.pop(account, None)
                out.append(self._safe_answer(b, p.chat_id, ASK_LOST))
            self._next(b, out)
        return out + self.poll_drafts()

    # ── voice drafts (BOT-1c) ──
    def _voice(self, b: Binding, m: Incoming) -> Outgoing:
        """Hand a voice message to the ERP, which transcribes it on its own
        machine and drafts a CRM entry; the card comes from `poll_drafts`."""
        if "contacts" not in self.modules(b):
            return self._answer(b, m.chat_id, NO_CONTACTS)
        if b.account_id in self._drafts:
            return Outgoing(m.chat_id, DRAFT_BUSY)
        if m.voice_seconds > MAX_VOICE_SECONDS:
            return Outgoing(m.chat_id, VOICE_TOO_LONG)
        if self.fetch_voice is None:
            return Outgoing(m.chat_id, VOICE_UNREADABLE)
        try:
            data = self.fetch_voice(m.voice)
        except Exception as exc:  # noqa: BLE001 - the adapter's error, never its URL
            log.warning("voice message not fetched: %s", type(exc).__name__)
            return Outgoing(m.chat_id, VOICE_UNREADABLE)
        try:
            out = self.erp.post_file(b.token, "/api/v1/bot/drafts", field="audio", filename="voice.ogg",
                                     data=data, content_type=m.voice_type or "audio/ogg",
                                     fields={"seconds": str(m.voice_seconds)})
        except Forbidden as exc:
            return self._answer(b, m.chat_id, exc.detail or NO_CONTACTS)
        except ErpError as exc:
            if exc.status in (404, 405):
                return self._answer(b, m.chat_id, NO_DRAFTS_HERE)  # an ERP from before BOT-1c
            if exc.status in (400, 409, 413, 422):
                return Outgoing(m.chat_id, exc.detail or DRAFT_BUSY)
            raise
        text = draft_status_text(out)
        self._drafts[b.account_id] = Pending(int(out["id"]), m.chat_id, self.clock(), shown=text)
        return Outgoing(m.chat_id, text, track=f"draft:{b.account_id}")

    def poll_drafts(self) -> list[Outgoing]:
        out: list[Outgoing] = []
        for account, p in list(self._drafts.items()):
            b = self.store.get(self.messenger, account)
            if b is None:
                self._drafts.pop(account, None)
                continue
            try:
                d = self.erp.get(b.token, f"/api/v1/bot/drafts/{p.ask_id}")
            except Unauthorized:
                self._forget(b)
                out.append(Outgoing(p.chat_id, UNLINKED_NOW))
                continue
            except (Unreachable, ErpError, Forbidden):
                if self.clock() - p.started > ASK_GIVE_UP_SECONDS:
                    self._drafts.pop(account, None)
                    out.append(self._safe_answer(b, p.chat_id, DRAFT_LOST))
                continue
            text = draft_status_text(d)
            if text != p.shown and p.message_id:
                out.append(Outgoing(p.chat_id, text, edit_id=p.message_id))
                p.shown = text
            status = d.get("status")
            if status == "ready":
                self._drafts.pop(account, None)
                out.append(self._card(b, p.chat_id, d))
            elif status == "question":
                # A question by voice (run-through 5b: "Wer sind unsere
                # nächsten Gäste?" became a CRM note): the ERP drafted nothing
                # and hands back what it heard; it is asked as if typed, with
                # the same stages, rights and model rules (BOT-1b).
                self._drafts.pop(account, None)
                heard = " ".join(str(d.get("heard") or "").split())
                if not heard:
                    out.append(self._safe_answer(b, p.chat_id, DRAFT_LOST))
                    continue
                if d.get("source") != "text":  # typed: the user sees their own words above
                    out.append(Outgoing(p.chat_id, f"Heard: \"{_clip(heard, 300)}\""))
                try:
                    out.append(self._ask(b, p.chat_id, heard))
                except (Unreachable, ErpError, Unauthorized, Forbidden):
                    out.append(Outgoing(p.chat_id, ERP_DOWN))
            elif status in ("failed", "expired"):
                self._drafts.pop(account, None)
                out.append(self._safe_answer(b, p.chat_id, d.get("error") or DRAFT_LOST))
            elif self.clock() - p.started > ASK_GIVE_UP_SECONDS:
                self._drafts.pop(account, None)
                out.append(self._safe_answer(b, p.chat_id, DRAFT_LOST))
        return out

    def _card(self, b: Binding, chat_id: str, d: dict) -> Outgoing:
        text = render_card(d)
        self._card_text[int(d["id"])] = text
        self._card_heard[int(d["id"])] = " ".join(str(d.get("heard") or "").split())
        return Outgoing(chat_id, text, card_buttons(d), track=f"card:{b.account_id}:{int(d['id'])}:{chat_id}")

    def _card_shown(self, key: str, message_id: str) -> None:
        """Tell the ERP which message the card went out as: its buttons are
        bound to that message, and to nothing else (F59)."""
        try:
            _, account, draft_id, chat_id = key.split(":", 3)
            b = self.store.get(self.messenger, account)
            if b is None or not message_id:
                return
            self.erp.post(b.token, f"/api/v1/bot/drafts/{int(draft_id)}/shown",
                          {"chat_id": chat_id, "message_id": message_id})
        except (ValueError, Unreachable, ErpError, Forbidden, Unauthorized) as exc:
            # The buttons then refuse ("does not belong to this draft"); the
            # user sends the voice message again. Nothing is saved either way.
            log.warning("draft card not registered: %s", type(exc).__name__)

    def _decide(self, b: Binding, m: Incoming) -> "Outgoing | list[Outgoing]":
        """A tap on Save or Discard. Sent with where it came from; the ERP
        decides whether it belongs to the draft."""
        try:
            _, sid, act, nonce = m.button.split(":", 3)
            draft_id = int(sid)
            choice = int(act[1:]) if act.startswith("s") else 0
        except ValueError:
            return Outgoing(m.chat_id, BAD_BUTTON)
        # "q" (second run-through: "Wer sind …?" heard as "Wir sind …" became a
        # draft with no contact): the ERP discards the draft, then the bot asks
        # the words as a question. The ERP saves nothing either way.
        action = "discard" if act in ("d", "q") else "save"
        try:
            d = self.erp.post(b.token, f"/api/v1/bot/drafts/{draft_id}/decision", {
                "action": action, "choice": choice, "nonce": nonce, "chat_id": m.chat_id,
                "account_id": m.account_id, "message_id": m.message_id})
        except Forbidden as exc:
            return Outgoing(m.chat_id, exc.detail or BAD_BUTTON)
        except ErpError as exc:
            if exc.status in (404, 409, 410, 422):
                return Outgoing(m.chat_id, exc.detail or DRAFT_CLOSED)
            raise
        card = self._card_text.pop(draft_id, "")
        heard = self._card_heard.pop(draft_id, "")
        result = ASKED_INSTEAD if act == "q" else render_result(d)
        done = (Outgoing(m.chat_id, f"{card}\n\n{result}".strip(), edit_id=m.message_id, drop_buttons=True)
                if m.message_id else Outgoing(m.chat_id, result))
        if act != "q":
            return done
        if not heard:
            return [done, Outgoing(m.chat_id, DRAFT_LOST)]  # the bot restarted since the card
        try:
            return [done, self._ask(b, m.chat_id, heard)]
        except (Unreachable, ErpError, Forbidden):
            return [done, Outgoing(m.chat_id, ERP_DOWN)]

    def _safe_answer(self, b: Binding, chat_id: str, text: str) -> Outgoing:
        try:
            return self._answer(b, chat_id, text)
        except (Unreachable, ErpError, Unauthorized, Forbidden):
            return Outgoing(chat_id, text)

    # ── reminders ──
    def reminders(self, now_local: datetime, default_at: tuple[int, int] = DEFAULT_REMINDER) -> list[Outgoing]:
        """Once per day and account, at or after that account's time: a setting
        of the user in the ERP, "off" sends nothing, `default_at` when
        the ERP names none. A round missed while the bot was off is made up
        until REMINDER_CATCH_UP_UNTIL (for a time at or after 11:00, for one
        hour after it); after that the day is marked done without a message.
        Run-through 2026-11-23: an account paired at 21:01 got "Good morning"
        at once, because a new pairing has no round yet."""
        now = (now_local.hour, now_local.minute)
        today = now_local.date()
        out: list[Outgoing] = []
        for b in self.store.all(self.messenger):
            if b.last_reminder == today.isoformat():
                continue
            try:
                at = self.reminder_time(b, default_at)
            except Unauthorized:
                self._forget(b)
                continue
            except (Unreachable, ErpError, Forbidden):
                continue  # not marked: the next tick tries again
            if at is None or now < at:
                continue
            if now >= max(REMINDER_CATCH_UP_UNTIL, (at[0] + 1, at[1])):
                b.last_reminder = today.isoformat()
                self.store.put(b)
                continue
            try:
                if "dashboard" in self.modules(b):
                    text = caps.tasks_reminder(self.erp.get(b.token, "/api/v1/bridge/briefing?days=1"), today)
                    if text:
                        out.append(Outgoing(b.chat_id, text))
            except Unauthorized:
                self._forget(b)
                continue
            except (Unreachable, ErpError, Forbidden):
                continue  # not marked: the next tick tries again
            b.last_reminder = today.isoformat()
            self.store.put(b)
        return out


_MARKS = {"done": "✓", "running": "…", "failed": "✗", "refused": "–"}


def status_text(ask: dict) -> str:
    """The status message of a question: one line per step, as the ERP reports them."""
    head = {"done": "Done.", "failed": "Stopped.", "interrupted": "Stopped."}.get(
        str(ask.get("status", "")), "Let me look that up…")
    lines = [head]
    for st in ask.get("steps") or []:
        count = st.get("count")
        tail = f": {count} found" if isinstance(count, int) and str(st.get("key", "")).startswith("read:") else ""
        lines.append(f"{_MARKS.get(st.get('state', ''), _MARKS['running'])} {st.get('label', '')}{tail}")
    return "\n".join(lines)


# ── voice drafts (BOT-1c): what the user sees ──

def draft_status_text(d: dict) -> str:
    """The status message of a draft, one line per step, as the ERP reports them.
    A typed note is not a voice message (run-through 5b-ter): the head follows
    the ERP's `source`."""
    working = "Working on your note…" if d.get("source") == "text" else "Working on your voice message…"
    head = {"ready": "Done.", "saved": "Done.", "discarded": "Done.", "question": "Done.", "failed": "Stopped.",
            "expired": "Stopped."}.get(str(d.get("status", "")), working)
    lines = [head]
    for st in d.get("steps") or []:
        lines.append(f"{_MARKS.get(st.get('state', ''), _MARKS['running'])} {st.get('label', '')}")
    return "\n".join(lines)


def _day(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%a %d %b")
    except (TypeError, ValueError):
        return str(iso)


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render_card(d: dict) -> str:
    """The draft as the user reviews it. Everything on it is what the ERP
    stored; a tap on Save saves exactly this, nothing typed in between."""
    lines = ["Draft for the CRM, not saved yet."]
    cands = d.get("candidates") or []
    said = d.get("contact") or ""
    again = "send it again" if d.get("source") == "text" else "send the voice message again"
    if cands and all(c.get("kind") == "company" for c in cands):
        # BOT-1e: no person named, the note goes on the company it named.
        if len(cands) == 1:
            lines.append(f"Company: {cands[0]['name']} (no person named; the note goes on the company)")
        else:
            lines.append("No person named. Which company? Tap the right one below:")
            lines += [f"• {c['name']}" for c in cands]
    elif len(cands) == 1:
        c = cands[0]
        lines.append(f"Contact: {c['name']}" + (f" ({c['company']})" if c.get("company") else ""))
    elif cands:
        lines.append(f"Which {said or 'contact'}? Tap the right one below:")
        lines += [f"• {c['name']}" + (f" ({c['company']})" if c.get("company") else "") for c in cands]
    else:
        lines.append(f"I found no contact named \"{said}\"." if said else "I heard no contact's name.")
        lines.append(f"Add the contact in the ERP, then {again}.")
    lines += ["", "Note:", d.get("note") or ""]
    tasks = d.get("tasks") or []
    if tasks:
        lines += ["", "Tasks for you:"]
        for t in tasks:
            if t.get("due"):
                when = f", due {_day(t['due'])}"
            elif t.get("said"):
                when = f", no date (you said \"{_clip(t['said'], 30)}\")"
            else:
                when = ", no date"
            lines.append(f"• {t.get('title', '')}{when}")
    companies = {c.get("company") for c in cands if c.get("company")}
    if len(cands) == 1 and companies:
        lines.append(f"\nThe note goes on {cands[0]['company']} too.")
    if d.get("heard"):
        said = "You wrote" if d.get("source") == "text" else "Heard"
        lines += ["", f"{said}: \"{_clip(d['heard'], 300)}\""]
    lines += ["", "Nothing is saved until you tap Save. The draft expires in 24 hours."]
    return "\n".join(lines)


def offers_question(d: dict) -> bool:
    """A card with no contact and no task (second run-through: "Wer sind
    unsere nächsten Gäste?" heard as "Wir sind …") offers to ask the words as
    a question. The user decides; nothing is guessed."""
    return not (d.get("candidates") or []) and not (d.get("tasks") or []) and bool(d.get("heard"))


def card_buttons(d: dict) -> list[list[tuple[str, str]]]:
    nonce = d.get("nonce") or ""
    if not nonce:
        return []
    base = f"{DRAFT_BUTTON}{int(d['id'])}"
    cands = d.get("candidates") or []
    rows: list[list[tuple[str, str]]] = []
    if len(cands) == 1:
        rows.append([("Save", f"{base}:s0:{nonce}"), ("Discard", f"{base}:d:{nonce}")])
        return rows
    for i, c in enumerate(cands[:3]):
        rows.append([(_clip(f"Save to {c['name']}" + (f" ({c['company']})" if c.get("company") else ""), 60),
                      f"{base}:s{i}:{nonce}")])
    if offers_question(d):
        rows.append([("Ask as a question", f"{base}:q:{nonce}")])
    rows.append([("Discard", f"{base}:d:{nonce}")])
    return rows


def render_result(d: dict) -> str:
    if d.get("status") == "discarded":
        return "✗ Discarded. Nothing was saved."
    notes = len(d.get("note_ids") or [])
    tasks = len(d.get("task_ids") or [])
    bits = ["a note" if notes <= 1 else f"{notes} notes (the contact and the company)"]
    if tasks:
        bits.append(f"{tasks} task" + ("s" if tasks != 1 else ""))
    text = f"✓ Saved to the CRM: {' and '.join(bits)}."
    if d.get("person_url"):
        text += f"\nOpen or correct it in the ERP: {d['person_url']}"
    return text
