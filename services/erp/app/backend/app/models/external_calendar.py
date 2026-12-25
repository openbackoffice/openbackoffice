"""Calendars subscribed by address (CAL-MULTI, 2026-12-23): Google, Outlook,
Apple, anything that publishes an iCal feed.

Until then there was one Google calendar per installation, its secret address
sitting in `app_settings` in plain text and handed to every dashboard account.

Two scopes in one table, the difference being one column, as with mailboxes:

- personal: `owner_user_id` set. Only the owner sees it, admins included (D94).
- shared: `owner_user_id` NULL. Kept by admins, for one company or, with
  `tenant_id` NULL, for everybody.

The address is a CAPABILITY: whoever holds it reads the whole calendar from
anywhere, without an account here. It is stored encrypted and no response
carries it, not even to the person who typed it in.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Text
from sqlmodel import Field, SQLModel


class ExternalCalendar(SQLModel, table=True):
    __tablename__ = "external_calendars"
    __table_args__ = (
        # A personal calendar belongs to a person, never also to a company: a
        # row carrying both would be one careless query away from being shared.
        CheckConstraint(
            "owner_user_id IS NULL OR tenant_id IS NULL",
            name="ck_external_calendars_one_scope",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Set = personal. Deleting the account deletes the row (user_purge).
    #: Never clear it: NULL means "shared with everybody".
    owner_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    #: Shared calendars only. NULL = for every company.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)
    name: str
    #: One of `property_tree.CALENDAR_COLORS`.
    color: str = Field(default="violet")
    active: bool = Field(default=True)
    url_enc: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
