"""The block rule at the mail host (MAIL-BLOCK).

cPanel lets a mailbox manage its own filters with its own password (measured
2026-12-23 with `Email/list_filters` on the webmail port). A rule moves the
sender's mail into the mailbox's spam folder before any client sees it. It is
never discarded: a wrong block must stay recoverable.

Nothing in here retries. A refused password does not become right by being sent
again (docs/mail-safety.md, R3); the caller records the failure and a person
presses "Try again".
"""
import logging
import re
from typing import Optional

from app.models.mail_block import KIND_ADDRESS
from app.services.mail_accounts import MailAccount
from app.services.mail_transport import imap_connection, webmail_client

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 20

#: What may stand in a rule. The mail host expands `$` and `\` inside a filter
#: string, so a sender address carrying either is refused rather than escaped.
_SAFE_VALUE = re.compile(r"^[a-z0-9.!#%&'*+/=?^_~@-]+$")

_LIST_LINE = re.compile(r'^\((?P<flags>[^)]*)\) (?:"(?P<sep>[^"]*)"|NIL) (?P<name>.+)$')
_SPAM_NAMES = ("junk", "spam", "junk e-mail", "junk email")


class FilterHostError(RuntimeError):
    """The mail host did not take the rule. The text is shown to the user."""


class FilterHostAuthError(FilterHostError):
    """The mail host refused the mailbox password."""


def is_safe_value(value: str) -> bool:
    return bool(_SAFE_VALUE.match(value))


def rule_name(value: str) -> str:
    return f"ERP block {value}"


def rule_conditions(kind: str, value: str) -> list[tuple[str, str]]:
    """(operator, text) pairs on the From header, any one of which is enough.

    Two, because the header is either `Name <a@b>` or a bare `a@b`. Anchored on
    the closing bracket or the end: a plain "contains @shop.co" would also catch
    every address at shop.co plus a longer ending.
    """
    if kind == KIND_ADDRESS:
        return [("contains", f"<{value}>"), ("is", value)]
    return [("contains", f"@{value}>"), ("ends", f"@{value}")]


def spam_folder_path(list_lines: list) -> Optional[str]:
    """The spam folder from an IMAP LIST answer, as the filter API names it
    ("/.Junk"). The server's own \\Junk mark wins over a guess by name."""
    by_name: Optional[str] = None
    for raw in list_lines:
        if not isinstance(raw, bytes):
            continue
        m = _LIST_LINE.match(raw.decode("ascii", "replace"))
        if not m:
            continue
        sep = m["sep"] or "."
        name = m["name"].strip().strip('"')
        parts = name.split(sep)
        if len(parts) > 1 and parts[0].upper() == "INBOX":
            parts = parts[1:]
        path = "/." + ".".join(parts)
        if "\\junk" in m["flags"].lower():
            return path
        if by_name is None and parts[-1].lower() in _SPAM_NAMES:
            by_name = path
    return by_name


def _find_spam_folder(account: MailAccount) -> str:
    with imap_connection(account.imap_host, account.imap_port, timeout=TIMEOUT_SECONDS) as client:
        client.login(account.imap_user, account.imap_password)
        typ, data = client.list()
    folder = spam_folder_path(data or []) if typ == "OK" else None
    if folder is None:
        raise FilterHostError("This mailbox has no spam folder on the mail server.")
    return folder


def _call(client, account: MailAccount, function: str, params: dict):
    response = client.get(
        f"/execute/Email/{function}",
        params={"account": account.address, **params},
        auth=(account.imap_user, account.imap_password),
    )
    if response.status_code in (401, 403):
        raise FilterHostAuthError("The mail server refused the mailbox password.")
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict):
        # Also the webmail login page, which comes back as a 200.
        raise FilterHostError("The mail server does not offer filter rules for this mailbox.")
    if body.get("status") != 1:
        errors = body.get("errors") or ["no reason given"]
        raise FilterHostError(f"The mail server refused the rule: {errors[0]}"[:500])
    return body.get("data")


def _stored_destinations(data) -> list[str]:
    actions = data.get("actions") if isinstance(data, dict) else None
    return [str(a.get("dest") or "") for a in actions or [] if isinstance(a, dict)]


def install_rule(account: MailAccount, kind: str, value: str) -> None:
    """Blocking. Create (or overwrite) the rule, then read it back.

    The read-back is the point: a rule whose folder the host understood
    differently would put mail where nobody looks. Such a rule is taken out
    again, and the block counts as failed.
    """
    if not is_safe_value(value):
        raise FilterHostError("This sender address contains characters a filter rule cannot hold.")
    folder = _find_spam_folder(account)
    params = {"filtername": rule_name(value), "action1": "save", "dest1": folder}
    for n, (match, text) in enumerate(rule_conditions(kind, value), start=1):
        params |= {
            f"part{n}": "$header_from:", f"match{n}": match, f"val{n}": text, f"opt{n}": "or",
        }
    with webmail_client(account.imap_host, timeout=TIMEOUT_SECONDS) as client:
        _call(client, account, "store_filter", params)
        stored = _stored_destinations(
            _call(client, account, "get_filter", {"filtername": rule_name(value)})
        )
        if len(stored) == 1 and stored[0].endswith(folder) and stored[0].count(folder) == 1:
            return
        logger.error("Mail %s: rule stored with destination %s, wanted %s — removing it",
                     account.key, stored, folder)
        _call(client, account, "delete_filter", {"filtername": rule_name(value)})
    raise FilterHostError("The mail server stored the rule with a wrong folder; it was removed again.")


def remove_rule(account: MailAccount, value: str) -> None:
    """Blocking. A rule somebody already deleted by hand counts as removed."""
    name = rule_name(value)
    with webmail_client(account.imap_host, timeout=TIMEOUT_SECONDS) as client:
        existing = _call(client, account, "list_filters", {}) or []
        if any(isinstance(f, dict) and f.get("filtername") == name for f in existing):
            _call(client, account, "delete_filter", {"filtername": name})
