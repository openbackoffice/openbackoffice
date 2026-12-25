"""
HR notifications (Session 4f): when an employee completes a self-service flow
(leave request filed / review prep finished), the tenant's designated user gets
an email — "nach Beendigung Mail-Benachrichtigung an den im Tenant hinterlegten
User" (the operator). tenant B -> a colleague, tenant A -> a colleague/the operator; configured per tenant
in Settings -> Company.

Deliberately NOT here (scope decision 2026-07-16): any mail to employees
themselves — process updates stay manual for now.

Delivery is best-effort: a notification failure must never fail the employee's
submission, so everything is logged, nothing raised. Same dev fallback as
password reset: without SMTP config the mail is logged instead of sent.
"""
import logging
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.tenant import Tenant
from app.models.user import User
from app.services.email import _env, send_email
from app.services.system_email import SystemEmailConfig, env_config

logger = logging.getLogger(__name__)

# Lives in tenants.settings JSON next to leave_working_days — a per-tenant
# operational setting, not a schema column.
HR_NOTIFY_SETTINGS_KEY = "hr_notify_user_id"


async def resolve_hr_notify_user(session: AsyncSession, tenant: Tenant) -> Optional[User]:
    """The user configured to receive this tenant's HR notifications, or None
    (unset, unknown id, or deactivated user — each logged, never raised)."""
    user_id = (tenant.settings or {}).get(HR_NOTIFY_SETTINGS_KEY)
    if not user_id:
        logger.warning(
            "No HR notify user configured for tenant %s — notification skipped", tenant.name
        )
        return None
    user = (await session.exec(select(User).where(User.id == user_id))).first()
    if not user or not user.is_active:
        logger.warning(
            "HR notify user %s for tenant %s is missing or inactive — notification skipped",
            user_id, tenant.name,
        )
        return None
    return user


def _send_notification(
    to_user: User,
    subject: str,
    template_name: str,
    context: dict,
    config: Optional[SystemEmailConfig] = None,
) -> None:
    """Render + send one notification. Sync (smtplib) — callers wrap in
    run_in_threadpool. Never raises.

    Since Session 21 the config is handed in by the caller (which holds a
    session and can read the stored credentials); omitting it falls back to
    `.env`, which is what keeps this callable from anywhere.
    """
    config = config or env_config()
    if not config.configured:
        logger.warning(
            "System email not configured — would have sent '%s' to %s", subject, to_user.email
        )
        return
    try:
        template = _env.get_template(template_name)
        html_body = template.render(recipient_name=to_user.name, **context)
        send_email(to_user.email, subject, html_body, context["text_body"], config)
    except Exception:
        # Best-effort by design: the employee's submission already succeeded.
        logger.exception("Failed to send HR notification '%s' to %s", subject, to_user.email)


def send_leave_request_submitted(
    to_user: User,
    employee_name: str,
    tenant_display_name: str,
    leave_type_name: str,
    start_date: date,
    end_date: date,
    workdays: Decimal,
    peak_season_conflict: bool,
    accrual_shortfall_days: Optional[Decimal],
    config: Optional[SystemEmailConfig] = None,
) -> None:
    # The consolidated inbox hosts the approval queue (feedback 2026-07-19).
    approvals_link = f"{settings.frontend_base_url}/staff/inbox"
    warnings = []
    if peak_season_conflict:
        warnings.append("falls into a peak season")
    if accrual_shortfall_days:
        warnings.append(f"runs {accrual_shortfall_days} day(s) ahead of accrual")
    warning_line = f" Note: {'; '.join(warnings)}." if warnings else ""
    text_body = (
        f"Hi {to_user.name},\n\n"
        f"{employee_name} ({tenant_display_name}) has filed a leave request via their "
        f"self-service link:\n\n"
        f"  {leave_type_name}: {start_date.isoformat()} to {end_date.isoformat()} "
        f"({workdays} working day(s)){warning_line}\n\n"
        f"Review it in the approval queue:\n{approvals_link}\n"
    )
    _send_notification(
        to_user,
        f"Leave request from {employee_name} ({tenant_display_name})",
        "leave_request_submitted_email.html.jinja",
        {
            "employee_name": employee_name,
            "tenant_display_name": tenant_display_name,
            "leave_type_name": leave_type_name,
            "start_date": start_date,
            "end_date": end_date,
            "workdays": workdays,
            "warnings": warnings,
            "approvals_link": approvals_link,
            "text_body": text_body,
        },
        config,
    )


def send_onboarding_submitted(
    to_user: User,
    employee_name: str,
    tenant_display_name: str,
    employee_id: int,
    field_count: int,
    include_competency_check: bool,
    config: Optional[SystemEmailConfig] = None,
) -> None:
    """Session 26. The third HR trigger, same best-effort contract as the two above.

    The wording matters: it says nothing has been written yet, because that is
    the whole design and an HR user who assumes otherwise would stop checking.
    """
    review_link = f"{settings.frontend_base_url}/staff/{employee_id}"
    check_line = (
        "The form included a skills check; the result is on the same page.\n\n"
        if include_competency_check else ""
    )
    text_body = (
        f"Hi {to_user.name},\n\n"
        f"{employee_name} ({tenant_display_name}) has completed their onboarding form "
        f"via the link you sent ({field_count} field(s) filled in).\n\n"
        f"Nothing has been written to the personnel record yet — open the file to "
        f"compare and transfer the fields you want to keep.\n\n"
        f"{check_line}"
        f"{review_link}\n"
    )
    _send_notification(
        to_user,
        f"Onboarding submission from {employee_name} ({tenant_display_name})",
        "onboarding_submitted_email.html.jinja",
        {
            "employee_name": employee_name,
            "tenant_display_name": tenant_display_name,
            "include_competency_check": include_competency_check,
            "review_link": review_link,
            "text_body": text_body,
        },
        config,
    )


def send_review_prep_completed(
    to_user: User,
    employee_name: str,
    tenant_display_name: str,
    review_year: int,
    employee_id: int,
    config: Optional[SystemEmailConfig] = None,
) -> None:
    review_link = f"{settings.frontend_base_url}/staff/{employee_id}?tab=reviews"
    text_body = (
        f"Hi {to_user.name},\n\n"
        f"{employee_name} ({tenant_display_name}) has completed their preparation for "
        f"the {review_year} annual review via their self-service link.\n\n"
        f"Their input is now released to the manager side:\n{review_link}\n"
    )
    _send_notification(
        to_user,
        f"Review prep completed — {employee_name} ({tenant_display_name})",
        "review_prep_completed_email.html.jinja",
        {
            "employee_name": employee_name,
            "tenant_display_name": tenant_display_name,
            "review_year": review_year,
            "review_link": review_link,
            "text_body": text_body,
        },
        config,
    )
