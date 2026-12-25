"""WhatsApp Business messages, forwarded from the phone (WA-FWD-1, 2026-10-25).

the operator, 2026-10-25: a guest's WhatsApp to the tenant B number was seen after ~20
hours. WhatsApp Web keeps signing Business accounts out and WhatsApp for
Windows does not do Business at all, so the only device that reliably KNOWS
about a message is the Android phone itself.

What arrives here is therefore not a WhatsApp message but the phone's
NOTIFICATION of one, sent by a forwarding app (Message487, F-Droid) with a
token that may do nothing but deliver (`whatsapp` scope, `api/v1/deps.py`).
Two consequences that are easy to forget and that shape every column below:

1. **`sender_label` is whatever WhatsApp put in the notification title.** For a
   contact saved in the phone's address book that is the NAME and there is no
   number anywhere in the notification. Only an unsaved sender shows up as a
   number, which is the only case `sender_phone` is filled.
2. **We only ever see what the notification showed.** A chat that was open on
   the phone when the message came in raises no notification and never
   arrives. Nothing is replied from here — replies stay in the Business app.

Decided in the scope sync (the operator, 2026-10-25): full number and text go to
Telegram (to the operator only), and the message is KEPT on the customer's CRM card
the way guest mails are — matched by number, else by exact name, else left
for a human to link from the card.

The deliberately rejected alternative, for the next reader who wonders: the
unofficial WhatsApp-Web clones (Baileys, whatsapp-web.js) would read the real
messages, but they risk a ban on the business number and hang on the same
linked-device mechanism that signs out today. Meta's "Coexistence" route is the
proper one and is parked on the roadmap.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel

#: How a message came to be on a CRM card. The card shows "auto" vs "by hand",
#: and a re-run of the matcher never touches a `manual` row.
#:   phone          the notification title WAS a number, and one contact has it
#:   booking_phone  the number is on a booking whose guest is a CRM contact
#:   name           the title equals exactly one contact's full name
#:   manual         somebody linked it on the card
WHATSAPP_MATCH_TYPES = ["phone", "booking_phone", "name", "manual"]

#: `test` is the forwarding app's connection test. It goes to Telegram (that is
#: the proof the whole chain works) but never onto a CRM card.
#: `reply` (2026-10-25, the operator: "wenn man auch die antwort reinkopieren
#: könnte") is OUR answer, pasted on the card by a person after answering in
#: the WhatsApp Business app. Nothing sends it — it is a record, so the card
#: shows both sides. It hangs on the message it answers (`reply_to_id`), never
#: on a person: link, unlink and a deleted contact move it along for free.
#: It is born `notified_at` = now, because it must never reach Telegram as an
#: incoming message.
WHATSAPP_MESSAGE_TYPES = ["notification", "test", "reply"]
#: The kinds that came IN from the phone. The Telegram outbox reads only these.
WHATSAPP_INBOUND_TYPES = ("notification", "test")


class WhatsAppMessage(SQLModel, table=True):
    __tablename__ = "whatsapp_messages"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: The company whose phone it came in on. Strictly bound: the number IS
    #: tenant B's, so the row is too — the CRM card that shows it is cross-tenant,
    #: the message is not.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: The forwarding app's own id, kept across its retries. Unique, so a retry
    #: after a lost acknowledgement is answered "accepted" without a second row.
    event_id: str = Field(max_length=64, unique=True, index=True)
    #: The app's editable device label ("tenant B-phone"), for "which phone sent it".
    device_code: Optional[str] = Field(default=None, max_length=80)
    message_type: str = Field(default="notification", max_length=20)

    sender_label: str = Field(max_length=200)
    #: Digits only, with country code ("27821234567"). Only when the title was a
    #: number — see the module docstring.
    sender_phone: Optional[str] = Field(default=None, max_length=20, index=True)
    body: str = Field(sa_column=Column(Text, nullable=False))
    #: The notification carried a picture. The picture itself is not stored.
    had_images: bool = Field(default=False)

    #: When the phone saw it (from the app), naive UTC like every other column.
    occurred_at: datetime = Field(index=True)
    received_at: datetime = Field(default_factory=datetime.utcnow)
    #: Which credential delivered it. A token that is revoked tomorrow still
    #: says where yesterday's rows came from.
    api_token_id: Optional[int] = Field(default=None, foreign_key="api_tokens.id")

    person_id: Optional[int] = Field(default=None, foreign_key="persons.id", index=True)
    match_type: Optional[str] = Field(default=None, max_length=20)  # WHATSAPP_MATCH_TYPES
    linked_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    #: When the bot confirmed the Telegram message went out. NULL = still owed.
    notified_at: Optional[datetime] = None

    #: For a `reply`: the incoming message it answers. NULL for everything else.
    reply_to_id: Optional[int] = Field(
        default=None, foreign_key="whatsapp_messages.id", index=True
    )
