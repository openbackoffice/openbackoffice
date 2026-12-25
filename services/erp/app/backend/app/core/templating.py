"""The one autoescape policy every Jinja environment in this app uses.

Exists because there were two environments (`services/pdf.py` for documents,
`services/email.py` for outbound mail) and both carried the SAME defect, found
in the B/1 security round (SEC-B-17):

    autoescape=select_autoescape(["html"])

`select_autoescape` matches on the file SUFFIX. Every template in
`app/templates/` is named `*.html.jinja`, which ends in `.jinja` — so the check
returned False for all of them and autoescape was off everywhere. Measured:

    invoice.html.jinja              autoescape=False
    invoice.html   (counterfactual) autoescape=True

Two consequences, both reachable by an ordinary user typing into a form:
a rendered invoice took `item.description` as MARKUP, and WeasyPrint then
fetched whatever URL that markup pointed at (proven against a local listener).
An outbound email took the same path towards its recipient.

One function rather than two corrected copies, for the reason `rate_limit.py`
gives about its own limiter: a rule that lives in two places is a rule that
gets fixed in one of them.

`default=True` and `default_for_string=True` invert the failure direction. A
template this misses now escapes anyway, and a template rendered with
`from_string` (no filename at all, so no suffix to match) is covered too. Where
raw HTML really is intended, the template says `| safe` and that stays working —
`invitation_email.html.jinja` is the one legitimate case today.
"""
from typing import Final

from jinja2 import select_autoescape

#: Suffixes that unambiguously mean "this output is markup".
MARKUP_SUFFIXES: Final[tuple[str, ...]] = ("html", "htm", "xml", "jinja", "html.jinja")


def markup_autoescape():
    """The autoescape callable for any Environment that renders HTML."""
    return select_autoescape(
        enabled_extensions=MARKUP_SUFFIXES,
        default_for_string=True,
        default=True,
    )
