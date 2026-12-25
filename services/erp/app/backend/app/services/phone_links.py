"""
A guest's phone number as a WhatsApp chat link (GUEST-COMM-2, 2026-10-14).

Airbnb stopped handing out guest emails, and the platform chat of an old
booking can point at the wrong platform (Paul Heyn: a direct booking whose
chat link still opened Booking.com). A number the guest gave us is the one
contact that is always theirs, and the operator answers from WhatsApp Business Web.

wa.me wants the number in international form, digits only, no "+". The rule
here is deliberately strict about ONE thing: a number written nationally
("082 123 4567") gets NO link. Guessing the country would send the first
message of a stay to a stranger whenever the guess is wrong, and the guests
come from everywhere (the operator, scope sync: no button, a hint instead).

What counts as international, measured on the stored numbers of the live
bookings on 2026-10-14:
  "+49 1577 9333105"  -> 4915779333105   (the usual form)
  "0041793528449"     -> 41793528449     (00 = the international prefix)
  "27823307125"       -> 27823307125     (as imports store it: no "+", but a
                                          national number never starts with
                                          1-9 in ZA, DE or CH, it starts with 0)
  "+49 (0)1577 …"     -> 491577…         (the "(0)" is the trunk digit that
                                          is NOT dialled from abroad)
"""
import re
import unicodedata
from typing import Optional

# E.164 caps a full number at 15 digits; the shortest real ones (small
# countries) have 8 including the country code.
_MIN_DIGITS = 8
_MAX_DIGITS = 15

# Separators people type between digit groups. Anything else (letters, "ext",
# "#") means it is not a plain number, and a link to a guess is worse than none.
_SEPARATORS = re.compile(r"[\s\-./() ]")
_TRUNK_ZERO = re.compile(r"\(\s*0\s*\)")


def whatsapp_digits(raw: Optional[str]) -> Optional[str]:
    """The number as wa.me wants it, or None when it is empty, national or not
    a number at all."""
    if not raw:
        return None
    # Invisible format characters (Unicode category Cf) come along when a
    # number is copied out of WhatsApp or a phone's contacts: the dev copy of
    # booking 18 holds "‪+44 7443 256995‬", bidi marks around it.
    text = "".join(ch for ch in raw if unicodedata.category(ch) != "Cf")
    text = _TRUNK_ZERO.sub("", text.strip())
    if text.startswith("+"):
        international = True
        text = text[1:]
    else:
        international = False
    digits = _SEPARATORS.sub("", text)
    # Not str.isdigit(): that accepts "²" and other Unicode digits.
    if not re.fullmatch(r"[0-9]+", digits):
        return None
    if not international:
        if digits.startswith("00"):
            digits = digits[2:]
        elif digits.startswith("0"):
            return None  # national form: the country is unknown
    if digits.startswith("0"):
        return None  # "+0…" or "000…" is no country code
    if not _MIN_DIGITS <= len(digits) <= _MAX_DIGITS:
        return None
    return digits


def whatsapp_url(raw: Optional[str]) -> Optional[str]:
    digits = whatsapp_digits(raw)
    return f"https://wa.me/{digits}" if digits else None
