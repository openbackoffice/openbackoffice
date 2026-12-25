"""Links into the guest site, and the company contact block (GS-1, 2026-10-07).

The website (guest-site.example) hosts two pages per unit that the ERP
links, in English and German:

    guest folder     /guest/<slug>                  DE: /de/guest/<slug>
    indemnity        /guest/indemnity?unit=<slug>   DE: /de/guest/indemnity?unit=<slug>

(A third, /guest/<slug>/before-booking, exists but is NOT linked: the operator, GS-1
review round — it is an image for the listings and already uploaded there.)

GS-2 (2026-10-09), what a BOOKING adds to the two links — the website reads
these (COWORK-WEB prompt, "what the ERP promises the website"):

    indemnity      &arrival=YYYY-MM-DD&departure=YYYY-MM-DD&first_name=<name>
                   to prefill the form. Dates and the FIRST name only (the operator’s
                   scope-sync): a URL ends up in the web host's logs, the
                   browser history and forwarded mails, so no surname, no
                   e-mail address.
    guest folder   ?indemnity=done once the guest's indemnity is matched to
                   the booking, so the folder can hide "confirm now". Only in
                   mails rendered after that moment; the website also
                   remembers a submission in the browser on its own.

The ERP never stores these URLs; it BUILDS them from the base URL (the
instance value `guest_site_base_url`, see `base_url()`), the unit's
`guest_slug` and the guest's language. A stored URL per unit and language
would be six fields that each can go stale on their own; the pattern is one
rule. Without a base URL there are no links at all: an installation without
such a website must not send guests to somebody else's.

⚠️ The pages are noindex and the guest folder carries the wifi password. These
links belong in guest mails and booking documents only.
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from typing import Optional
from datetime import date
from urllib.parse import quote, urlencode

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.person import Person
from app.models.tenant import Tenant
from app.services import instance_values

GUEST_LANGUAGES = ("en", "de")

#: Same shape as the website's slugs: lower case, digits, single hyphens.
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def guest_language(person: Optional[Person]) -> str:
    """'de' only when the linked CRM person says so — everything else is 'en'
    (the operator, GS-1: the booking flow is English and asks nothing)."""
    lang = (getattr(person, "language", None) or "en").lower()
    return lang if lang in GUEST_LANGUAGES else "en"


@dataclass(frozen=True)
class GuestLinks:
    guest_folder: str
    indemnity: str


async def base_url(session: AsyncSession) -> str:
    """The installation's guest site, "" when it has none (NI-1). Loaded by the
    async callers and handed down, so `links_for` stays pure."""
    return (await instance_values.get(session, instance_values.GUEST_SITE_BASE_URL)).rstrip("/")


def links_for(slug: Optional[str], language: str = "en", *, base: str) -> Optional[GuestLinks]:
    """The two links of one unit in one language; None without a slug or
    without a guest site (`base`, from `base_url()`)."""
    base = base.strip().rstrip("/")
    if not slug or not base:
        return None
    s = quote(slug, safe="-")
    prefix = f"{base}/de" if language == "de" else base
    return GuestLinks(
        guest_folder=f"{prefix}/guest/{s}",
        indemnity=f"{prefix}/guest/indemnity?unit={s}",
    )


def prefilled_indemnity(url: str, check_in: date, check_out: date, first_name: str) -> str:
    """The unit's indemnity link with the stay's dates and the first name."""
    params = {"arrival": check_in.isoformat(), "departure": check_out.isoformat()}
    if first_name.strip():
        params["first_name"] = first_name.strip()
    return f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"


def folder_with_indemnity_done(url: str) -> str:
    """The guest folder link once the indemnity is in (hides "confirm now")."""
    return f"{url}{'&' if '?' in url else '?'}indemnity=done"


def first_name_of(guest_name: Optional[str], person: Optional[Person]) -> str:
    """The CRM person's first name, else the first word of the booking's name."""
    if person is not None and person.first_name:
        return person.first_name
    name = (guest_name or "").strip()
    return name.split(" ")[0] if name else ""


def for_booking(
    links: GuestLinks, check_in: date, check_out: date, first_name: str, indemnity_done: bool
) -> GuestLinks:
    """The unit's two links as ONE stay sends them (GS-2): the indemnity
    prefilled, the folder marked once the indemnity is in."""
    return GuestLinks(
        guest_folder=folder_with_indemnity_done(links.guest_folder) if indemnity_done else links.guest_folder,
        indemnity=prefilled_indemnity(links.indemnity, check_in, check_out, first_name),
    )


# ── Company contact block ────────────────────────────────────────
#
# Stored in tenants.settings["contact"] (no column: the guest signature already
# lives in settings and these three belong next to it). Used by the team
# signature under guest mails, personal mail signatures, the invoice and the
# {{contact_phone}} / {{whatsapp_url}} placeholders.

CONTACT_SETTINGS_KEY = "contact"


@dataclass(frozen=True)
class CompanyContact:
    #: The standard number, as people should read it: "+27 82 123 4567".
    phone: str
    #: The number is a WhatsApp (Business) number as well as a phone line.
    whatsapp: bool
    #: Free text, one line per person, printed under the standard number
    #: ("if nobody answers"). Guest-facing, so names and numbers only.
    fallback: str

    @property
    def whatsapp_url(self) -> str:
        digits = re.sub(r"\D", "", self.phone)
        return f"https://wa.me/{digits}" if (self.whatsapp and digits) else ""

    @property
    def phone_label(self) -> str:
        """"+27 82 123 4567 (WhatsApp & call)" — or the bare number."""
        if not self.phone:
            return ""
        return f"{self.phone} (WhatsApp & call)" if self.whatsapp else self.phone

    @property
    def fallback_lines(self) -> list[str]:
        return [ln.strip() for ln in (self.fallback or "").splitlines() if ln.strip()]


def contact_of(tenant: Optional[Tenant]) -> CompanyContact:
    cfg = ((tenant.settings or {}) if tenant else {}).get(CONTACT_SETTINGS_KEY) or {}
    return CompanyContact(
        phone=(cfg.get("phone") or "").strip(),
        whatsapp=bool(cfg.get("whatsapp")),
        fallback=(cfg.get("fallback") or "").strip(),
    )


def contact_html(contact: CompanyContact, *, with_fallback: bool) -> str:
    """The contact lines as mail HTML ('' when no number is configured)."""
    if not contact.phone:
        return ""
    phone = html_lib.escape(contact.phone_label)
    if contact.whatsapp_url:
        phone = f'<a href="{contact.whatsapp_url}">{phone}</a>'
    out = phone
    lines = contact.fallback_lines if with_fallback else []
    if lines:
        out += (
            '<br><span style="font-size:12px">If nobody answers:<br>'
            + "<br>".join(html_lib.escape(ln) for ln in lines)
            + "</span>"
        )
    return out


def contact_text(contact: CompanyContact, *, with_fallback: bool) -> str:
    if not contact.phone:
        return ""
    out = contact.phone_label
    if contact.whatsapp_url:
        out += f" · {contact.whatsapp_url}"
    lines = contact.fallback_lines if with_fallback else []
    if lines:
        out += "\nIf nobody answers:\n" + "\n".join(lines)
    return out
