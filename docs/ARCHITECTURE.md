# Architecture

How this repository is built and how an instance comes about. For setting up a machine,
read [`operator-guide.md`](operator-guide.md) instead; this document is for whoever wants
to understand or change the installer.

## Repository layout

```
README.md                  what this is, the version, where to start
install.sh                 entry point: check | new | upgrade | backup | filing | dyndns | restore | vpn | bot | remove | egress
instance.example.yml       placeholders only; the planned full shape of an instance's settings
.github/workflows/         CI: LF, bash -n, shellcheck, tests, identity gate
lib/                       shell functions sourced by install.sh
  common.sh                logging, umask discipline, files written with an explicit mode
  checks.sh                pre-flight: hardware, OS, versions, network, the instance's user
  tz.sh                    the machine's time zone and whether it is the site's
  net.sh                   netplan check, the Tailscale command for a node
  egress.sh                egress lock: set / check / lift
  answers.sh               setup answers: terminal or answer file (parsed, never sourced)
  erp.sh                   `install.sh new` for the ERP, driven by services/erp/
  upgrade.sh               `install.sh upgrade`: labelled backup, new copy, checks, swap
  backup.sh                `install.sh backup init|now|run|status|list|verify`, driven by services/backup/
  restore.sh               `install.sh restore` from one snapshot of backup.sh
  filing.sh                `install.sh filing init|run|status`: documents into the accounting folders
  dyndns.sh                `install.sh dyndns init|run|status`: a public name that follows the line
  vpn.sh                   `install.sh vpn status`: the mesh VPN in operation, read-only
  bot.sh                   the messenger bot's .env lines and files; `install.sh bot token|status`
  remove.sh                `install.sh remove`: retire one instance
services/<name>/            one folder per service, a README.md in each
  erp/service.conf         non-secret settings, version, setup questions
  erp/secrets.def          secret NAMES only, never values
  erp/env.map              the ERP's .env as a table, neutral name -> ERP name
  erp/compose.override.yml ERP settings a new instance must not inherit (empty today)
  erp/app/                 the ERP itself, at this repository's version
  backup/                  backup.conf (what a snapshot holds), the timer units and their installer
  filing/                  filing.conf, the timer units and their installer
  dyndns/                  dyndns.conf, the timer units and their installer
  vpn/                     nvpn.conf (pinned version and checksum) and its installer
  bot/                     the messenger bot: its code (bot/), compose.yml, env.map, service.conf, tests
backup/targets/            targets.def: storage types (backup's off-site target, filing), one row each
tools/                     repository gates: identity / secret scan, LF check
tests/run.sh               unit tests for lib/ (fakes, no root, no network)
docs/                      the operator guide and this document
```

A service is described by data: for the ERP, `install.sh` learns what to ask and what to
generate from `service.conf` and `secrets.def`; for the backup, what a snapshot holds from
`backup.conf`; never from code.

## Where the ERP comes from

`services/erp/service.conf` says it in `ERP_SOURCE`:

- `tree`: the ERP is in `services/erp/app/`, at the version in `ERP_TAG`. `new` and
  `upgrade` copy it into the instance directory; nothing is fetched from anywhere. A new
  version arrives with `git pull` of this repository.
- `clone`: the ERP is cloned from a repository of its own at the tag in `ERP_TAG`, and
  `new` asks for that repository's URL. This is how the installer is developed; a checkout
  that carries `services/erp/app/` does not need it.

## Instance concept

- **One repository, n instances**, each on a machine of its own. Nothing in this
  repository belongs to an instance.
- `instance.yml` is written at setup on the machine, into the instance's own directory,
  never into a checkout of this repository. It holds what the installer knows today
  (name, host names, ERP version and source); `instance.example.yml` is the planned full
  shape, with placeholders.
- **One user per instance**: not root, no sudo, in the `docker` group, holding no other
  instance. This separates files and prevents accidental coupling; it does not separate
  instances from each other, because the `docker` group reaches every container of the
  machine. One machine per household or business is the real separation.
- **One instance per machine** in practice: the ERP publishes fixed ports (9443, 5433).
- Network identity (host name, addresses, VPN membership) is set up per machine, never
  copied from another one.
- Secrets live in the instance's `.env`, mode `600`, written through a file in memory.
  The `.env` holds infrastructure only (database password, data key); credentials of
  outside services are entered in the ERP itself and never asked by the installer.

## Setup order

```
checks → user → repository → new (unarmed) → first run → backup → timer → arm
```

1. **Checks** — hardware, OS, minimum versions, network, the instance's user.
2. **New** — the ERP copied, secrets generated, the stack started **unarmed**: the backend
   enforces arming, and every outgoing channel (mail, payment, messenger, AI) stays off
   until it is armed. A restore starts unarmed too, and on a foreign machine only behind
   an egress lock, which the operator lifts after checking the data.
3. **First run** — the ERP's own setup assistant at `/setup`: first admin, companies,
   modules, region, logos.
4. **Backup** — a local directory and an off-site target, a key whose private half only
   the operator holds, one restore proven, and the daily timer installed and enabled;
   `install.sh backup status` with 0 findings after a run the timer started.
5. **Arm** — last and deliberate: per channel, in the ERP's settings, after a test.

## Backup

- **Engine:** `pg_dump` and `tar`, encrypted with `age` to a recipient (public key), copied
  off site with `rclone`. The machine holds only the public key: it writes snapshots it
  cannot read.
- **Selection:** a directory plus an exclude list, never a name pattern, so a directory a
  later version adds is in without anyone naming it. What one snapshot holds is listed in
  `services/backup/backup.conf`.
- **Operation:** a system timer per instance (`services/backup/`), at midnight local time
  where the machine stands, caught up after downtime. `backup status` measures operation;
  a run by hand only proves the function.

## Filing

```
ERP ──> <instance>/outbox (document + job) ──> filing run, every minute ──> rclone ──> the company's folder
                 └────────────── result ◄──────────────┘
```

- **The ERP holds no credential for the storage** and does not know what it is. It names a
  folder per company; everything that reaches the storage runs on the machine, as the
  instance's user.
- **The machine decides what may be written to.** `filing init` turns the folders named in
  the ERP into a list (`<instance>/filing.conf`). A job for any other folder is refused,
  because a cloud drive's sign-in covers the whole account and the ERP must not.
- **One machine.** The list names the machine it was written on. A copy of the instance on
  another one files nothing until `filing init` ran there. This path therefore needs no
  arming in the ERP: naming a folder, connecting it and installing the timer are three
  deliberate steps on this machine.
- **One version.** The run calls the ERP's own script from the instance's copy, so the two
  halves of the exchange always match.

## Services

| Service | Role |
|---|---|
| `erp` | the ERP stack |
| `backup` | daily encrypted backup, local plus an optional off-site target |
| `filing` | documents into each company's accounting folder, on any storage, optional |
| `dyndns` | a public name that follows a line whose address changes, optional |
| `vpn` | operator access: Tailscale as the base, an account-free mesh VPN (Nostr VPN) beside it, optional |
| `bot` | the messenger bot: the ERP from a phone, in Telegram, as the person who asks, read-only except saving a voice draft by a tap (below) |

**Planned, not built yet:** a tunnel for public access on a domain of its own, an
agent layer that learns, and a knowledge tree with a nightly
wiki chain. `install.sh add-service` is reserved for them and not implemented yet. Bitcoin, Lightning and payment servers are out of scope: they belong on
a machine of their own.

## The messenger bot

One core that knows what the bot can do, one adapter per messenger (Telegram today). The
core never touches the database: every answer is a call to the ERP's API, the same routes
the browser uses.

```
phone (Telegram) ──> bot container ──> ERP backend (same compose project)
                       │  shared secret: heartbeat, pairing, unpairing; reads no data
                       │  per-person token: every read, with that person's rights
                       └─ state/: which Telegram account holds which token (700, in the backup)
```

- **As the person, never more.** Linking an account in the ERP (*Settings*, *Profile*,
  *Messenger*) mints a read-only token for that person; the ERP applies the person's
  modules and companies to every read made with it. A part the person cannot open is
  refused by the ERP, and the bot passes the refusal on. Unlinking, revoking the token or
  switching the person's account off ends it at the next message.
- **Unarmed means silent.** The bot asks the ERP every 30 seconds whether its channel is
  armed on this machine, and opens no connection to the messenger while the answer is no
  (or while the ERP does not answer). A restored copy therefore never answers anybody.
- **Delivering is code.** Each button or command runs one fixed route and one fixed way
  of printing its answer. Text the bot does not understand gets the menu back, never a
  guess. The bot makes no AI call of its own; when free questions come, they go through
  the ERP, which holds the AI settings, their limits and their arming.
- **One write, by a tap.** A voice message goes to the ERP, which transcribes it on
  the same machine and drafts a CRM entry; the bot shows the draft with *Save* and *Discard*.
  The tap carries no text, only where it came from (chat, account, message) and the draft's
  nonce, and the ERP saves only when all of them belong to that draft and the person may
  write that contact in the browser.
- **No build.** The stock Python image, pinned by digest, runs the bot's code (standard
  library only) from a read-only mount; `install.sh` copies the code on every `new`,
  `upgrade` and `restore`, and a hash of it in the environment recreates the container
  when it changed.
