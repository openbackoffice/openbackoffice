"""Guest-facing receipt links and the delivery record behind them (Session 16-B).

The three facts this module keeps apart — issued, retrieved, sent — are the whole
point; see `app/models/receipt_link.py` for why they must not collapse into one
"delivered" flag.

Everything that turns a token into a row, or a set of rows into an answer to
"did the guest get their receipt?", lives here, so the API layer never has to
reason about hashing or about what counts as delivered.
"""
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.security import hash_reset_token
from app.models.receipt_link import SENT_CHANNEL_DEVICE_SHARE, ReceiptLink

#: 256 bits. The token IS the identity of the receipt, so it has to be
#: unguessable on its own — there is no second factor behind it and, by D90, no
#: expiry to limit the window either.
_TOKEN_BYTES = 32


def public_url(token: str) -> str:
    """Where the QR code points.

    `frontend_base_url` is the deployment's CANONICAL address (localhost in
    dev; since T-3b the external https://erp.example.org on the box,
    via BF2_PUBLIC_URL) — external on purpose, because the guest scanning this
    QR is usually on mobile data, not on the house wifi. It matters that this
    reads from configuration rather than from the request: the till and the
    guest's phone reach the server by different names, and a link built from
    the request host would hand out whatever the till happened to type.
    """
    return f"{settings.frontend_base_url}/r/{token}"


@dataclass(frozen=True)
class DeliverySummary:
    """The three facts, aggregated over every link a sale ever had.

    Aggregated rather than "the latest link" because re-showing the QR mints a
    second link (the plaintext of the first is unrecoverable). A guest who
    scanned the first one has retrieved the receipt, and that must stay true when
    the seller shows the code again.
    """

    link_count: int = 0
    issued_at: Optional[datetime] = None          # earliest — when it first became retrievable
    retrieved_count: int = 0
    first_retrieved_at: Optional[datetime] = None
    last_retrieved_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None            # latest share from a staff device

    @property
    def is_issued(self) -> bool:
        return self.link_count > 0

    @property
    def is_retrieved(self) -> bool:
        return self.retrieved_count > 0


def summarise(links: Iterable[ReceiptLink]) -> DeliverySummary:
    links = list(links)
    if not links:
        return DeliverySummary()
    retrieved = [li for li in links if li.first_retrieved_at is not None]
    sent = [li.sent_at for li in links if li.sent_at is not None]
    return DeliverySummary(
        link_count=len(links),
        issued_at=min(li.issued_at for li in links),
        retrieved_count=sum(li.retrieved_count for li in links),
        first_retrieved_at=min((li.first_retrieved_at for li in retrieved), default=None),
        last_retrieved_at=max(
            (li.last_retrieved_at for li in links if li.last_retrieved_at is not None),
            default=None,
        ),
        sent_at=max(sent, default=None),
    )


async def mint(
    session: AsyncSession, *, sale_id: int, user_id: Optional[int]
) -> tuple[ReceiptLink, str]:
    """Create a link and return it together with its PLAINTEXT token.

    The plaintext is returned exactly once and never stored — same contract as
    the 4f magic link. Calling this again for the same sale is fine and does not
    disturb any link already handed out.
    """
    raw = secrets.token_urlsafe(_TOKEN_BYTES)
    link = ReceiptLink(
        sale_id=sale_id,
        token_hash=hash_reset_token(raw),
        issued_by_user_id=user_id,
    )
    session.add(link)
    await session.commit()
    await session.refresh(link)
    return link, raw


async def resolve(session: AsyncSession, token: str) -> Optional[ReceiptLink]:
    """Look a plaintext token up. None means "no such link" — the caller answers
    404 without saying why, because there is nothing here worth enumerating."""
    if not token or len(token) > 200:
        # A length cap before the hash: the lookup is O(1) either way, but there
        # is no legitimate token longer than this and no reason to hash junk.
        return None
    result = await session.exec(
        select(ReceiptLink).where(ReceiptLink.token_hash == hash_reset_token(token))
    )
    return result.first()


async def record_retrieval(session: AsyncSession, link: ReceiptLink) -> None:
    """Stamp that somebody opened it.

    EVERY open counts, including staff previewing the page before sharing it: an
    unauthenticated route has nothing it could trust to tell a guest's phone from
    the till. Over-counting is the honest direction to fail in, which is why the
    screen says "opened" and not "the guest received it".
    """
    now = datetime.utcnow()
    if link.first_retrieved_at is None:
        link.first_retrieved_at = now
    link.last_retrieved_at = now
    link.retrieved_count += 1
    session.add(link)
    await session.commit()


async def record_sent(session: AsyncSession, link: ReceiptLink) -> ReceiptLink:
    """Stamp that staff pushed the receipt out through their device's share sheet.

    The web app never does the sending. It hands the URL to the operating system,
    which is exactly why AirDrop works here although there is no web API for it —
    and also why the channel is recorded as "device_share" rather than as
    WhatsApp or AirDrop: the share sheet deliberately does not report which
    target was chosen.
    """
    link.sent_at = datetime.utcnow()
    link.sent_channel = SENT_CHANNEL_DEVICE_SHARE
    session.add(link)
    await session.commit()
    await session.refresh(link)
    return link


async def links_for_sales(
    session: AsyncSession, sale_ids: list[int]
) -> dict[int, list[ReceiptLink]]:
    """One query for a whole page of sales — the day-end list shows delivery
    status per row, and a query per row would be a fresh N+1."""
    if not sale_ids:
        return {}
    result = await session.exec(
        select(ReceiptLink)
        .where(ReceiptLink.sale_id.in_(sale_ids))  # type: ignore[attr-defined]
        .order_by(ReceiptLink.issued_at, ReceiptLink.id)
    )
    grouped: dict[int, list[ReceiptLink]] = {}
    for link in result.all():
        grouped.setdefault(link.sale_id, []).append(link)
    return grouped
