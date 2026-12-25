"""
Guest-communication automation (Session 9) — turns the per-booking activation
(off | full_series | custom, D30–D33) into actual mails through the one and
only send path, services/mail_smtp.send_mail().

Schedule semantics (D31 + scope-sync guarantees):

- before_7d    due check_in−7,  window closes check_in−4. Any later would
               crowd the day-before mail — and it keeps the promise that
               activating a booking 3 days before arrival never fires the
               "one week to go" mail after the fact.
- before_1d    due check_in−1,  window closes on the check-in day itself.
- during_stay  due mid-stay (check_in + nights//2), stays of 3+ nights only
               (D31 — four mails inside five days is the Overkill the operator
               ruled out); window closes on the last occupied night.
- after_3d     due check_out+3, window closes check_out+5.
- review_7d    due check_out+7, window closes check_out+10 (Session 21).

Plus one MANUAL touchpoint that this runner never sends: `on_booking` goes out
when somebody presses the button on the booking (D127). See
models/guest_message.py for why a date trigger cannot work for it.

A touchpoint becomes due at 09:00 business time (`business_tz`) on its due day and is retried
hourly while its window is open — that covers the dev PC being offline over a
weekend. Once a window closes unsent, the touchpoint is logged as `skipped`
and NEVER back-sent.

Account resolution never goes through "the active company" — a scheduler has
none (D29 lesson). The account is the property's tenant's mailbox, falling
back to the single configured account.

The signature is the configurable TEAM signature (D33), not a personal one:
tenants.settings["guest_signature"] = {"html": ..., "image_url": ...} — the
image slot is for the planned WhatsApp Business QR / invite link.
"""
import asyncio
import html as html_lib
import logging
import re
import smtplib  # the exception class only; sending goes through mail_smtp
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.timezone import business_tz
from app.models.booking import Booking
from app.models.guest_message import (
    ASSISTED_TOUCHPOINTS,
    AUTO_TOUCHPOINTS,
    MANUAL_TOUCHPOINTS,
    GuestMessageSend,
    GuestMessageTemplate,
)
from app.models.mail import Mail
from app.models.person import Person
from app.models.property import Property
from app.models.tenant import Tenant
from app.services.mail_accounts import (
    MailAccount,
    get_company_account_for_tenant,
    get_mail_accounts,
)
from app.services import guest_site, mail_crm_link, placeholders, property_tree
from app.services.mail_smtp import (
    MailSentButNotRecorded,
    html_to_text,
    send_mail,
)

logger = logging.getLogger(__name__)

SEND_FROM_HOUR = 9  # local wall-clock hour a due day becomes actionable

GUEST_SIGNATURE_SETTINGS_KEY = "guest_signature"

# One runner at a time (scheduler + boot + manual endpoint), same pattern as
# the mail poll lock.
_automation_lock = asyncio.Lock()


# ── Schedule (pure) ──────────────────────────────────────────────


@dataclass(frozen=True)
class TouchpointWindow:
    touchpoint: str
    due: date
    last_valid: date  # inclusive — after this day the touchpoint is skipped


def touchpoint_schedule(check_in: date, check_out: date) -> dict[str, TouchpointWindow]:
    """The four touchpoints of one stay, in canonical order. during_stay is
    absent entirely for stays under 3 nights (D31)."""
    nights = (check_out - check_in).days
    schedule: dict[str, TouchpointWindow] = {
        "before_7d": TouchpointWindow(
            "before_7d", check_in - timedelta(days=7), check_in - timedelta(days=4)
        ),
        "before_1d": TouchpointWindow(
            "before_1d", check_in - timedelta(days=1), check_in
        ),
    }
    if nights >= 3:
        due = check_in + timedelta(days=nights // 2)
        schedule["during_stay"] = TouchpointWindow(
            "during_stay", due, min(due + timedelta(days=2), check_out - timedelta(days=1))
        )
    schedule["after_3d"] = TouchpointWindow(
        "after_3d", check_out + timedelta(days=3), check_out + timedelta(days=5)
    )
    # The review ask, a clear week after the thank-you so the two never arrive
    # together. Airbnb's own review window is 14 days from check-out, so the
    # whole window here stays comfortably inside the period in which a review
    # can still be written.
    schedule["review_7d"] = TouchpointWindow(
        "review_7d", check_out + timedelta(days=7), check_out + timedelta(days=10)
    )
    return schedule


def active_touchpoints(booking: Booking) -> list[str]:
    """Which touchpoints the booking's activation covers, schedule-filtered
    (custom may name during_stay on a 2-night stay — the schedule drops it)."""
    schedule = touchpoint_schedule(booking.check_in, booking.check_out)
    if booking.automation_mode == "full_series":
        return list(schedule)
    if booking.automation_mode == "custom":
        chosen = set(booking.automation_touchpoints or [])
        return [t for t in schedule if t in chosen]
    return []


BEDS_TOUCHPOINT = "before_7d_beds"
BEDS_DAYS_BEFORE = 7


def beds_window(booking: Booking) -> Optional[TouchpointWindow]:
    """RENT-FIN-3 (E5): 7 days before arrival, or straight away for a stay
    booked later than that; open until the day before arrival (the guest is
    asked to answer by then). None when the stay was booked so late that not
    even one day is left: then housekeeping asks at the door."""
    due = booking.check_in - timedelta(days=BEDS_DAYS_BEFORE)
    made = (booking.created_at or datetime.utcnow()).date()
    if made > due:
        due = made
    last_valid = booking.check_in - timedelta(days=1)
    if due > last_valid:
        return None
    return TouchpointWindow(BEDS_TOUCHPOINT, due, last_valid)


def beds_mail_applies(booking: Booking, prop: Optional[Property]) -> bool:
    """Whether the automatic bed-question mail is this stay's pre-arrival mail.
    The ONE guest mail that is on without anybody switching it on (E6), so it
    has its own off switch per booking."""
    return bool(
        prop is not None and prop.bed_can_be_split
        and not booking.auto_followups_off
        and booking.status in ("confirmed", "completed")
    )


def window_state(window: TouchpointWindow, now_local: datetime) -> str:
    """'pending' (not yet due), 'due' (send now), or 'missed' (window closed)."""
    today = now_local.date()
    if today < window.due or (today == window.due and now_local.hour < SEND_FROM_HOUR):
        return "pending"
    if today > window.last_valid:
        return "missed"
    return "due"


def local_now() -> datetime:
    return datetime.now(business_tz())


# ── Placeholders ─────────────────────────────────────────────────

# The pattern itself now lives in services/placeholders.py — this module keeps
# only the guest-specific KNOWN SET and its value builder.

# Keys must stay in sync with placeholder_values(); the API exposes this list
# so the template editor can offer insert chips and validate on save.
KNOWN_PLACEHOLDERS = [
    "guest_name",
    "guest_first_name",
    "property_name",
    "property_address",
    "google_maps_url",
    "booklet_url",
    "check_in",
    "check_out",
    "nights",
    "guests_count",
    # GS-1 (2026-10-07): built from the unit's guest_slug + the guest's
    # language (services/guest_site.py); empty without a slug.
    "indemnity_url",
    # GS-1: the company's standard number (tenants.settings["contact"]).
    "contact_phone",
    "whatsapp_url",
    # GS-BTC: the guest's Bitcoin pay link, the Bitcoin price, and a ready
    # paragraph with both (services/booking_bitcoin.py). All are empty when
    # nothing is open, the link ran out, or Bitcoin is not set up.
    "bitcoin_pay_url",
    "bitcoin_amount",
    "bitcoin_offer",
    # GS-2: the last day the link works (14 days from making it on the bot,
    # never past the arrival day), as a date in the guest's language.
    "bitcoin_valid_until",
    # RENT-FIN-3: the payment reminder (`rental_followups.reminder_values`).
    # Filled for that mail only; elsewhere they render empty, and the status
    # screen says so like for any other gap.
    "balance_due",
    "payment_reference",
    "bank_details",
    "link_sent_on",
    "card_link",
]

#: Placeholders whose value is server-built HTML, inserted unescaped.
RAW_PLACEHOLDERS = frozenset({"bitcoin_offer", "bank_details"})
#: Placeholders that are legitimately empty and must not raise the "would
#: render as nothing" warning: the paragraph simply drops out of the mail.
OPTIONAL_PLACEHOLDERS = frozenset({"bitcoin_offer"})

_DATE_FORMAT = "%a, %d %b %Y"  # "Fri, 04 Dec 2026"

# GS-1: a German mail gets a German date ("Fr., 04. Dez. 2026"). Spelled out
# here rather than via setlocale: the container's locales are not part of the
# image contract, and a process-wide setlocale would change every other
# strftime in the backend as a side effect.
_DE_WEEKDAYS = ("Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So.")
_DE_MONTHS = ("Jan.", "Feb.", "März", "Apr.", "Mai", "Juni",
              "Juli", "Aug.", "Sept.", "Okt.", "Nov.", "Dez.")


def format_guest_date(day: date, language: str) -> str:
    if language == "de":
        return f"{_DE_WEEKDAYS[day.weekday()]}, {day.day:02d}. {_DE_MONTHS[day.month - 1]} {day.year}"
    return day.strftime(_DATE_FORMAT)


def placeholder_values(
    booking: Booking,
    prop: Property,
    person: Optional[Person] = None,
    *,
    root: Optional[Property] = None,
    tenant: Optional[Tenant] = None,
    indemnity_done: bool = False,
    guest_base: str = "",
) -> dict[str, str]:
    """Bookings carry ONE free-text guest_name (no first/last split like the
    CRM, the operator 2026-07-24) — so when the booking is linked to a CRM person,
    {{guest_first_name}} comes from her real first_name field; without a link
    it falls back to the first token of guest_name.

    `root` is the BUILDING the property belongs to (Session RS). Address, map
    link and booklet live on the building and are inherited by its units; after
    A.5 every booking sits on a unit, so without the root the first stay in a
    new apartment would send a confirmation with no address and no booklet —
    and `empty_placeholders` would warn about a gap that does not exist.

    Stays synchronous and session-free by design (it is called from render paths
    that have neither), so the CALLERS load the root. All four do.

    GS-1: with a `guest_slug` on the unit, {{booklet_url}} is the guest folder
    on the website in the guest's language and wins over the stored
    `guest_booklet_url` — the stored link stays the fallback for units the
    website does not (yet) cover. `tenant` supplies the contact placeholders;
    callers without one get them empty.

    GS-2: {{indemnity_url}} carries the stay's dates and the first name so the
    form opens prefilled, and the guest folder carries `indemnity=done` once
    the indemnity is matched (`indemnity_done`, loaded by `render_context`).
    The parameters ride only on the website's own links, never on a stored
    `guest_booklet_url` (a PDF does not read them). See guest_site.py.

    `guest_base` is the installation's guest site (NI-1 instance value,
    loaded by `render_context`). Empty = no website links, the stored booklet
    link is the only one.
    """
    nights = (booking.check_out - booking.check_in).days
    guest_name = (booking.guest_name or "").strip()
    first_name = guest_site.first_name_of(guest_name, person)
    inherited, _ = property_tree.effective_values(prop, root)
    language = guest_site.guest_language(person)
    links = guest_site.links_for(prop.guest_slug, language, base=guest_base)
    if links is not None:
        links = guest_site.for_booking(links, booking.check_in, booking.check_out, first_name, indemnity_done)
    contact = guest_site.contact_of(tenant)
    return {
        "guest_name": guest_name,
        "guest_first_name": first_name,
        # The unit's own name — a listing name is what the guest booked under.
        "property_name": prop.name,
        "property_address": inherited["address"] or "",
        "google_maps_url": inherited["google_maps_url"] or "",
        "booklet_url": (links.guest_folder if links else inherited["guest_booklet_url"]) or "",
        "check_in": format_guest_date(booking.check_in, language),
        "check_out": format_guest_date(booking.check_out, language),
        "nights": str(nights),
        "guests_count": str(booking.guests_count) if booking.guests_count else "",
        "indemnity_url": links.indemnity if links else "",
        # The bare number: the templates' sentences already say "call or
        # WhatsApp us on …"; the "(WhatsApp & call)" label is for signatures.
        "contact_phone": contact.phone,
        "whatsapp_url": contact.whatsapp_url,
    }


async def render_context(
    session: AsyncSession,
    booking: Booking,
    prop: Property,
    person: Optional[Person],
) -> tuple[dict[str, str], str]:
    """(placeholder values, guest language) for one booking — the single place
    that loads what `placeholder_values` needs (building root, company), so the
    send path, the preview and the status screen cannot drift apart.

    Writes nothing: without a live Bitcoin link the values carry the sample
    (booking_bitcoin.SAMPLE_LINK). Whatever sends the text calls
    `with_pay_link` first, for a template that needs one (BTC-PHANTOM-1)."""
    from app.services import booking_bitcoin, indemnity

    tenant = await session.get(Tenant, prop.tenant_id)
    done = booking.id is not None and booking.id in await indemnity.confirmed_for_bookings(session, [booking.id])
    values = placeholder_values(
        booking, prop, person,
        root=await property_tree.root_of(session, prop), tenant=tenant, indemnity_done=done,
        guest_base=await guest_site.base_url(session),
    )
    language = guest_site.guest_language(person)
    values.update(await booking_bitcoin.placeholder_values(session, booking, prop, language))
    return values, language


async def with_pay_link(
    session: AsyncSession,
    booking_id: int,
    values: dict[str, str],
    language: str,
    *texts: str,
) -> tuple[dict[str, str], Optional[int]]:
    """(values, link id) for a text that is about to go to the guest. Makes the
    Bitcoin link only when the texts carry it ({{bitcoin_pay_url}},
    {{bitcoin_offer}}); otherwise returns the values unchanged and no id. The
    caller marks the link shared once the text went out."""
    from app.services import booking_bitcoin

    if not booking_bitcoin.LINK_PLACEHOLDERS & set(used_placeholders(*texts)):
        return values, None
    booking = await session.get(Booking, booking_id)
    prop = await session.get(Property, booking.property_id) if booking else None
    if booking is None or prop is None:  # pragma: no cover - FK guarantees it
        return values, None
    link = await booking_bitcoin.prepare_link(session, booking, prop.tenant_id)
    link_id = link.id if link is not None else None
    fresh = await booking_bitcoin.placeholder_values(session, booking, prop, language)
    return {**values, **fresh}, link_id


async def mark_pay_link_shared(session: AsyncSession, link_id: Optional[int]) -> None:
    """Best effort, after the send row is committed (the `_link_to_guest`
    rule): a failure here must not turn a delivered mail into a retry."""
    if link_id is None:
        return
    from app.models.booking_payment import BookingPayLink
    from app.services import booking_bitcoin

    try:
        link = await session.get(BookingPayLink, link_id)
        if link is not None:
            booking_bitcoin.mark_shared(session, link)
            await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("Could not mark Bitcoin link %s as shared", link_id)


def contains_sample_link(*texts: str) -> bool:
    from app.services import booking_bitcoin

    return any(booking_bitcoin.SAMPLE_LINK in t for t in texts)


async def without_answered_indemnity(
    session: AsyncSession, booking_id: Optional[int], body: str
) -> str:
    """`body` without the indemnity ask when THIS stay's indemnity is already
    in (the operator, 2026-12-20: "sofern nicht schon beantwortet").

    GS-IND-BACK put the ask into the confirmation and both pre-arrival mails,
    and those arrive days apart: a guest who confirms right after booking would
    otherwise be asked again a week before arrival, by a mail that does not even
    have the reminder's "if you have already done it, ignore this" line. The
    guest folder already hides its "Confirm now" button in that case (GS-2's
    `?indemnity=done`), so the mail saying it anyway is the last place that has
    not caught up.

    The lookup only happens for a text that carries the known paragraph, so
    every other template costs nothing. Byte-exact: an own sentence stays, and
    the manual `indemnity_reminder` is worded differently on purpose — somebody
    pressing that button means it.
    """
    from app.services import indemnity, rental_templates

    stripped = rental_templates.without_indemnity_paragraph(body)
    if stripped is None or booking_id is None:
        return body
    if booking_id in await indemnity.confirmed_for_bookings(session, [booking_id]):
        return stripped
    return body


def template_texts(template: GuestMessageTemplate, language: str) -> tuple[str, str]:
    """(subject, body_html) in the guest's language. Each German field falls
    back to the English one on its own when empty (GS-1)."""
    if language == "de":
        subject = (template.subject_de or "").strip() or template.subject
        body = (template.body_html_de or "").strip() or template.body_html
        return subject, body
    return template.subject, template.body_html


def used_placeholders(*texts: str) -> list[str]:
    """Known placeholders the texts actually reference."""
    return placeholders.known_used(texts, KNOWN_PLACEHOLDERS)


def empty_placeholders(subject: str, body_html: str, values: dict[str, str]) -> list[str]:
    """Placeholders this template uses that would render as NOTHING.

    Found in the browser during Session 21: the booking-confirmation template
    says "our guest booklet has everything: {{booklet_url}}", and on a property
    with no booklet link that sentence ends in a colon and stops. The mail sends
    happily — every placeholder is spelled correctly, so save-time validation has
    nothing to object to. The gap is between a template being VALID and being
    complete for this particular booking, and only the booking can answer that.
    """
    return [
        name for name in used_placeholders(subject, body_html)
        if name not in OPTIONAL_PLACEHOLDERS and not (values.get(name) or "").strip()
    ]


def unknown_placeholders(*texts: str) -> list[str]:
    """Placeholder names used in the texts that we cannot fill — rejected at
    template save time so a typo never reaches a guest."""
    return placeholders.unknown_used(texts, KNOWN_PLACEHOLDERS)


def render_placeholders(text: str, values: dict[str, str], *, escape_html: bool) -> str:
    """Substitute placeholders; values are HTML-escaped for bodies (guest names
    are untrusted input) and left raw for the plain-text subject header."""
    return placeholders.render(
        text, values, escape_html=escape_html, raw=RAW_PLACEHOLDERS if escape_html else frozenset()
    )


# GS-1 review round (the operator, 2026-10-08): "keine Abstände, Hyperlinks sollen als
# solche sichtbar sein". The editor writes bare <p> and <a>; whether a mail
# client puts space between paragraphs or underlines a link is then up to the
# client. Inline styles are the one thing every client honours, so the guest
# mail carries them, added at render time so the stored template stays plain.
_P_TAG = re.compile(r"<p(?=[\s>])(?![^>]*\bstyle=)")
_A_TAG = re.compile(r"<a(?=\s)(?![^>]*\bstyle=)")
P_STYLE = "margin:0 0 14px 0"
A_STYLE = "color:#1a5fb4;text-decoration:underline"


def email_ready_html(body_html: str) -> str:
    """Paragraph spacing and visible links as inline styles (see above)."""
    body_html = _P_TAG.sub(f'<p style="{P_STYLE}"', body_html)
    return _A_TAG.sub(f'<a style="{A_STYLE}"', body_html)


# GUEST-COMM-2: the same message as plain text for a chat (Airbnb gives us no
# guest email any more, the operator 2026-10-14). A chat shows no link text, so a
# link becomes "text (url)": "our guest folder (https://…)". A link whose text
# IS the address (a mailto, a bare URL) is written once.
_LINK_RE = re.compile(
    r"<a\b[^>]*?\bhref\s*=\s*(\"([^\"]*)\"|'([^']*)')[^>]*>(.*?)</a\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
_LIST_ITEM_RE = re.compile(r"<li\b[^>]*>", flags=re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def _expand_link(match: re.Match) -> str:
    href = html_lib.unescape(match.group(2) if match.group(2) is not None else match.group(3)).strip()
    label_html = match.group(4)
    label = html_lib.unescape(_TAG_RE.sub("", label_html)).strip()
    target = href[len("mailto:"):] if href.lower().startswith("mailto:") else href
    if not target:
        # An empty placeholder rendered into the href: the words alone, no "()".
        return label_html
    if not label or label == target or label == href:
        return html_lib.escape(target)
    return f"{label_html} ({html_lib.escape(target)})"


def chat_text(body_html: str, signature_text: str = "") -> str:
    """The rendered body (placeholders already filled, HTML-escaped values) as
    the text a person pastes into a chat: paragraphs as blank-line breaks,
    list items as "- ", links spelled out, then the team signature."""
    html = _LINK_RE.sub(_expand_link, body_html)
    html = _LIST_ITEM_RE.sub("- ", html)
    # One blank line between paragraphs, as a chat reader expects; html_to_text
    # alone keeps them on consecutive lines.
    html = re.sub(r"</(p|ul|ol)\s*>", r"\g<0>\n", html, flags=re.IGNORECASE)
    text = html_to_text(html)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    signature = signature_text.strip()
    if signature.startswith("--"):
        # The mail separator means nothing in a chat.
        signature = signature[2:].strip()
    return f"{text}\n\n{signature}" if signature else text


# ── Template resolution (D30: property override > global default) ─


async def resolve_template(
    session: AsyncSession, property_id: int, touchpoint: str
) -> Optional[GuestMessageTemplate]:
    """Unit template > BUILDING template > global default (Session RS, A.3b).

    The middle stage is the one that was added. Without it, a template pinned to
    a building stops applying the moment its apartments become children — no
    error, no message, just a different mail, because the two-stage lookup falls
    straight through to the global default.
    """
    prop = await session.get(Property, property_id)
    candidates = property_tree.template_property_ids(prop) if prop else [property_id]
    result = await session.exec(
        select(GuestMessageTemplate).where(
            GuestMessageTemplate.touchpoint == touchpoint,
            or_(
                GuestMessageTemplate.property_id.in_(candidates),  # type: ignore[attr-defined]
                GuestMessageTemplate.property_id.is_(None),
            ),
        )
    )
    rows = result.all()
    chosen: Optional[GuestMessageTemplate] = None
    for candidate in candidates:            # leaf first, then its building
        specific = next((r for r in rows if r.property_id == candidate), None)
        if specific is not None:
            chosen = specific
            break
    if chosen is None:
        chosen = next((r for r in rows if r.property_id is None), None)
        if chosen is None and touchpoint in SUGGESTED_FALLBACK:
            chosen = suggested_template(touchpoint)
    return await without_indemnity_when_off(session, chosen)


async def without_indemnity_when_off(
    session: AsyncSession, template: Optional[GuestMessageTemplate]
) -> Optional[GuestMessageTemplate]:
    """GS-IND-BACK: the one ask, taken out again where the online indemnity is
    off or impossible.

    Since 2026-12-20 three default texts carry the indemnity paragraph, so the
    `indemnity_online` switch has to be able to undo that without anybody
    editing three templates — and the beds mail has no row to edit at all, it
    falls back to the suggested text (SUGGESTED_FALLBACK). An installation
    without a guest site is the second case: there `{{indemnity_url}}` renders
    empty, so the paragraph would be a dead link in every guest mail.

    Returns a DETACHED copy when it strips something. The row handed out here
    comes from the session, and editing it would have the next flush write the
    shortened text into the database — a template nobody asked to change.
    """
    from app.services import indemnity, rental_templates

    if template is None:
        return None
    body = rental_templates.without_indemnity_paragraph(template.body_html)
    body_de = rental_templates.without_indemnity_paragraph(template.body_html_de)
    if body is None and body_de is None:
        return template                      # nothing of ours in this text
    if await indemnity.online(session) and await guest_site.base_url(session):
        return template
    return GuestMessageTemplate(
        property_id=template.property_id, touchpoint=template.touchpoint,
        subject=template.subject, body_html=body if body is not None else template.body_html,
        subject_de=template.subject_de,
        body_html_de=body_de if body_de is not None else template.body_html_de,
    )


#: RENT-FIN-3: touchpoints that send the repo's suggested text while nobody has
#: saved one. New migrations write no data (ID-3), so these two have no seeded
#: row, and "No template configured" would make the one automatic guest mail
#: fail on every installation until somebody opened the editor. The older
#: touchpoints keep their rule (a deleted template fails loudly): their rows
#: were seeded, so a missing one is a person's decision.
SUGGESTED_FALLBACK = frozenset(AUTO_TOUCHPOINTS + ASSISTED_TOUCHPOINTS)


def suggested_template(touchpoint: str) -> Optional[GuestMessageTemplate]:
    """The suggested text as an unsaved template (never added to a session)."""
    from app.services import rental_templates

    s = rental_templates.guest_template_by_touchpoint(touchpoint)
    if s is None:
        return None
    return GuestMessageTemplate(
        property_id=None, touchpoint=touchpoint, subject=s.subject, body_html=s.body_html,
        subject_de=s.subject_de or None, body_html_de=s.body_html_de or None,
    )


# ── Team signature (D33) ─────────────────────────────────────────


def render_team_signature(tenant: Tenant, account: MailAccount) -> tuple[str, str]:
    """(html, text) — the configurable no-person signature for automated
    sends. Custom HTML comes from the Company-Settings editor (3 trusted
    users); the optional image URL is the future WhatsApp QR / invite slot."""
    cfg = (tenant.settings or {}).get(GUEST_SIGNATURE_SETTINGS_KEY) or {}
    custom_html = (cfg.get("html") or "").strip()
    image_url = (cfg.get("image_url") or "").strip()

    if custom_html:
        inner = custom_html
    else:
        inner = (
            f"<strong>The {html_lib.escape(account.display_name)} Team</strong><br>"
            f'<a href="mailto:{account.address}">{account.address}</a>'
        )
        # GS-1: the standard number and, under it, who to try if nobody
        # answers. Only in the DEFAULT block — a custom signature is the
        # company's own wording and gets nothing appended to it.
        contact = guest_site.contact_html(guest_site.contact_of(tenant), with_fallback=True)
        if contact:
            inner += "<br>" + contact
    if image_url:
        inner += (
            f'<br><img src="{html_lib.escape(image_url, quote=True)}" alt="" '
            'style="max-width:220px;margin-top:8px">'
        )

    html_sig = (
        '<div style="margin-top:24px;padding-top:12px;border-top:1px solid #ddd;'
        'color:#555555;font-size:13px;line-height:1.5">'
        + inner
        + "</div>"
    )
    text_sig = "--\n" + html_to_text(inner)
    return html_sig, text_sig


# ── Account resolution ───────────────────────────────────────────


async def account_for_tenant_id(
    session: AsyncSession, tenant_id: int
) -> Optional[MailAccount]:
    """The tenant's SHARED mailbox — never 'the active company' (there is none in
    a scheduler, D29 lesson), and since Session 18 never a personal one either: a
    guest must not receive mail from whichever colleague happens to have
    registered a private address on that company.

    The fallback is gated on there being exactly ONE COMPANY, not on there being
    exactly one mailbox (Session 21). Counting mailboxes was correct in Session 9,
    when tenant B's env account was the only one that existed. With two company
    mailboxes it became a BRAND LEAK: whenever the property's company had no
    usable mailbox — not created, deactivated, password unreadable after a
    SECRET_KEY change — "the only other candidate" was the other company, and the
    tenant B guest received their arrival mail from someone@example.com. No error,
    no `failed` row, just the wrong letterhead.

    So the fallback now only covers the single-company case it was written for
    (there it still earns its keep: an env account whose tenant_name does not
    resolve to a row has tenant_id None and would otherwise never match). With
    more than one company, no mailbox means no send — the caller records a
    `failed` row that says so, which is the Session 9 semantics: fail loudly
    rather than quietly do the wrong thing.
    """
    account = await get_company_account_for_tenant(session, tenant_id)
    if account is None:
        tenant_count = len((await session.exec(select(Tenant.id))).all())
        if tenant_count == 1:
            candidates = [
                a for a in await get_mail_accounts(session)
                if a.smtp_configured and not a.is_personal
            ]
            if len(candidates) == 1:
                account = candidates[0]
    if account and account.smtp_configured:
        return account
    return None


async def account_for_property(
    session: AsyncSession, prop: Property
) -> Optional[MailAccount]:
    return await account_for_tenant_id(session, prop.tenant_id)


# ── Runner ───────────────────────────────────────────────────────


async def process_due_messages(now_local: Optional[datetime] = None) -> dict:
    """Scheduler/endpoint entry point — own session, serialized by the lock."""
    from app.core.database import AsyncSessionLocal
    from app.services import indemnity, nightsbridge_mail
    from app.services.mail_transport import announce_blocked, mail_outbound_allowed

    # GS-1: read new indemnity submissions from the already-synced mailbox.
    # Before the outbound check on purpose — it opens no connection, it only
    # reads `mails`, so it must run where sending is switched off too. Its
    # failure must never cost the guest mails their run.
    try:
        async with AsyncSessionLocal() as session:
            await indemnity.ingest_pending(session)
    except Exception:
        logger.exception("Indemnity ingest failed; guest automation continues")
    # GS-1 review round: NightsBridge booking mails become bookings — same
    # reasoning, same place, and BEFORE the guest mails so a stay that arrived
    # by mail an hour ago is already there when its mails are due.
    try:
        async with AsyncSessionLocal() as session:
            await nightsbridge_mail.ingest_pending(session)
    except Exception:
        logger.exception("NightsBridge mail ingest failed; guest automation continues")

    if not mail_outbound_allowed():
        # A1. Stopped before the pass rather than at the socket, so a blocked
        # environment does not leave a trail of 'failed' rows in the send log
        # for touchpoints that were never actually attempted.
        announce_blocked("the guest automation pass was skipped")
        return {"skipped": "outbound disabled"}

    # The needs-you mails (RENT-MAIL-1) are NOT sent from here: they have their
    # own ten-minute job (`attention.run_needs_you_tick`), which also picks up a
    # guest mail that failed in this pass.
    async with _automation_lock:
        async with AsyncSessionLocal() as session:
            return await process_with_session(session, now_local or local_now())


async def run_with_session(session: AsyncSession) -> dict:
    """Manual-trigger entry point (POST /guest-automation/run) — uses the
    request's session (tests inject theirs), serialized against the scheduler
    by the same lock."""
    async with _automation_lock:
        return await process_with_session(session, local_now())


async def offered_manual_touchpoints(session: AsyncSession) -> list[str]:
    """The manual touchpoints a booking offers right now.

    GS-IND-OFF: `indemnity_reminder` only while the online indemnity is on.
    Its template and any send-log rows stay; the mail is just not offered and
    not sent, because it asks the guest for a form nobody wants any more."""
    from app.services import indemnity

    if await indemnity.online(session):
        return list(MANUAL_TOUCHPOINTS)
    return [tp for tp in MANUAL_TOUCHPOINTS if tp != "indemnity_reminder"]


async def send_touchpoint_now(
    session: AsyncSession, booking: Booking, touchpoint: str
) -> dict:
    """Send ONE touchpoint immediately, on a human's say-so (D127).

    Everything downstream is the scheduled path: the same template resolution,
    the same company-mailbox rule, the same one-row-per-(booking, touchpoint)
    log. Only the trigger differs — which is the whole point of a manual
    touchpoint, and the reason a failure here still lands in the send log rather
    than only in an HTTP response the user may have navigated away from.

    The due date recorded is today: for a mail whose trigger is "somebody pressed
    the button", the day it went out IS its schedule.
    """
    prop = await session.get(Property, booking.property_id)
    if prop is None:  # pragma: no cover - FK guarantees it
        raise ValueError("Booking has no property")
    person = (
        await session.get(Person, booking.crm_person_id)
        if booking.crm_person_id else None
    )
    values, language = await render_context(session, booking, prop, person)
    today = local_now().date()
    window = TouchpointWindow(touchpoint, today, today)

    report = {"sent": 0, "failed": 0, "skipped": 0, "details": []}
    async with _automation_lock:
        await _send_touchpoint(
            session, booking.id, booking.property_id, prop.tenant_id,
            booking.guest_email, values, touchpoint, window, report,
            language=language, person_id=booking.crm_person_id,
        )
    return report


async def process_with_session(session: AsyncSession, now_local: datetime) -> dict:
    """One pass over every automation-active booking. Commits per send (a
    poison booking must never roll back earlier successful sends — same
    per-message pattern as the mail poll)."""
    today = now_local.date()
    # review_7d's window is the last to close (check_out+10) — anything whose
    # check-out lies further back can produce no work at all. This bound MUST be
    # widened whenever a later touchpoint is added, or the new one silently never
    # fires for exactly the stays it was written for.
    horizon = today - timedelta(days=11)
    result = await session.exec(
        select(Booking).where(
            Booking.automation_mode != "off",
            Booking.status.in_(["confirmed", "completed"]),
            Booking.guest_email.is_not(None),
            Booking.check_out >= horizon,
        )
    )
    bookings = result.all()

    report = {
        "bookings_checked": len(bookings),
        "sent": 0,
        "failed": 0,
        "skipped": 0,
        "details": [],
    }
    booking_ids = [b.id for b in bookings]
    for booking in bookings:
        try:
            await _process_booking(session, booking, now_local, report)
        except Exception:
            # Defensive net — _send_touchpoint already contains the real
            # error handling. Never let one booking block the rest.
            logger.exception("Guest automation failed for booking %s", booking.id)
            await session.rollback()

    # RENT-FIN-3 (E5/E6): the pre-arrival mail with the bed question, on units
    # whose bed can be split, WITHOUT a series being switched on. Ids first:
    # the passes above commit and roll back, and an expired row must not be
    # read again in an async session.
    beds_ids = (await session.exec(
        select(Booking.id)
        .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
        .where(
            Property.bed_can_be_split == True,  # noqa: E712
            Booking.auto_followups_off == False,  # noqa: E712
            Booking.status.in_(["confirmed", "completed"]),  # type: ignore[attr-defined]
            Booking.guest_email.is_not(None),  # type: ignore[union-attr]
            Booking.check_in > today,
        )
        .order_by(Booking.id)
    )).all()
    report["bookings_checked"] += len([i for i in beds_ids if i not in booking_ids])
    for booking_id in beds_ids:
        try:
            booking = await session.get(Booking, booking_id)
            if booking is not None:
                await _process_beds(session, booking, now_local, report)
        except Exception:
            logger.exception("Bed-question mail failed for booking %s", booking_id)
            await session.rollback()
    return report


async def _beds_owns_pre_arrival(session: AsyncSession, booking: Booking, prop: Property) -> bool:
    """True while the bed-question mail stands in for `before_7d`: it applies,
    or it already went out (switching follow-ups off afterwards must not send
    the guest a second pre-arrival mail)."""
    if beds_mail_applies(booking, prop):
        return True
    sent = (await session.exec(
        select(GuestMessageSend.id).where(
            GuestMessageSend.booking_id == booking.id,
            GuestMessageSend.touchpoint == BEDS_TOUCHPOINT,
            GuestMessageSend.status == "sent",
        )
    )).first()
    return sent is not None


async def _process_beds(
    session: AsyncSession, booking: Booking, now_local: datetime, report: dict
) -> None:
    prop = await session.get(Property, booking.property_id)
    if not beds_mail_applies(booking, prop):
        return
    window = beds_window(booking)
    if window is None:
        return
    booking_id = booking.id
    existing = {
        row.touchpoint: row.status
        for row in (await session.exec(
            select(GuestMessageSend).where(GuestMessageSend.booking_id == booking_id)
        )).all()
    }
    status = existing.get(BEDS_TOUCHPOINT)
    if status in ("sent", "skipped"):
        return
    if status is None and existing.get("before_7d") == "sent":
        # The guest already has a pre-arrival mail (the series was on before
        # the unit got its tick). A second "see you soon" would be noise; the
        # row says why, and the bed question is a person's to ask now.
        await _upsert_send_row(
            session, booking_id, BEDS_TOUCHPOINT, window.due, status="skipped",
            error="The pre-arrival mail had already gone out; ask about the beds personally",
        )
        report["skipped"] += 1
        return
    state = window_state(window, now_local)
    if state == "pending":
        return
    if state == "missed":
        if status is None:
            await _upsert_send_row(
                session, booking_id, BEDS_TOUCHPOINT, window.due, status="skipped",
                error="Send window missed; the system was offline",
            )
            report["skipped"] += 1
        return
    person = await session.get(Person, booking.crm_person_id) if booking.crm_person_id else None
    property_id, tenant_id = booking.property_id, prop.tenant_id
    guest_email, person_id = booking.guest_email, booking.crm_person_id
    values, language = await render_context(session, booking, prop, person)
    await _send_touchpoint(
        session, booking_id, property_id, tenant_id, guest_email,
        values, BEDS_TOUCHPOINT, window, report, language=language, person_id=person_id,
    )


async def _process_booking(
    session: AsyncSession, booking: Booking, now_local: datetime, report: dict
) -> None:
    schedule = touchpoint_schedule(booking.check_in, booking.check_out)
    active = active_touchpoints(booking)
    if not active:
        return

    prop = await session.get(Property, booking.property_id)
    if prop is None:  # pragma: no cover - FK guarantees it
        return
    if "before_7d" in active and await _beds_owns_pre_arrival(session, booking, prop):
        # RENT-FIN-3: on a unit whose bed can be split, the bed-question mail
        # IS the pre-arrival mail (`_process_beds`); the guest gets one, not two.
        active = [t for t in active if t != "before_7d"]
        if not active:
            return
    person = (
        await session.get(Person, booking.crm_person_id)
        if booking.crm_person_id else None
    )

    # Snapshot every value the send loop needs as plain scalars/dicts NOW:
    # a rollback in one touchpoint's error path expires the ORM instances,
    # and a later attribute access would lazy-load without a greenlet
    # (sqlalchemy.exc.MissingGreenlet — found by the retry test).
    booking_id = booking.id
    property_id = booking.property_id
    tenant_id = prop.tenant_id
    guest_email = booking.guest_email
    person_id = booking.crm_person_id
    values, language = await render_context(session, booking, prop, person)

    result = await session.exec(
        select(GuestMessageSend).where(GuestMessageSend.booking_id == booking_id)
    )
    existing = {row.touchpoint: row.status for row in result.all()}

    for touchpoint in active:
        window = schedule[touchpoint]
        status = existing.get(touchpoint)
        if status in ("sent", "skipped"):
            continue  # terminal states

        state = window_state(window, now_local)
        if state == "pending":
            continue
        if state == "missed":
            # A failed row keeps its error as the record; only an untouched
            # touchpoint gets the explicit skip entry.
            if status is None:
                await _upsert_send_row(
                    session, booking_id, touchpoint, window.due,
                    status="skipped",
                    error="Send window missed; activated too late or the system was offline",
                )
                report["skipped"] += 1
                report["details"].append(
                    {"booking_id": booking_id, "touchpoint": touchpoint, "result": "skipped"}
                )
            continue

        # state == "due": fresh send, or hourly retry of a failed row.
        await _send_touchpoint(
            session, booking_id, property_id, tenant_id, guest_email,
            values, touchpoint, window, report, language=language,
            person_id=person_id,
        )


async def _send_touchpoint(
    session: AsyncSession,
    booking_id: int,
    property_id: int,
    tenant_id: int,
    guest_email: str,
    values: dict[str, str],
    touchpoint: str,
    window: TouchpointWindow,
    report: dict,
    *,
    language: str = "en",
    person_id: Optional[int] = None,
    make_pay_link: bool = True,
) -> None:
    """`make_pay_link=False` (RENT-FIN-3, the reminder with Bitcoin left off):
    no Bitcoin link is made, whatever the template names; the caller has
    emptied the Bitcoin values."""
    async def record_failure(message: str) -> None:
        await _upsert_send_row(
            session, booking_id, touchpoint, window.due, status="failed", error=message
        )
        report["failed"] += 1
        report["details"].append(
            {"booking_id": booking_id, "touchpoint": touchpoint,
             "result": "failed", "error": message}
        )

    template = await resolve_template(session, property_id, touchpoint)
    if template is None:
        await record_failure(
            "No template configured for this touchpoint; will retry while the window is open"
        )
        return

    account = await account_for_tenant_id(session, tenant_id)
    if account is None:
        await record_failure("No mail account with SMTP configured for the property's company")
        return
    tenant = await session.get(Tenant, tenant_id)

    subject_src, body_src = template_texts(template, language)
    body_src = await without_answered_indemnity(session, booking_id, body_src)
    pay_link_id = None
    if make_pay_link:
        values, pay_link_id = await with_pay_link(
            session, booking_id, values, language, subject_src, body_src
        )
    subject = render_placeholders(subject_src, values, escape_html=False)
    body_html = email_ready_html(render_placeholders(body_src, values, escape_html=True))
    if contains_sample_link(subject, body_html):
        # Cannot happen while with_pay_link runs above; if it ever does, the
        # guest must not get a link that leads nowhere.
        await record_failure("The Bitcoin link could not be made; not sent")
        return
    signature = render_team_signature(tenant, account)

    try:
        mail = await send_mail(
            session,
            account,
            user=None,  # system send — no logged-in user exists here
            tenant_id=tenant_id,
            to_addrs=[guest_email],
            subject=subject,
            body_html=body_html,
            signature_override=signature,
        )
        mail_id = mail.id
        await _upsert_send_row(
            session, booking_id, touchpoint, window.due,
            status="sent", sent_at=datetime.utcnow(), mail_id=mail_id,
        )
        # AFTER the send row is committed, never in the same commit: a link
        # that fails must not turn a delivered mail into a `failed` row, which
        # the hourly retry would then send a second time.
        if person_id is not None:
            await _link_to_guest(session, mail_id, person_id)
        await mark_pay_link_shared(session, pay_link_id)
        report["sent"] += 1
        report["details"].append(
            {"booking_id": booking_id, "touchpoint": touchpoint, "result": "sent"}
        )
        logger.info(
            "Guest automation sent %s for booking %s to %s",
            touchpoint, booking_id, guest_email,
        )
    except MailSentButNotRecorded as exc:
        # The guest HAS the mail — log the send as sent; only the Sent record
        # is missing (never retry, that would double-send).
        await session.rollback()
        await _upsert_send_row(
            session, booking_id, touchpoint, window.due,
            status="sent", sent_at=datetime.utcnow(),
            error=f"Delivered, but storing the Sent record failed: {exc}",
        )
        await mark_pay_link_shared(session, pay_link_id)
        report["sent"] += 1
        report["details"].append(
            {"booking_id": booking_id, "touchpoint": touchpoint, "result": "sent"}
        )
        logger.error(
            "Guest automation %s for booking %s delivered but not recorded: %s",
            touchpoint, booking_id, exc,
        )
    except Exception as exc:
        await session.rollback()
        await record_failure(str(exc))
        # Lets the manual-send endpoint tell bad guest data from an outage.
        report["details"][-1]["recipient_refused"] = isinstance(
            exc, smtplib.SMTPRecipientsRefused
        )
        logger.warning(
            "Guest automation %s for booking %s failed: %s", touchpoint, booking_id, exc
        )


async def _link_to_guest(session: AsyncSession, mail_id: int, person_id: int) -> None:
    """Hang a sent guest mail on the booking's CRM person (see
    mail_crm_link.link_booking_guest for why the address match is not enough).
    Best effort: the mail is out and logged; a missing link is a gap on the
    contact page, not a reason to touch the send log."""
    try:
        mail = await session.get(Mail, mail_id)
        person = await session.get(Person, person_id)
        if mail is None or person is None:  # person hard-deleted since
            return
        await mail_crm_link.link_booking_guest(session, mail, person_id)
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("Could not link guest mail %s to person %s", mail_id, person_id)


async def _upsert_send_row(
    session: AsyncSession,
    booking_id: int,
    touchpoint: str,
    due: date,
    *,
    status: str,
    sent_at: Optional[datetime] = None,
    mail_id: Optional[int] = None,
    error: Optional[str] = None,
) -> GuestMessageSend:
    """Create or update THE row of (booking, touchpoint) and commit — one
    committed row per outcome, so a later crash can never replay a send."""
    result = await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == touchpoint,
        )
    )
    row = result.first()
    if row is None:
        row = GuestMessageSend(
            booking_id=booking_id, touchpoint=touchpoint, due_date=due, status=status
        )
    row.status = status
    row.due_date = due
    row.sent_at = sent_at
    row.mail_id = mail_id
    row.error = error
    # Everything that comes through here is the mail path (GUEST-COMM-2): a
    # resend after a manual mark is a mail, and the row says so again.
    row.channel = "email"
    row.marked_by_user_id = None
    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    return row


async def mark_sent_manually(
    session: AsyncSession, booking: Booking, touchpoint: str, user_id: int
) -> GuestMessageSend:
    """Record that a person sent this touchpoint outside the system — pasted
    into the Airbnb chat or WhatsApp (GUEST-COMM-2). The row is `sent` with
    channel `manual`, which the runner treats as terminal like any sent row.

    Under the runner's lock: an hourly run that reached this booking a moment
    earlier must not mail the guest the text a person just pasted. The due date
    is the touchpoint's own day where it has one, else today (the manual
    touchpoints' rule in send_touchpoint_now)."""
    window = touchpoint_schedule(booking.check_in, booking.check_out).get(touchpoint)
    if touchpoint == BEDS_TOUCHPOINT:
        window = beds_window(booking)
    due = window.due if window else local_now().date()
    async with _automation_lock:
        row = (await session.exec(
            select(GuestMessageSend).where(
                GuestMessageSend.booking_id == booking.id,
                GuestMessageSend.touchpoint == touchpoint,
            )
        )).first()
        if row is None:
            row = GuestMessageSend(
                booking_id=booking.id, touchpoint=touchpoint, due_date=due, status="sent"
            )
        row.status = "sent"
        row.channel = "manual"
        row.marked_by_user_id = user_id
        row.sent_at = datetime.utcnow()
        row.mail_id = None
        row.error = None
        row.updated_at = datetime.utcnow()
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row
