#!/usr/bin/env bash
# services/filing/timer-install.sh — the filing timer of ONE instance.
#
#   sudo services/filing/timer-install.sh INSTANCE_DIR           install or update, enable, start
#   sudo services/filing/timer-install.sh INSTANCE_DIR --remove  stop it and take its files away
#
# Run as root, idempotent. It installs the two template units of this folder
# verbatim, writes the instance's drop-in (user and directories), enables and
# starts the timer, and prints the END STATE of every assertion, measured from
# systemd rather than from what it just wrote. Exit code = number of
# assertions that do not hold. The same pattern as services/backup/timer-install.sh.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKOUT="$(cd "$HERE/../.." && pwd)"
UNIT=sovereign-filing
# Tests point this at a scratch directory; then no root is needed.
UNIT_DIR="${SOVEREIGN_UNIT_DIR:-/etc/systemd/system}"

say()  { printf '[sovereign] %s\n' "$*"; }
okay() { printf '[sovereign] ok    %s\n' "$*"; }
bad()  { printf '[sovereign] FAIL  %s\n' "$*" >&2; nbad=$((nbad + 1)); }
die()  { printf '[sovereign] FAIL  %s\n' "$*" >&2; exit 1; }
nbad=0

inst="" remove=""
while [ $# -gt 0 ]; do
  case "$1" in
    --remove)  remove=1; shift ;;
    -h|--help) sed -n '2,5p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)        die "unknown option $1" ;;
    *)         [ -z "$inst" ] || die "one instance directory only"; inst="$1"; shift ;;
  esac
done
[ -n "$inst" ] || die "usage: sudo $0 INSTANCE_DIR [--remove]"
if [ -z "${SOVEREIGN_UNIT_DIR:-}" ] && [ "$(id -u)" -ne 0 ]; then
  die "needs root (it writes to $UNIT_DIR): sudo $0 $inst"
fi
[ -d "$inst" ] || die "$inst is not a directory"
inst="$(cd "$inst" && pwd)"
[ -f "$inst/.sovereign-erp" ] || die "$inst was not set up by install.sh (no marker)"
name="$(head -n1 "$inst/.sovereign-erp")"
[[ "$name" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || die "the instance marker holds no valid name"
timer="$UNIT@$name.timer"; svc="$UNIT@$name.service"

if [ -n "$remove" ]; then
  systemctl disable --now "$timer" >/dev/null 2>&1 || true
  if [ -d "$UNIT_DIR/$svc.d" ]; then
    rm -f "${UNIT_DIR:?}/${svc:?}.d/50-instance.conf"
    rmdir "${UNIT_DIR:?}/${svc:?}.d" || bad "$UNIT_DIR/$svc.d holds files this script did not write"
  fi
  others="$(find "$UNIT_DIR" -maxdepth 1 -type d -name "$UNIT@*.service.d" | wc -l)"
  if [ "$others" -eq 0 ]; then
    rm -f "${UNIT_DIR:?}/${UNIT:?}@.service" "${UNIT_DIR:?}/${UNIT:?}@.timer"
    say "templates removed: no instance uses them any more"
  else
    say "templates kept: $others other instance(s) use them"
  fi
  systemctl daemon-reload || bad "systemctl daemon-reload failed"
  v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
  if [ "$v" != enabled ]; then okay "timer $timer is ${v:-not installed}, not enabled"; else bad "timer $timer still enabled"; fi
  v="$(systemctl is-active "$timer" 2>/dev/null)" || true
  if [ "$v" != active ]; then okay "timer $timer is ${v:-inactive}"; else bad "timer $timer still active"; fi
  say "nothing files documents of $name on its own any more; documents queued from now on wait"
  exit "$nbad"
fi

[ -f "$inst/filing.conf" ] || die "$inst has no filing.conf: run ./install.sh filing init $inst first"
user="$(stat -c %U "$inst")"
[ "$user" != root ] || die "$inst belongs to root; filing runs as the instance's user, never as root"
group="$(id -gn "$user")"
for p in "$inst" "$CHECKOUT"; do
  [[ "$p" != *[[:space:]]* ]] || die "path '$p' contains whitespace; systemd's Environment= would split it"
done
[ -x "$CHECKOUT/install.sh" ] || die "$CHECKOUT/install.sh missing or not executable"
as_user() { if [ "$(id -u)" -eq 0 ]; then runuser -u "$user" -- "$@"; else "$@"; fi; }

put() {  # put DEST — content from stdin, mode 644, unless it is the same already
  local new; new="$(cat; printf x)"; new="${new%x}"
  if [ -f "$1" ] && [ "$(cat "$1"; printf x)" = "${new}x" ]; then say "unchanged: $1"; return 0; fi
  install -d -m 755 "$(dirname "$1")"
  printf '%s' "$new" >"$1"; chmod 644 "$1"; say "written:   $1"
}
put "$UNIT_DIR/$UNIT@.service" <"$HERE/$UNIT@.service"
put "$UNIT_DIR/$UNIT@.timer" <"$HERE/$UNIT@.timer"
put "$UNIT_DIR/$svc.d/50-instance.conf" <<CONF
# Written by services/filing/timer-install.sh for instance $name. Re-run it, do not edit.
[Service]
User=$user
Group=$group
Environment=SOVEREIGN_CHECKOUT=$CHECKOUT SOVEREIGN_INSTANCE=$inst
CONF
systemctl daemon-reload || die "systemctl daemon-reload failed"
systemctl enable "$timer" >/dev/null 2>&1 || bad "systemctl enable $timer failed"
systemctl restart "$timer" || bad "systemctl restart $timer failed"

# ── end state, each assertion measured ───────────────────────────────────────
v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
if [ "$v" = enabled ]; then okay "timer enabled: it comes back after a restart"; else bad "timer is '${v:-?}', not enabled"; fi
v="$(systemctl is-active "$timer" 2>/dev/null)" || true
if [ "$v" = active ]; then okay "timer active: a run every minute"; else bad "timer is '${v:-?}', not active"; fi
v="$(systemctl show -p User --value "$svc" 2>/dev/null)" || v=""
if [ "$v" = "$user" ]; then okay "runs as $user"; else bad "service runs as '${v:-root}', expected $user"; fi
v="$(systemctl show -p Environment --value "$svc" 2>/dev/null)" || v=""
case " $v " in
  *" SOVEREIGN_INSTANCE=$inst "*) okay "files for $inst with $CHECKOUT/install.sh" ;;
  *) bad "service environment is '$v'" ;;
esac
# A here-string, never `cmd | grep -q` under pipefail (see the backup's script).
while IFS= read -r remote; do
  if grep -qx "$remote:" <<<"$(as_user rclone listremotes 2>/dev/null)"; then okay "$user's rclone knows the storage $remote:"
  else bad "$user's rclone does not know the storage $remote: (filing init connects it)"; fi
done < <(sed -n 's/^FILING_FOLDER=\([^/:][^:]*\):.*/\1/p' "$inst/filing.conf" | sort -u)

if [ "$nbad" -eq 0 ]; then say "filing timer of $name installed: every assertion holds"
else say "filing timer of $name: $nbad assertion(s) do NOT hold (FAIL lines above)"; fi
say "in a minute or two, without root: $CHECKOUT/install.sh filing status $inst"
exit "$nbad"
