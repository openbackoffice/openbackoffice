"""FB8 — one answer to "where does a task point", shared by three surfaces.

The rule is FB3's, worked out for the dashboard calendar. What these tests
protect is that it now lives in ONE place: before FB8 the calendar had it
right, `notifications_feed` hard-coded `url="/"`, and the board rendered no
link at all. Three copies, two of them wrong.

No database here on purpose — the rule is about three attributes, and a test
that needs a session to check a precedence order is a test nobody runs while
changing the precedence order.
"""
from types import SimpleNamespace

from app.services.task_links import (
    TASK_FALLBACK_URL,
    contact_link,
    internal_link,
    task_url,
)


def _task(links=None, contact_id=None, contact_type=None):
    return SimpleNamespace(
        links=links or [], contact_id=contact_id, contact_type=contact_type
    )


def test_an_internal_link_wins_over_the_contact():
    """FB1's "Send invoice X" reminder: it carries both, and the DOCUMENT is
    what the task is about. the operator found this one on the first Thursday it
    fired, pointing at the dashboard."""
    task = _task(links=["/finance/invoices/42"], contact_id=7, contact_type="company")
    assert task_url(task) == "/finance/invoices/42"


def test_an_external_url_is_never_treated_as_a_route():
    """The trap the leading-slash test exists for: `links` also holds OneDrive
    URLs, and one of those can carry `/finance/invoices/` inside its PATH. Given
    to the router it resolves to a route that does not exist."""
    external = "https://onedrive.live.com/x/finance/invoices/999"
    assert internal_link([external]) is None
    task = _task(links=[external], contact_id=7, contact_type="person")
    assert task_url(task) == "/contacts/persons/7", "falls through to the contact"


def test_the_contact_is_used_when_no_document_is_named():
    assert task_url(_task(contact_id=3, contact_type="person")) == "/contacts/persons/3"
    assert task_url(_task(contact_id=3, contact_type="company")) == "/contacts/companies/3"


def test_a_half_written_contact_link_is_not_guessed():
    """A type without an id (or the reverse) is a data question. Building
    `/contacts/companies/None` would be a link that 404s while looking valid."""
    assert contact_link("company", None) is None
    assert contact_link(None, 5) is None
    assert task_url(_task(contact_type="company")) == TASK_FALLBACK_URL


def test_the_fallback_is_the_board_not_the_dashboard():
    """`/` is the dashboard, which is where `notifications_feed` used to send
    every task. The board is the surface that actually shows tasks as cards."""
    assert task_url(_task()) == "/board"
