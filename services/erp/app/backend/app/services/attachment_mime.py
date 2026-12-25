"""The content type a mail attachment really has, when the sender's label lies.

Why this exists (2026-11-11): NightsBridge, Hertex and the bank send their
PDFs as ``application/octet-stream`` (and Hertex receipts as ``image/pdf``). The
scanner reads by file name (``document_scanner.rasterize``) and would have read
them fine, but the mail screen offers "Read as invoice" by content type, so on
exactly these mails the button never appeared. Measured on the dev copy: 16 of
162 PDFs carried the generic label, every NightsBridge statement among them.

The rule is deliberately narrow:

* Only a GENERIC or known-bogus label is replaced. A sender who says
  ``text/plain`` for a ``.pdf`` file keeps ``text/plain``; that is a different
  story and guessing over it would hide it.
* The replacement comes from a closed list of document types the scanner can
  read. A file called ``x.html`` labelled octet-stream stays octet-stream,
  because this value is also what the download route serves (under nosniff),
  and a file name is something the sender chooses.
"""

from __future__ import annotations

from typing import Optional

#: Labels that say "I don't know" rather than naming a type. Each one seen in
#: the wild from some mail client or billing system.
GENERIC_TYPES = frozenset({
    "application/octet-stream",
    "binary/octet-stream",
    "application/binary",
    "application/download",
    "application/x-download",
    "application/force-download",
    "application/unknown",
})

#: Labels that name the right thing the wrong way. ``image/pdf`` is Hertex's.
PDF_ALIASES = frozenset({"image/pdf", "application/x-pdf", "application/acrobat", "text/pdf"})

#: The only types a label may be upgraded TO. Matches what the scanner can
#: rasterize, which is the whole reason for the upgrade.
BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def effective_mime(declared: Optional[str], filename: Optional[str]) -> str:
    """The declared type, unless it is generic and the extension names a document.

    >>> effective_mime("application/octet-stream", "N1101412.pdf")
    'application/pdf'
    >>> effective_mime("application/octet-stream", "page.html")
    'application/octet-stream'
    """
    base = (declared or "").split(";", 1)[0].strip().lower() or "application/octet-stream"
    name = (filename or "").strip().lower()
    dot = name.rfind(".")
    by_extension = BY_EXTENSION.get(name[dot:]) if dot >= 0 else None

    if base in PDF_ALIASES:
        return "application/pdf"
    if base in GENERIC_TYPES and by_extension:
        return by_extension
    return base
