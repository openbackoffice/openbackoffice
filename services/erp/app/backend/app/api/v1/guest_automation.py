"""
Guest-communication automation API (Session 9, D30–D33).

Cross-tenant in the rentals style (module class 5): templates and per-booking
activation are visible and editable for all three users regardless of active
company; by-id access checks existence only. Template editing is open to all
users — the checklist-template precedent (test round 2026-07-23 revised the
admin gate away).

Route layout: literal /guest-templates routes live here; the per-booking
routes extend the /bookings path space with /automation suffixes — no overlap
with the bookings router's /{booking_id} routes.
"""
from datetime import date, datetime
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.booking import Booking
from app.models.guest_message import (
    ASSISTED_TOUCHPOINTS,
    AUTO_TOUCHPOINTS,
    AUTOMATION_MODES,
    GUEST_TOUCHPOINTS,
    MANUAL_TOUCHPOINTS,
    SCHEDULED_TOUCHPOINTS,
    GuestMessageSend,
    GuestMessageTemplate,
)
from app.models.property import Property
from app.models.tenant import Tenant
from app.models.user import User
from app.services import guest_automation, guest_crm, rental_templates
from app.services.guest_automation import (
    BEDS_TOUCHPOINT,
    KNOWN_PLACEHOLDERS,
    account_for_property,
    active_touchpoints,
    render_placeholders,
    render_team_signature,
    resolve_template,
    touchpoint_schedule,
    unknown_placeholders,
    window_state,
)
from app.services import instance_arming

router = APIRouter(tags=["guest-automation"])

# The order the booking page lists the touchpoints in. The bed-question mail
# replaces "7 days before arrival" on a studio, so it stands in that place
# rather than after the review request (found in the RENT-FIN-3 browser check).
_LISTING_ORDER = [
    listed
    for touchpoint in GUEST_TOUCHPOINTS
    if touchpoint != BEDS_TOUCHPOINT
    for listed in ((touchpoint, BEDS_TOUCHPOINT) if touchpoint == "before_7d" else (touchpoint,))
]


# ── Schemas ──────────────────────────────────────────────────────


class GuestTemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    property_id: Optional[int] = None        # NULL = global default (D30)
    touchpoint: str
    subject: str
    body_html: str
    # GS-1: German version; empty = the English text goes to German guests too.
    subject_de: Optional[str] = None
    body_html_de: Optional[str] = None


class GuestTemplateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: Optional[int]
    property_name: Optional[str]             # resolved for the editor list
    touchpoint: str
    subject: str
    body_html: str
    subject_de: Optional[str]
    body_html_de: Optional[str]
    updated_at: datetime


class SuggestedTemplateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    touchpoint: str
    subject: str
    body_html: str
    subject_de: str
    body_html_de: str


class GuestTemplatesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    templates: list[GuestTemplateOut]
    touchpoints: list[str]
    manual_touchpoints: list[str]
    placeholders: list[str]
    #: The researched starting texts (Session 21). Shipped with the list rather
    #: than behind their own endpoint so the editor can offer "use the suggested
    #: text" on any scope without a second round trip — including a property
    #: override, which the seeding migration deliberately did not touch.
    suggestions: list[SuggestedTemplateOut]


class AutomationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str
    # Only read (and required non-empty) in custom mode.
    touchpoints: Optional[list[str]] = None


class TouchpointStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    touchpoint: str
    # False when the schedule drops it (during_stay on a <3-night stay, D31).
    applicable: bool
    enabled: bool
    # True for touchpoints the runner never sends on its own (D127) — the screen
    # renders a send button for those instead of a schedule.
    manual: bool
    #: RENT-FIN-3: goes on its own without a series (the bed-question mail on
    #: a unit whose bed can be split). Off per booking with
    #: `auto_followups_off`.
    automatic: bool = False
    due_date: Optional[date]
    last_valid_date: Optional[date]
    # off | manual | scheduled | due | sent | failed | skipped | window_missed
    state: str
    sent_at: Optional[datetime]
    mail_id: Optional[int]
    error: Optional[str]
    #: How a `sent` row came about (GUEST-COMM-2): "email" | "manual", None
    #: before anything was sent. "manual" = pasted into a chat by a person.
    sent_via: Optional[str] = None
    #: Who marked it as sent by hand; None for mails.
    marked_by_name: Optional[str] = None
    template_source: Optional[str]           # "property" | "default" | None
    #: Placeholders this touchpoint's template uses that would render EMPTY for
    #: this booking — a valid template that is nonetheless incomplete here
    #: (Session 21, found in the browser: "our guest booklet: " and then nothing,
    #: on a property with no booklet link).
    empty_placeholders: list[str] = []


class ManualSendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Required to send a touchpoint that already went out. A guest receiving the
    #: same booklet mail twice is a small embarrassment, but it is one the API
    #: should make somebody ask for rather than allow on a double-click.
    confirm_resend: bool = False


class AutomationPrerequisitesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    guest_email: bool
    #: There is an address AND it looks like one (GL-1b). False = the card
    #: offers copying as the way, not an error (GUEST-COMM-2: Airbnb guests).
    guest_email_valid: bool
    guest_name: bool
    status_ok: bool
    account_configured: bool


class AutomationStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    mode: str
    touchpoints_selected: list[str]
    prerequisites: AutomationPrerequisitesOut
    touchpoints: list[TouchpointStatusOut]


class AutomationPreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    touchpoint: str
    to_addr: Optional[str]
    subject: str
    body_html: str
    signature_html: str
    template_source: str                     # "property" | "default"
    #: 'en' | 'de' — the language the guest would get (GS-1).
    language: str
    #: GUEST-COMM-2: the same message as plain text for the Airbnb chat or
    #: WhatsApp — links spelled out, team signature as text, no subject.
    chat_text: str
    #: BTC-PHANTOM-1: the Bitcoin link does not exist yet, the texts carry the
    #: sample in its place. It is made when the message is sent or copied.
    sample_link: bool = False
    #: RENT-FIN-3: what the person should know before sending, in words (the
    #: payment reminder: no card link pasted yet, no bank account in Settings,
    #: no NightsBridge link on record). Empty for the other touchpoints.
    warnings: list[str] = []


class BalanceReminderIn(BaseModel):
    """RENT-FIN-3: the payment reminder as the person sends it. The card link
    is the fresh one they made in NightsBridge; Bitcoin is off unless ticked
    (the operator, scope sync 2026-12-03)."""
    model_config = ConfigDict(extra="forbid")
    card_link: str = ""
    include_bitcoin: bool = False
    #: Only one reminder per stay; a second one must be asked for.
    confirm_resend: bool = False


class FollowupOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str                       # reminder | contact | release
    due_on: date
    task_id: Optional[int]
    closed_at: Optional[datetime]
    note: Optional[str]


class BalanceReminderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    booking_id: int
    #: A reminder makes sense now: we collect, confirmed, not arrived, open.
    applies: bool
    #: Why not, in words, when `applies` is false.
    reason: Optional[str]
    open_amount: Optional[str]
    #: The day of the newest NightsBridge card link, if one came in.
    link_sent_on: Optional[date]
    #: The day the ERP asks for the reminder (task + mail + bell).
    reminder_day: Optional[date]
    sent_at: Optional[datetime]
    #: email | manual (marked as sent, e.g. by WhatsApp)
    sent_channel: Optional[str]
    #: The error of a failed send, until one succeeds.
    last_error: Optional[str]
    guest_email: Optional[str]
    guest_email_valid: bool
    auto_followups_off: bool
    followups: list[FollowupOut]


# ── Templates (D30: global default + property override) ──────────


@router.get("/guest-templates", response_model=GuestTemplatesResponse)
async def list_guest_templates(
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    # Property-pinned templates belong to that property's company; a NULL
    # property_id is shared configuration. F1: a one-company user must not see
    # another company's pinned templates (nor their property names).
    allowed_props = (await session.exec(
        select(Property.id).where(tenant_scope(Property, perms))
    )).all()
    result = await session.exec(
        select(GuestMessageTemplate, Property)
        .join(Property, Property.id == GuestMessageTemplate.property_id, isouter=True)
        .where(
            (GuestMessageTemplate.property_id.is_(None))
            | (GuestMessageTemplate.property_id.in_(allowed_props or [0]))
        )
        .order_by(GuestMessageTemplate.property_id.nulls_first(), GuestMessageTemplate.id)
    )
    templates = [
        GuestTemplateOut(
            id=tpl.id,
            property_id=tpl.property_id,
            property_name=prop.name if prop else None,
            touchpoint=tpl.touchpoint,
            subject=tpl.subject,
            body_html=tpl.body_html,
            subject_de=tpl.subject_de,
            body_html_de=tpl.body_html_de,
            updated_at=tpl.updated_at,
        )
        for tpl, prop in result.all()
    ]
    return GuestTemplatesResponse(
        templates=templates,
        touchpoints=GUEST_TOUCHPOINTS,
        manual_touchpoints=MANUAL_TOUCHPOINTS,
        placeholders=KNOWN_PLACEHOLDERS,
        suggestions=[
            SuggestedTemplateOut(
                touchpoint=s.touchpoint, subject=s.subject, body_html=s.body_html,
                subject_de=s.subject_de, body_html_de=s.body_html_de,
            )
            for s in rental_templates.GUEST_TEMPLATES
        ],
    )


@router.put("/guest-templates", response_model=GuestTemplateOut)
async def upsert_guest_template(
    body: GuestTemplateIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """One template per (scope, touchpoint) — PUT is the natural verb, the
    editor always works on that logical slot."""
    if body.touchpoint not in GUEST_TOUCHPOINTS:
        raise HTTPException(422, f"touchpoint must be one of: {', '.join(GUEST_TOUCHPOINTS)}")
    if not body.subject.strip() or not body.body_html.strip():
        raise HTTPException(422, "subject and body_html must not be empty")
    unknown = unknown_placeholders(
        body.subject, body.body_html, body.subject_de or "", body.body_html_de or ""
    )
    if unknown:
        raise HTTPException(
            422,
            "Unknown placeholder(s): "
            + ", ".join(f"{{{{{name}}}}}" for name in unknown)
            + ". Available: " + ", ".join(f"{{{{{name}}}}}" for name in KNOWN_PLACEHOLDERS),
        )
    prop = None
    if body.property_id is not None:
        prop = await session.get(Property, body.property_id)
        if not prop:
            raise HTTPException(404, "Property not found")
        assert_tenant_allowed(prop.tenant_id, perms)

    result = await session.exec(
        select(GuestMessageTemplate).where(
            GuestMessageTemplate.touchpoint == body.touchpoint,
            GuestMessageTemplate.property_id == body.property_id
            if body.property_id is not None
            else GuestMessageTemplate.property_id.is_(None),
        )
    )
    tpl = result.first()
    if tpl is None:
        tpl = GuestMessageTemplate(
            property_id=body.property_id,
            touchpoint=body.touchpoint,
            subject=body.subject,
            body_html=body.body_html,
            subject_de=_blank_to_none(body.subject_de),
            body_html_de=_blank_to_none(body.body_html_de),
            created_by_user_id=user.id,
        )
    else:
        tpl.subject = body.subject
        tpl.body_html = body.body_html
        tpl.subject_de = _blank_to_none(body.subject_de)
        tpl.body_html_de = _blank_to_none(body.body_html_de)
        tpl.updated_at = datetime.utcnow()
    session.add(tpl)
    await session.commit()
    await session.refresh(tpl)
    return GuestTemplateOut(
        id=tpl.id,
        property_id=tpl.property_id,
        property_name=prop.name if prop else None,
        touchpoint=tpl.touchpoint,
        subject=tpl.subject,
        body_html=tpl.body_html,
        subject_de=tpl.subject_de,
        body_html_de=tpl.body_html_de,
        updated_at=tpl.updated_at,
    )


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    """The rich-text editor sends "<p></p>" for an emptied field; both that and
    whitespace mean "no German version", so the English one is used."""
    if value is None:
        return None
    stripped = value.strip()
    return None if stripped in ("", "<p></p>", "<p><br></p>") else value


@router.delete("/guest-templates/{template_id}", status_code=204)
async def delete_guest_template(
    template_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Removing a property override falls the property back to the global set;
    removing a global template makes the touchpoint fail visibly at send time
    (and retry while its window is open) rather than silently skip."""
    tpl = await session.get(GuestMessageTemplate, template_id)
    if not tpl:
        raise HTTPException(404, "Template not found")
    if tpl.property_id is not None:
        # F1: a pinned template belongs to its property's company.
        prop = await session.get(Property, tpl.property_id)
        if prop is None:
            raise HTTPException(404, "Template not found")
        assert_tenant_allowed(prop.tenant_id, perms)
    await session.delete(tpl)
    await session.commit()


# ── Per-booking activation + status ──────────────────────────────


def _bad_address(email: str) -> str:
    """Refused before any mail server sees it: a stored address that bookings.py
    would no longer accept (saved before the shape check existed)."""
    return (
        f"The guest email \"{email}\" is not an email address. "
        "Correct it on the booking, then send again."
    )


async def _get_booking(session: AsyncSession, booking_id: int) -> Booking:
    booking = await session.get(Booking, booking_id)
    if not booking:
        raise HTTPException(404, "Booking not found")
    return booking


async def _require_booking(
    session: AsyncSession, booking_id: int, perms: Permissions
) -> Booking:
    """By id, and only in a company the caller holds (the bookings router's
    gate: the company comes from the property)."""
    booking = await _get_booking(session, booking_id)
    prop = await session.get(Property, booking.property_id)
    if prop is None:
        raise HTTPException(404, "Booking not found")
    assert_tenant_allowed(prop.tenant_id, perms)
    return booking


async def _automation_status(
    session: AsyncSession, booking: Booking
) -> AutomationStatusOut:
    prop = await session.get(Property, booking.property_id)
    schedule = touchpoint_schedule(booking.check_in, booking.check_out)
    active = set(active_touchpoints(booking))
    account = await account_for_property(session, prop) if prop else None

    from app.models.person import Person

    person = (
        await session.get(Person, booking.crm_person_id)
        if booking.crm_person_id else None
    )
    values, language = (
        await guest_automation.render_context(session, booking, prop, person)
        if prop else ({}, "en")
    )

    result = await session.exec(
        select(GuestMessageSend).where(GuestMessageSend.booking_id == booking.id)
    )
    sends = {row.touchpoint: row for row in result.all()}
    marker_ids = {row.marked_by_user_id for row in sends.values() if row.marked_by_user_id}
    marker_names = {
        u.id: u.name
        for u in (await session.exec(select(User).where(User.id.in_(marker_ids)))).all()
    } if marker_ids else {}
    now_local = guest_automation.local_now()

    # GS-IND-OFF: a manual touchpoint that is not offered is not listed at
    # all, so the card has no button for it (the reminder with the online
    # indemnity off). Its send-log row, if any, stays in the database.
    offered = set(await guest_automation.offered_manual_touchpoints(session))
    # RENT-FIN-3: on a unit whose bed can be split, the bed-question mail is
    # the pre-arrival mail and is listed in its place (also once sent, should
    # follow-ups be switched off afterwards).
    beds_row = sends.get(BEDS_TOUCHPOINT)
    beds = guest_automation.beds_mail_applies(booking, prop) or (
        beds_row is not None and beds_row.status == "sent"
    )
    beds_window = guest_automation.beds_window(booking) if beds else None
    if beds_window is not None and guest_automation.beds_mail_applies(booking, prop):
        active.add(BEDS_TOUCHPOINT)
    touchpoint_rows: list[TouchpointStatusOut] = []
    for touchpoint in _LISTING_ORDER:
        if touchpoint in MANUAL_TOUCHPOINTS and touchpoint not in offered:
            continue
        if touchpoint in ASSISTED_TOUCHPOINTS:
            continue  # the payment reminder has its own panel and endpoints
        if (touchpoint == "before_7d" and beds) or (touchpoint == BEDS_TOUCHPOINT and not beds):
            continue
        window = beds_window if touchpoint == BEDS_TOUCHPOINT else schedule.get(touchpoint)
        row = sends.get(touchpoint)
        template = await resolve_template(session, booking.property_id, touchpoint)
        template_source = None
        empty: list[str] = []
        if template is not None:
            template_source = "property" if template.property_id is not None else "default"
            empty = guest_automation.empty_placeholders(
                *guest_automation.template_texts(template, language), values
            )

        is_manual = touchpoint in MANUAL_TOUCHPOINTS

        if row is not None:
            state = row.status  # sent | failed | skipped
        elif is_manual:
            # Never "scheduled" and never "off": it is always available, it just
            # waits for somebody to press the button.
            state = "manual"
        elif window is None:
            state = "off"      # not applicable for this stay length
        elif touchpoint not in active:
            state = "off"
        else:
            state = {
                "pending": "scheduled",
                "due": "due",
                "missed": "window_missed",
            }[window_state(window, now_local)]

        touchpoint_rows.append(TouchpointStatusOut(
            touchpoint=touchpoint,
            # A manual touchpoint applies to every stay — it has no window to
            # fall outside of.
            applicable=is_manual or window is not None,
            enabled=is_manual or touchpoint in active,
            manual=is_manual,
            automatic=touchpoint in AUTO_TOUCHPOINTS,
            due_date=window.due if window else None,
            last_valid_date=window.last_valid if window else None,
            state=state,
            sent_at=row.sent_at if row else None,
            mail_id=row.mail_id if row else None,
            error=row.error if row else None,
            sent_via=row.channel if row and row.status == "sent" else None,
            marked_by_name=marker_names.get(row.marked_by_user_id) if row else None,
            template_source=template_source,
            empty_placeholders=empty,
        ))

    return AutomationStatusOut(
        booking_id=booking.id,
        mode=booking.automation_mode,
        touchpoints_selected=list(booking.automation_touchpoints or []),
        prerequisites=AutomationPrerequisitesOut(
            guest_email=bool(booking.guest_email),
            guest_email_valid=bool(booking.guest_email)
            and guest_crm.looks_like_email(booking.guest_email),
            guest_name=bool(booking.guest_name and booking.guest_name.strip()),
            status_ok=booking.status in ("confirmed", "completed"),
            account_configured=account is not None,
        ),
        touchpoints=touchpoint_rows,
    )


@router.get("/bookings/{booking_id}/automation", response_model=AutomationStatusOut)
async def get_booking_automation(
    booking_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    return await _automation_status(session, booking)


@router.patch("/bookings/{booking_id}/automation", response_model=AutomationStatusOut)
async def patch_booking_automation(
    booking_id: int,
    body: AutomationPatch,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    booking = await _require_booking(session, booking_id, perms)
    if body.mode not in AUTOMATION_MODES:
        raise HTTPException(422, f"mode must be one of: {', '.join(AUTOMATION_MODES)}")

    if body.mode != "off":
        # Status first (the fundamental refusal), then guest data — a blocked
        # owner block should hear "blocked", not "no guest email".
        if booking.status not in ("confirmed", "completed"):
            raise HTTPException(
                422, f"Cannot activate on a {booking.status} booking"
            )
        # NEVER activate a series that cannot address its guest properly.
        if not booking.guest_email:
            raise HTTPException(
                422, "Cannot activate: the booking has no guest email"
            )
        if not guest_crm.looks_like_email(booking.guest_email):
            raise HTTPException(422, f"Cannot activate: {_bad_address(booking.guest_email)}")
        if not (booking.guest_name and booking.guest_name.strip()):
            raise HTTPException(
                422, "Cannot activate: the booking has no guest name"
            )

    if body.mode == "custom":
        chosen = body.touchpoints or []
        if not chosen:
            raise HTTPException(
                422, "custom mode needs at least one touchpoint, or set mode off"
            )
        invalid = [t for t in chosen if t not in SCHEDULED_TOUCHPOINTS]
        if invalid:
            # Naming a manual touchpoint here is refused rather than dropped: a
            # selection the runner would silently ignore looks, on the screen,
            # exactly like one it honours (Session 21).
            raise HTTPException(
                422,
                f"Unknown or manual-only touchpoint(s): {', '.join(invalid)}. "
                f"The series covers: {', '.join(SCHEDULED_TOUCHPOINTS)}",
            )
        # De-dup, keep canonical order.
        booking.automation_touchpoints = [t for t in SCHEDULED_TOUCHPOINTS if t in chosen]

    booking.automation_mode = body.mode
    booking.updated_at = datetime.utcnow()
    session.add(booking)
    await session.commit()
    await session.refresh(booking)
    return await _automation_status(session, booking)


@router.get(
    "/bookings/{booking_id}/automation/preview/{touchpoint}",
    response_model=AutomationPreviewOut,
)
async def preview_booking_automation(
    booking_id: int,
    touchpoint: str,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Exactly what the guest would receive, rendered with the booking's real
    values — the trust anchor of the whole feature. One exception: where the
    Bitcoin link does not exist yet, the sample stands in for it. A preview
    makes nothing (BTC-PHANTOM-1); the send does."""
    if touchpoint not in GUEST_TOUCHPOINTS:
        raise HTTPException(422, f"touchpoint must be one of: {', '.join(GUEST_TOUCHPOINTS)}")
    booking = await _require_booking(session, booking_id, perms)
    return await _preview(session, booking, touchpoint, for_guest=False)


@router.post(
    "/bookings/{booking_id}/automation/chat-text/{touchpoint}",
    response_model=AutomationPreviewOut,
)
async def chat_text_for_guest(
    booking_id: int,
    touchpoint: str,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The preview for "Copy for chat" (GUEST-COMM-2): the text goes to the
    guest, so a Bitcoin link it carries is made now and counts as shared. A
    POST, because unlike the preview it writes (BTC-PHANTOM-1)."""
    if touchpoint not in GUEST_TOUCHPOINTS:
        raise HTTPException(422, f"touchpoint must be one of: {', '.join(GUEST_TOUCHPOINTS)}")
    booking = await _require_booking(session, booking_id, perms)
    return await _preview(session, booking, touchpoint, for_guest=True)


async def _preview(
    session: AsyncSession, booking: Booking, touchpoint: str, *, for_guest: bool,
    context: Optional[tuple[dict, str]] = None,
) -> AutomationPreviewOut:
    """`context` = (values, language) already built by the caller (RENT-FIN-3:
    the payment reminder adds its own values to the usual ones)."""
    booking_id = booking.id
    prop = await session.get(Property, booking.property_id)
    template = await resolve_template(session, booking.property_id, touchpoint)
    if template is None:
        raise HTTPException(404, "No template configured for this touchpoint")
    template_source = "property" if template.property_id is not None else "default"

    from app.models.person import Person

    tenant = await session.get(Tenant, prop.tenant_id)
    account = await account_for_property(session, prop)
    # Bookings carry one free-text guest_name; the linked CRM person (if any)
    # supplies the real first name, exactly like the runner does.
    person = (
        await session.get(Person, booking.crm_person_id)
        if booking.crm_person_id else None
    )
    # The preview is the more important of the two placeholder paths: the send
    # path getting the building's address right but the preview showing a gap
    # would undermine exactly the trust this route exists for.
    if context is not None:
        values, language = context
    else:
        values, language = await guest_automation.render_context(session, booking, prop, person)
    subject_src, body_src = guest_automation.template_texts(template, language)
    # The preview shows what the guest would get, the ask already dropped where
    # the indemnity is in — the two must not differ, or the preview stops being
    # worth looking at.
    body_src = await guest_automation.without_answered_indemnity(session, booking_id, body_src)
    if for_guest:
        values, link_id = await guest_automation.with_pay_link(
            session, booking_id, values, language, subject_src, body_src
        )
        await guest_automation.mark_pay_link_shared(session, link_id)
    signature_html = signature_text = ""
    if tenant and account:
        signature_html, signature_text = render_team_signature(tenant, account)
    body_rendered = render_placeholders(body_src, values, escape_html=True)
    subject = render_placeholders(subject_src, values, escape_html=False)
    return AutomationPreviewOut(
        touchpoint=touchpoint,
        to_addr=booking.guest_email,
        subject=subject,
        body_html=guest_automation.email_ready_html(body_rendered),
        signature_html=signature_html,
        template_source=template_source,
        language=language,
        chat_text=guest_automation.chat_text(body_rendered, signature_text),
        sample_link=guest_automation.contains_sample_link(subject, body_rendered),
    )


async def _require_markable(
    session: AsyncSession, booking: Booking, touchpoint: str
) -> None:
    """The refusals mark-sent shares with sending, minus the email: a booking
    without one is exactly the case this exists for (Airbnb)."""
    if touchpoint not in GUEST_TOUCHPOINTS:
        raise HTTPException(422, f"touchpoint must be one of: {', '.join(GUEST_TOUCHPOINTS)}")
    if (touchpoint in MANUAL_TOUCHPOINTS
            and touchpoint not in await guest_automation.offered_manual_touchpoints(session)):
        raise HTTPException(422, "This message is switched off in Settings > Instance")
    if booking.status not in ("confirmed", "completed"):
        raise HTTPException(422, f"Cannot mark a message on a {booking.status} booking")
    if touchpoint in ASSISTED_TOUCHPOINTS:
        return  # RENT-FIN-3: a reminder sent by WhatsApp counts as sent
    if touchpoint == BEDS_TOUCHPOINT:
        # RENT-FIN-3: the Airbnb case (no address): copied into the chat.
        if guest_automation.beds_window(booking) is None:
            raise HTTPException(422, "The bed question does not apply to a stay booked this late")
        return
    if (touchpoint not in MANUAL_TOUCHPOINTS
            and touchpoint not in touchpoint_schedule(booking.check_in, booking.check_out)):
        raise HTTPException(422, "This message does not apply to a stay this short")


@router.post(
    "/bookings/{booking_id}/automation/mark-sent/{touchpoint}",
    response_model=AutomationStatusOut,
)
async def mark_touchpoint_sent(
    booking_id: int,
    touchpoint: str,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """"I sent this by hand" (GUEST-COMM-2): the text was copied into the Airbnb
    chat or WhatsApp. Any touchpoint, scheduled ones included — the runner then
    leaves it alone, because the guest already has it.

    Refused when it is already sent: over a mail it would erase the record of
    that mail, over a manual mark it changes nothing. Undo is the DELETE."""
    booking = await _require_booking(session, booking_id, perms)
    await _require_markable(session, booking, touchpoint)
    existing = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == touchpoint,
        )
    )).first()
    if existing is not None and existing.status == "sent":
        how = "marked as sent by hand" if existing.channel == "manual" else "sent by email"
        when = f" on {existing.sent_at:%d %b %Y}" if existing.sent_at else ""
        raise HTTPException(409, f"Already {how}{when}")
    await guest_automation.mark_sent_manually(session, booking, touchpoint, user.id)
    booking = await _get_booking(session, booking_id)
    await _sync_followups(session, booking, touchpoint)
    return await _automation_status(session, booking)


async def _sync_followups(session: AsyncSession, booking: Booking, touchpoint: str) -> None:
    """RENT-FIN-3: a reminder marked (or unmarked) as sent moves the follow-up
    steps at once: the reminder task closes, the personal contact is planned."""
    if touchpoint not in ASSISTED_TOUCHPOINTS:
        return
    from app.services import rental_followups

    await rental_followups.sync_one(session, booking)
    await session.commit()


@router.delete(
    "/bookings/{booking_id}/automation/mark-sent/{touchpoint}",
    response_model=AutomationStatusOut,
)
async def unmark_touchpoint_sent(
    booking_id: int,
    touchpoint: str,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Take back a mark made by mistake. Only a MANUAL mark: an emailed row is
    the record of a real mail and stays. With the mark gone, a scheduled
    touchpoint is the runner's again — inside its window it is mailed."""
    if touchpoint not in GUEST_TOUCHPOINTS:
        raise HTTPException(422, f"touchpoint must be one of: {', '.join(GUEST_TOUCHPOINTS)}")
    booking = await _require_booking(session, booking_id, perms)
    row = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == touchpoint,
        )
    )).first()
    if row is None or row.channel != "manual":
        raise HTTPException(404, "No manual mark on this message")
    await session.delete(row)
    await session.commit()
    booking = await _get_booking(session, booking_id)
    await _sync_followups(session, booking, touchpoint)
    return await _automation_status(session, booking)


@router.post(
    "/bookings/{booking_id}/automation/send/{touchpoint}",
    response_model=AutomationStatusOut,
)
async def send_touchpoint_manually(
    booking_id: int,
    touchpoint: str,
    body: ManualSendIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Send a manual-only touchpoint now (D127).

    Only touchpoints the runner never owns are allowed. Letting this drive a
    scheduled one too would sound convenient and would hand the send log two
    authors for the same row — the automation would then look at a `sent` row it
    did not write and consider its window closed.
    """
    if touchpoint not in MANUAL_TOUCHPOINTS:
        raise HTTPException(
            422,
            f"Only these touchpoints are sent by hand: {', '.join(MANUAL_TOUCHPOINTS)}",
        )
    if touchpoint not in await guest_automation.offered_manual_touchpoints(session):
        raise HTTPException(
            422,
            "The online indemnity is switched off: guests sign the paper form at check-in, "
            "so the indemnity reminder is not sent. Switch it on in Settings > Instance.",
        )
    booking = await _require_booking(session, booking_id, perms)

    # Same order of refusals as activation: the fundamental one first.
    if booking.status not in ("confirmed", "completed"):
        raise HTTPException(422, f"Cannot send on a {booking.status} booking")
    if not booking.guest_email:
        raise HTTPException(422, "The booking has no guest email")
    if not guest_crm.looks_like_email(booking.guest_email):
        raise HTTPException(422, _bad_address(booking.guest_email))

    existing = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == touchpoint,
        )
    )).first()
    if existing is not None and existing.status == "sent" and not body.confirm_resend:
        when = f" on {existing.sent_at:%d %b %Y}" if existing.sent_at else ""
        raise HTTPException(
            409, f"Already sent{when} — confirm to send it again"
        )

    guest_email = booking.guest_email  # read before a failed send rolls back and expires it
    report = await guest_automation.send_touchpoint_now(session, booking, touchpoint)
    if report["failed"]:
        # The failure is already recorded in the send log; surface it here too so
        # the person who pressed the button is not left guessing.
        failure = report["details"][0] if report["details"] else {}
        detail = failure.get("error") or "Send failed"
        # A refused RECIPIENT is the booking's data, not an outage: 422, with
        # the server's words. Never 502 for it — behind the tunnel Cloudflare
        # replaces any 502 with its own "origin returned an invalid response"
        # page, and the reason never reaches the screen (booking 44, 2026-10-11).
        if failure.get("recipient_refused"):
            raise HTTPException(
                422,
                f"The mail server refused the guest address \"{guest_email}\": "
                f"{detail}. Correct the email on the booking and send again.",
            )
        raise HTTPException(502, f"Could not send: {detail}")

    booking = await _get_booking(session, booking_id)
    return await _automation_status(session, booking)


# ── RENT-FIN-3: the payment reminder (prepared here, sent by a person) ──


def _clean_card_link(value: str) -> str:
    """The fresh NightsBridge card link: one https address, nothing else. A
    link that is not one would be a dead button in the guest's mail."""
    link = (value or "").strip()
    parsed = urlparse(link)
    if (not link or parsed.scheme != "https" or not parsed.netloc
            or any(c.isspace() for c in link) or len(link) > 2000):
        raise HTTPException(
            422, "Paste the card payment link from NightsBridge (it starts with https://)"
        )
    return link


async def _reminder_out(
    session: AsyncSession, booking: Booking
) -> BalanceReminderOut:
    from app.services import booking_bitcoin, rental_followups

    status = await rental_followups.reminder_status(
        session, booking, booking_bitcoin.local_today()
    )
    return BalanceReminderOut(
        booking_id=booking.id,
        guest_email=booking.guest_email,
        guest_email_valid=bool(
            booking.guest_email and guest_crm.looks_like_email(booking.guest_email)
        ),
        auto_followups_off=booking.auto_followups_off,
        **{**status, "followups": [FollowupOut(**f) for f in status["followups"]]},
    )


@router.get("/bookings/{booking_id}/balance-reminder", response_model=BalanceReminderOut)
async def get_balance_reminder(
    booking_id: int,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The Payment reminder panel: does a reminder make sense, the amount,
    the NightsBridge link, when the ERP asks, whether it went out, and the
    follow-up steps with their tasks."""
    booking = await _require_booking(session, booking_id, perms)
    return await _reminder_out(session, booking)


@router.post(
    "/bookings/{booking_id}/balance-reminder/preview",
    response_model=AutomationPreviewOut,
)
async def preview_balance_reminder(
    booking_id: int,
    body: BalanceReminderIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Exactly what the guest would get, with the link as pasted. Writes
    nothing: a POST only because the link travels in the body. With Bitcoin
    ticked the sample link stands in, as in every preview (BTC-PHANTOM-1)."""
    from app.services import rental_followups

    booking = await _require_booking(session, booking_id, perms)
    link = (body.card_link or "").strip()
    warnings = []
    if not link:
        warnings.append("Paste the fresh card payment link from NightsBridge.")
    else:
        try:
            link = _clean_card_link(link)
        except HTTPException as exc:
            warnings.append(str(exc.detail))
    values, language = await rental_followups.reminder_context(
        session, booking, link, body.include_bitcoin
    )
    if not values.get("bank_details"):
        warnings.append(
            "No bank account in Settings > Company: the bank transfer lines will be empty."
        )
    if not values.get("link_sent_on"):
        warnings.append(
            "No NightsBridge card link is on record for this stay, so the sentence about "
            "the link the guest received has no date. Adjust the text or contact the "
            "guest personally."
        )
    out = await _preview(
        session, booking, rental_followups.REMINDER_TOUCHPOINT, for_guest=False,
        context=(values, language),
    )
    out.warnings = warnings
    return out


@router.post(
    "/bookings/{booking_id}/balance-reminder/send",
    response_model=BalanceReminderOut,
)
async def send_balance_reminder(
    booking_id: int,
    body: BalanceReminderIn,
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Send the prepared reminder now. Through `_send_touchpoint` → `send_mail`,
    the one send path with the central guard: outside production it sends
    nothing (mail-safety). One per stay unless confirmed again."""
    from app.services import rental_followups

    booking = await _require_booking(session, booking_id, perms)
    link = _clean_card_link(body.card_link)
    if booking.status != "confirmed":
        raise HTTPException(422, f"Cannot send a payment reminder on a {booking.status} booking")
    if not booking.guest_email:
        raise HTTPException(
            422, "The booking has no guest email. Copy the text into the chat instead."
        )
    if not guest_crm.looks_like_email(booking.guest_email):
        raise HTTPException(422, _bad_address(booking.guest_email))
    existing = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == rental_followups.REMINDER_TOUCHPOINT,
        )
    )).first()
    if existing is not None and existing.status == "sent" and not body.confirm_resend:
        when = f" on {existing.sent_at:%d %b %Y}" if existing.sent_at else ""
        raise HTTPException(409, f"Already sent{when}. Confirm to send it again.")

    guest_email = booking.guest_email  # read before a failed send expires it
    report = await rental_followups.send_reminder(session, booking, link, body.include_bitcoin)
    if report["failed"]:
        failure = report["details"][0] if report["details"] else {}
        detail = failure.get("error") or "Send failed"
        if failure.get("recipient_refused"):
            raise HTTPException(
                422,
                f"The mail server refused the guest address \"{guest_email}\": "
                f"{detail}. Correct the email on the booking and send again.",
            )
        raise HTTPException(502, f"Could not send: {detail}")
    booking = await _get_booking(session, booking_id)
    return await _reminder_out(session, booking)


@router.post(
    "/guest-automation/run",
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def run_guest_automation(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Manual trigger — same code path as the hourly scheduler job (mail-poll
    precedent). Report errors are plain strings; fine for 3 trusted users."""
    return await guest_automation.run_with_session(session)
