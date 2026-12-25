"""A voice message turned into a CRM draft, saved only after approval (BOT-1c, D200).

A row is born when the bot posts a voice message to `POST /bot/drafts`. The
job behind it transcribes the audio on this machine (the MEET-1 transcriber,
never a cloud), lets a LOCAL model write a draft (who, the note, the next
steps), and matches the contact in code with the user's own token. Then the
draft waits for its user's tap in the chat it came from.

Nothing reaches the CRM before that tap. `POST /bot/drafts/{id}/decision`
writes the note (and its tasks) through the same `_create_note` the browser
uses, and only when every binding below holds:

  * the caller is the bot token of the binding the draft was made through,
  * the chat and account the tap came from are that binding's,
  * the message tapped is the one the draft card was sent as (`message_id`,
    reported by the bot once, first report wins),
  * the nonce in the button is this draft's (an HMAC the ERP derives, so it is
    stored nowhere and cannot be read back out of the table),
  * the draft is still open (`resolved_at IS NULL`, asked in the UPDATE) and
    not expired,
  * the user may write that contact in the browser (`contacts: manage` and
    the contact's company), checked with the user's rights uncapped.

Data: the transcript and the draft text live here only while the draft is
open. On save, discard or expiry they are blanked; what was saved lives in
the CRM, and the row keeps a trace without data (status, ids, durations).
The audio is deleted as soon as it is transcribed.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel

STATUSES = ("queued", "transcribing", "drafting", "ready", "saved", "discarded", "expired", "failed")
OPEN_STATUSES = ("queued", "transcribing", "drafting", "ready")


class BotDraft(SQLModel, table=True):
    __tablename__ = "bot_drafts"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    #: The binding the voice message came through. Its chat is the only chat
    #: the draft can be approved from.
    binding_id: int = Field(
        sa_column=Column(Integer, ForeignKey("messenger_bindings.id", ondelete="CASCADE"), nullable=False)
    )
    chat_id: str = Field(max_length=64)
    #: The draft card's message in that chat, reported by the bot after sending
    #: it. A tap on any other message is refused.
    message_id: Optional[str] = Field(default=None, max_length=64)
    status: str = Field(default="queued", max_length=20)
    steps: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    models: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: "voice" or "text" (second run-through: a meeting note typed into the
    #: chat). A text draft has no audio and skips the transcriber.
    source: str = Field(default="voice", max_length=8, sa_column_kwargs={"server_default": "voice"})
    audio_seconds: Optional[int] = None
    language: Optional[str] = Field(default=None, max_length=8)
    #: Open drafts only; blanked when resolved.
    transcript: Optional[str] = None
    #: {"contact": str, "note": str, "tasks": [{"title": str, "due": "YYYY-MM-DD"|None}]}
    draft: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    #: The contacts the code matched, at most three, each
    #: {"id", "name", "tenant_id", "company_id", "company"}. One means no question.
    candidates: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    expires_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    resolved_action: Optional[str] = Field(default=None, max_length=20)
    person_id: Optional[int] = None
    note_ids: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    task_ids: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    error: Optional[str] = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    finished_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
