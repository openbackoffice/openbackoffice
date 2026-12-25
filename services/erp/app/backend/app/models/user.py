from datetime import datetime
from typing import Optional
from sqlalchemy import JSON, Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    name: str
    role: str = Field(default="user")  # 'admin', 'user', 'service'
    # Session 12 (RBAC): the preset an admin last applied, e.g. 'accountant'.
    # A LABEL for the admin UI and for auditing only — the actual rights live in
    # user_module_permissions and are what require_module() reads. Keeping the
    # preset non-authoritative is what allows per-user overrides (D42).
    role_preset: Optional[str] = None
    #: ⚠️ The six credential columns on this model carry `repr=False`, and
    #: this one is where a reader would first wonder why. pytest prints the repr
    #: of every test argument, and `admin_user` is an argument to a few hundred
    #: tests here — so on 2026-09-10, when a mail fixture broke, every failure
    #: report in that run opened with a full `User(...)` dump. Hashes are not
    #: plaintext, but a bcrypt hash in a shared log is still an offline attack
    #: someone else gets to run at their leisure, and `totp_secret_enc` below is
    #: not a hash at all — it is recoverable with the key.
    #:
    #: The sibling case is the one that actually leaked: `SystemEmailConfig`
    #: printed the live `erp@` password the same way, same run.
    password_hash: Optional[str] = Field(default=None, repr=False)  # NULL for service accounts
    refresh_token_hash: Optional[str] = Field(default=None, repr=False)
    # Service-Token-Validation: implemented in Phase 2 — see docs/the bot-bridge.md
    service_token_hash: Optional[str] = Field(default=None, repr=False)  # sha256, not bcrypt
    default_tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    is_active: bool = Field(default=True)
    avatar_path: Optional[str] = None  # relative path under /app/data/avatars, served at /media/avatars/...
    # Forgot-password flow: sha256(token) so a lookup can use a plain WHERE clause
    # (unlike bcrypt — not needed here since the token itself is already a high-entropy
    # random value, not a user-chosen password).
    password_reset_token_hash: Optional[str] = Field(default=None, repr=False)
    password_reset_expires_at: Optional[datetime] = None
    # ── TOTP second factor (Session SEC-2FA) ────────────────────────────────
    # Voluntary for everyone including admins (the operator 2026-08-07). Enabled means
    # `totp_enabled_at` is set — the secret alone is NOT the switch: setup
    # stores it first and only the code-verified enable step arms it, so an
    # abandoned setup can never lock anyone out.
    #
    # The secret is ENCRYPTED (Fernet, own HKDF info string in core/secrets.py),
    # not hashed — verification needs the plaintext back, same as mailbox
    # passwords. The documented price is the same too: rotating SECRET_KEY makes
    # every stored TOTP secret unreadable, which fails CLOSED at the login step.
    # recovery.md carries that consequence next to break-glass.
    totp_secret_enc: Optional[str] = Field(default=None, repr=False)
    #: Doubles as the admin-visible fact ("since when") in Settings → Users.
    totp_enabled_at: Optional[datetime] = None
    #: Highest RFC-6238 time-step counter that ever signed this user in. A code
    #: at or below it is refused — an observed code cannot be replayed inside
    #: its 30-second window. Survives disable+re-enable resets (nulled then).
    totp_last_counter: Optional[int] = None
    #: The half-signed-in state between "password was right" and "code was
    #: right": sha256 of a short-lived token the login hands the browser
    #: instead of real tokens. Same single-slot pattern as the reset token —
    #: a second login attempt simply overwrites the first.
    totp_pending_token_hash: Optional[str] = Field(default=None, index=True, repr=False)
    totp_pending_expires_at: Optional[datetime] = None
    # Mail signature sources (Session 7) — rendered under outgoing mails next to
    # the account branding. Both optional; the signature degrades gracefully.
    job_title: Optional[str] = None
    phone: Optional[str] = None
    # Appearance (Session 14-D, 2026-07-27). Two columns rather than a settings
    # blob so an admin can read them in the users list and a migration can
    # backfill them — same reasoning as `default_tenant_id` sitting here.
    #
    # Why on the ACCOUNT and not in localStorage: a colleague reads on more than one
    # machine, and the whole point of the setting is that he never lands on an
    # unreadable screen. The browser still caches the last value to avoid a
    # flash before /auth/me answers, but the account is the source of truth.
    theme: str = Field(default="dark")  # 'dark' | 'light'
    # Percent of the browser's base font size. 125 is the DEFAULT for everyone
    # (the operator 2026-07-27) — the readable setting is the one you get without
    # knowing the setting exists.
    text_scale: int = Field(default=125)  # 100 | 115 | 125 | 150
    # Minutes of inactivity before this account is signed out on its own device
    # (FB10 Teil 2b). NULL = off, which is today's behaviour and stays the
    # default: 15 | 30 | 60 otherwise.
    #
    # Optional, unlike text_scale above, and that is the whole design. "Off" has
    # to be a value the column can hold, because a number would mean every
    # account silently acquired a timeout it never asked for.
    #
    # PRIVATE (the operator’s decision): it protects the person holding the device, so
    # it is theirs to set. An admin-visible column would make it a policy, and a
    # policy is a different conversation.
    auto_logout_minutes: Optional[int] = Field(default=None)
    # Sidebar order, as a list of nav paths (22-B feedback round: "die
    # menu-items customizierbar sein - reihenfolge anpassbar"). Same reasoning
    # as `theme` above: it belongs to the person, not to one browser.
    #
    # Stored as PATHS rather than module keys, because the sidebar has entries
    # that are not modules (Settings, My page) and two entries that share one
    # module key (Dashboard and Board, D137). Unknown or missing paths are
    # tolerated on read — the frontend orders what it knows and appends the
    # rest — so adding or removing a nav entry can never strand a saved order.
    nav_order: Optional[list[str]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    # Which sidebar entries this user has hidden (FB6). Paths, like `nav_order`
    # above and for the same reasons.
    #
    # NULL is NOT "nothing hidden" — it means "I have never decided, use the
    # default for my role preset" (`PRESET_NAV_HIDDEN`). An empty list means "I
    # decided, and I want everything". Without that distinction a later change
    # to the defaults could never reach anyone who had opened the editor once.
    #
    # It is display only. Hiding is not a permission: `RequireModule` and
    # `require_module` keep answering exactly as before, and a hidden entry
    # stays reachable by URL. A test holds that down.
    nav_hidden: Optional[list[str]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    # Notifications (Session 23-A, D150-D152). Three columns, no notification
    # table: the feed is DERIVED from the state of tasks, bookings, invoices and
    # the staff inbox, so there is nothing per-item to store. See
    # `app/services/notifications_feed.py` for why that was the choice.
    #
    # WHICH SOURCES ARE SWITCHED OFF — not which are on (FB9-1, 2026-08-10).
    #
    # This column used to be `notification_sources` and stored the opposite: the
    # sources a person had SELECTED. That reading has one failure mode, and it
    # cost half an hour of the Session-27 play-through round before anybody saw
    # it. Session 27 added `suggestions` to the registry. An account that had
    # never opened the settings held NULL, i.e. "everything", and got the new
    # source. An account that had once configured its bell held an explicit list
    # from before `suggestions` existed — and so the new source arrived SILENTLY
    # OFF. The more attentive user was punished, and the bell simply stayed
    # quiet with nothing wrong anywhere.
    #
    # Storing the OFF set inverts that permanently: a source nobody has ever
    # decided about is not in the set, so it is on. Every future source is on by
    # default for everyone, with no migration to remember and nothing to forget.
    #
    # An empty list therefore means "all sources on" and is the value a new
    # account starts with. NULL means the same thing and only occurs on rows
    # written before the migration; both are handled, because a default that
    # depends on nobody ever inserting a NULL is not a default.
    #
    # The API still speaks in terms of what is ON (`SettingsUpdate.sources` is
    # the checked boxes), and `put_settings` inverts once against the registry
    # as it stands at that moment. That is deliberate: a full snapshot from the
    # UI is unambiguous at the instant it is sent, and it is only STORAGE that
    # has to survive the registry growing later.
    notification_sources_off: Optional[list[str]] = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    # 'off' | 'weekly_monday'. Off is the default because the digest sends real
    # mail: nobody gets post they did not ask for (the operator 2026-08-01).
    notification_digest: str = Field(default="off")
    # BOT-1b (blueprint E101): when the messenger bot sends this account its
    # morning list, as "HH:MM" in the installation's time zone, or "off".
    # Next to the digest because it is the same kind of choice: a push the user
    # asked for, at a time the user picked. The bot reads it from /auth/me.
    messenger_reminder: str = Field(default="07:30", max_length=5)
    # When this account last had a digest (or was found to have nothing to say).
    #
    # This is the ONE place in the notification feature that stores rather than
    # derives, and the exception is principled: "did a mail leave the building"
    # is an EVENT, and D150 says events need rows. Nothing else can answer it.
    #
    # It exists because the the production box is off between 22:00 and 08:00. The first
    # cut fired the digest when the local hour EQUALLED 7, which on a machine
    # that sleeps through 07:00 means it would never have fired at all — not
    # late, never. With this stamp the job asks "is this week's digest still
    # owed?" instead, so it catches up whenever the box is next awake.
    notification_digest_last_sent_at: Optional[datetime] = None
    # What "unread" means when items have no rows to mark. Every derived item
    # carries the instant it BECAME TRUE, and anything newer than this stamp is
    # new to this reader. One column instead of a join table, and it degrades
    # honestly: a NULL stamp means "never looked", so everything counts.
    notifications_seen_at: Optional[datetime] = None
    # The CRM person this login IS (2026-07-25, D52). the operator: "was wir von
    # externen personen erfassen, das fliesst auch von internen personen ins
    # crm". Rather than copying a second set of contact columns onto `users`,
    # the profile page edits THIS person — one record, visible to the team like
    # any other contact. NULL until the user first saves contact details (or an
    # admin backfills), so nothing breaks for accounts that never do.
    #
    # Note the difference to `employees.user_account_id`: that links a login to a
    # PERSONNEL FILE (bank details, leave, salary — class 4, tenant-bound). This
    # links a login to a CONTACT CARD (phone, birthday, address — cross-tenant,
    # everyone may read). A user can have both, one, or neither.
    #
    # `use_alter=True` is load-bearing, not decoration: `persons.created_by_user_id`
    # already points at `users`, so this column closes a CIRCULAR foreign-key
    # dependency. Postgres is perfectly happy with it (both sides nullable), but
    # SQLAlchemy's create_all/drop_all — which is how the TEST database is built —
    # cannot topologically sort two tables that each depend on the other and
    # raises CircularDependencyError before a single test runs. use_alter tells it
    # to emit this one constraint as a separate ALTER TABLE afterwards. The
    # Alembic migration was already doing the equivalent (add_column, then
    # create_foreign_key), which is why production never saw this.
    person_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("persons.id", use_alter=True, name="fk_users_person_id"),
            nullable=True,
            index=True,
        ),
    )
