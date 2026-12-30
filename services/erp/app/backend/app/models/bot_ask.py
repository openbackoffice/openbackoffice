"""One free question to the messenger assistant, and the trace it leaves (BOT-1b, D199).

A row is born when the bot (or any client of the user) posts a question to
`POST /bot/ask`, and it is the job's whole state while the route runs: the
steps the bot shows as its status line come from `steps`, the answer it sends
comes from `answer`.

After that the row is the TRACE the learning loop (blueprint BOT-1d) will read,
and by the operator's choice (2026-11-25) a trace without data:

  kept 90 days  question, plan, steps (labels, counts, durations), models,
                token counts, status, the ids of the sources an answer cited
  kept 30 min   the answer text, so a follow-up ("and last week?") can be read
                against it; then blanked by `bot_assistant.purge`, and with it
                a list of places to choose from (`pending`, LEARN-1)

Nothing the ERP holds is copied here: no mail text, no invoice line, no note.
A trace says that "invoice 12 and mail 340 were used", never what they said.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel

#: queued -> running -> done | failed. `interrupted` is a running row found by
#: a restarted backend: the task that ran it is gone.
STATUSES = ("queued", "running", "done", "failed", "interrupted")


class BotAsk(SQLModel, table=True):
    __tablename__ = "bot_asks"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    )
    #: Who asked through what: "messenger" or "api". Informational.
    via: str = Field(default="api", max_length=20)
    status: str = Field(default="queued", max_length=20)
    question: str = Field(max_length=1000)
    #: The validated plan: [{"capability": str, "args": {...}}, ...].
    plan: Optional[list] = Field(default=None, sa_column=Column(JSON, nullable=True))
    #: [{"key": str, "label": str, "state": "running"|"done"|"failed"|"skipped",
    #:   "count": int|None, "ms": int|None}, ...] — what the status line shows.
    steps: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: [{"stage": str, "model": str, "where": "local"|"cloud", "in": int, "out": int}, ...]
    models: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: Ids of the evidence the answer cited ("invoice:12"), never their content.
    sources: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    answer: Optional[str] = None
    #: "question", or "teach" for a message that taught something (LEARN-1); its
    #: text is not kept in the trace (`teaching.TAUGHT_QUESTION`).
    kind: str = Field(default="question", max_length=10)
    #: Why this question is on the list of knowledge gaps: "not_found" (searched,
    #: nothing answered it) or "wrong" (the user said so). None: not on it.
    gap: Optional[str] = Field(default=None, max_length=12)
    #: Places to choose from ("which one? 1, 2, 3"). Blanked with the answer.
    pending: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    #: A sentence for the user when status is failed; never a stack trace.
    error: Optional[str] = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    finished_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
