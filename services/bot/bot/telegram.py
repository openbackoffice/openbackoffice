"""Telegram adapter: long polling, private chats, inline buttons.

The bot token is part of every Telegram URL, so no URL is ever logged or put
into an error text (net.py keeps its errors URL-free for the same reason).
"""
from __future__ import annotations

from typing import Any, Callable

from bot import net
from bot.core import Incoming, Outgoing

API = "https://api.telegram.org"
MESSENGER = "telegram"
MAX_TEXT = 4000  # Telegram's limit is 4096 characters
MAX_VOICE_BYTES = 20 * 1024 * 1024  # what the bot API serves at most


class TelegramError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def _explain(status: int) -> str:
    if status == 401:
        return "Telegram refused the bot token"
    if status == 409:
        return "another program polls this bot token at the same time"
    if status == 429:
        return "Telegram asks to slow down"
    return f"Telegram answered {status}"


class Telegram:
    def __init__(self, token: str, transport: Callable[..., Any] = net.request):
        self.token = token
        self.transport = transport

    def _call(self, method: str, body: dict, timeout: float = 20.0) -> Any:
        try:
            out = self.transport("POST", f"{API}/bot{self.token}/{method}", body=body, timeout=timeout)
        except net.HttpError as exc:
            raise TelegramError(exc.status, _explain(exc.status)) from None
        except net.TransportError as exc:
            raise TelegramError(0, f"Telegram not reachable ({exc})") from None
        if not isinstance(out, dict) or not out.get("ok"):
            raise TelegramError(0, "Telegram gave no usable answer")
        return out.get("result")

    def get_me(self) -> str:
        return (self._call("getMe", {}) or {}).get("username", "")

    def get_updates(self, offset: int, timeout: int = 25) -> list[dict]:
        return self._call("getUpdates", {
            "offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"],
        }, timeout=timeout + 10) or []

    def send(self, out: Outgoing) -> str:
        """Send a message, or replace the text of one sent before (a status
        line, BOT-1b). Returns the message's id, "" when Telegram named none."""
        body: dict = {"chat_id": out.chat_id, "text": out.text[:MAX_TEXT]}
        if out.buttons:
            body["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": data[:64]} for label, data in row] for row in out.buttons
            ]}
        if out.edit_id:
            body["message_id"] = int(out.edit_id)
            if out.drop_buttons:
                # A draft card that was saved or discarded loses its buttons
                # (BOT-1c): an empty keyboard says so explicitly.
                body["reply_markup"] = {"inline_keyboard": []}
            try:
                self._call("editMessageText", body)
            except TelegramError as exc:
                if exc.status != 400:  # 400: the text did not change, or the message is gone
                    raise
            return out.edit_id
        result = self._call("sendMessage", body)
        return str((result or {}).get("message_id", "")) if isinstance(result, dict) else ""

    def download(self, file_id: str, max_bytes: int = MAX_VOICE_BYTES) -> bytes:
        """A file the user sent (a voice message, BOT-1c), as bytes. Telegram's
        bot API serves files up to 20 MB; bigger ones are refused before the
        download. The file URL holds the bot token, so it is never logged."""
        info = self._call("getFile", {"file_id": file_id}) or {}
        if not info.get("file_path") or int(info.get("file_size") or 0) > max_bytes:
            raise TelegramError(0, "the voice message is too large or gone")
        try:
            data = self.transport("GET", f"{API}/file/bot{self.token}/{info['file_path']}",
                                  timeout=60.0, binary=True)
        except net.HttpError as exc:
            raise TelegramError(exc.status, _explain(exc.status)) from None
        except net.TransportError as exc:
            raise TelegramError(0, f"Telegram not reachable ({exc})") from None
        if not isinstance(data, bytes) or len(data) > max_bytes:
            raise TelegramError(0, "the voice message is too large")
        return data

    def answer_button(self, callback_id: str) -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id})
        except TelegramError:
            pass  # only stops the spinner on the button


def _display(user: dict) -> str:
    if user.get("username"):
        return "@" + user["username"]
    return (user.get("first_name") or "")[:60]


def parse(update: dict) -> tuple[Incoming | None, str]:
    """An update as the core's Incoming, plus the callback id to answer (or "")."""
    if "callback_query" in update:
        cq = update["callback_query"]
        msg = cq.get("message") or {}
        chat = msg.get("chat") or {}
        user = cq.get("from") or {}
        return Incoming(
            messenger=MESSENGER, account_id=str(user.get("id", "")), chat_id=str(chat.get("id", "")),
            button=str(cq.get("data", "")), display=_display(user), private=chat.get("type") == "private",
            message_id=str(msg.get("message_id", "")),
        ), str(cq.get("id", ""))
    msg = update.get("message")
    if not msg:
        return None, ""
    chat = msg.get("chat") or {}
    user = msg.get("from") or {}
    voice = msg.get("voice") or msg.get("audio")
    if voice and voice.get("file_id"):
        # BOT-1c: a voice message (or an audio file) becomes a CRM draft.
        return Incoming(
            messenger=MESSENGER, account_id=str(user.get("id", "")), chat_id=str(chat.get("id", "")),
            display=_display(user), private=chat.get("type") == "private",
            sent_at=float(msg.get("date") or 0), voice=str(voice["file_id"]),
            voice_seconds=int(voice.get("duration") or 0),
            voice_type=str(voice.get("mime_type") or "audio/ogg"),
            message_id=str(msg.get("message_id", "")),
        ), ""
    if "text" not in msg:
        return None, ""
    return Incoming(
        messenger=MESSENGER, account_id=str(user.get("id", "")), chat_id=str(chat.get("id", "")),
        text=msg["text"], display=_display(user), private=chat.get("type") == "private",
        sent_at=float(msg.get("date") or 0),
    ), ""
