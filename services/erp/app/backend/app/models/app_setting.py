from datetime import datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class AppSetting(SQLModel, table=True):
    """Generic global key-value settings. Admin-writable only."""

    __tablename__ = "app_settings"

    key: str = Field(primary_key=True)
    value: Optional[str] = None
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    updated_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
