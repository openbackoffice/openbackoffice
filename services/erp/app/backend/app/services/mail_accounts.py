"""
Mail account registry — the ONLY place that knows which mailboxes exist, who
owns them and which company each belongs to. Business logic (poll, send, API)
works off `MailAccount` values and never reads a credential itself.

One source: the database (`mail_accounts`) — mailboxes an admin set up in
Company Settings → Integrations, plus the personal ones users registered in
their profile.

Until the cutover (Session 24-CUT) there was a second one, the Session 7
mailbox from `.env`, which a database row of the same key shadowed. It is gone,
and so are its variables in the compose and example files (ID-1, step 5a); the
note under "Sources" below says what is left of it.

Everything here is now async and session-bound. The Session 7 `lru_cache` is
gone on purpose: the whole point of this session is that accounts change at
runtime, and a cached registry would keep polling a mailbox whose password an
admin just corrected.

An account is "configured" once its IMAP host+user+password are set; SMTP is
independent (send fails with a clear error if it is not).
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.secrets import SecretDecryptionError, decrypt_secret
from app.models.mail_account import SCOPE_COMPANY, SCOPE_PERSONAL, MailAccountConfig
from app.models.tenant import Tenant

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MailAccount:
    key: str            # stable identifier, stored on Mail.account_key
    tenant_name: str    # tenants.name — kept for logging and env resolution
    address: str        # the mailbox address, also the From: for sends
    display_name: str   # From: display name + signature branding
    imap_host: str
    imap_port: int
    imap_user: str
    #: ⚠️ `repr=False` on both passwords, and it is not cosmetic. This object is
    #: passed to `poll_account`, `send_mail` and `_deliver`, so it is a local in
    #: every traceback along the mail path and an argument in every mail test —
    #: and pytest prints the repr of both. The measured case is the sibling
    #: object: on 2026-09-10 a failed fixture assertion printed the whole
    #: `SystemEmailConfig` and put a live mailbox password in the test output.
    #: Same shape of object, same exposure, so the same treatment.
    imap_password: str = field(repr=False)
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str = field(repr=False)
    #: Where replies to mail from this mailbox go, or None for "write no
    #: `Reply-To` header at all" (MK-3). Read by BOTH sending paths —
    #: `mail_smtp.send_mail()` and `newsletter.build_message()` — because the
    #: value belongs to the MAILBOX rather than to what is being sent.
    #:
    #: Set today on `someone@example.com` alone, whose inbox is deliberately
    #: never polled; every other account keeps None and is unaffected. See
    #: `models/mail_account.py` for the full reasoning.
    #:
    #: ⚠️ It sits down here among the defaulted fields for a MECHANICAL reason,
    #: not a semantic one: it belongs beside `address` and `display_name`, but a
    #: dataclass field with a default cannot precede one without. Given a
    #: default rather than made required so the four test fixtures that build a
    #: `MailAccount` by hand do not all have to name a field they do not care
    #: about.
    reply_to: Optional[str] = None
    #: The company this mailbox belongs to, resolved when the registry loads.
    #: Optional because an env account can name a tenant that does not exist —
    #: and every consumer fails CLOSED on None (the poll raises, sending finds
    #: no account, `may_use_account` denies) rather than falling back to some
    #: default company.
    tenant_id: Optional[int] = None
    scope: str = SCOPE_COMPANY
    #: Set iff scope == personal — mails polled into this account are visible
    #: only to this user (D94). Stamped onto every Mail row at ingest/send.
    owner_user_id: Optional[int] = None
    #: Where this account came from: "db" or "env". The settings UI can only
    #: edit db accounts; env ones are shown read-only with their origin.
    source: str = "db"
    config_id: Optional[int] = None
    #: False when a stored password cannot be decrypted (SECRET_KEY rotated).
    #: The account still LISTS — silently vanishing would be the worse failure —
    #: but the poll disables it (A4) and the UI can say why.
    credentials_readable: bool = True
    #: In a network-failure backoff window until this moment (A3), or None.
    #: Carried here so the poll loop can skip an account without a second query
    #: per tick; `mail_health` owns writing it. Naive UTC.
    retry_after: Optional[datetime] = None
    #: Kept out of the Mail module's day-to-day surface (MK-2 Teil B).
    #:
    #: Carried on the dataclass since MK-3-FB2 rather than re-queried by each
    #: caller. `GET /mail/accounts` used to fetch a second set of config rows
    #: just to learn this, which made the registry's claim to be "the ONLY place
    #: that knows which mailboxes exist" untrue for exactly one field.
    #:
    #: ⚠️ It has a SECOND reading, and that is what made it worth lifting: a
    #: mailbox deliberately kept out of everyday mail is one that exists to send
    #: campaigns. `_sendable_accounts` sorts on it so the newsletter composer
    #: offers the newsletter mailbox first — see there for the measured reason.
    hidden_in_mail_module: bool = False

    @property
    def imap_configured(self) -> bool:
        return bool(
            self.imap_host and self.imap_user and self.imap_password
            and self.credentials_readable
        )

    @property
    def smtp_configured(self) -> bool:
        return bool(
            self.smtp_host and self.smtp_user and self.smtp_password
            and self.credentials_readable
        )

    @property
    def is_personal(self) -> bool:
        return self.scope == SCOPE_PERSONAL


# ── Key generation ───────────────────────────────────────────────

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: str) -> str:
    return _SLUG_RE.sub("-", value.lower()).strip("-") or "mailbox"


async def generate_key(
    session: AsyncSession, *, scope: str, tenant: Tenant, owner_user_id: Optional[int]
) -> str:
    """Mint the stable identifier for a new account.

    Company mailboxes key off the tenant NAME rather than a counter, which is
    the whole backwards-compatibility story: tenant B's mailbox becomes `tenant B`,
    matching the env account and therefore every mail row and poll marker
    written since Session 7. A second mailbox for the same company (bookings@)
    falls through to the numeric suffix.

    Until the cutover this also had to dodge the keys of any still-configured
    env mailbox. That branch is gone with the env source itself (Session 24-CUT,
    D-C) — every mailbox is a row now, so the row keys are the whole namespace.
    """
    if scope == SCOPE_PERSONAL:
        base = f"u{owner_user_id}-{_slug(tenant.name)}"
    else:
        base = _slug(tenant.name)
    taken = set((await session.exec(select(MailAccountConfig.key))).all())
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


# ── Sources ──────────────────────────────────────────────────────
#
# There used to be two: `_env_accounts()` read the Session 7 `.env` mailbox, and
# `_from_config()` reads a row. The env source was removed at the cutover
# (Session 24-CUT, D-C) once both company mailboxes existed as rows.
#
# `MailAccount.source` survives it and still reads "db" everywhere. It is left
# in place deliberately rather than dropped along with its only alternative: the
# field is what a later reader checks when wondering whether an account can be
# edited, and a constant is cheaper than discovering the question again.


def _from_config(config: MailAccountConfig, tenant_name: str) -> MailAccount:
    readable = True
    try:
        imap_password = decrypt_secret(config.imap_password_enc)
        smtp_password = decrypt_secret(config.smtp_password_enc)
    except SecretDecryptionError:
        logger.error(
            "Mail account '%s': stored credentials are unreadable — SECRET_KEY "
            "changed. The password must be re-entered.", config.key,
        )
        imap_password = smtp_password = ""
        readable = False
    return MailAccount(
        key=config.key,
        tenant_id=config.tenant_id,
        tenant_name=tenant_name,
        address=config.address,
        display_name=config.display_name or config.address,
        # Empty string is normalised to None here rather than at every reader:
        # a blank text input must mean "no Reply-To header", never a header with
        # nothing in it.
        reply_to=config.reply_to or None,
        imap_host=config.imap_host,
        imap_port=config.imap_port,
        imap_user=config.imap_user,
        imap_password=imap_password,
        smtp_host=config.smtp_host,
        smtp_port=config.smtp_port,
        smtp_user=config.smtp_user,
        smtp_password=smtp_password,
        scope=config.scope,
        owner_user_id=config.owner_user_id,
        source="db",
        config_id=config.id,
        credentials_readable=readable,
        retry_after=config.retry_after,
        hidden_in_mail_module=config.hidden_in_mail_module,
    )


async def get_mail_accounts(session: AsyncSession) -> tuple[MailAccount, ...]:
    """Every active account. The database is the only source (D-C).

    Session 18 built this as "database first, env where no row claims the key",
    which was the migration path: the row keyed `tenant B` shadowed the env
    mailbox and inherited its history. The cutover finished that migration and
    removed the env source, so there is one source again — which is the point of
    D-C, and the reason a missing mailbox now means a missing ROW rather than an
    ambiguity between two places.
    """
    configs = (await session.exec(
        select(MailAccountConfig).where(MailAccountConfig.active == True)  # noqa: E712
        .order_by(MailAccountConfig.id)  # type: ignore[arg-type]
    )).all()
    tenants = {t.id: t for t in (await session.exec(select(Tenant))).all()}

    accounts: list[MailAccount] = []
    for config in configs:
        tenant = tenants.get(config.tenant_id)
        accounts.append(_from_config(config, tenant.name if tenant else ""))
    return tuple(accounts)


async def get_account(session: AsyncSession, key: str) -> Optional[MailAccount]:
    return next((a for a in await get_mail_accounts(session) if a.key == key), None)


async def get_company_account_for_tenant(
    session: AsyncSession, tenant_id: int
) -> Optional[MailAccount]:
    """The SHARED mailbox of a company. Personal accounts are excluded on
    purpose: a scheduler or a guest-automation run must never send from
    somebody's private address just because it happens to sit on that tenant."""
    return next(
        (a for a in await get_mail_accounts(session)
         if a.tenant_id == tenant_id and not a.is_personal),
        None,
    )


async def account_addresses(session: AsyncSession) -> set[str]:
    """Lower-cased own mailbox addresses — the CRM auto-matcher must never
    link our own accounts as 'contacts'."""
    return {a.address.lower() for a in await get_mail_accounts(session) if a.address}


def may_use_account(account: MailAccount, user, perms) -> bool:
    """Whether this user may read from and send through this mailbox.

    Personal mailboxes answer to their owner alone (D94) and deliberately do NOT
    consult the company axis: it is the user's own address, and requiring the
    tenant right as well would lock someone out of their own mail the moment an
    admin narrowed their companies.
    """
    if account.is_personal:
        return account.owner_user_id == user.id
    return account.tenant_id is not None and perms.may_use_tenant(account.tenant_id)


async def visible_accounts(session: AsyncSession, user, perms) -> list[MailAccount]:
    return [a for a in await get_mail_accounts(session) if may_use_account(a, user, perms)]
