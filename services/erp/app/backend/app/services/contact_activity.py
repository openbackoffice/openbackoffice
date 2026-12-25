"""When did anything last happen on this contact? (FB8, Block C)

WHY NOT `updated_at`
--------------------
Because it does not mean what the name suggests. Measured before writing this:
`grep -rn "onupdate" backend/app/` returns nothing, and `persons.updated_at` is
written in exactly three places — the contact form (`persons.py`), its company
twin (`companies.py`), and the identity reconcile in `staff.py`. Notes, tags,
mail links, invoices and bookings never touch it.

So `updated_at` really means "somebody last saved the edit mask". A contact with
five notes from this week can carry a June stamp, and that is precisely the
contact that should be at the top. Hence: derived, not read.

DERIVED, NOT STORED
-------------------
No column on `persons`/`companies`, no trigger, no denormalisation. Measured on
production 2026-08-10: 34 people and 17 companies. At that size one grouped
aggregate per list call is cheaper than any consistency obligation — and a
stored column would need every one of the seven writers below to remember it.

THE RULE THAT COSTS THE MOST, AND WHERE THE OBVIOUS ANSWER IS WRONG
--------------------------------------------------------------------
**Every source inherits the filter its own module applies in its own list.**
The reflex — put `tenant_scope()` over all of it — is wrong in BOTH directions:

* **For notes it would be too STRICT.** `architecture.md` records the CRM as a
  documented cross-tenant module ("tenant_id bleibt, ist aber KEIN View-Filter")
  and `history.py` reads notes with no tenant filter at all. Scoping the preview
  would hide a note that is plainly visible one click later in the history, and
  a test pinning that would enshrine a rule the system does not have.
* **For mail it would be too WEAK.** A personal mailbox is invisible even to
  colleagues in the same company (`mail.py::_visibility`, D94). `tenant_scope`
  alone would publish subject lines out of somebody's private mailbox through
  the contact list — a brand-new leak through a brand-new channel.

On top of that comes the MODULE axis, which plays no part in the contact list
today: a user without `finance` must not learn an invoice number here, even
though they may see the contact. Same shape as `build_feed` in the bell.

WHAT SHOWS ITS CONTENT, AND WHAT ONLY COUNTS
--------------------------------------------
the operator’s decision (2026-08-10): **every source with rows feeds the ORDER; only
notes put their text in the preview line.** The other six are structurally more
expensive to render safely, and the value of the preview is mostly in the note
anyway. `PREVIEW_SOURCES` is the whole switch — widening it later means walking
each source's escaping and label rules, not flipping a boolean.
"""
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.permissions import Permissions, tenant_scope, tenant_scope_or_global
from app.models.booking import Booking
from app.models.crm_note import CrmNote
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.kb_link import KbLink
from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.models.property import Property
from app.models.task import Task
from app.models.user import User

logger = logging.getLogger(__name__)

PERSON = "person"
COMPANY = "company"

#: Preview text length. Shorter than the mail list's 160 (`mail.py`) on purpose:
#: this sits on a contact tile, which is far narrower than a mail row, and a
#: line that always ellipsises tells the reader nothing they could not guess.
PREVIEW_LEN = 90

#: Which kinds may put their CONTENT on the tile. See the module docstring —
#: this is a decision, not a default.
PREVIEW_SOURCES: frozenset[str] = frozenset({"note"})

#: Human wording for `last_activity_kind`. The frontend styles off the KIND and
#: never parses the label, so these can change without breaking a screen.
KIND_LABELS: dict[str, str] = {
    "note": "New note",
    "mail": "Mail",
    "invoice": "Invoice",
    "incoming_invoice": "Supplier invoice",
    "task": "Task",
    "booking": "Booking",
    "kb_link": "Document",
}


@dataclass(frozen=True)
class Activity:
    """The newest thing that happened on one contact, as far as THIS caller may
    see. Two readers can legitimately get different answers — that is the point
    of the per-source rules, not a bug in them."""

    at: datetime
    kind: str
    #: Preview text, or None when the kind is not in `PREVIEW_SOURCES` (or has
    #: nothing to show). None is a normal answer, not a missing value.
    label: Optional[str]


#: `[text](url)` -> `text`. Notes are markdown, and the ones the system writes
#: itself carry a link at the end (a booking note ends with
#: "· [Open booking](/rentals/bookings/24)").
#:
#: Found by looking at the real dev list, not by a test: raw link syntax ate
#: forty of the ninety characters and the reader learned nothing from any of
#: them. The TEXT is kept rather than dropped — "Open booking" is still a fact
#: about the note — while the URL goes, because a tile is not clickable
#: markdown.
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _preview(kind: str, source: Optional[str]) -> Optional[str]:
    """Flatten and cut, the same way `mail._snippet` does.

    `" ".join(split())` and not a `replace("\\n", " ")`: a note is markdown and
    carries runs of newlines and indentation, which would otherwise arrive as a
    line of blanks.
    """
    if kind not in PREVIEW_SOURCES or not source:
        return None
    flat = " ".join(_MD_LINK.sub(r"\1", source).split())
    return flat[:PREVIEW_LEN] or None


def _fold(
    into: dict[tuple[str, int], Activity],
    rows,
    kind: str,
) -> None:
    """Keep the newest per contact. Rows are `(target_type, target_id, at, text)`.

    Newest-wins rather than first-wins, because the sources arrive in registry
    order, not in time order.
    """
    for target_type, target_id, at, text in rows:
        if at is None or target_id is None:
            continue
        key = (target_type, int(target_id))
        current = into.get(key)
        if current is None or at > current.at:
            into[key] = Activity(at=at, kind=kind, label=_preview(kind, text))


async def last_activity(
    session: AsyncSession, user: User, perms: Permissions
) -> dict[tuple[str, int], Activity]:
    """One dict for the whole list, built from at most seven grouped queries.

    Bulk by construction — the house rule this module is held to is the one
    written on `persons._companies_for`: "Same trap, so the same shape." A
    per-row lookup here would be 51 contacts times seven sources.

    Sources with no rows on production are still queried: `ledger_entries`
    measured 0 and was therefore left out of the code entirely, but a source
    that merely happens to be empty today must not silently disappear.

    ⚠️ The contacts screen loads people and companies through TWO endpoints, so
    this runs twice per page and computes both halves each time. Stated rather
    than optimised: at 34 + 17 rows it is not worth a shared cache, and each
    endpoint staying independently correct is worth more than the saved queries.
    If the contact count ever grows by an order of magnitude, the fix is one
    combined endpoint, not a cache — a cache would have to know about all seven
    writers.
    """
    found: dict[tuple[str, int], Activity] = {}

    # ── Notes ────────────────────────────────────────────────────────────────
    # No tenant filter, deliberately — see the module docstring. This is also
    # the only source whose text reaches the tile.
    notes = (
        await session.exec(
            select(CrmNote.target_type, CrmNote.target_id, CrmNote.created_at, CrmNote.content)
            .order_by(CrmNote.created_at)
        )
    ).all()
    _fold(found, notes, "note")

    # ── Tasks (module: dashboard) ────────────────────────────────────────────
    if perms.has("dashboard"):
        tasks = (
            await session.exec(
                select(Task.contact_type, Task.contact_id, Task.created_at)
                .where(
                    Task.contact_id != None,  # noqa: E711
                    # The list's own predicate, character for character.
                    (Task.visibility == "company") | (Task.owner_user_id == user.id),
                    tenant_scope_or_global(Task, perms),
                )
            )
        ).all()
        _fold(found, [(t, i, a, None) for t, i, a in tasks], "task")

    # ── Invoices, both directions (module: finance) ──────────────────────────
    if perms.has("finance"):
        for model, person_col, company_col in (
            (Invoice, Invoice.recipient_person_id, Invoice.recipient_company_id),
            (IncomingInvoice, IncomingInvoice.counterparty_person_id,
             IncomingInvoice.counterparty_company_id),
        ):
            kind = "invoice" if model is Invoice else "incoming_invoice"
            for column, target_type in ((person_col, PERSON), (company_col, COMPANY)):
                rows = (
                    await session.exec(
                        select(column, func.max(model.created_at))
                        .where(column != None, tenant_scope(model, perms))  # noqa: E711
                        .group_by(column)
                    )
                ).all()
                _fold(found, [(target_type, r[0], r[1], None) for r in rows], kind)

    # ── Mail (module: mail) ──────────────────────────────────────────────────
    # `received_at` and NOT `mail_contact_links.created_at`: the latter is when
    # the LINK was made, which can be a reindex run. The visibility clause is
    # imported rather than restated — a personal mailbox is invisible even to a
    # colleague in the same company, and `tenant_scope` alone would leak it.
    if perms.has("mail"):
        from app.api.v1.mail import _visibility

        for column, target_type in (
            (MailContactLink.person_id, PERSON),
            (MailContactLink.company_id, COMPANY),
        ):
            rows = (
                await session.exec(
                    select(column, func.max(Mail.received_at))
                    .join(Mail, MailContactLink.mail_id == Mail.id)  # type: ignore[arg-type]
                    .where(column != None, _visibility(user, perms))  # noqa: E711
                    .group_by(column)
                )
            ).all()
            _fold(found, [(target_type, r[0], r[1], None) for r in rows], "mail")

    # ── Bookings (module: rentals) ───────────────────────────────────────────
    # The company comes from the PROPERTY, as everywhere else in rentals; a
    # booking carries no tenant of its own (the gap B/2 found).
    if perms.has("rentals"):
        rows = (
            await session.exec(
                select(Booking.crm_person_id, func.max(Booking.created_at))
                .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
                .where(Booking.crm_person_id != None, tenant_scope(Property, perms))  # noqa: E711
                .group_by(Booking.crm_person_id)
            )
        ).all()
        _fold(found, [(PERSON, r[0], r[1], None) for r in rows], "booking")

    # ── KB links (module: knowledge) ─────────────────────────────────────────
    # D63: the document store is its own key and is NOT handed out with any
    # other module. A contact-list preview must not become the fourth way in.
    if perms.has("knowledge"):
        rows = (
            await session.exec(
                select(KbLink.target_type, KbLink.target_id, func.max(KbLink.created_at))
                .group_by(KbLink.target_type, KbLink.target_id)
            )
        ).all()
        _fold(found, [(r[0], r[1], r[2], None) for r in rows], "kb_link")

    return found
