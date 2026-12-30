"""What the team taught the messenger assistant (LEARN-1, D201).

Three kinds, all in the user's own words and none written by a model:

  fact    "Remember: the bins go out on Tuesday", or the right answer to a
          question the assistant got wrong. `questions` then holds the question.
  source  where the answer to a question stands: `target_ref` names a document,
          a contact, a company or a mail. The CONTENT is never copied here; it
          is read again, with the asking user's rights, every time.
  alias   two names for one thing (`names`), so that either finds it.

**It takes effect at once, for everyone who may see it** (the operator, 2026-12-26:
no approval step). Who may see a row is therefore decided by the row, and all
three conditions have to hold (`learning.readable`):

  tenant_id  the company it belongs to, one the reader holds
  modules    every module named here is one the reader holds, so a sentence
             about pay reaches nobody without Staff
  personal   only the user who taught it (always set for a personal mailbox)
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel

KINDS = ("fact", "source", "alias")
MAX_TEXT = 1000


class AssistantLearning(SQLModel, table=True):
    __tablename__ = "assistant_learnings"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: Who taught it. The team's knowledge outlives an account; a personal row
    #: does not (`teaching.purge`).
    user_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True),
    )
    kind: str = Field(max_length=10)
    text: str = Field(max_length=MAX_TEXT)
    #: The questions it answers, newest last. A second wording that led to the
    #: same source is added here: that is how it learns other words for a thing.
    questions: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    names: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: "kb:<path>", "person:<id>", "company:<id>" or "mail:<id>".
    target_ref: Optional[str] = Field(default=None, max_length=500)
    modules: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    personal: bool = Field(default=False)
    used_count: int = Field(default=0)
    last_used_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
