from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# Where the printed rating came from (decision D10): pulled from a completed annual
# review, or entered by hand at issuing time because no review existed. Recorded so
# it stays auditable what the judgement was based on.
RATING_SOURCES = ["review", "manual"]


class ProofOfWorkCertificate(SQLModel, table=True):
    """A voluntary reference certificate ("Zeugnis") — issued at exit OR any time on
    request, possibly several times over the years (Session 4e, decisions D9-D13).

    Its purpose is the employee's next job: punctuality, reliability, what they
    learned here (Elton: tiling, flooring). Legally separate from the BCEA s42
    Certificate of Service, which is mandatory, facts-only, and has its own endpoint.

    This is an own table rather than fields on Employee because issuing is an EVENT:
    "at exit or on initiative, any time, repeatedly". Each row is a snapshot (D11) —
    the printed ratings and skills are frozen here at issuing time. A certificate
    handed to someone in 2027 must not silently change because a review was edited or
    a skill added in 2028.
    """
    __tablename__ = "proof_of_work_certificates"

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)

    issued_at: datetime = Field(default_factory=datetime.utcnow)
    issued_by_user_id: int = Field(foreign_key="users.id")

    # The employment period the certificate covers.
    period_from: date
    period_to: date

    # The PRINTED ratings — a snapshot, not a live view (D11). Prefilled from the most
    # recent completed review, overridable at issuing; the review stays untouched.
    punctuality: Optional[str] = None        # RATING_SCALE vocabulary
    reliability: Optional[str] = None
    rating_source: str                       # see RATING_SOURCES (D10)
    # Set when the prefill came from a review — which one, for the audit trail.
    source_review_id: Optional[int] = Field(default=None, foreign_key="annual_reviews.id")

    # Free text "besonders hervorzuheben".
    highlights: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # The skills PRINTED on this certificate — frozen copy of employee.skills_acquired
    # at issuing time (D12). Same shape: [{skill, acquired_on, note}].
    skills_snapshot: list = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )

    # A voluntary certificate is issued because the employee WANTS it — recorded at
    # issuing (the issued_at timestamp doubles as the consent date). Never auto-sent.
    employee_requested: bool = Field(default=True)

    # OneDrive link to the signed, filed copy — link, not upload (4e storage decision).
    document_url: Optional[str] = None
