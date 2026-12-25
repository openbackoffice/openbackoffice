"""Fuzzy contact-name matching, shared by every "which contact is this?" feature.

Lived inside bank.py from Session 3b until Session 15 needed the identical
comparison to suggest a counterparty for a scanned incoming invoice. Copying it
would have meant two thresholds drifting apart — the same reasoning that put the
leave entitlement formula and the sticky toolbar in one place each.

Both callers compare a free-text name that a machine produced (a bank statement's
counterparty column, a vision model's reading of a letterhead) against contact
names a human typed. The normalisation exists because those two rarely agree
character for character: "tenant B PTY LTD" and "tenant B" are the same supplier.
"""
import re
from difflib import SequenceMatcher

# A candidate is suggested at or above this similarity (decision 2026-07-14,
# Runde 3, Frage C). Deliberately generous: the result is always a SUGGESTION a
# human confirms, so a near miss costs a click and a missed match costs retyping.
NAME_MATCH_THRESHOLD = 0.6

_COMPANY_SUFFIXES = re.compile(
    r"\b(pty|ltd|limited|inc|incorporated|cc|proprietary|company|co)\b", re.IGNORECASE
)


def normalize_name(name: str) -> str:
    name = _COMPANY_SUFFIXES.sub(" ", name or "")
    name = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    return re.sub(r"\s+", " ", name).strip()


def name_similarity(a: str, b: str) -> float:
    """0..1. Containment scores 1.0: "tenant B" inside "tenant B the town" is the
    same party, but SequenceMatcher would punish it for the length difference."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na in nb or nb in na:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()
