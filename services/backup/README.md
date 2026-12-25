# services/backup

**Purpose.** A daily encrypted backup of one instance, kept locally; an off-site target is
optional and modular.

**Rules.** Select by directory plus exclude list, never by name pattern. Upstream
bandwidth matters: a restore takes as long as the backup. A backup counts once a restore from it was verified. A manual run proves the
function, never the operation: operation is a timer that is installed, enabled, and has run
by itself.

**Commands.**

```
./install.sh backup init   <instance dir> [--answers FILE]   local directory, off-site target, key
./install.sh backup now    <instance dir> [--label NAME]     one snapshot, then the off-site copy
./install.sh backup run    <instance dir>                    what the timer calls: now, retention, status
./install.sh backup status <instance dir>                    read-only; exit code = number of findings
./install.sh backup list   <instance dir>                    local and off-site snapshots
./install.sh backup verify <instance dir> [--snapshot ID] [--remote] [--key-file FILE]
./install.sh restore --from <backup dir | remote:path> [--snapshot ID] [--key-file FILE] [--answers FILE]
sudo services/backup/timer-install.sh <instance dir> [--disable | --remove]
```

- **Engine:** `pg_dump` and `tar`, encrypted with `age` to a recipient, copied with
  `rclone`. The machine holds only the public key: it writes snapshots it cannot read.
  `init` shows the private key once and has it pasted back as proof, then clears the
  screen; from then on the key lives only where the operator keeps it.
- **What a snapshot holds (format 2):** see `backup.conf` in this folder. The database, the
  ERP's data directory minus its exclude list, the instance files (`.env` with the data
  key, `instance.yml`, marker, backup settings), and the **instance tree**: the whole
  instance directory minus `BACKUP_TREE_EXCLUDE` (the ERP copy, the model cache, the status
  directory, the knowledge export the ERP rewrites). Intake, outbox, AI state and keys,
  `certs` (a CA bundle the ERP may be given for a payment server) and the knowledge tree
  are in, and so is any directory a later ERP version adds. Docker volumes other than the
  database are not: the proxy's own certificate authority is made new after a restore. Checksums are written last; a directory without them is an interrupted run, never a
  snapshot. Format 1 snapshots (no instance tree) still restore, with empty bind sources.
- **Timer:** `sovereign-backup@.service` and `sovereign-backup@.timer` in this folder,
  installed verbatim into `/etc/systemd/system` by `timer-install.sh`; per instance only a
  drop-in (user, directories) and the time of day from `BACKUP_TIME` in the instance's
  `backup.conf` (default 00:00, in the **machine's** time zone). **The machine's zone must
  be the site's**, because the rule is midnight where the machine stands:
  `sudo timedatectl set-timezone <Area/City>` during setup. `timer-install.sh` and
  `install.sh check` report UTC as a finding unless the instance's `backup.conf` says
  `SITE_TIMEZONE=UTC`; with `SITE_TIMEZONE=<Area/City>` there, any other machine zone fails
  the timer install. `Persistent=true`: a run missed while the machine was off is caught up
  at the next start. A system unit with `User=` rather than a user unit: no linger, no
  login session, and every user can read its state.
- **Retention:** after a successful run only. Keeps the newest `BACKUP_KEEP_LOCAL` (7) here
  and `BACKUP_KEEP_OFFSITE` (30) off-site, plus, outside those counts, the newest snapshot a
  key has opened (`verify` with the key records it) and every labelled one
  (`backup now --label before-upgrade`). Interrupted runs and copies are removed.
- **Status:** every run, failure included, ends by writing
  `<instance>/status/backup-status.json`, which the ERP's backup panel reads. A summary
  only: times, sizes, outcome, whether the timer or a person started it; no path, no
  location, no key. `backup status` checks the timer (installed as in this repository,
  enabled, active, schedule as configured, Persistent, this directory, this user), the last
  run (by the timer, younger than 48 h, complete), the newest snapshot (intact, copied
  off-site) and whether a key has ever opened one. What it cannot measure is "NOT measured"
  and counts as a finding.
- **Targets:** `backup/targets/targets.def`. `init` leads a cloud drive's browser consent
  itself and proves every target with a probe before a key is made.
- **Restore:** checksums, key and instance archive are checked before anything is written.
  On a foreign machine the egress lock must be measured as set. The instance tree comes
  back owned by the instance's user, never over the `.env` the restore wrote. Every channel
  is disarmed before the backend first starts. The timer is a host unit and is never in a
  snapshot: the restore names the install command.

**Open.** One storage root per instance with a subfolder per service. The knowledge tree
is in the normal snapshot; once it is large, every night is a full copy, and the engine is
revisited for it. On a new machine, a restore from a cloud drive needs the rclone remote
set up by hand first (`init` leads that consent, `restore` does not).
