"""
Mail accounts as DATA (Session 18) instead of environment variables.

Until now the one mailbox lived in `.env` (IMAP_*_tenant B) and was assembled by
services/mail_accounts.py. the operator’s requirement for this session moved that into
the app: "erp@ ... soll im admin-bereich mit credentials bespielt werden können,
genau wie info@tenant B und someone@example.com" — company mailboxes are set up
by an admin in Company Settings → Integrations, and every user may additionally
register their own personal mailbox in their profile.

Two scopes, one table, because the difference is exactly one column:

- `company` — owner_user_id NULL. A shared mailbox. Its mails are visible to
  everyone holding that company (D29 shared-inbox semantics: read/replied live
  on the mail row, so one of the three answering marks it answered for all).
- `personal` — owner_user_id set. Only the owner sees its mails (D94). This is
  the first per-user boundary in the mail module; the enforcement lives on
  `mails.owner_user_id`, denormalised at ingest exactly like tenant_id, so
  visibility never depends on a config row that can be edited or deleted later.

`key` is the stable identifier written onto every Mail row and into the IMAP
poll state. It is generated once from tenant (and user) and then never changes —
renaming it would orphan mail history and re-baseline the mailbox. Company
accounts key off the tenant name, which is why the tenant B mailbox created in the
UI lands on exactly the key `tenant B` that the .env account already used, and its
Session 7/8 mail history stays attached.

Passwords are encrypted with app.core.secrets (never hashed — IMAP needs the
plaintext on every poll, see that module) and never leave the backend: the API
returns `imap_password_set: bool`, not the value.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

SCOPE_COMPANY = "company"
SCOPE_PERSONAL = "personal"
SCOPES = [SCOPE_COMPANY, SCOPE_PERSONAL]


class MailAccountConfig(SQLModel, table=True):
    __tablename__ = "mail_accounts"
    __table_args__ = (
        UniqueConstraint("key", name="uq_mail_accounts_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Stable identifier stored on Mail.account_key — generated, never edited.
    key: str = Field(index=True)
    scope: str = Field(default=SCOPE_COMPANY)
    #: The company this mailbox belongs to. Set for BOTH scopes: a personal
    #: address is name@company, and the badge on its mails says so.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: Set iff scope == personal. Deleting the user deletes this row
    #: (user_purge OWNED_TABLES) — the credential belongs to the account.
    owner_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)

    address: str                      # the mailbox address, also the From:
    display_name: str = ""            # From: display name + signature branding

    #: Where replies to mail from THIS mailbox should go (MK-3). NULL means
    #: "nowhere special" — no `Reply-To` header is written at all, and a reply
    #: goes to `address` the ordinary way.
    #:
    #: The column hangs on the MAILBOX, not on what is being sent, and both
    #: sending paths read it: `mail_smtp.send_mail()` and the newsletter's own
    #: `newsletter.build_message()`. One field, one meaning — if only the
    #: newsletter honoured it, the same column would mean two different things
    #: at two mailboxes.
    #:
    #: ⚠️ It is NOT a global switch, which is the tempting misreading. It is set
    #: on `someone@example.com` alone; every other mailbox keeps NULL and is
    #: completely unaffected. Replies to `someone@example.com` still go to
    #: `someone@example.com`.
    #:
    #: Why it exists at all: the newsletter mailbox is send-only and is
    #: deliberately never polled (`imap_host` blank, measured 2026-08-17). A
    #: reply to it would be delivered into a box nobody opens — so without this
    #: the default path leads nowhere, which is a stronger reason than
    #: convenience.
    reply_to: Optional[str] = None

    imap_host: str = ""
    imap_port: int = 993              # IMAPS
    imap_user: str = ""
    imap_password_enc: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    smtp_host: str = ""
    smtp_port: int = 465              # SMTPS
    smtp_user: str = ""
    smtp_password_enc: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))

    #: Off switch that keeps the credentials — a mailbox under maintenance is
    #: not polled and cannot be sent from, without anyone retyping a password.
    active: bool = Field(default=True)

    #: Keep this mailbox out of the Mail module's day-to-day surface (MK-2 Teil
    #: B). It stays a fully live account everywhere else — it is NOT an off
    #: switch, and the difference matters in both directions:
    #:
    #:   * `active=False` would hide it from `get_mail_accounts()` entirely, and
    #:     the newsletter could then not resolve its own sending account at all
    #:     (`POST /marketing/campaigns/{id}/send` would answer 422). That is the
    #:     wrong tool and an easy one to reach for.
    #:   * Leaving IMAP blank is not enough either. The poll does skip it, but
    #:     `GET /mail/accounts` feeds two lists that do not ask about IMAP: the
    #:     mailbox switcher (MailList.tsx, which maps every account unfiltered)
    #:     and the composer's sender picker (ReplyEditor.tsx, which filters on
    #:     `can_send` — precisely what a newsletter mailbox has).
    #:
    #: The second one is the reason this column exists rather than a screen
    #: tweak: an ordinary reply sent from `someone@example.com` is a
    #: mis-click nobody notices, on the address whose reputation the mailing
    #: list depends on.
    #:
    #: Filtered in `GET /mail/accounts` only — deliberately NOT in
    #: `visible_accounts()`, which the newsletter's own sending-account picker
    #: uses. Hiding it there would hide it from the feature it was created for.
    hidden_in_mail_module: bool = Field(default=False)

    # ── Failure health (mail-safety A3/A4, 2026-09-10) ───────────────────────
    #
    # The incident these six exist for: a stale password retried every five
    # minutes, forever, at full speed, until the provider blocked the line's IP.
    # A wrong credential does not become right by being tried again — but a
    # timeout does, so the two must never share a counter.
    #
    # Auth failures count towards a hard stop; network failures buy time.
    consecutive_auth_failures: int = Field(default=0)
    consecutive_network_failures: int = Field(default=0)
    #: Set by network failures only. While it lies in the future the poll skips
    #: this account (5 -> 10 -> 20 -> 40 -> 60 minutes). Naive UTC, like every
    #: other timestamp on this table.
    retry_after: Optional[datetime] = Field(default=None)
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    last_error_at: Optional[datetime] = Field(default=None)
    #: Why the machine switched this mailbox off: 'auth_failed' or
    #: 'decryption_failed'. NULL means a person did it in the settings screen,
    #: and that distinction is what lets the UI say "re-enter the password"
    #: rather than "somebody deactivated this".
    disabled_reason: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
