"""Values that belong to ONE installation, not to the code (NI-1, 2026-09-25).

Until NI-1 a handful of settings carried the bot's answer as their code default
— `brevo_tenant_key = "tenant B"`, the tenant B blog as the style corpus, tenant B as
the letterhead on proof-of-work certificates. On the bot that was invisible; on
any other installation it was a company name the operator never typed, pointing
at a company that does not exist there.

The rule since NI-1 (the operator, NI-0 N1: "aus dem Repo kommen nie tenant B- oder
tenant A-Daten"):

    app_settings row   ->  environment (`settings`)  ->  empty = off

The row is what an installation says about itself. the bot got its rows from
migration `d1f4a2c7e9b3`, which writes them ONLY where a tenant named `tenant B`
exists — so the bot behaves exactly as before and a fresh installation starts
with nothing. The environment layer stays because the test suite and the dev
container set these through `settings` and have no row.

A row that exists but is empty means "off", deliberately: an operator who clears
the value must not have the environment quietly fill it back in.
"""
import re

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.app_setting import AppSetting

#: The company that does the marketing (`tenants.name`): the mailing list,
#: website sign-ups and hand-entered subscribers file into it. Was
#: `brevo_tenant_key` until tenant B-WEB-1 (renamed by migration f21w1a7c3e90).
MARKETING_TENANT_KEY = "marketing_tenant_key"
#: The company the content catalogue, WordPress push and style corpus belong to.
CONTENT_TENANT_KEY = "content_tenant_key"
#: Folder of the company's own published site, one half of the style corpus.
CONTENT_STYLE_SITE_PATH = "content_style_site_path"
#: The company whose letterhead a proof-of-work certificate carries. Empty =
#: the employer's own, which is the right answer for most installations.
CERTIFICATE_BRAND_TENANT = "certificate_brand_tenant"

#: GS-BTC: Bitcoin is this many percent cheaper than card or EFT, at the till
#: and on the pay page. Empty = no discount. See services/bitcoin_pricing.py.
BITCOIN_DISCOUNT_PERCENT = "bitcoin_discount_percent"
#: GS-BTC: the one crossover point. Up to this amount Bitcoin is offered over
#: Lightning only, above it on-chain only — never both, see methods_for in
#: services/bitcoin_pricing.py (BTC-GAP). Set it to what the channel can
#: actually receive, with room to spare. Empty = on-chain only at every amount.
BITCOIN_LIGHTNING_MAX_AMOUNT = "bitcoin_lightning_max_amount"
#: GS-2: a guest pay link works this many days from the day it was made, never
#: past the arrival day. Empty = up to the arrival day (the GS-BTC rule).
BITCOIN_LINK_VALID_DAYS = "bitcoin_link_valid_days"
#: INV-BTC-1: the company (`tenants.name`) the BTCPay store belongs to. Only its
#: outgoing invoices may offer Bitcoin: money for another company landing in
#: this store's wallet would be one more intercompany debt. Empty = no invoice
#: offers Bitcoin.
BITCOIN_INVOICE_TENANT = "bitcoin_invoice_tenant"
#: GS-IND-OFF: "true" = guests confirm the indemnity online before arrival
#: (the GS-1 flow); anything else = paper at check-in. See `get_flag`.
INDEMNITY_ONLINE = "indemnity_online"

#: GS-1: the website that hosts the per-unit guest folders and the online
#: indemnity; links are built from it (services/guest_site.py). Empty = no
#: guest-site links, the stored booklet link stays the only one.
GUEST_SITE_BASE_URL = "guest_site_base_url"
#: GS-1: the address the website's indemnity form mails from. Only mails from
#: it are read as submissions (services/indemnity.py). Empty = nothing is read.
INDEMNITY_SENDER = "indemnity_sender"
#: RENT-MAIL-1: the address every case that needs a human is mailed to, once
#: per case (services/attention.py). Empty = no mail; the bell still shows it.
ATTENTION_EMAIL = "attention_email"
#: RENT-MAIL-1: also told when the machine switches a mailbox off — then the
#: company inbox itself may be the thing that is no longer read.
OPS_ALERT_EMAIL = "ops_alert_email"
#: MEET-1: words whisper should spell right here: places, company and product
#: names, comma-separated. Fed to every transcription with the contact's name
#: and the participants. Empty = only those.
MEETING_VOCABULARY = "meeting_vocabulary"

#: ID-2: what the channel assistant in Streams is called, and how it is
#: summoned (`@` + the name, lower case). Empty = "Assistant". One word, so
#: the mention is unambiguous; the settings writer refuses anything else.
ASSISTANT_NAME = "assistant_name"
#: ID-2: one sentence the AI prompts use to say who they work for: the
#: companies, what they do, where. Empty = the prompts leave the sentence out.
AI_BUSINESS_ABOUT = "ai_business_about"
#: ID-2: the place the business is in, as a reader would name it. Kept as a
#: proper noun in translations and used in one newsletter closing line.
#: Empty = that line is left out and nothing extra is protected.
PLACE_NAME = "place_name"

#: key -> the `settings` attribute that is the fallback.
INSTANCE_KEYS: dict[str, str] = {
    MARKETING_TENANT_KEY: "marketing_tenant_key",
    CONTENT_TENANT_KEY: "content_tenant_key",
    CONTENT_STYLE_SITE_PATH: "content_style_site_path",
    CERTIFICATE_BRAND_TENANT: "certificate_brand_tenant",
    BITCOIN_DISCOUNT_PERCENT: "bitcoin_discount_percent",
    BITCOIN_LIGHTNING_MAX_AMOUNT: "bitcoin_lightning_max_amount",
    BITCOIN_LINK_VALID_DAYS: "bitcoin_link_valid_days",
    BITCOIN_INVOICE_TENANT: "bitcoin_invoice_tenant",
    GUEST_SITE_BASE_URL: "guest_site_base_url",
    INDEMNITY_SENDER: "indemnity_sender",
    INDEMNITY_ONLINE: "indemnity_online",
    ATTENTION_EMAIL: "attention_email",
    OPS_ALERT_EMAIL: "ops_alert_email",
    MEETING_VOCABULARY: "meeting_vocabulary",
    ASSISTANT_NAME: "assistant_name",
    AI_BUSINESS_ABOUT: "ai_business_about",
    PLACE_NAME: "place_name",
}

#: What the assistant is called when the installation has not named it.
DEFAULT_ASSISTANT_NAME = "Assistant"
#: A name the mention can be built from: one word, letters, digits, - and _.
ASSISTANT_NAME_MAX = 32


def valid_assistant_name(value: str) -> bool:
    """One word of at most ASSISTANT_NAME_MAX characters, starting with a
    letter. Empty is valid too: it means the default."""
    value = value.strip()
    return value == "" or re.fullmatch(
        r"[^\W\d_][\w-]{0,%d}" % (ASSISTANT_NAME_MAX - 1), value,
    ) is not None


async def assistant_name(session: AsyncSession) -> str:
    """The channel assistant's name on this installation."""
    return await get(session, ASSISTANT_NAME) or DEFAULT_ASSISTANT_NAME


async def get(session: AsyncSession, key: str) -> str:
    """The installation's value for `key`, stripped; "" when nothing is set."""
    if key not in INSTANCE_KEYS:
        raise KeyError(f"not an instance value: {key}")  # wiring bug
    row = await session.get(AppSetting, key)
    if row is not None:
        return (row.value or "").strip()
    return (getattr(settings, INSTANCE_KEYS[key], "") or "").strip()


#: What a flag row may hold. "" counts as off, like every empty instance value.
FLAG_VALUES = ("", "true", "false")


async def get_flag(session: AsyncSession, key: str) -> bool:
    """An on/off instance value: on only for the exact word "true".

    Strict on purpose. A row reading "ja", "1" or "yes" is not a typo the code
    should guess at: the settings writer refuses anything outside FLAG_VALUES,
    so such a row was written past it and is read as off, the safe side for
    every flag that exists (GS-IND-OFF: off = no mail asks the guest for
    anything)."""
    return (await get(session, key)).lower() == "true"


async def proper_nouns(session: AsyncSession) -> list[str]:
    """Names a translation must leave as they are: every company's display
    name, then the place (ID-2). Read here so the AI services, which take no
    session, get them as a plain list."""
    from sqlmodel import select

    from app.models.tenant import Tenant

    rows = (await session.exec(select(Tenant).order_by(Tenant.id))).all()
    names = [t.display_name for t in rows if (t.display_name or "").strip()]
    place = await get(session, PLACE_NAME)
    return [*names, place] if place else names
