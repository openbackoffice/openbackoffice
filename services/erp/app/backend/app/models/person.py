from datetime import date, datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class Person(SQLModel, table=True):
    __tablename__ = "persons"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    first_name: str
    last_name: str
    birthday: Optional[date] = None
    show_birthday_in_calendar: bool = Field(default=False)  # opt-in (scoping-decisions.md C2)
    primary_email: Optional[str] = Field(default=None, index=True)
    secondary_email: Optional[str] = None
    phone: Optional[str] = None
    phone_secondary: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None
    # Profession (FB2) — used for one-person "companies" like a person or
    # a person, where opening a Company row for a single trader would be
    # more paperwork than the contact ever gets, but a job title is still worth
    # writing down. Free text; no dropdown, because the two examples are
    # already unclassifiable ("landscape gardener", "signage guy") and the
    # taxonomy would be its own maintenance burden.
    profession: Optional[str] = None
    notes: Optional[str] = None  # markdown, timestamped-append
    # Bank details (FB2) — mirror of the Tenant columns and the same five
    # fields the Employee model carries. On a Person these are for someone we
    # PAY (a supplier we treat as an individual), which is why the field set is
    # the outgoing-payment shape, not the customer-billing shape.
    bank_name: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_branch_code: Optional[str] = None
    bank_swift_bic: Optional[str] = None
    # OneDrive folder link — the whole-contact analogue of `crm_notes.document_url`
    # (which is per-note). A place to hang the shared folder where correspondence,
    # contracts and receipts live, so one click from the CRM opens it. URL only,
    # no upload — same rule as everywhere else (D75, D101).
    onedrive_folder_url: Optional[str] = None
    # Language for guest communication (GS-1, 2026-10-07): 'en' | 'de'.
    # the operator: "default wird also englisch, und wenn wir einen gast im crm auf
    # deutsch umstellen, dann gilt das." The website's booking flow is English
    # only and asks nothing, so there is no other source to read it from. A
    # booking without a linked person is English.
    language: str = Field(default="en")
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    is_archived: bool = Field(default=False)
