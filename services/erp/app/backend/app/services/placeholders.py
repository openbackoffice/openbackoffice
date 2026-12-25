"""`{{placeholder}}` substitution, shared by every editable message template.

Pulled out of `guest_automation` in Session 24-ONB, when the invitation mail
became editable and needed exactly the same three operations: find what a text
references, reject what cannot be filled, substitute at send time. Same move as
`_name_similarity` leaving `bank.py` for `services/name_matching.py` in Session
15 — the second caller is the moment a helper stops belonging to its first one.

The guest module keeps its own public names (`unknown_placeholders`,
`render_placeholders`) as thin wrappers over these, so no call site or test
changed. What differs between the two callers is only the KNOWN SET, which is
why that is a parameter here and a module constant there.
"""
import html as html_lib
import re

#: `{{ name }}` with optional inner spacing. Names are ASCII identifiers, which
#: keeps the pattern from swallowing a stray brace in prose.
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_]+)\s*\}\}")


def find_placeholders(*texts: str) -> set[str]:
    """Every placeholder name the texts reference, known or not."""
    found: set[str] = set()
    for text in texts:
        found.update(PLACEHOLDER_RE.findall(text))
    return found


def known_used(texts: tuple[str, ...], known: list[str] | set[str]) -> list[str]:
    """Sorted intersection of what the texts use and what we can fill."""
    return sorted(find_placeholders(*texts) & set(known))


def unknown_used(texts: tuple[str, ...], known: list[str] | set[str]) -> list[str]:
    """Sorted placeholder names we cannot fill.

    Callers reject these at SAVE time rather than discovering them at send
    time, so a typo never reaches a recipient.
    """
    return sorted(find_placeholders(*texts) - set(known))


def render(
    text: str, values: dict[str, str], *, escape_html: bool, raw: frozenset[str] = frozenset()
) -> str:
    """Substitute placeholders.

    `escape_html` is the caller's answer to "is this string about to become
    markup?": True for an HTML body (a guest name or an inviter name is
    untrusted input and must not be able to inject a tag), False for a plain
    subject header. An unknown name renders as the empty string, which is the
    same thing it would do in any template engine and is already guarded
    against by save-time validation.

    `raw` names values that ARE markup, built by the server from nothing a
    user typed (GS-BTC: the Bitcoin paragraph with its link). They are
    inserted as they are; everything else is escaped as before.
    """

    def repl(match: re.Match) -> str:
        name = match.group(1)
        value = values.get(name, "")
        if escape_html and name not in raw:
            return html_lib.escape(value)
        return value

    return PLACEHOLDER_RE.sub(repl, text)
