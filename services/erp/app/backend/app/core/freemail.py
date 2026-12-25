"""Mail providers whose domain says nothing about who someone works for.

NI-4 (the operator, 2026-09-26): ONE global list. Until here there were two that had
drifted apart — `services/knowledge.py` (the KB scan's company guess) and
`services/mail_crm_link.py` (linking mail to a CRM company by domain) — and
NI-1 had filed the South African entries under the jurisdiction package.

They are not law, they are a fact about the internet: a Swiss installation
that receives mail from someone@mweb.co.za gains from knowing it is a freemail
address and loses nothing. So every provider stays in, for every installation.
The instance guard allows this file's `.co.za` entries by name.
"""
from typing import Optional

FREEMAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com", "googlemail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com",
    "yahoo.com", "yahoo.co.uk", "ymail.com",
    "icloud.com", "me.com", "mac.com",
    "aol.com", "gmx.com", "gmx.net", "gmx.ch", "gmx.de",
    "web.de", "t-online.de", "bluewin.ch", "hispeed.ch",
    "proton.me", "protonmail.com", "tutanota.com", "zoho.com",
    "mail.com", "yandex.com", "qq.com",
    # South African consumer providers.
    "telkomsa.net", "vodamail.co.za", "mweb.co.za", "webmail.co.za",
})


def is_freemail_domain(domain: Optional[str]) -> bool:
    return bool(domain) and domain.strip().lower().lstrip("@") in FREEMAIL_DOMAINS
