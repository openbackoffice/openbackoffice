#!/usr/bin/env bash
# services/backup/timer-install.sh — the daily backup timer of ONE instance.
#
#   sudo services/backup/timer-install.sh INSTANCE_DIR            install or update, enable, start
#   sudo services/backup/timer-install.sh INSTANCE_DIR --disable  stop and disable (files stay)
#   sudo services/backup/timer-install.sh INSTANCE_DIR --remove   root's part of retiring the
#                                                                 instance (then: install.sh remove)
#
# One file, run as root, idempotent: a second run changes nothing and says so.
# It installs the two template units of this folder verbatim into
# /etc/systemd/system, writes the instance's two drop-ins (user and
# directories; time of day from the instance's backup.conf), enables and
# starts the timer, and then prints the END STATE of every assertion on its
# own line, measured from systemd rather than from what it just wrote. Exit
# code = number of assertions that do not hold.
#
# Why a system unit with User= and not a user unit: it runs without a login
# session and needs no linger, and is-enabled / is-active / show answer for it
# to every user, so `install.sh backup status` checks it without root
# (operator's choice, 2026-11-12, BACKUP-2).
#
# Change the time: edit BACKUP_TIME in the instance's backup.conf, run this
# again. Note: a Persistent timer whose new time has already passed today,
# and that has not run since, runs at once when it is restarted here.
#
# The time is local time WHERE THE MACHINE STANDS, and systemd reads it in the
# machine's zone; so the machine's zone must be the site's. UTC counts as an
# assertion that does not hold, unless the instance's backup.conf (or the
# environment) says SITE_TIMEZONE=UTC. SITE_TIMEZONE=<Area/City> makes the
# check exact: any other machine zone fails.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKOUT="$(cd "$HERE/../.." && pwd)"
# shellcheck source=lib/tz.sh
. "$CHECKOUT/lib/tz.sh"
UNIT=sovereign-backup
# Tests point this at a scratch directory; then no root is needed. Unset or
# empty means the real one, and root is required.
UNIT_DIR="${SOVEREIGN_UNIT_DIR:-/etc/systemd/system}"
# Where systemd keeps a Persistent timer's stamp (its last trigger). A stamp
# outlives its timer: one of a removed instance stayed on the drill host.
STAMP_DIR="${SOVEREIGN_TIMER_STAMPS:-/var/lib/systemd/timers}"

say()  { printf '[sovereign] %s\n' "$*"; }
okay() { printf '[sovereign] ok    %s\n' "$*"; }
bad()  { printf '[sovereign] FAIL  %s\n' "$*" >&2; nbad=$((nbad + 1)); }
die()  { printf '[sovereign] FAIL  %s\n' "$*" >&2; exit 1; }
nbad=0

inst="" disable="" remove=""
while [ $# -gt 0 ]; do
  case "$1" in
    --disable) disable=1; shift ;;
    --remove)  remove=1; shift ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)        die "unknown option $1" ;;
    *)         [ -z "$inst" ] || die "one instance directory only"; inst="$1"; shift ;;
  esac
done
[ -n "$inst" ] || die "usage: sudo $0 INSTANCE_DIR [--disable | --remove]"
if [ -z "${SOVEREIGN_UNIT_DIR:-}" ] && [ "$(id -u)" -ne 0 ]; then
  die "needs root (it writes to $UNIT_DIR): sudo $0 $inst"
fi
[ -d "$inst" ] || die "$inst is not a directory"
inst="$(cd "$inst" && pwd)"

# ── what the instance says ───────────────────────────────────────────────────
[ -f "$inst/.sovereign-erp" ] || die "$inst was not set up by install.sh (no marker)"
name="$(head -n1 "$inst/.sovereign-erp")"
[[ "$name" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || die "the instance marker holds no valid name"

# ── remove: root's part of retiring the instance (F3, FIX-1) ─────────────────
# Before anything else, and without needing backup.conf: an instance may be
# retired after its backup settings are gone. The timer goes first, so no run
# starts into a directory that is being removed.
if [ -n "$remove" ]; then
  timer="$UNIT@$name.timer"; svc="$UNIT@$name.service"
  systemctl disable --now "$timer" >/dev/null 2>&1 || true
  rm -rf "${UNIT_DIR:?}/$svc.d" "${UNIT_DIR:?}/$timer.d"
  rm -f "$STAMP_DIR/stamp-$timer"
  # the templates go only when no other instance uses them
  others="$(find "$UNIT_DIR" -maxdepth 1 -type d -name "$UNIT@*.service.d" | wc -l)"
  if [ "$others" -eq 0 ]; then
    rm -f "$UNIT_DIR/$UNIT@.service" "$UNIT_DIR/$UNIT@.timer"; say "templates removed: no instance uses them any more"
  else
    say "templates kept: $others other instance(s) use them"
  fi
  systemctl daemon-reload || bad "systemctl daemon-reload failed"
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  if [ "$v" != enabled ]; then okay "timer $timer is ${v:-not installed}, not enabled"; else bad "timer $timer still enabled"; fi
  v="$(systemctl is-active "$timer" 2>/dev/null)" || true
  if [ "$v" != active ]; then okay "timer $timer is ${v:-inactive}"; else bad "timer $timer still active"; fi
  for d in "$UNIT_DIR/$svc.d" "$UNIT_DIR/$timer.d" "$STAMP_DIR/stamp-$timer"; do
    if [ ! -e "$d" ]; then okay "gone: $d"; else bad "still there: $d"; fi
  done
  if [ "$nbad" -eq 0 ]; then
    say "root's part done; next, as the instance's user: $CHECKOUT/install.sh remove $inst"
  fi
  exit "$nbad"
fi

[ -f "$inst/backup.conf" ] || die "$inst has no backup.conf: run ./install.sh backup init $inst first"
conf() { sed -n "s/^$1=//p" "$inst/backup.conf" | tr -d '\r' | tail -n1; }  # last wins, as in lib/backup.sh
# the default lives in one place: services/backup/backup.conf
btime="$(conf BACKUP_TIME)"
[ -n "$btime" ] || btime="$(sed -n 's/^BACKUP_TIME_DEFAULT=\([0-9:]*\).*/\1/p' "$HERE/backup.conf")"
[[ "$btime" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || die "backup.conf: BACKUP_TIME '$btime' is not HH:MM"
target="$(conf BACKUP_TARGET)"; remote="$(conf BACKUP_REMOTE)"
site_tz="$(conf SITE_TIMEZONE)"; [ -n "$site_tz" ] || site_tz="${SITE_TIMEZONE:-}"
user="$(stat -c %U "$inst")"
[ "$user" != root ] || die "$inst belongs to root; the backup runs as the instance's user, never as root"
group="$(id -gn "$user")"
for p in "$inst" "$CHECKOUT"; do
  [[ "$p" != *[[:space:]]* ]] || die "path '$p' contains whitespace; systemd's Environment= would split it"
done
[ -x "$CHECKOUT/install.sh" ] || die "$CHECKOUT/install.sh missing or not executable"

timer="$UNIT@$name.timer"; svc="$UNIT@$name.service"
as_user() { if [ "$(id -u)" -eq 0 ]; then runuser -u "$user" -- "$@"; else "$@"; fi; }

# ── disable ──────────────────────────────────────────────────────────────────
if [ -n "$disable" ]; then
  systemctl disable --now "$timer" >/dev/null 2>&1 || true
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  if [ "$v" != enabled ]; then okay "timer $timer is ${v:-not installed}, not enabled"; else bad "timer $timer still enabled"; fi
  v="$(systemctl is-active "$timer" 2>/dev/null)" || true
  if [ "$v" != active ]; then okay "timer $timer is ${v:-inactive}"; else bad "timer $timer still active"; fi
  say "unit files and drop-ins stay in $UNIT_DIR; nothing backs up $name on its own any more"
  exit "$nbad"
fi

# ── files ────────────────────────────────────────────────────────────────────
put() {  # put SRC DEST — install with mode 644 unless the content is the same
  if cmp -s "$1" "$2" 2>/dev/null; then say "unchanged: $2"
  else install -D -m 644 "$1" "$2"; say "written:   $2"; fi
}
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/instance.conf" <<EOF
# Written by services/backup/timer-install.sh for instance $name. Re-run it, do not edit.
[Service]
User=$user
Group=$group
Environment=SOVEREIGN_CHECKOUT=$CHECKOUT SOVEREIGN_INSTANCE=$inst
EOF
cat >"$tmp/schedule.conf" <<EOF
# Written by services/backup/timer-install.sh from BACKUP_TIME in $inst/backup.conf.
[Timer]
OnCalendar=
OnCalendar=*-*-* $btime:00
EOF
put "$HERE/$UNIT@.service" "$UNIT_DIR/$UNIT@.service"
put "$HERE/$UNIT@.timer"   "$UNIT_DIR/$UNIT@.timer"
put "$tmp/instance.conf"   "$UNIT_DIR/$svc.d/50-instance.conf"
put "$tmp/schedule.conf"   "$UNIT_DIR/$timer.d/50-schedule.conf"

systemctl daemon-reload || die "systemctl daemon-reload failed"
systemctl enable "$timer" >/dev/null 2>&1 || bad "systemctl enable $timer failed"
# restart, not start: an already running timer takes a new time only this way
systemctl restart "$timer" || bad "systemctl restart $timer failed"

# ── end state, each assertion measured ───────────────────────────────────────
for f in service timer; do
  if cmp -s "$HERE/$UNIT@.$f" "$UNIT_DIR/$UNIT@.$f"; then okay "unit $UNIT@.$f is this repository's"
  else bad "unit $UNIT@.$f differs from this repository's"; fi
done
v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
if [ "$v" = enabled ]; then okay "timer enabled: it comes back after a restart"; else bad "timer is '${v:-?}', not enabled"; fi
v="$(systemctl is-active "$timer" 2>/dev/null)" || true
if [ "$v" = active ]; then okay "timer active, next run: $(systemctl show -p NextElapseUSecRealtime --value "$timer" 2>/dev/null)"
else bad "timer is '${v:-?}', not active"; fi
v="$(systemctl show -p TimersCalendar --value "$timer" 2>/dev/null)" || v=""
case "$v" in
  *"OnCalendar=*-*-* $btime:00 "*) okay "schedule: daily at $btime local time ($(timedatectl show -p Timezone --value 2>/dev/null || printf 'time zone unknown'))" ;;
  *) bad "schedule is '${v:-none}', expected daily at $btime" ;;
esac
zone="$(machine_timezone)"
case "$(tz_verdict "$zone" "$site_tz")" in
  ok)          okay "time zone $zone is the site's: $btime there" ;;
  unconfirmed) okay "time zone $zone, taken as the site's (set SITE_TIMEZONE=$zone in backup.conf to confirm)" ;;
  utc)         bad "time zone not set to the site's: the machine runs $zone, so $btime is $btime UTC" \
               "(sudo timedatectl set-timezone <Area/City>, then run this again; SITE_TIMEZONE=UTC in backup.conf if UTC is meant)" ;;
  mismatch)    bad "time zone not set to the site's: the machine runs $zone, backup.conf says $site_tz" \
               "(sudo timedatectl set-timezone $site_tz, then run this again)" ;;
  *)           bad "time zone NOT measured: timedatectl gave no zone" ;;
esac
v="$(systemctl show -p Persistent --value "$timer" 2>/dev/null)" || v=""
if [ "$v" = yes ]; then okay "Persistent: a run missed while off is caught up at the next start"; else bad "timer not Persistent"; fi
v="$(systemctl show -p User --value "$svc" 2>/dev/null)" || v=""
if [ "$v" = "$user" ]; then okay "runs as $user"; else bad "service runs as '${v:-root}', expected $user"; fi
v="$(systemctl show -p Environment --value "$svc" 2>/dev/null)" || v=""
case " $v " in
  *" SOVEREIGN_INSTANCE=$inst "*) okay "backs up $inst with $CHECKOUT/install.sh" ;;
  *) bad "service environment is '$v'" ;;
esac
# Here-strings, never `cmd | grep -q` under pipefail: grep -q leaves at the
# first match, the writer dies of SIGPIPE, and a match reads as a miss (seen
# in the first test run of this script).
if grep -qx docker <<<"$(id -nG "$user" | tr ' ' '\n')"; then okay "$user is in the docker group (the run reaches the database)"
else bad "$user is not in the docker group: the run cannot dump the database"; fi
if as_user test -r "$inst/.env"; then okay "$user can read the instance's .env"; else bad "$user cannot read $inst/.env"; fi
case "$target" in
  ''|none|local) ;;
  *) if grep -qx "${remote%%:*}:" <<<"$(as_user rclone listremotes 2>/dev/null)"; then
       okay "$user's rclone knows the off-site remote ${remote%%:*}:"
     else bad "$user's rclone has no remote ${remote%%:*}: (backup init sets it up)"; fi ;;
esac

if [ "$nbad" -eq 0 ]; then say "timer of $name installed: every assertion holds"
else say "timer of $name: $nbad assertion(s) do NOT hold (FAIL lines above)"; fi
say "check any time, without root: $CHECKOUT/install.sh backup status $inst"
exit "$nbad"
