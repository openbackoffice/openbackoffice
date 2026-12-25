from typing import Optional
from sqlmodel import Field, SQLModel


class Tag(SQLModel, table=True):
    __tablename__ = "tags"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True)
    color: Optional[str] = Field(default="#6b7280")


class ContactTag(SQLModel, table=True):
    __tablename__ = "contact_tags"

    id: Optional[int] = Field(default=None, primary_key=True)
    tag_id: int = Field(foreign_key="tags.id", index=True)
    target_type: str  # 'person' | 'company'
    target_id: int
