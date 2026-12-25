from datetime import datetime
from typing import Optional
from sqlalchemy import Column, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class UserDashboardConfig(SQLModel, table=True):
    """Per-user dashboard layout (Session 10). One row per user.

    `widgets` is an ORDERED list of {"key": str, "enabled": bool} — the order IS
    the render order on the board. The valid keys live in the widget registry
    (api/v1/dashboard.py); unknown keys are dropped on read and rejected on
    write, so a registry change never strands a stored config.

    No tenant_id: the dashboard is a cross-tenant aggregation surface (class 1),
    and the layout belongs to the USER, not to a company.
    """

    __tablename__ = "user_dashboard_configs"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", unique=True, index=True)
    widgets: list = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    updated_at: datetime = Field(default_factory=datetime.utcnow)
