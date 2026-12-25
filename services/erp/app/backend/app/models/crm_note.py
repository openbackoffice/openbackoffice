from datetime import datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class CrmNote(SQLModel, table=True):
    __tablename__ = "crm_notes"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    target_type: str  # 'person' | 'company'
    target_id: int = Field(index=True)
    content: str  # markdown
    # follow_up_date was dropped in Session 10: a follow-up is a real task now
    # (tasks.crm_note_id points back here); the notes API derives the date from
    # the open linked task.
    # Optional link to a source document (OneDrive/email/KB path) — URL only,
    # no file storage (same pattern as incoming_invoices.document_link).
    document_url: Optional[str] = None
    #: NULL only for a note the system wrote on its own; `system_author` then
    #: names the writer. GS-BTC: the NightsBridge mail import links guests
    #: with no person behind it, and the booking note was silently skipped
    #: because a note needed a user (Mats, Jonas, Ali, 2026-10-08).
    author_id: Optional[int] = Field(default=None, foreign_key="users.id")
    system_author: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


async def note_author_name(session, note: CrmNote) -> str:
    """The name a note is shown under: its user, else the system writer.

    One place for history, the edit response and the KB export, so a system
    note cannot read "NightsBridge mail" in one and "Unknown" in another."""
    if note.author_id is not None:
        from app.models.user import User

        author = await session.get(User, note.author_id)
        if author:
            return author.name
    return note.system_author or "Unknown"
