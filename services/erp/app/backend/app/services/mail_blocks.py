"""Which senders are blocked, and which may never be (MAIL-BLOCK)."""
from typing import Optional

from sqlalchemy import func
from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.freemail import is_freemail_domain
from app.models.mail import Mail
from app.models.mail_block import KIND_ADDRESS, KIND_DOMAIN, BlockedSender
from app.services import instance_values
from app.services.mail_accounts import account_addresses
from app.services.mail_filter_host import is_safe_value


def split_sender(from_addr: Optional[str]) -> tuple[str, str]:
    """(address, domain), lower case; two empty strings without a usable one."""
    address = (from_addr or "").strip().lower()
    local, at, domain = address.rpartition("@")
    if not (at and local and "." in domain and is_safe_value(address)):
        return "", ""
    return address, domain


def matches(kind: str, value: str):
    """SQL clause: this mail came from the blocked sender.

    `split_part`, not LIKE: an underscore in a pattern is a wildcard."""
    sender = func.lower(Mail.from_addr)
    if kind == KIND_ADDRESS:
        return sender == value
    return func.split_part(sender, "@", 2) == value


def _covers(domain: str, protected: str) -> bool:
    return domain == protected or domain.endswith("." + protected)


async def refusal(session: AsyncSession, kind: str, address: str, domain: str) -> Optional[str]:
    """Why this sender must not be blocked, or None.

    Several jobs read the mails table: bookings, card payments, payouts,
    invoices, website forms, bounces. A rule at the mail host would starve them
    without an error anywhere, so those senders are refused here.
    """
    # Imported here: these services import the mail registry themselves.
    from app.services import newsletter_intake, rental_documents, rental_payment_mail

    if not address:
        return "This mail has no usable sender address."
    own = {a.rpartition("@")[2] for a in await account_addresses(session)}
    if any(_covers(domain, d) for d in own if d):
        return "This is one of your own mail domains."
    website = (await instance_values.get(session, instance_values.INDEMNITY_SENDER)).strip().lower()
    if website and (address == website or
                    (kind == KIND_DOMAIN and domain == website.rpartition("@")[2])):
        return "Your website forms arrive from this sender."
    machine = {
        d.lstrip("@") for d in (
            *rental_payment_mail._nb_domains(),
            *rental_payment_mail._AIRBNB_DOMAINS,
            *rental_documents._BK_INVOICE_DOMAINS,
        )
    }
    if any(_covers(domain, d) for d in machine):
        return "Bookings and payments are read from this sender's mail."
    if address.partition("@")[0] in newsletter_intake._BOUNCE_SENDERS:
        return "Delivery failure notices come from this sender."
    if kind == KIND_DOMAIN and is_freemail_domain(domain):
        return "This is a public mail provider. Block the single address instead."
    return None


async def is_blocked(session: AsyncSession, mail_account_id: Optional[int], from_addr: str) -> bool:
    address, domain = split_sender(from_addr)
    if mail_account_id is None or not address:
        return False
    return (await session.exec(
        select(BlockedSender.id).where(
            BlockedSender.mail_account_id == mail_account_id,
            or_(
                (BlockedSender.kind == KIND_ADDRESS) & (BlockedSender.value == address),
                (BlockedSender.kind == KIND_DOMAIN) & (BlockedSender.value == domain),
            ),
        ).limit(1)
    )).first() is not None
