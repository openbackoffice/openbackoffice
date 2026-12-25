from datetime import datetime
from typing import Optional

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class PeakSeason(SQLModel, table=True):
    """A recurring month/day window (no year — it repeats annually, and may wrap
    the year boundary like 15.11-15.01) during which certain leave types raise a
    conflict warning on submit. Per tenant: the resort's peak differs from the
    holding's."""
    __tablename__ = "peak_seasons"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    name_display: str                        # e.g. "Summer peak"
    start_month: int                         # 1-12
    start_day: int                           # 1-31
    end_month: int
    end_day: int

    # Leave-type CODES this window flags. Default: only regular holidays — sick,
    # family etc. stay unflagged (the operator 2026-07-16).
    block_types: list = Field(default_factory=lambda: ["annual"], sa_column=Column(JSONB))

    created_at: datetime = Field(default_factory=datetime.utcnow)
