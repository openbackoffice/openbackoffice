from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

# What a magic link lets the employee do. One purpose per token — a link is an
# invitation to ONE process, not a session.
TOKEN_PURPOSES = ["leave_request", "review_prep", "onboarding"]


class StaffAccessToken(SQLModel, table=True):
    """Self-service magic link (Session 4f).

    Sent to an employee via WhatsApp/mail by one of the three ERP users; opening
    /self/{token} lets them run exactly one HR process (file a leave request or
    fill their review prep) without a login. THE TOKEN IS THE IDENTITY, so:

    - only sha256(token) is stored (same rationale as users.password_reset_token_hash:
      the plaintext is a high-entropy secrets.token_urlsafe(32) value, sha256 lookup
      is enough — and a DB leak exposes no usable links);
    - hard expiry (default 48h, the operator’s "gültig z.B. 2 Tage");
    - single-use: the FINAL submission stamps used_at and kills the link. Viewing
      and saving a review-prep draft do NOT consume it (scope-sync 2026-07-19) —
      a forwarded/leaked link dies with first use, but multi-sitting prep works;
    - revocable at any time (revoked_at) from the employee page.

    The plaintext link is shown exactly once, at creation — it cannot be recovered,
    only replaced.
    """
    __tablename__ = "staff_access_tokens"

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    purpose: str  # see TOKEN_PURPOSES

    # Pinned at creation for review_prep tokens (NULL for leave_request): the link
    # targets the review the admin sent it for, even if another one gets opened
    # before it is used.
    annual_review_id: Optional[int] = Field(default=None, foreign_key="annual_reviews.id")

    # Pinned at creation for onboarding tokens (NULL for the other two, Session
    # 26): whether this link carries a skills check. Same "decided when the link
    # is made" reasoning as annual_review_id above — HR ticks the box for the
    # role in front of them, and the link keeps meaning that even if somebody
    # changes their mind later. There is no role master to hang it off:
    # `position` is free text.
    include_competency_check: Optional[bool] = Field(default=None)

    token_hash: str = Field(unique=True, index=True)  # sha256 hex, never the plaintext
    expires_at: datetime
    used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    created_by_user_id: int = Field(foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
