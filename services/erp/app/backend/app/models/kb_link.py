from datetime import datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class KbLink(SQLModel, table=True):
    __tablename__ = "kb_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    target_type: str  # 'person' | 'company'
    target_id: int = Field(index=True)
    kb_path: str  # relative path within ~/knowledge, e.g. "wiki/company/tenant A.md"
    source: str = Field(default="manual")  # 'manual' | 'auto'
    created_at: datetime = Field(default_factory=datetime.utcnow)
    created_by_id: Optional[int] = Field(default=None, foreign_key="users.id")
