"""Where does a task POINT? One answer, used by every surface that shows one.

The rule itself is not new — it was worked out in FB3 for the dashboard calendar
after the operator found a "Send invoice X" reminder that landed on the dashboard, the
single least useful destination for a task whose whole purpose is "open this
document and send it". What is new (FB8) is that it lives in one place.

Before this module the same question was answered three times and differently:

  * `calendar_aggregator._get_tasks`  — correct since FB3
  * `notifications_feed._task_items`  — hard-coded `url="/"`, i.e. the exact bug
                                        FB3 fixed, still open in a second surface
  * `pages/board/BoardPage.tsx`       — rendered no link at all

Three copies of a rule are three chances to disagree, and here two of the three
already did. A fix that only touched the board would have left the bell broken.

THE ORDER OF PRECEDENCE, and why it is this way round
-----------------------------------------------------
1. **The first INTERNAL link on the task.** If a task names a document, that
   document is what the task is about. `startswith("/")` is the whole test:
   `links` also holds OneDrive URLs, and those belong in a new tab, never in the
   router.
2. **The linked contact**, person or company. Useful when the task is about
   somebody rather than about a document.
3. **The board.** A destination that always exists.

The contact still becomes the SUBTITLE either way where a surface has one (see
the calendar); it only takes the LINK when the task did not name a document of
its own.
"""
from typing import Optional, Protocol


class _TaskLike(Protocol):
    """Structural, not nominal, so this module imports no models.

    `Task` satisfies it, and so does anything else carrying the same three
    attributes — which keeps the rule testable without a database row.
    """

    links: list[str]
    contact_id: Optional[int]
    contact_type: Optional[str]


#: Where a task goes when it names neither a document nor a contact.
#:
#: `/board` and not `/`: since D137 the board is the surface that shows every
#: task as a card, so it is the one place where an unspecific task is findable.
#: `/` is the dashboard, which is what `notifications_feed` used to send every
#: single task entry to.
TASK_FALLBACK_URL = "/board"

CONTACT_PATHS = {"person": "/contacts/persons", "company": "/contacts/companies"}


def internal_link(links: Optional[list[str]]) -> Optional[str]:
    """The first in-app route among a task's links, or None.

    A leading slash is the test rather than a hostname check, because that is
    what the router can accept. An absolute `https://…/finance/invoices/42` is
    an EXTERNAL document that happens to share a path shape — handing it to the
    router would produce a route that does not exist.
    """
    return next((url for url in (links or []) if url.startswith("/")), None)


def contact_link(
    contact_type: Optional[str], contact_id: Optional[int]
) -> Optional[str]:
    """The contact page for a task's linked contact, or None.

    Both halves are required. A task carrying a type without an id (or the
    other way round) is a half-written link, and guessing which half to trust
    would build a URL that 404s.
    """
    if contact_id is None or contact_type not in CONTACT_PATHS:
        return None
    return f"{CONTACT_PATHS[contact_type]}/{contact_id}"


def task_url(task: _TaskLike) -> str:
    """The one destination for a task. Never None — every surface needs a link."""
    return (
        internal_link(task.links)
        or contact_link(task.contact_type, task.contact_id)
        or TASK_FALLBACK_URL
    )
