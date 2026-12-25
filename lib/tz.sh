# shellcheck shell=bash
# The machine's time zone, and whether it is the site's.
# Sourced by lib/checks.sh (install.sh check) and services/backup/timer-install.sh.
# Pure functions: nothing here prints a verdict or changes the host.
#
# Why this exists (INST-B-1, 2026-11-12): the backup timer runs at BACKUP_TIME in
# the MACHINE's zone. The rule was always "midnight local time where the box
# stands". A machine left on the installer's UTC turned that into 01:00 at the
# site in winter, and it looked like a choice because the script printed it.
# A machine zone is an install default, not a decision; UTC therefore counts as
# a finding unless the operator says UTC is meant (SITE_TIMEZONE=UTC).

TIMEDATECTL="${TIMEDATECTL:-timedatectl}"
LOCALTIME_LINK="${LOCALTIME_LINK:-/etc/localtime}"

# machine_timezone — prints the zone name (Europe/Zurich, Etc/UTC), or nothing
# when it cannot be measured. timedatectl first; without systemd the target of
# /etc/localtime, which is how timedatectl itself stores it.
machine_timezone() {
  local z=""
  z="$($TIMEDATECTL show -p Timezone --value 2>/dev/null)" || z=""
  if [ -z "$z" ] && [ -L "$LOCALTIME_LINK" ]; then
    z="$(readlink "$LOCALTIME_LINK" 2>/dev/null)" || z=""
    case "$z" in */zoneinfo/*) z="${z##*/zoneinfo/}" ;; *) z="" ;; esac
  fi
  printf '%s' "$z"
}

# tz_is_utc ZONE — true for every name tzdata gives UTC (they are links to it).
tz_is_utc() {
  case "${1#posix/}" in
    UTC|UCT|Universal|Zulu|GMT|GMT0|GMT+0|GMT-0|Greenwich) return 0 ;;
    Etc/UTC|Etc/UCT|Etc/Universal|Etc/Zulu|Etc/GMT|Etc/GMT0|Etc/GMT+0|Etc/GMT-0|Etc/Greenwich) return 0 ;;
  esac
  return 1
}

# tz_verdict ZONE SITE — one of: unmeasured | mismatch | utc | ok | unconfirmed
#   SITE empty: UTC is "utc" (a finding), any other zone "unconfirmed" (taken as
#   the site's, but nobody said so). SITE set: equal is "ok", UTC against
#   SITE=UTC (any spelling) is "ok", anything else "mismatch".
tz_verdict() {
  local zone="$1" site="${2:-}"
  if [ -z "$zone" ]; then echo unmeasured; return; fi
  if [ -n "$site" ]; then
    if [ "$zone" = "$site" ] || { tz_is_utc "$zone" && tz_is_utc "$site"; }; then echo ok
    else echo mismatch; fi
    return
  fi
  if tz_is_utc "$zone"; then echo utc; else echo unconfirmed; fi
}
