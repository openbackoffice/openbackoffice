"""
Manual topic assignment for a knowledge-base file (Session 19, D102).

The topic of a file is normally DERIVED — from the generated `00_Topic_Index.md`
first, from its folder second. That covers the corpus without anyone maintaining
a list, but a derivation is never right about everything, and the operator asked for a
structure that keeps learning ("mit inhalten und manuellen eingriffen wachsend").

A row here is that intervention: it wins over both derivations and it may name a
topic that does not exist yet, which is how a new topic comes into being.

No `tenant_id`: a topic is a property of the document, not of a company. Which
company a file belongs to is derived from its folder and never stored (D103).
"""
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel


class KbTopicOverride(SQLModel, table=True):
    __tablename__ = "kb_topic_overrides"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Relative path inside ~/knowledge, e.g. "wiki/company/Rentals/dumbo.md".
    #: Unique: one file has exactly one topic.
    kb_path: str = Field(unique=True, index=True)
    topic: str
    assigned_by_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
