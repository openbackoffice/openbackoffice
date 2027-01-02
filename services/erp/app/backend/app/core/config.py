from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # ── ONE model_config, at the bottom of the class ─────────────────────────
    # There used to be a second assignment right here, and Python being Python,
    # the later one silently won. Two of them meant two places to change a
    # setting and one of them doing nothing — the same failure shape as
    # CORS_ORIGINS below. Found in the B/1 security round; the surviving
    # definition is at the end of the class where the alias generator can refer
    # to the fields above it.

    # ── No default for the two values a stack cannot run without (ID-3, D-0) ──
    # Both used to carry a dev default here. Every compose file sets them (the
    # production one with `${…:?}`), so the defaults never ran anywhere that
    # mattered; what they did do was ship a known password and a known signing
    # key in the code, one forgotten variable away from being used. Without a
    # default, a missing variable stops the process at import with the field's
    # name instead. The URL carries the database password, hence `repr=False`.
    database_url: str = Field(repr=False)

    # ── `repr=False` on every secret in this class, and it is load-bearing ────
    #
    # A value that is not in the repr cannot be printed by accident, and
    # accident is the whole failure mode. Measured on 2026-09-10: a failing
    # fixture assertion in `test_login_hardening.py` printed the complete
    # `SystemEmailConfig` object, so the live password of
    # `someone@example.com` — the account the invoices go out on — stood in
    # plain text in the pytest output, and therefore in every terminal
    # scrollback and every log file that run ever touched.
    #
    # Nobody wrote a logging statement to make that happen. pytest prints the
    # repr of every test argument and of both sides of a failed assertion; a
    # traceback prints locals. So "we do not log secrets" is not a rule anyone
    # can keep by being careful — the framework does the printing.
    #
    # `secret_key` is the one that matters most, and it is not the one anybody
    # would have looked for. HKDF derives the Fernet key for EVERY stored
    # mailbox password and EVERY TOTP secret from it (`core/secrets.py`), so
    # this single line leaking is worth more than all the others together.
    #
    # ⚠️ A new secret field needs this too. `test_secrets_never_in_repr.py`
    # fails when one arrives without it, rather than trusting the next reader
    # to notice this comment.
    secret_key: str = Field(repr=False)
    environment: str = "development"

    # JWT
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    algorithm: str = "HS256"

    # Ceilings on request bodies (F4, core/body_limit.py). The first covers
    # everything that is not a file; the largest such field today is 1 MB of
    # base64 (whatsapp.py). The second has to stay above the 60 MB video cap of
    # services/content_assets.py. Both compose files pass them through.
    max_request_body_bytes: int = 2 * 1024 * 1024
    max_upload_body_bytes: int = 100 * 1024 * 1024

    # Knowledge-Base
    knowledge_base_path: str = "/knowledge"  # bind-mount in Docker; override in .env

    # ERP -> Knowledge export (Session 19, D100/D105). A SECOND, writable mount
    # pointing at `raw/company/erp/` inside the KB; the main mount above stays
    # read-only. Empty = the export does nothing, which is the default: the
    # target has to be chosen on purpose. On the the production box it points at a
    # sandbox outside ~/knowledge until the go-live cutover (Session 24), so
    # staging's copied test contacts never enter the real corpus.
    kb_export_path: str = ""

    # ── Topic-index consumption (Session TI-A, 2026-08-13) ───────────────
    # Whether the ERP reads the bot's generated `wiki/00_Topic_Index.md` as the
    # second step of the topic priority chain (override -> index -> folder ->
    # "Uncategorised"). OFF, and that is the decision, not a safety default:
    #
    #   contrib/the bot/TOPIC-INDEX.md §9 — the folder fallback already covers
    #   100 % of the corpus and only moves when folders move, while the index
    #   re-rolls ~40 % of its assignments every night (§7, 57 versions over 61
    #   days: 19 % of entries survive a night with the same topic). It took a
    #   stable topic away from 180 files and gave them a nightly lottery ticket
    #   for the 6.5 % it covered.
    #
    # This is a CONSUMER switch, not a teardown: the box keeps generating the
    # file, `parse_topic_index()` and the format contract in §6 are untouched,
    # and flipping this back to True restores the old behaviour with no
    # migration. Deliberately not read from the box's .env — nothing has to be
    # set anywhere for the decision to hold.
    kb_topic_index_enabled: bool = False

    # CORS — comma-separated origins.
    #
    # SEC-A-07: the field is `cors_origins_raw`, so pydantic-settings looked for
    # `CORS_ORIGINS_RAW`, while every compose file has always set `CORS_ORIGINS`.
    # `extra="ignore"` swallowed the mismatch without a word, so production ran
    # on the two localhost defaults below with `allow_credentials=True`, and
    # `docker-compose.prod.yml` carried a comment claiming otherwise. Measured:
    #
    #     CORS_ORIGINS=https://proof-a.invalid      -> ['http://localhost:5173', ...]
    #     CORS_ORIGINS_RAW=https://proof-b.invalid  -> ['https://proof-b.invalid']
    #
    # Harmless so far only because the SPA and the API share one Caddy origin.
    # The alias makes the knob real BEFORE step C, where somebody will set
    # BF2_PUBLIC_URL and reasonably expect CORS to follow.
    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://localhost:3000",
        validation_alias="CORS_ORIGINS",
    )

    # Frontend base URL — used to build links embedded in emails (password reset)
    frontend_base_url: str = "http://localhost:5173"

    # ── The newsletter's public face (MK-5) ───────────────────────────────────
    #
    # ⚠️ **Both of these exist to remove a DOMAIN MISMATCH from a bulk mail**,
    # and the occasion is measured: on 2026-09-08 campaign 10 went to 94 people
    # from `someone@example.com`, and GMX filed it as spam. SPF, DKIM and
    # DMARC are all in order for that domain (checked 2026-09-09: SPF
    # `include:_spf.tld-mx.com`, a published `default._domainkey`, DMARC
    # `p=quarantine` with strict alignment on both axes). What is NOT in order is
    # what the mail points AT: every link in it, and the masthead image, resolved
    # to `erp.example.org` — a domain with no mail relationship to the
    # sender, no reputation, and a Cloudflare tunnel to a home machine behind it.
    # A body whose links live on a different domain from the From address is a
    # long-standing filter signal, and a remote image from that same unknown host
    # is a second one.
    #
    # ⚠️ **Both default to empty, which means "behave exactly as before".** They
    # are inert until DNS exists for them; a setting that silently changed 94
    # unsubscribe links the moment it was deployed would be worse than the
    # problem. See `docs/known-context.md` for what has to be set up first.
    #
    # ⚠️ And a warning about the FIRST one specifically: whatever host is put
    # here has to actually SERVE the SPA, because `/unsubscribe/{token}` and
    # `/preferences/{token}` are frontend routes. A redirect to the ERP would
    # hand the reader straight back to the domain this is meant to keep out of
    # the mail. The intended shape is a second hostname on the same tunnel.
    newsletter_base_url: str = ""
    #: Absolute URL of the mail masthead, served from the sender's own domain.
    #: When empty, `newsletter.mail_logo_url` falls back to the `-email.png`
    #: convention on `frontend_base_url`, which is what MK-3 built.
    newsletter_logo_url: str = ""

    # ── The master switch for every mail server connection (A1, 2026-09-10) ──
    #
    # OFF by default, and that default is the whole point. `mail_outbound_allowed()`
    # in services/mail_transport.py reads it: production always sends, every other
    # environment needs this set to true on purpose.
    #
    # The reason is measured, not theoretical. A second, complete bf2 stack ran on
    # the developer notebook against a production dump; its mailbox rows were live,
    # its passwords stale, and the IMAP poll produced ten failed logins an hour
    # until domains.co.za blocked the whole line's IP — Outlook, websites and mail
    # for everyone on that connection, several times a day. Nothing in the code was
    # wrong; nothing in the code said "you are not production, do not dial out"
    # either. See docs/mail-safety.md.
    mail_outbound_enabled: bool = False

    # ── Instance arming (SAFE-1b, docs/mail-safety.md §7) ──
    #
    # R6: an instance only acts outward on a channel that was armed ON THIS
    # MACHINE. The machine is the host's /etc/machine-id, mounted read-only at
    # this path (both compose files). Missing or empty file → no identity → every
    # channel reads unarmed. Fail closed.
    instance_machine_id_path: str = "/run/bf2/machine-id"
    # Phase 1 of M4: `false` only LOGS "WOULD BLOCK <channel>" once per channel
    # and process and lets the call through; `true` blocks. Flipping this is
    # SAFE-1c, not a side effect of anything else. Passed through by both
    # compose files — a setting the container never sees is a dead switch (H19).
    arming_enforce: bool = False

    # SMTP — system email for password-reset + future notifications.
    # Kept separate from the imaplib/smtplib inbox module (v1, unchanged) — this is
    # outbound-only, single account. Fill real values in .env (gitignored), never here.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = Field(default="", repr=False)
    smtp_from_email: str = ""
    smtp_from_name: str = "OpenBackoffice"
    smtp_use_tls: bool = True

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password)

    # ── Mail module (Session 7) ──────────────────────────────────────────
    # The nine `*_tenant B` settings that lived here were REMOVED at the cutover
    # (Session 24-CUT, D-C). Session 18 turned mailboxes into encrypted records
    # in `mail_accounts` and gave the new row the key `tenant B` on purpose, so it
    # would shadow this account and inherit its mail history and poll marker.
    # That adoption is done: both company mailboxes are rows, and the env path
    # had been returning nothing for weeks.
    #
    # A second mailbox is now added in Settings → Company mailboxes. There is no
    # `*_tenant A` block to copy, and adding one would re-create the split-brain
    # this removal ends.

    # Poll cadence for all configured accounts (scope-sync 2026-07-23: 5 min).
    mail_poll_interval_minutes: int = 5

    # Guest-communication runner cadence (Session 9). Hourly is plenty: due
    # times are day-granular (send from 09:00 local time) and the runner
    # catches up after downtime within each touchpoint's send window.
    guest_automation_interval_minutes: int = 60

    # RENT-MAIL-1b: how often booking mails are read and needs-you cases are
    # mailed (services/attention.py). Ten minutes because the point is "sofort":
    # the hourly guest run left up to an hour between a booking mail and the
    # alert about it. `<= 0` = off (A0): no alert mail at all, the bell stays.
    needs_you_interval_minutes: int = 10

    # ── Guest site (GS-1, 2026-10-07) ─────────────────────────────────────
    # The website that hosts the per-unit guest folders, the "please read
    # before booking" pages and the online indemnity. Links are BUILT from this
    # base, the unit's `guest_slug` and the guest's language — see
    # services/guest_site.py. The pages are noindex and carry the wifi
    # password, so these links only ever go into guest mails and booking
    # documents, never onto a public page.
    #
    # Both values are INSTANCE VALUES (services/instance_values.py): the
    # app_settings row wins, this is only the fallback, and the default is
    # empty = off. GS-1 shipped the bot's website and sender address here,
    # which broke the NI-1 rule; migration a9e3f5c1b7d2 moved them into rows
    # written only where a `tenant B` tenant exists.
    guest_site_base_url: str = ""
    # The sender address the website's indemnity form mails from. Mails from
    # it that arrive in a synced company mailbox are read as indemnity
    # submissions (services/indemnity.py). A mail is never treated as one on
    # the strength of its subject alone: anybody can write a subject.
    indemnity_sender: str = ""
    # RENT-MAIL-1: where a case that needs a human is mailed, once per case
    # (services/attention.py), and the extra address for a mailbox the machine
    # switched off. Instance values like the two above: empty = no mail, the
    # bell still shows the case.
    attention_email: str = ""
    ops_alert_email: str = ""
    # GS-IND-OFF (the operator, 2026-10-10): guests sign the indemnity on PAPER at
    # check-in. Off = no indemnity paragraph in new default texts, no
    # reminder mail, no bell, no "online indemnity" links in the ERP. Ingest,
    # review and the 3-year retention keep running. Fallback only: the
    # installation's value is the `indemnity_online` row in `app_settings`
    # (Settings → Instance), see services/instance_values.py. A string like
    # every instance fallback: "true" = on, empty or anything else = off.
    indemnity_online: str = ""

    # ── NightsBridge booking mails (GS-1, 2026-10-08) ─────────────────────
    # NightsBridge (the channel manager, BBID 40274) mails every new booking
    # and every cancellation to info@tenant B — with guest, dates, unit, amount
    # and its own booking id. Those mails are read into bookings
    # (services/nightsbridge_mail.py). Comma-separated; a mail counts only
    # from one of these senders AND with a recognised subject. The addresses
    # are NightsBridge's own, the same for every property that uses it — a
    # fact about the vendor, not about this installation (allow-listed in
    # tests/test_instance_neutrality.py).
    nightsbridge_senders: str = "booking@nightsbridge.co.za,noreply@nightsbridge.co.za"
    # Who may bring a bank statement by mail (RENT-FIN-5): domains of banks,
    # comma-separated. The sender alone proves nothing, so a mailed statement
    # also has to be protected with the company's own number; see
    # services/rental_doc_intake.py. A fact about the bank, like the above.
    bank_statement_domains: str = "standardbank.co.za"
    # The iCal feed sync is OFF since the NightsBridge mails arrived (the operator,
    # 2026-10-08): the feeds mirrored a booking from one platform as a block on
    # the other, so the calendar showed blocked dates instead of guests. The
    # code stays for an installation without NightsBridge; set true to use it.
    ical_sync_enabled: bool = False

    # ── Mail AI drafting (Session 8, D25) — provider-agnostic ────────────
    # OpenAI-compatible chat-completions endpoint. Start: PPQ + Claude Sonnet;
    # after the the production box migration a local model (Ollama etc.) is just a
    # different base_url/model here — no code change. The model slug must
    # exist at the provider (PPQ slugs can differ from Anthropic's IDs).
    mail_ai_base_url: str = "https://api.ppq.ai"
    # Empty on purpose (AI-1a): an unconfigured task takes its model from the
    # shared catalog (`ai/models.catalog.json`, lane by task kind), not from a
    # literal here. Until 2026-09-26 this line said `claude-sonnet-5`, and on
    # the first instance every cloud task ran on it without anyone having
    # chosen it — no row and no .env named a model.
    mail_ai_model: str = ""
    mail_ai_api_key: str = Field(default="", repr=False)
    mail_ai_timeout_seconds: int = 90  # LLM calls are slow; UI shows a loading state

    # BOT-1b (D199). The local model server the messenger assistant's local
    # stages use when their Settings → AI rows name no endpoint, e.g.
    # `http://host.docker.internal:11434/v1` for an Ollama on the host. Empty =
    # those stages are "not configured", and the assistant says so; it never
    # borrows the cloud default instead (that would be the silent switch).
    ai_local_base_url: str = ""
    # Seconds one local call may take. Generous on purpose: a 4B model on a
    # CPU-only box answers at ~5 tokens/s (measured on the drill host,
    # 2026-11-25), and the operator chose result over speed.
    ai_local_timeout_seconds: int = 600

    # Where the shared model catalog is mounted (read-only), see
    # services/model_catalog.py.
    ai_home: str = "/ai"

    # AI-1b. The host's AI state directory (`~/.local/state/ai` of the host
    # user), mounted READ-ONLY: the ERP shows the measured hardware profile in
    # Settings → AI and never writes it. Missing → "not measured".
    ai_state_dir: str = "/run/bf2/ai-state"
    # AI-1b (E1 = E5). The ONE place the host's programs get the cloud key
    # from: the ERP writes `<dir>/ppq.env` (mode 600, owned by the host user)
    # while `ai_cloud` is armed for this machine and removes it otherwise.
    # Missing directory → nothing is written, and that is reported, not guessed.
    ai_keys_dir: str = "/run/bf2/ai-keys"
    # The container runs as root; the readers run as the host user. Without the
    # chown the file would be root's and unreadable for them. 1000 is the first
    # user on a fresh install; bf2-host-audit.sh compares it with the real owner.
    ai_keys_uid: int = 1000
    ai_keys_gid: int = 1000

    @property
    def mail_ai_configured(self) -> bool:
        return bool(self.mail_ai_api_key)

    # ── Document scanning / OCR (Session 15) ─────────────────────────────
    # Same provider-agnostic idea as MAIL_AI above, but its own three settings:
    # drafting and vision are different capabilities and will end up on
    # different local models (a text model cannot read an invoice). Each falls
    # back to the MAIL_AI value when left empty, so today one PPQ key serves
    # both and pointing OCR at a local vision model later touches only .env.
    doc_ai_base_url: str = ""
    doc_ai_model: str = ""
    doc_ai_api_key: str = Field(default="", repr=False)
    # 85, not 120 (Session RS, C.3). Cloudflare gives up on a running request
    # after roughly 100 seconds, so a 120-second provider timeout is not
    # reachable from outside: the user gets a Cloudflare error page instead of
    # an ERP message, and the ERP never learns that anything went wrong. The
    # value has to sit BELOW the edge's window for the origin to be the one that
    # answers.
    #
    # 85 is measured, not guessed. `ai_usage_log`, task 'ocr', production,
    # 2026-08-15: the slowest SUCCESSFUL scan of the last 30 runs took 25 709 ms
    # — so 85 s is 3.3x the worst real case and cuts off nothing that works. The
    # only failure in those 30 runs took 127 419 ms, which is exactly the shape
    # this cap exists to stop. Before raising it again, re-measure; before
    # lowering it, check the same column.
    doc_ai_timeout_seconds: int = 85  # vision on a multi-page scan is slower than a text draft

    @property
    def doc_ai_effective_base_url(self) -> str:
        return self.doc_ai_base_url or self.mail_ai_base_url

    @property
    def doc_ai_effective_model(self) -> str:
        return self.doc_ai_model or self.mail_ai_model

    @property
    def doc_ai_effective_api_key(self) -> str:
        return self.doc_ai_api_key or self.mail_ai_api_key

    @property
    def doc_ai_configured(self) -> bool:
        return bool(self.doc_ai_effective_api_key)

    # Attachment storage root — override in tests; /app/data is the host-persisted
    # bind mount all other disk artefacts (avatars, invoice PDFs) already use.
    mail_attachments_dir: str = "/app/data/mail-attachments"

    # ── Automatic document intake (Session 25, D120) ─────────────────────
    # The directory a host-side rclone timer mirrors the watched OneDrive
    # folders into, plus the control file this backend writes for it. Empty =
    # the whole feature is inert, which is the default for the same reason
    # kb_export_path is: a target this consequential is chosen on purpose.
    # Compose sets it; the folders themselves are rows an admin creates and
    # each one is disabled until switched on.
    document_intake_path: str = ""
    # Supplier invoices arrive at human speed and the mirror runs on its own
    # timer anyway, so this is about how soon a drop shows up, not throughput.
    document_intake_interval_minutes: int = 10
    # BOT-BELEG-1: box folders (`box:card-receipts`) hold what the bot drops
    # there after a ✅. Nothing to mirror, so they are read every minute: the
    # slip should be booked while the chat is still open. `<= 0` switches the
    # minute job off; the regular pass above still reads them.
    document_intake_box_interval_minutes: int = 1

    # ── Filing into the accountants' OneDrive folders (FIN-FILE-1) ────────
    # The other direction of the same arrangement: this backend drops job files
    # here, deploy/bf2-accounting-filing.sh on the host uploads or moves with
    # rclone and leaves a result file. Empty = filing is off and sending an
    # invoice does exactly what it did before.
    accounting_outbox_path: str = ""

    # Read-only directory where the host backup chain drops its status summary
    # (Session 24-PRE-2). Empty in dev, where there is no chain to report on —
    # the panel then says so rather than inventing a green tick.
    ops_status_path: str = ""

    # UPD-1. The ONE writable host directory for updates: the host leaves
    # status.json and the deploy run's state here, the backend drops a request
    # file (apt.request / deploy.request) that a systemd path unit picks up.
    # Empty = the panel says "not set up on this machine" and nothing can be
    # requested — the state in dev, where there is no host behind it.
    updates_path: str = ""

    # ── Marketing company (the Brevo block until tenant B-WEB-1) ───────────
    # The company that does the marketing, resolved against `tenants.name` at
    # run time (services/marketing.resolve_marketing_tenant_id). Only the
    # fallback: the installation's answer lives in `app_settings`
    # (services/instance_values.py). Brevo itself is gone: the company site's
    # sign-ups arrive by mail (NL-WEB-1), the welcome mail is the ERP's own.
    marketing_tenant_key: str = ""

    # ── Content catalogue (Session SO-1) ─────────────────────────────────
    # Credentials for reading back what was published. ⚠️ **FALLBACK ONLY since
    # CRED-UI-1:** they are entered in Settings → Instance → Module settings and
    # live in `app_settings`. Nothing but services/connection_settings.py may
    # read them. With nothing entered the pull job registers, runs, finds nothing
    # configured and no-ops, which is the `register_jobs` contract.
    #
    # ⚠️ **Read is all this needs, and the token it will get can also write.**
    # The Meta token is a SYSTEM-USER token carrying `pages_manage_posts` and
    # `instagram_content_publish`; there is no read-only variant of it in the
    # current app. Putting it here therefore hands the ERP the ability to post,
    # which nothing in this session uses and nothing should until SO-2 decides
    # who executes. Worth revisiting with a purpose-made read token.
    content_facebook_page_id: str = ""
    content_facebook_token: str = Field(default="", repr=False)
    content_instagram_account_id: str = ""
    # Graph is pinned rather than floating: v18.0 is what the bot's adapters
    # have been posting through for months, so it is the version whose answers
    # are known to match what actually went out.
    content_graph_version: str = "v18.0"

    content_x_api_key: str = Field(default="", repr=False)
    content_x_api_secret: str = Field(default="", repr=False)
    content_x_access_token: str = Field(default="", repr=False)
    content_x_access_secret: str = Field(default="", repr=False)
    # The account whose timeline is read back. Numeric id, not a handle: a
    # handle can be changed by its owner and the id cannot.
    content_x_user_id: str = ""

    # tenant B-WEB-1: the three CONTENT_WP_* settings are gone with WordPress.
    # The company site lives in app_settings (services/company_website.py).

    # Raw material collected through the bot's `/idea`. Already mounted
    # read-only into the container (`/knowledge:ro` in docker-compose.prod.yml),
    # so this needs no new mount. ⚠️ In dev the mount points at
    # `knowledge-test-subset`, where this path does not exist — the importer
    # treats a missing directory as "nothing to import", never as an error.
    content_idea_path: str = "/knowledge/blog-inbox"

    # Where the composer learns the writing voice (BLOG-3 Durchspielrunde).
    # Both folders sit on the SAME read-only knowledge mount as the material
    # above, so this needs no new mount either — verified inside the production
    # container on 2026-08-29.
    #
    # ⚠️ The split is deliberate and the two are NOT interchangeable.
    # `voice` is the operator’s own long-form writing (the recovered operator.example blog,
    # 14 articles, German) and is what the Telegram bot has always anchored on —
    # measured, its size sort means the bot reaches nothing else. `site` is what
    # tenant-b.example currently carries, refreshed weekly by a host timer
    # (`the bot-website-ingest.timer`, Sundays 17:00), and it contributes the
    # subject matter and the place. `content_style_corpus` takes a quota from
    # each, because a size sort would drop the site half every time.
    #
    # ⚠️ Global, like the company website (app_settings), and therefore tied to
    # `content_tenant_key`: these are one person's voice and one company's site.
    content_style_voice_path: str = "/knowledge/blog-inbox/_stil-refs"
    # Empty since NI-1 — the site folder is the installation's, see
    # services/instance_values.py; empty = the corpus uses the voice half only.
    content_style_site_path: str = ""

    # The company the catalogue belongs to, resolved against `tenants.name` at
    # run time. NOT an id, and the reason is measured: dev and production carry
    # different ids for the same company, and MK-3 filed 96 subscribers under
    # the wrong one exactly that way. Empty since NI-1, like `marketing_tenant_key`.
    content_tenant_key: str = ""
    # The company whose letterhead a proof-of-work certificate carries (by
    # `tenants.name`). Empty = the employer's own. NI-1, instance_values.py.
    certificate_brand_tenant: str = ""

    # Posting happens roughly three times a month (SO-0). Hourly is already
    # generous; it exists so a post made through the bot shows up in the
    # catalogue the same day rather than at the next restart.
    content_pull_interval_minutes: int = 60
    content_timeout_seconds: int = 60
    # XE-1: how often the X engagement job looks. Searches are spaced by the
    # settings card (window ÷ searches per day); this is only the resolution.
    # `<= 0` means off, like every scheduler variable (mail-safety rule 6).

    # ── Meeting recorder (MEET-1) ────────────────────────────────────────
    # How often the pipeline looks for a recording to transcribe or analyse.
    # The tick only STARTS work (one recording at a time, in the background);
    # a 2-hour meeting takes ~45 minutes of transcription regardless of this
    # (MEET-2 measurement on the bot: real-time factor 0.38 on dense speech).
    # `<= 0` means off, like every scheduler variable (mail-safety rule 6).
    meeting_pipeline_interval_minutes: int = 1
    # faster-whisper model name. `medium` is the operator’s choice after the step-0
    # measurement on the bot (10 min English: small 40 s, medium 107 s, turbo
    # 79 s; medium had the best punctuation and numbers).
    meeting_whisper_model: str = "medium"
    # CPU threads for CTranslate2. The step-0 measurement used 8 at nice 19.
    meeting_whisper_threads: int = 8
    # Where the Hugging Face cache with the whisper weights is mounted. Read
    # only, and the model is resolved from it as a DIRECTORY, so the
    # transcription never reaches the hub. Empty = let faster-whisper download
    # (dev only; production sets this through compose).
    meeting_hf_cache_path: str = ""
    # BOT-1c (D200): the whisper model for messenger voice messages. Empty =
    # the first of small, medium, base found in the cache above (the operator
    # chose `small` for the drill host; instance A holds `medium`).
    bot_voice_whisper_model: str = ""
    # Audio is deleted this many days after the minutes are done (or the
    # recording failed). the operator, scope sync 2026-10-15: 30 days, not backed up.
    meeting_audio_retention_days: int = 30
    # Words whisper should spell right on THIS installation: places, company and
    # product names (step 0: a place and Kaaimans were wrong in every model). An
    # instance value (`instance_values.MEETING_VOCABULARY`), comma-separated;
    # this is only the fallback for the suite and the dev container.
    meeting_vocabulary: str = ""

    # ID-2 (identity pass 5b): who the AI speaks for. Instance values
    # (`instance_values.ASSISTANT_NAME` and the two beside it), so a new
    # installation's assistant is not called after instance A's bot and its
    # prompts do not name instance A's companies or town. Empty = the neutral
    # product wording; these are only the fallback for the suite and dev.
    assistant_name: str = ""
    ai_business_about: str = ""
    place_name: str = ""
    # MEET-1 feedback: the PRIVATE minutes lane (the operator 2026-10-16, "TEE model
    # GLM-5.3"). The ERP's own instance of PPQ's private-mode proxy, bound to the
    # bf2 Docker network's gateway (contrib/the production box/units/bf2-tee-proxy.service).
    # Empty = no private lane: a sensitive recording fails with that sentence.
    meeting_private_base_url: str = ""
    # MEET-2: speaker separation (sherpa-onnx). The two ONNX models are baked
    # into the image at build time with a pinned sha256 (backend/Dockerfile),
    # so there is no host mechanism and no download at run time. A directory
    # without them (an image built before MEET-2) leaves the transcript without
    # speaker labels and says so; it never fails the recording.
    meeting_diarization_dir: str = "/opt/bf2-models/diarization"
    # Clustering threshold when nobody said how many people speak. Higher =
    # fewer speakers. Tuned in MEET-2 against AMI ES2004a (4 speakers) and a
    # one-voice recording; the numbers are in docs/known-context.md → MEET-2.
    meeting_diarization_threshold: float = 1.0
    # Automatic count only: a voice with less than this share of the talk time
    # is folded into the nearest main voice (`meeting_audio.fold_minor_speakers`).
    # AMI, threshold 1.0: 7 voices raw (DER 26 %), 4 after folding at 5 % (DER
    # 24 %, better than a FIXED count of 4 at 31 %); the one-voice recording
    # stays at 1. The price: someone who says under 5 % is folded into another
    # voice. A recorder who knows the count sets it, and nothing is folded.
    meeting_diarization_min_share: float = 0.05

    # ── Bitcoin at the till (POS-BTC-1) ──────────────────────────────────
    # The ERP talks to BTCPay Server on the the Bitcoin box and to nothing else: BTCPay
    # holds the rate, the invoice life cycle and the connection to Core
    # Lightning and the node. What the ERP holds is ONE API key that can create
    # and read invoices of ONE store — no key material, no rune, no macaroon,
    # nothing that can move money. `services/btcpay.check_key` measures that on
    # every "Test & arm" rather than trusting the label on the key.
    #
    # ⚠️ FALLBACK ONLY since CRED-UI-1: they are entered in Settings → Instance →
    # Module settings and live in `app_settings`. Nothing but
    # services/connection_settings.py may read these four; whether Bitcoin is
    # set up is `connection_settings.btcpay().configured`. Nothing anywhere =
    # greyed out in the till with the reason, how every installation starts.
    btcpay_url: str = ""
    btcpay_store_id: str = ""
    btcpay_api_key: str = Field(default="", repr=False)
    # Path INSIDE the container to the StartOS root CA (PEM). BTCPay's
    # certificate is issued by the the Bitcoin box's own CA, so the system trust store
    # cannot verify it. ⚠️ There is no `verify=False` fallback anywhere: an
    # unreadable file makes Bitcoin unavailable, it does not make it
    # unverified. See `btcpay.tls_context`.
    btcpay_ca_bundle: str = ""
    # How long a guest has to pay. Lightning invoices die with it, so a longer
    # value widens the window in which a cancelled sale can still be paid
    # (D2: the payment then wins). BTCPay's own default is 15.
    btcpay_invoice_expiry_minutes: int = 15
    # The background reconcile (see services/pos_bitcoin.py). `<= 0` switches
    # it off, the house rule for every interval (main.add_interval_job).
    btcpay_reconcile_interval_minutes: int = 1
    # One request on the LAN. Short on purpose: the till waits on it.
    btcpay_timeout_seconds: float = 8.0

    # Bolt Card (POS-BTC-2): the most a single tap may pay, in the till's
    # currency (the operator: R1000). Bigger sales use the QR. `<= 0` switches card
    # payments off. See services/boltcard.py.
    boltcard_max_amount: float = 1000.0

    # GS-BTC: "Bitcoin is always 2 % cheaper than card or EFT" and "Lightning up
    # to R1000, above that on-chain" (the operator, 2026-10-07/08). Fallbacks only:
    # the installation's values live in `app_settings` and are changed in
    # Settings → Instance without a deploy (services/bitcoin_pricing.py).
    # Empty = no discount / no Lightning limit.
    bitcoin_discount_percent: str = ""
    bitcoin_lightning_max_amount: str = ""
    # GS-2: days a guest pay link works from the day it was made, capped at the
    # arrival day. Fallback only, like the two above; empty = arrival day.
    bitcoin_link_valid_days: str = ""
    # INV-BTC-1: the company (`tenants.name`) the BTCPay store belongs to. Only
    # ITS outgoing invoices may offer Bitcoin; empty = no invoice does. Fallback
    # only, like the three above (instance value `bitcoin_invoice_tenant`).
    bitcoin_invoice_tenant: str = ""
    # Public pay page (/pay/{token}): invoices one link may open per hour.
    # Each click at an expired invoice opens a new one; this caps what a
    # leaked link can do to the BTCPay store.
    booking_pay_invoices_per_hour: int = 12

    # ── Messenger bot (BOT-1a, D198) ─────────────────────────────────────
    # The shared secret between this backend and the instance's messenger bot
    # container. Generated by the installer and written into the instance's
    # .env; never asked, never typed. It authenticates the BOT PROCESS on the
    # three machine routes (`api/v1/messenger.py`): heartbeat, pairing, nothing
    # that reads ERP data. Data is read with a per-user token minted at pairing.
    # Empty means: this installation has no bot, and those routes answer 404.
    messenger_bot_secret: str = Field(default="", repr=False)

    @property
    def messenger_configured(self) -> bool:
        return len(self.messenger_bot_secret) >= 32

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins_raw.split(",")]

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    # The one and only model_config for this class — see the note at the top.
    #
    # `extra="ignore"` stays, deliberately, even though it is what hid SEC-A-07.
    # The box's .env legitimately carries values this class does not model
    # (host-side backup and intake settings read by shell scripts), so
    # `extra="forbid"` would refuse to start the backend over a variable that
    # was never addressed to it. The lesson from SEC-A-07 is therefore written
    # down as a rule rather than enforced by the parser: a field whose env name
    # differs from its attribute name MUST carry an explicit
    # `validation_alias`, and `cors_origins_raw` above is the worked example.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="",
        extra="ignore",
        populate_by_name=True,
        # A validation error otherwise prints `input_value`: the whole input,
        # every OTHER field included, cut off after a few characters. Measured
        # in ID-3 with DATABASE_URL unset: the error showed the first
        # characters of SECRET_KEY. `repr=False` does not reach that text.
        hide_input_in_errors=True,
    )


settings = Settings()
