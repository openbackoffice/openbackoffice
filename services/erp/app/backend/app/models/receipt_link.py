from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

# How a receipt left the till by staff action. The OS share sheet cannot tell us
# which app the user picked (that is deliberate on Apple's and Google's side), so
# there is one honest value rather than a WhatsApp/AirDrop guess.
SENT_CHANNEL_DEVICE_SHARE = "device_share"
SENT_CHANNELS = [SENT_CHANNEL_DEVICE_SHARE]


class ReceiptLink(SQLModel, table=True):
    """A guest-facing link to ONE till receipt (Session 16-B).

    the operator’s question that started this: "wie schaffen wir es, nachzuweisen dass
    wir den beleg übergeben haben?" The answer inverts the usual assumption —
    **paper proves nothing.** A slip handed across the counter leaves no trace at
    all; a scanned QR code leaves a timestamp. Going digital is not a compromise
    on proof, it is the first proof there has ever been.

    Modelled honestly, that is THREE separate facts, and they must not collapse
    into one "delivered" flag:

      issued     the link exists and the receipt is retrievable      (always)
      retrieved  somebody opened it                                  (on a scan)
      sent       staff pushed it out from their own device           (on a share)

    What no system can do: a guest who ignores the code leaves no retrieval. What
    is then provable is "made available", not "handed over" — and that limit
    belongs in the wording on screen rather than being papered over.

    Design notes, each of which was a decision:

    - **Only sha256(token) is stored**, same as `staff_access_tokens` (4f) and
      `users.password_reset_token_hash`. The plaintext is a 256-bit
      `secrets.token_urlsafe(32)` value, so a hash lookup is exact, and a database
      leak hands out no working links.
    - **No expiry** (D90). A receipt is a document, not an access grant: whoever
      digs it out in two years for a warranty claim should find it. This is the
      one place this table deliberately differs from the 4f magic link, which
      writes into a live HR workflow and therefore dies after 48 hours.
    - **A sale may have several links, and issuing a new one does NOT kill the
      old.** The plaintext cannot be recovered after creation, so re-showing the
      QR from the day-end list means minting again; if that replaced the previous
      link it would silently break the bookmark of a guest who already scanned.
      Two live links are no more capability than one — both read the same
      read-only receipt.
    - **There is no revoke, on purpose.** Offered alongside D90 and declined:
      more screen for a case that will not come up on a receipt for a beer. If it
      ever does, that is a decision with its own column, not a dead one sitting
      here waiting.
    - **Retrieval counts every open, by anyone.** Staff previewing the page
      before sharing it registers as a retrieval, because an unauthenticated
      route cannot be told apart from a guest's phone by anything it could
      trust. Overcounting is the honest failure direction here; the UI says
      "opened", not "the guest received it".
    """

    __tablename__ = "receipt_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    sale_id: int = Field(foreign_key="sales.id", index=True)

    #: sha256 hex of the plaintext token — never the token itself.
    token_hash: str = Field(unique=True, index=True)

    # ── Fact 1: issued ────────────────────────────────────────────
    issued_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    #: Nullable so purging a user account leaves the delivery record standing and
    #: merely unattributed (services/user_purge.py bucket 2) — the same reason
    #: `sales.seller_user_id` is nullable. Proof of delivery must not vanish with
    #: the member of staff who issued it.
    issued_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    # ── Fact 2: retrieved ─────────────────────────────────────────
    first_retrieved_at: Optional[datetime] = None
    last_retrieved_at: Optional[datetime] = None
    retrieved_count: int = Field(default=0)

    # ── Fact 3: sent ──────────────────────────────────────────────
    #: Stamped when staff push the receipt out through the device's own share
    #: sheet (WhatsApp, AirDrop, Messages). The web app never does the sending —
    #: it hands the URL to the operating system, which is precisely why AirDrop
    #: works here while there is no web API for it. See SENT_CHANNELS.
    sent_at: Optional[datetime] = None
    sent_channel: Optional[str] = None
