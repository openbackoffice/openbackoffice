from datetime import datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class Company(SQLModel, table=True):
    __tablename__ = "companies"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    name: str = Field(index=True)
    vat_number: Optional[str] = None
    registration: Optional[str] = None
    industry: Optional[str] = None
    primary_address: Optional[str] = None
    primary_email: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = None  # markdown, timestamped-append
    # Bank details of the OTHER party (FB2) — a supplier's bank we transfer to,
    # not our own (that stays on the Tenant, edited in Settings→Company). Same
    # five columns as Person and Employee for consistency. On the two own-company
    # cards these are read-only and mirrored from the Tenant, same rule as
    # `SETTINGS_OWNED_FIELDS` — otherwise the Bank on the "tenant A" CRM row
    # could drift from the one Finance actually prints on invoices.
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    # OneDrive folder link — see the identical field on Person for the reason.
    onedrive_folder_url: Optional[str] = None
    status: str = Field(default="active")  # 'active', 'archived'
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
