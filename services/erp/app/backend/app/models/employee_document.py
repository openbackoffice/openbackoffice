from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel

# Base SA-employment set + tenant A/tenant B specifics from the operator’s scope-sync (2026-07-15):
# id_copy (scanned ID), police_clearance (Strafregisterauszug), leave_request (signed &
# approved leave/absence forms — the absence WORKFLOW itself is Session 4b, this is just
# the stored document), staff_data_sheet (Mitarbeiter-Stammdatenblatt). Enum is kept
# inclusive: an unused value costs nothing, a missing one would need a migration.
EMPLOYEE_DOCUMENT_TYPES = [
    "contract", "certificate", "UIF", "medical", "SARS", "work_permit",
    "id_copy", "police_clearance", "leave_request", "staff_data_sheet",
    "termination", "other",
]


class EmployeeDocument(SQLModel, table=True):
    """A document in the personnel file — either an UPLOAD or a LINK, never neither.

    Since Session 4e the preferred form is a link into the shared OneDrive workspace
    (storage decision: one truth, no HR PII duplicated onto the server; picked via
    OneDriveLinkField). Uploads remain possible until the picker has passed the operator’s
    end-to-end test — Session 6 then switches this to link-only.
    """
    __tablename__ = "employee_documents"
    # A row must point somewhere: file on disk or external link. Declared here (not
    # only in the migration) because the test DB builds via create_all().
    __table_args__ = (
        CheckConstraint(
            "(file_path IS NOT NULL) OR (external_url IS NOT NULL)",
            name="ck_employee_document_has_source",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)

    doc_type: str                            # see EMPLOYEE_DOCUMENT_TYPES
    # Display name for BOTH kinds: original upload filename, or the picked OneDrive
    # file's name (search + list rendering key off it).
    filename: str

    # Upload variant — stored under /app/data/staff-documents/{employee_id}/ and served
    # ONLY through the authenticated download endpoint — never a public static mount,
    # unlike avatars (this is sensitive HR PII, like invoice PDFs). All three NULL for
    # link documents.
    file_path: Optional[str] = None          # relative to /app/data
    mime_type: Optional[str] = None
    size_bytes: Optional[int] = None

    # Link variant (4e): points into the shared OneDrive workspace. NULL for uploads.
    external_url: Optional[str] = None

    uploaded_at: datetime = Field(default_factory=datetime.utcnow)
    uploaded_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    description: Optional[str] = None

    # Which leave request this document belongs to, when it is one (2026-08-19).
    #
    # the operator had a signed leave sheet in his hand and nowhere to put it: the link
    # field for one existed at exactly ONE moment — the "Historic backfill"
    # checkbox while CREATING a request — and `PATCH /leave/requests/{id}` refuses
    # anything past draft, so an approved request could never gain one. Chantel's
    # annual leave had a link only because it was entered as a backfill; the sick
    # and family-responsibility sheets, filed through the normal workflow, had no
    # field at all.
    #
    # It sits HERE rather than on the request (which is where `document_url` used
    # to live) because a signed sheet is a document in the personnel file that
    # happens to be about a request — not a property of the request. That way one
    # row shows up in both places, which is what the operator asked for ("oder umgekehrt
    # … dass es automatisch auch bei dokumenten erscheint"), and there is no
    # second copy to go stale. Same reasoning as FB7's identity sync: one fact,
    # one home, two surfaces.
    #
    # NULL for every other document — a contract or an ID copy belongs to the
    # person, not to a leave request.
    leave_request_id: Optional[int] = Field(
        default=None, foreign_key="leave_requests.id", index=True
    )
