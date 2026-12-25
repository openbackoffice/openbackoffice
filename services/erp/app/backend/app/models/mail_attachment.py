"""
Mail attachments — stored on disk under data/mail-attachments/{year}/{mail_id}/
(scope-sync 2026-07-23: everything on disk, no DB blobs — same host-persisted
pattern as avatars/invoice PDFs, simple folder backup). Rows hold metadata and
the relative path; download goes through an authenticated endpoint.
"""
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel


class MailAttachment(SQLModel, table=True):
    __tablename__ = "mail_attachments"

    id: Optional[int] = Field(default=None, primary_key=True)
    mail_id: int = Field(foreign_key="mails.id", index=True)
    # Path relative to the mail-attachments root ("{year}/{mail_id}/{filename}") —
    # never absolute, so the storage root can move without a data migration.
    file_path: str
    filename: str  # original client-facing name (sanitized)
    mime_type: str
    size_bytes: int
    # RFC 2392 Content-ID for inline images (cid: references in body_html).
    content_id: Optional[str] = None

    #: The draft incoming invoice this attachment was read into (FB5).
    #:
    #: The second intake route, next to the watched OneDrive folder. the operator’s
    #: reasoning: the detour through the folder is "eigentlich redundant, wenn
    #: wir invoices direkt an die im system gepflegte emailadressen bekommen".
    #:
    #: It is also the whole de-duplication story, and it is deliberately
    #: THINNER than the folder intake's ledger. There, a separate table
    #: remembers every file ever seen so an automatic pass cannot recreate a
    #: draft somebody deleted. Here nothing runs on its own — a person presses
    #: a button — so SET NULL is right: deleting a bad draft and pressing again
    #: is the obvious repair, and a ledger that refused would be a mystery.
    #: That repair only became possible in the same round: incoming invoices
    #: had no DELETE endpoint at all until FB5, although the intake ledger's FK
    #: had been written for it since Session 25.
    incoming_invoice_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("incoming_invoices.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
