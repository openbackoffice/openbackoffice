"""Reading an amount the way it is actually written down.

Extracted from document_scanner in Session 15 when a second caller appeared and
the first real use went wrong: the operator copied "78 635,78" off a scanned invoice
into the payment field and the system recorded **7 863 578.00** — a thousand
times the invoice, silently accepted as settled. The scanner already knew how to
read that string; the payment form did not, because the parsing lived inside the
scanner instead of somewhere both could reach.

So: one parser, used everywhere an amount arrives as text from a human or a
model. The separator is decided per value, because South African documents mix
both conventions (comma decimals from the European side, point decimals from the
accounting packages).
"""
import re
from decimal import Decimal, InvalidOperation


def parse_amount(value) -> Decimal | None:
    """Return the number, or None if there isn't one.

    Rules, in order:
      both separators present -> whichever comes LAST is the decimal point
      one, repeated           -> a thousands separator ("1.234.567")
      one, once               -> decimal, unless exactly three digits follow it,
                                 where "1,234" is a thousand far more often
    Everything that is not a digit, separator or minus is dropped first, so
    "R 1 234,56" and "ZAR1,234.56" both work.
    """
    if value is None or isinstance(value, bool):
        return None
    text = re.sub(r"[^\d.,-]", "", str(value))
    if not text:
        return None

    last_dot, last_comma = text.rfind("."), text.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        decimal_sep = "." if last_dot > last_comma else ","
        text = text.replace("." if decimal_sep == "," else ",", "")
    elif last_dot >= 0 or last_comma >= 0:
        sep = "." if last_dot >= 0 else ","
        tail = len(text) - text.rfind(sep) - 1
        if text.count(sep) > 1 or tail == 3:
            text = text.replace(sep, "")
        decimal_sep = sep
    else:
        decimal_sep = "."
    text = text.replace(decimal_sep, ".")

    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None
