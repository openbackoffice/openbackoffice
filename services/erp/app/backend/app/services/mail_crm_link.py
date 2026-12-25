"""
Mail → CRM auto-link (Session 7).

Match order per scoping (prompt + C7 auto-match philosophy):
1. EXACT address match — from_addr against Person.primary/secondary_email and
   Company.primary_email (match_type "exact_from"); recipient addresses the
   same way (match_type "exact_to_or_cc", useful on sent mail).
2. DOMAIN fallback — only when from_addr found no exact match: the sender's
   domain against each company's website / primary-email domain. Free-mail
   providers are excluded (a company reachable via @gmail.com must NOT attract
   every gmail sender — that would link strangers to that company).

Own mailbox addresses (mail_accounts.account_addresses) never become links.
Companies are compared in Python: the table is small (<100 rows, CRM scoping)
and website values need normalization SQL can't do cleanly.

3. BOOKING RELAY (RENT-FIN-0, 2026-12-02) — a Booking.com message relay
   address names its reservation; the guest of that booking is linked
   (match_type "booking_relay"). See `relay_reservation_number`.

Auto-link is additive and idempotent — existing links (incl. manual ones) are
never removed, duplicates are skipped, and the partial unique indexes back
that up at the DB layer.
"""
import logging
import re
from typing import Iterable, Optional
from urllib.parse import urlparse

from sqlalchemy import String, cast, func, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.freemail import is_freemail_domain
from app.models.booking import Booking
from app.models.company import Company
from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.models.person import Person
from app.models.property import Property
from app.services.mail_accounts import account_addresses

logger = logging.getLogger(__name__)

#: Booking.com hands a guest TWO relay addresses, measured on the box
#: (2026-12-02, mails 754–767):
#:   on the reservation (NightsBridge passes it on, it lands in the CRM)
#:       gguest.100001@guest.booking.com
#:   on every message the guest writes, and on every reply to it
#:       6100000101-a1b2.c3d4.e5f6.g7h8@guest.booking.com
#: The second never matches an address on file, so every guest message and
#: every answer to it stayed unlinked and had to be attached by hand. Its
#: leading number is the Booking.com reservation number, which the booking
#: carries as `channel_ref` — a key, not a guess.
_BOOKING_RELAY = re.compile(r"^(\d{6,12})-[^@\s]+@guest\.booking\.com$", re.I)
_RELAY_DOMAIN = "%@guest.booking.com%"


def relay_reservation_number(addr: Optional[str]) -> Optional[str]:
    """'6100000101-d69x…@guest.booking.com' → '6100000101', else None."""
    m = _BOOKING_RELAY.match((addr or "").strip())
    return m.group(1) if m else None


async def _relay_guest(session: AsyncSession, tenant_id: int, number: str) -> Optional[int]:
    """The CRM person of the booking with this reservation number, in the
    mailbox's company. None when no such booking or it has no person yet —
    `link_relay_mails` comes back for it once it has."""
    return (await session.exec(
        select(Booking.crm_person_id)
        .join(Property, Property.id == Booking.property_id)
        .where(
            Booking.channel_ref == number,
            Booking.crm_person_id != None,  # noqa: E711
            Property.tenant_id == tenant_id,
        )
        .order_by(Booking.id)
    )).first()


def _mail_addresses(mail: Mail) -> Iterable[str]:
    yield mail.from_addr or ""
    yield from (mail.to_addrs or [])
    yield from (mail.cc_addrs or [])

def extract_domain(addr: Optional[str]) -> Optional[str]:
    if not addr or "@" not in addr:
        return None
    return addr.rsplit("@", 1)[1].strip().lower() or None


def website_domain(url: Optional[str]) -> Optional[str]:
    """'https://www.example.co.za/about' → 'example.co.za'."""
    if not url:
        return None
    candidate = url.strip()
    if "://" not in candidate:
        candidate = f"//{candidate}"
    host = (urlparse(candidate).netloc or "").split(":")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    return host or None


async def _find_person(session: AsyncSession, addr: str) -> Optional[Person]:
    lowered = addr.lower()
    return (await session.exec(
        select(Person).where(
            (func.lower(Person.primary_email) == lowered)
            | (func.lower(Person.secondary_email) == lowered),
            Person.is_archived == False,  # noqa: E712
        )
    )).first()


async def _find_company_exact(session: AsyncSession, addr: str) -> Optional[Company]:
    return (await session.exec(
        select(Company).where(
            func.lower(Company.primary_email) == addr.lower(),
            Company.status == "active",
        )
    )).first()


async def auto_link(session: AsyncSession, mail: Mail) -> list[MailContactLink]:
    """Create links for one mail. Caller commits. Returns the NEW links."""
    own = await account_addresses(session)
    existing = (await session.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    linked_persons = {l.person_id for l in existing if l.person_id}
    linked_companies = {l.company_id for l in existing if l.company_id}
    created: list[MailContactLink] = []

    def _add(match_type: str, person_id: Optional[int] = None, company_id: Optional[int] = None) -> None:
        link = MailContactLink(
            mail_id=mail.id, person_id=person_id, company_id=company_id, match_type=match_type,
        )
        session.add(link)
        created.append(link)
        if person_id:
            linked_persons.add(person_id)
        if company_id:
            linked_companies.add(company_id)

    # 1) exact matches — sender first, then recipients (sent-mail case)
    candidates: list[tuple[str, str]] = []
    if mail.from_addr and mail.from_addr.lower() not in own:
        candidates.append((mail.from_addr, "exact_from"))
    for addr in [*(mail.to_addrs or []), *(mail.cc_addrs or [])]:
        if addr and addr.lower() not in own:
            candidates.append((addr, "exact_to_or_cc"))

    from_had_exact = False
    for addr, match_type in candidates:
        person = await _find_person(session, addr)
        if person and person.id not in linked_persons:
            _add(match_type, person_id=person.id)
        company = await _find_company_exact(session, addr)
        if company and company.id not in linked_companies:
            _add(match_type, company_id=company.id)
        if match_type == "exact_from" and (person or company):
            from_had_exact = True

    # 1b) Booking.com relay — the address names the reservation, and the
    #     reservation knows its guest (see _BOOKING_RELAY).
    for addr, match_type in candidates:
        number = relay_reservation_number(addr)
        if not number:
            continue
        person_id = await _relay_guest(session, mail.tenant_id, number)
        if person_id and person_id not in linked_persons:
            _add("booking_relay", person_id=person_id)
        if match_type == "exact_from":
            # guest.booking.com is Booking.com's, never a company of ours.
            from_had_exact = True

    # 2) domain fallback — sender only, only when the sender had no exact hit
    sender_domain = extract_domain(mail.from_addr)
    if (
        not from_had_exact
        and sender_domain
        and not is_freemail_domain(sender_domain)
        and (not mail.from_addr or mail.from_addr.lower() not in own)
    ):
        companies = (await session.exec(
            select(Company).where(Company.status == "active")
        )).all()
        for company in companies:
            domains = {website_domain(company.website), extract_domain(company.primary_email)}
            if sender_domain in domains and company.id not in linked_companies:
                _add("domain", company_id=company.id)

    if created:
        logger.info("Mail %s: auto-linked %d contact(s)", mail.id, len(created))
    return created


async def link_relay_mails(
    session: AsyncSession, numbers: Optional[Iterable[str]] = None
) -> int:
    """Link every Booking.com relay mail whose booking is known NOW.

    `auto_link` only sees what exists when the mail arrives. Three things
    arrive later, and each leaves a mail unlinked without this pass: the
    NightsBridge mail that creates the booking (a guest can write first), the
    CRM person (made by that import), and the reservation number typed in by
    hand on a stay captured without one. So the pass runs after every
    NightsBridge import pass and after a booking save, and it is also what
    linked the mails that predate RENT-FIN-0.

    `numbers` narrows it to some reservations (a booking save). Additive and
    idempotent like the rest of this module. Caller commits. Returns the count
    of new links.
    """
    wanted = {n for n in (numbers or []) if n} if numbers is not None else None
    if wanted is not None and not wanted:
        return 0
    mails = (await session.exec(
        select(Mail).where(
            Mail.soft_deleted == False,  # noqa: E712
            or_(
                Mail.from_addr.ilike(_RELAY_DOMAIN),  # type: ignore[attr-defined]
                cast(Mail.to_addrs, String).ilike(_RELAY_DOMAIN),
                cast(Mail.cc_addrs, String).ilike(_RELAY_DOMAIN),
            ),
        ).order_by(Mail.id)
    )).all()
    created = 0
    for mail in mails:
        numbers_here = {n for n in map(relay_reservation_number, _mail_addresses(mail)) if n}
        if wanted is not None:
            numbers_here &= wanted
        for number in sorted(numbers_here):
            person_id = await _relay_guest(session, mail.tenant_id, number)
            if not person_id:
                continue
            exists = (await session.exec(
                select(MailContactLink.id).where(
                    MailContactLink.mail_id == mail.id,
                    MailContactLink.person_id == person_id,
                )
            )).first()
            if exists:
                continue
            session.add(MailContactLink(
                mail_id=mail.id, person_id=person_id, match_type="booking_relay",
            ))
            created += 1
    if created:
        await session.flush()
        logger.info("Booking.com relay: linked %d mail(s) to their guest", created)
    return created


async def link_booking_guest(
    session: AsyncSession, mail: Mail, person_id: int
) -> Optional[MailContactLink]:
    """A guest mail belongs to the guest of its booking, whatever address it
    went to. Caller commits; idempotent like the rest of this module.

    The address matcher alone is not enough here, and the gap was found in
    production (Paul Heyn, 2026-10-11): the guest's CRM person is a create-only
    copy (guest_crm), so once the booking's address is corrected, the person
    still carries the old one, the Sent record matches nobody, and the mail is
    missing from exactly the contact it was written to. The booking already
    KNOWS who the guest is, so it says so directly.
    """
    existing = (await session.exec(
        select(MailContactLink).where(
            MailContactLink.mail_id == mail.id,
            MailContactLink.person_id == person_id,
        )
    )).first()
    if existing:
        return None
    link = MailContactLink(mail_id=mail.id, person_id=person_id, match_type="booking")
    session.add(link)
    return link


async def create_manual_link(
    session: AsyncSession,
    mail: Mail,
    person_id: Optional[int] = None,
    company_id: Optional[int] = None,
) -> Optional[MailContactLink]:
    """Manual fallback when auto-match finds nothing. Exactly one target;
    returns None when that link already exists (idempotent). Caller commits."""
    existing = (await session.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    if person_id and any(l.person_id == person_id for l in existing):
        return None
    if company_id and any(l.company_id == company_id for l in existing):
        return None
    link = MailContactLink(
        mail_id=mail.id, person_id=person_id, company_id=company_id, match_type="manual",
    )
    session.add(link)
    return link
