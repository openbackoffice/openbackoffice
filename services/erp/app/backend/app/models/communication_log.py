from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel

# Base set + extra granularity the operator asked for ("all of the above", 2026-07-15):
# performance_review, disciplinary (formal, vs the lighter "warning"), resignation,
# promotion. Useful as a structured labour-relations trail.
COMMUNICATION_LOG_TYPES = [
    "note", "warning", "praise", "meeting", "incident",
    "performance_review", "disciplinary", "resignation", "promotion",
]


class CommunicationLog(SQLModel, table=True):
    """APPEND-ONLY audit trail of interactions with an employee.

    There is deliberately NO update/delete endpoint: editing a past entry would
    violate the audit trail. A correction is a NEW entry ("correcting my earlier
    note: ..."), not a mutation of the old one.
    """
    __tablename__ = "communication_logs"

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    author_user_id: int = Field(foreign_key="users.id")

    log_type: str                            # see COMMUNICATION_LOG_TYPES
    # nullable=False spelled out: Column(Text) alone defaults to nullable, which
    # contradicts the NOT NULL the table actually has and makes every autogenerate
    # run propose dropping the constraint. An append-only log must not take empty rows.
    body: str = Field(sa_column=Column(Text, nullable=False))

    created_at: datetime = Field(default_factory=datetime.utcnow)
