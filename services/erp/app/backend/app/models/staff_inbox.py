from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel

KIOSK_REQUEST_KINDS = ["leave", "sick", "document", "other"]
INBOX_STATUSES = ["new", "in_progress", "done", "dismissed"]


class StaffInboxItem(SQLModel, table=True):
    """Kiosk submissions (QR code in the coffee room -> public LAN form).

    Deliberately a separate inbox, NOT a direct LeaveRequest write: the endpoint is
    unauthenticated, so anyone on the WLAN could submit under any name. A human
    reviews each item and creates the real request on-behalf. matched_employee_id
    is a name-match SUGGESTION, never an auto-assignment.
    """
    __tablename__ = "staff_inbox_items"

    id: Optional[int] = Field(default=None, primary_key=True)
    # The QR code per coffee room carries the tenant in its URL.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    submitted_name: str                      # free-text, as typed on the kiosk form
    request_kind: str                        # see KIOSK_REQUEST_KINDS
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    matched_employee_id: Optional[int] = Field(default=None, foreign_key="employees.id")

    status: str = Field(default="new", index=True)  # see INBOX_STATUSES
    resolved_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    resolved_at: Optional[datetime] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
