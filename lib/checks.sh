# shellcheck shell=bash
# Pre-flight checks. Read-only: nothing here changes the host.
# Each check prints one line and returns non-zero on a hard failure.

# Minimums = lowest versions proven in production or on a drill host (E22, E34).
MIN_DOCKER="${MIN_DOCKER:-29.6}"
MIN_COMPOSE="${MIN_COMPOSE:-5.3}"
PROVEN_UBUNTU="${PROVEN_UBUNTU:-26.04}"
MIN_RAM_MB="${MIN_RAM_MB:-4096}"     # ERP stack without local models
MIN_DISK_GB="${MIN_DISK_GB:-20}"     # stack + images + one dump

# machine_timezone, tz_verdict (shared with services/backup/timer-install.sh)
# shellcheck source=lib/tz.sh
. "$(dirname "${BASH_SOURCE[0]}")/tz.sh"

# Overridable for tests.
OS_RELEASE="${OS_RELEASE:-/etc/os-release}"
MEMINFO="${MEMINFO:-/proc/meminfo}"

check_arch() {
  local arch; arch="$(uname -m)"
  if [ "$arch" = x86_64 ]; then log "arch $arch ok"
  else fail "arch $arch — images are amd64 only"; return 1; fi
}

check_os() {
  local id="" ver=""
  # shellcheck disable=SC1090
  [ -r "$OS_RELEASE" ] && { id="$(. "$OS_RELEASE"; echo "${ID:-}")"; ver="$(. "$OS_RELEASE"; echo "${VERSION_ID:-}")"; }
  if [ "$id" = ubuntu ] && [ "$ver" = "$PROVEN_UBUNTU" ]; then
    log "os ubuntu $ver ok (proven)"
  elif [ "$id" = ubuntu ] && version_ge "$ver" "$PROVEN_UBUNTU"; then
    warn "os ubuntu $ver — newer than proven $PROVEN_UBUNTU, continuing"
  else
    warn "os ${id:-unknown} ${ver:-?} — not proven (proven: ubuntu $PROVEN_UBUNTU), continuing"
  fi
}

check_ram() {
  local kb; kb="$(awk '/^MemTotal:/ {print $2}' "$MEMINFO")"
  if [ "$((kb / 1024))" -ge "$MIN_RAM_MB" ]; then log "ram $((kb / 1024)) MB ok"
  else fail "ram $((kb / 1024)) MB < $MIN_RAM_MB MB"; return 1; fi
}

check_disk() {  # check_disk PATH
  local path="${1:-/}" gb
  gb="$(df -P -BG "$path" | awk 'NR==2 {gsub("G","",$4); print $4}')"
  if [ "$gb" -ge "$MIN_DISK_GB" ]; then log "disk $path ${gb} GB free ok"
  else fail "disk $path ${gb} GB free < ${MIN_DISK_GB} GB"; return 1; fi
}

VGS="${VGS:-vgs}"
LSBLK="${LSBLK:-lsblk}"

# Without root `vgs` exits 5 and prints nothing. This check used to sum that
# nothing to 0 and report "fully allocated": green without a measurement
# (drill host, 2026-10-30). lsblk needs no root: free space per physical volume
# = its size minus the logical volumes on it.
_lv_free_lsblk() {
  $LSBLK -b -n -P -o NAME,SIZE,TYPE,PKNAME 2>/dev/null | awk '
    { delete f
      for (i = 1; i <= NF; i++) { split($i, kv, "="); gsub(/"/, "", kv[2]); f[kv[1]] = kv[2] } }
    f["TYPE"] == "lvm" { used[f["PKNAME"]] += f["SIZE"]; pv[f["PKNAME"]] = 1; next }
    { size[f["NAME"]] = f["SIZE"] }
    END { n = 0; for (p in pv) { n++; s += size[p] - used[p] }
          if (n == 0) exit 1
          printf "%d", s / 1073741824 }'
}

# Drill finding: the Ubuntu installer sized the root LV at a fraction of the
# disk. Report free space in the volume group; growing it is a human decision.
check_lv_full() {
  command -v "${VGS%% *}" >/dev/null 2>&1 || { log "lvm not in use"; return 0; }
  local out free how=vgs
  if out="$($VGS --noheadings --units g -o vg_free 2>/dev/null)" && [ -n "$out" ]; then
    free="$(awk '{gsub("g",""); s+=$1} END {printf "%d", s}' <<<"$out")"
  elif free="$(_lv_free_lsblk)"; then
    how="lsblk, vgs needs root"
  else
    warn "lvm: volume groups unreadable without root; NOT measured"
    human "sudo vgs -o vg_name,vg_size,vg_free"
    return 0
  fi
  if [ "${free:-0}" -gt 1 ]; then
    warn "volume group has ${free} GB unallocated ($how)"
    human "grow root: sudo lvextend -r -l +100%FREE /dev/mapper/<vg>-<lv>"
  else
    log "lvm fully allocated ($how)"
  fi
}

check_docker() {
  command -v docker >/dev/null 2>&1 || { fail "docker not installed"; return 1; }
  local v c
  v="$(docker version --format '{{.Server.Version}}' 2>/dev/null)" || v=""
  [ -n "$v" ] || { fail "docker daemon not reachable"; return 1; }
  c="$(docker compose version --short 2>/dev/null || echo 0)"
  version_ge "$v" "$MIN_DOCKER"  || { fail "docker $v < $MIN_DOCKER"; return 1; }
  version_ge "$c" "$MIN_COMPOSE" || { fail "compose $c < $MIN_COMPOSE"; return 1; }
  log "docker $v, compose $c ok"
}

# Drill finding: after `usermod -aG docker`, the running session does not have
# the group. Every docker call then fails with "permission denied" and looks
# like a broken install.
check_docker_group() {  # check_docker_group [USER]
  local user="${1:-$(id -un)}"
  if ! id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
    warn "$user is not in group docker"
    human "sudo usermod -aG docker $user — then log out and back in"
    return 1
  fi
  if [ "$user" = "$(id -un)" ] && ! id -nG | tr ' ' '\n' | grep -qx docker; then
    warn "$user is in group docker, but this session is not"
    human "log out and back in (or: newgrp docker) before continuing"
    return 1
  fi
  log "docker group ok for $user"
}

# Timers run in the machine's zone, and the rule is "local time where the box
# stands" (INST-B-1). A machine on UTC is a finding unless UTC is meant.
# check_timezone [SITE_ZONE] — SITE_ZONE defaults to $SITE_TIMEZONE. Returns 1
# on a finding; preflight() only warns, the timer installer counts it.
check_timezone() {
  local site="${1:-${SITE_TIMEZONE:-}}" zone
  zone="$(machine_timezone)"
  case "$(tz_verdict "$zone" "$site")" in
    ok)          log "time zone $zone ok (the site's)" ;;
    unconfirmed) log "time zone $zone (taken as the site's; set SITE_TIMEZONE=$zone in the instance's backup.conf to confirm, backup init asks for it, check <instance dir> reads it)" ;;
    utc)         warn "time zone not set to the site's: the machine runs $zone, and timers run in it"
                 human "sudo timedatectl set-timezone <Area/City where the machine stands>, or SITE_TIMEZONE=UTC if UTC is meant"
                 return 1 ;;
    mismatch)    warn "time zone not set to the site's: the machine runs $zone, the site is $site"
                 human "sudo timedatectl set-timezone $site"
                 return 1 ;;
    *)           warn "time zone NOT measured (no timedatectl answer, no $LOCALTIME_LINK link)"
                 human "timedatectl show -p Timezone"
                 return 1 ;;
  esac
}

# E8 (F1, FIX-1): an instance runs under a user of its own: not root, no sudo,
# and no other instance under the same user, neither one of this installer nor
# a stack of instance A's kind. NUC-1 ran a test build under instance A's user,
# and instance A's host defaults fitted by coincidence; INST-B-1's first run
# under a user of its own found one at once (F6). The docker group is
# check_docker_group's.
#
# check_instance_user [TARGET] — TARGET is the instance this run is for (its
# directory); it and everything inside it do not count as "other". Without
# TARGET every instance the user already holds is another one: plain `check`
# is the check before a NEW instance. The sudo check reads groups only: a rule
# in /etc/sudoers.d for this one user needs root to read, and asking sudo
# itself would log an attempt.
INSTANCE_ADMIN_GROUPS="${INSTANCE_ADMIN_GROUPS:-sudo admin wheel}"
check_instance_user() {
  local target="${1:-}" user uid g rc=0 d wd marks="" others="" m
  user="$(id -un)"; uid="$(id -u)"
  if [ "$uid" -eq 0 ]; then
    fail "running as root: an instance runs under a user of its own, never root"
    human "create one: docs/operator-guide.md, 'A user for the instance'"
    return 1
  fi
  for g in $(id -nG); do
    case " $INSTANCE_ADMIN_GROUPS " in
      *" $g "*) fail "$user is in group $g (sudo rights): the instance's user has none"; rc=1 ;;
    esac
  done
  [ -z "$target" ] || [ ! -d "$target" ] || target="$(cd "$target" && pwd)"
  target="${target%/}"
  _mine() { [ -n "$target" ] && { [ "$1" = "$target" ] || [[ "$1" == "$target"/* ]]; }; }
  # instances of this installer under the home: their marker files
  while IFS= read -r d; do
    d="${d%/.sovereign-erp}"; marks+="$d"$'\n'
    _mine "$d" || others+="  instance $(head -n1 "$d/.sovereign-erp" 2>/dev/null) in $d"$'\n'
  done < <(find "${HOME:-/nonexistent}" -maxdepth 3 -name .sovereign-erp -type f 2>/dev/null | LC_ALL=C sort)
  # compose stacks in a directory this user owns (instance A's kind has no marker)
  if wd="$(docker ps -a --format '{{.Label "com.docker.compose.project.working_dir"}}' 2>/dev/null)"; then
    while IFS= read -r d; do
      { [ -n "$d" ] && [ -d "$d" ] && [ "$(stat -c %u "$d")" = "$uid" ]; } || continue
      _mine "$d" && continue
      m=""; while IFS= read -r g; do [ -n "$g" ] && [[ "$d/" == "$g"/* ]] && m=1; done <<<"$marks"
      [ -n "$m" ] || others+="  a compose stack in $d"$'\n'
    done < <(printf '%s\n' "$wd" | LC_ALL=C sort -u)
  else
    warn "docker not reachable: stacks of other instances under $user NOT measured"
  fi
  if [ -n "$others" ]; then
    fail "$user already holds another instance; one user per instance:"
    printf '%s' "$others" >&2
    human "a user for this one: docs/operator-guide.md; if the check is FOR that instance: ./install.sh check <its directory>"
    rc=1
  fi
  [ "$rc" -ne 0 ] || log "user $user: not root, no sudo group, no other instance"
  return "$rc"
}

# site_tz_of DIR — SITE_TIMEZONE from the instance's backup.conf, or nothing.
# Parsed, never sourced, like every instance file.
site_tz_of() {
  [ -n "${1:-}" ] && [ -r "$1/backup.conf" ] || return 0
  sed -n 's/^SITE_TIMEZONE=//p' "$1/backup.conf" | tail -n1 | tr -d '\r'
}

# preflight [INSTANCE_DIR] — with the instance's directory, its backup.conf
# confirms the site's zone (F41: `check DIR` used to ignore it, so the zone
# stayed "taken as the site's" after backup init had written it).
preflight() {
  local rc=0 site="${SITE_TIMEZONE:-}"
  [ -n "$site" ] || site="$(site_tz_of "${1:-}")"
  check_arch || rc=1
  check_os
  check_timezone "$site" || true
  check_ram || rc=1
  check_disk / || rc=1
  check_lv_full
  check_net_dhcp || rc=1
  check_docker || rc=1
  check_docker_group "$(id -un)" || rc=1
  return "$rc"
}
