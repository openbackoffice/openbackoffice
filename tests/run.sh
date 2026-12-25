#!/usr/bin/env bash
# Unit tests for lib/, `install.sh new --prepare-only`, `install.sh backup` and
# the refusals of `install.sh restore`, and rule 3 of tools/identity-gate.sh.
# No root, no network, no real iptables, docker or rclone: fakes and a local
# fixture repository only. age is real (the backup tests are about encryption).
set -uo pipefail
# shellcheck source-path=SCRIPTDIR/..
# shellcheck disable=SC2034  # variables below are read by the sourced lib/ functions

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/common.sh
. "$ROOT/lib/common.sh"
# shellcheck source=lib/checks.sh
. "$ROOT/lib/checks.sh"
# shellcheck source=lib/net.sh
. "$ROOT/lib/net.sh"
# shellcheck source=lib/egress.sh
. "$ROOT/lib/egress.sh"
# shellcheck source=lib/answers.sh
. "$ROOT/lib/answers.sh"
# shellcheck source=lib/erp.sh
. "$ROOT/lib/erp.sh"
# shellcheck source=lib/bot.sh
. "$ROOT/lib/bot.sh"
# shellcheck source=lib/backup.sh
. "$ROOT/lib/backup.sh"
# shellcheck source=lib/restore.sh
. "$ROOT/lib/restore.sh"
# shellcheck source=lib/upgrade.sh
. "$ROOT/lib/upgrade.sh"

# The tests below exercise the clone path unless a case says tree. Set here, not
# read from service.conf: the generated extract says tree there (E88), and its
# copy of this file has to test both paths all the same.
export SOVEREIGN_ERP_SOURCE=clone

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP" "$ROOT/zz-gate-probe.tmp"' EXIT
pass=0; failn=0
ok()  { pass=$((pass + 1)); printf 'ok   %s\n' "$1"; }
nok() { failn=$((failn + 1)); printf 'FAIL %s\n' "$1"; }
t()   { local name="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else nok "$name"; fi; }
tn()  { local name="$1"; shift; if "$@" >/dev/null 2>&1; then nok "$name"; else ok "$name"; fi; }

# ── version_ge ───────────────────────────────────────────────────────────────
t  "version 29.8.0 >= 29.6"        version_ge 29.8.0 29.6
t  "version v5.5.1 >= 5.3"         version_ge v5.5.1 5.3
t  "version 29.6 >= 29.6"          version_ge 29.6 29.6
tn "version 29.5.9 < 29.6"         version_ge 29.5.9 29.6
tn "version 5.10 vs 5.3 not lexical" version_ge 5.3 5.10
t  "version suffix stripped"       version_ge 29.6.0-ce 29.6

# ── umask discipline ─────────────────────────────────────────────────────────
umask 022
with_umask 077 true
t  "with_umask leaves caller umask" assert_umask 022
tn "assert_umask detects drift"    assert_umask 077

# ── files with explicit mode ─────────────────────────────────────────────────
printf 'x\n' | write_file_mode 640 "$TMP/f"
t  "write_file_mode sets 640"      test "$(stat -c %a "$TMP/f")" = 640
mkdir -p "$TMP/shm"
printf 's3cr3t\n' | SOVEREIGN_SHM="$TMP/shm" write_secret_file "$TMP/secret"
t  "write_secret_file sets 600"    test "$(stat -c %a "$TMP/secret")" = 600
t  "write_secret_file content"     grep -qx s3cr3t "$TMP/secret"
t  "write_secret_file leaves no plaintext in shm" test -z "$(ls -A "$TMP/shm")"
t  "umask unchanged after secret"  assert_umask 022

# ── os / ram checks with fixtures ────────────────────────────────────────────
printf 'ID=ubuntu\nVERSION_ID="26.04"\n' >"$TMP/os"
t  "os proven ubuntu passes"       env OS_RELEASE="$TMP/os" bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_os"
printf 'MemTotal:  2000000 kB\n' >"$TMP/mem"
tn "ram 2 GB fails"                env MEMINFO="$TMP/mem" bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_ram"
printf 'MemTotal:  8000000 kB\n' >"$TMP/mem"
t  "ram 8 GB passes"               env MEMINFO="$TMP/mem" bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_ram"

# ── time zone: the machine's must be the site's (INST-B-1) ───────────────────
# fake timedatectl: prints $FAKE_TZ, or fails when it is empty (no systemd)
cat >"$TMP/timedatectl" <<'EOF'
#!/bin/sh
[ -n "${FAKE_TZ:-}" ] || exit 1
echo "$FAKE_TZ"
EOF
chmod +x "$TMP/timedatectl"
tz() {  # tz ZONE [SITE] — check_timezone with the fake; output in $TMP/tz.out
  env TIMEDATECTL="$TMP/timedatectl" FAKE_TZ="$1" LOCALTIME_LINK="${TZ_LINK:-$TMP/no-link}" \
    bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_timezone '${2:-}'" >"$TMP/tz.out" 2>&1
}
tn "tz: UTC without a site zone is a finding"      tz Etc/UTC
t  "tz: ... and says so, with the command"        bash -c "grep -q \"time zone not set to the site's\" '$TMP/tz.out' && grep -q 'HUMAN sudo timedatectl set-timezone' '$TMP/tz.out'"
tn "tz: every UTC spelling counts (Universal)"     tz Universal
t  "tz: UTC is fine when SITE_TIMEZONE=UTC says so" tz Etc/UTC UTC
t  "tz: the site's zone passes"                   tz Europe/Zurich Europe/Zurich
tn "tz: another zone than the site's is a finding" tz Africa/Johannesburg Europe/Zurich
t  "tz: ... and names the site's zone in the fix" grep -q 'HUMAN sudo timedatectl set-timezone Europe/Zurich' "$TMP/tz.out"
t  "tz: a non-UTC zone without a site is taken"   tz Europe/Zurich
# F41: it said "SITE_TIMEZONE=<zone> confirms it", which reads as confirmed
t  "tz: ... and says how to confirm it, not that it is confirmed" \
  bash -c "grep -q 'set SITE_TIMEZONE=Europe/Zurich in the instance.s backup.conf to confirm' '$TMP/tz.out' && ! grep -q 'confirms it' '$TMP/tz.out'"
tn "tz: no answer at all is NOT measured, a finding" tz ''
t  "tz: ... and says NOT measured"                grep -q 'time zone NOT measured' "$TMP/tz.out"
ln -s ../usr/share/zoneinfo/Etc/UTC "$TMP/localtime"
TZ_LINK="$TMP/localtime" tz ''
t  "tz: without systemd, /etc/localtime is read"  grep -q "the machine runs Etc/UTC" "$TMP/tz.out"
printf 'ID=ubuntu\nVERSION_ID="26.04"\n' >"$TMP/os-tz"
t  "tz: pre-flight only warns, a UTC machine does not stop it" \
  env TIMEDATECTL="$TMP/timedatectl" FAKE_TZ=Etc/UTC OS_RELEASE="$TMP/os-tz" bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_arch() { :; }; check_ram() { :; }; check_disk() { :; }; check_lv_full() { :; }; check_net_dhcp() { :; }; check_docker() { :; }; check_docker_group() { :; }; preflight"
# F41 (F35): `check DIR` reads SITE_TIMEZONE from the instance's backup.conf
pftz() {  # pftz ZONE [DIR] — preflight with every other check stubbed; output in $TMP/pftz.out
  env -u SITE_TIMEZONE TIMEDATECTL="$TMP/timedatectl" FAKE_TZ="$1" OS_RELEASE="$TMP/os-tz" bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_arch() { :; }; check_ram() { :; }; check_disk() { :; }; check_lv_full() { :; }; check_net_dhcp() { :; }; check_docker() { :; }; check_docker_group() { :; }; preflight '${2:-}'" >"$TMP/pftz.out" 2>&1
}
mkdir -p "$TMP/pftz-inst"; printf 'BACKUP_DIR=/x\nSITE_TIMEZONE=UTC\n' >"$TMP/pftz-inst/backup.conf"
pftz Etc/UTC "$TMP/pftz-inst"
t  "tz: check DIR takes SITE_TIMEZONE from the instance's backup.conf" grep -q "time zone Etc/UTC ok (the site's)" "$TMP/pftz.out"
pftz Etc/UTC
t  "tz: ... and without DIR the same UTC machine is a warning" grep -q "time zone not set to the site's" "$TMP/pftz.out"
printf 'SITE_TIMEZONE=Europe/Zurich\n' >"$TMP/pftz-inst/backup.conf"
pftz Africa/Johannesburg "$TMP/pftz-inst"
t  "tz: ... and a machine zone other than backup.conf's is named" grep -q "the site is Europe/Zurich" "$TMP/pftz.out"

# ── netplan check with a fake sysfs and fake `netplan get` ───────────────────
mkdir -p "$TMP/net/eno1/device" "$TMP/net/lo" "$TMP/net/wlp2s0/device"
echo 1 >"$TMP/net/eno1/carrier"; echo 1 >"$TMP/net/wlp2s0/carrier"
cat >"$TMP/netplan-dhcp" <<'EOF'
#!/bin/sh
case "$2" in ethernets.eno1.dhcp4) echo true ;; *) echo null ;; esac
EOF
cat >"$TMP/netplan-none" <<'EOF'
#!/bin/sh
echo null
EOF
chmod +x "$TMP/netplan-dhcp" "$TMP/netplan-none"
SYS_NET="$TMP/net" NETPLAN_GET="$TMP/netplan-dhcp get"
t  "netplan dhcp4 true passes"     check_net_dhcp
NETPLAN_GET="$TMP/netplan-none get"
tn "netplan without dhcp4 fails (offline-install case)" check_net_dhcp
# without root: netplan unreadable (drill host 2026-10-30), networkd readable
echo 1 >"$TMP/net/eno1/carrier"
printf '#!/bin/sh\necho "Permission denied" >&2; exit 1\n' >"$TMP/netplan-noroot"
mkdir -p "$TMP/nwd"
cat >"$TMP/networkctl" <<EOF
#!/bin/sh
echo "  Network File: $TMP/nwd/10-netplan-eno1.network"
echo "       Address: lease (DHCPv4 via gateway)"
EOF
chmod +x "$TMP/netplan-noroot" "$TMP/networkctl"
NETPLAN_GET="$TMP/netplan-noroot get" NETWORKCTL="$TMP/networkctl" NETWORKD_RUN="$TMP/nwd"
check_net_dhcp >"$TMP/net.out" 2>&1; rc=$?
t  "netplan unreadable, nothing rendered: not red"   test "$rc" = 0
t  "... but says NOT measured, never ok"            grep -q 'NOT measured' "$TMP/net.out"
touch "$TMP/nwd/10-netplan-eno1.network"
check_net_dhcp >"$TMP/net.out" 2>&1; rc=$?
t  "netplan unreadable, networkd shows the lease: ok" grep -q 'configured by netplan (dhcp4, read from networkd' "$TMP/net.out"
NETWORKD_RUN="$TMP/net-absent"
check_net_dhcp >"$TMP/net.out" 2>&1
tn "rendered file missing: no ok from runtime alone" grep -q 'configured by netplan' "$TMP/net.out"
NETPLAN_GET="$TMP/netplan-none get"
echo 0 >"$TMP/net/eno1/carrier"
t  "interface without carrier ignored" check_net_dhcp

# ── lvm without root ─────────────────────────────────────────────────────────
printf '#!/bin/sh\nexit 5\n' >"$TMP/vgs-noroot"
printf '#!/bin/sh\nexit 1\n' >"$TMP/lsblk-fail"
cat >"$TMP/lsblk-grow" <<'EOF'
#!/bin/sh
echo 'NAME="sda" SIZE="120000000000" TYPE="disk" PKNAME=""'
echo 'NAME="sda3" SIZE="107374182400" TYPE="part" PKNAME="sda"'
echo 'NAME="vg-lv" SIZE="64424509440" TYPE="lvm" PKNAME="sda3"'
EOF
sed 's/64424509440/107000000000/' "$TMP/lsblk-grow" >"$TMP/lsblk-full"
chmod +x "$TMP/vgs-noroot" "$TMP/lsblk-fail" "$TMP/lsblk-grow" "$TMP/lsblk-full"
lv() { VGS="$TMP/vgs-noroot" LSBLK="$TMP/$1" check_lv_full >"$TMP/lv.out" 2>&1; }
lv lsblk-fail
t  "lvm: vgs and lsblk unreadable says NOT measured" grep -q 'NOT measured' "$TMP/lv.out"
tn "lvm: ... and never 'fully allocated'"        grep -q 'fully allocated' "$TMP/lv.out"
lv lsblk-grow
t  "lvm: 40 GB free found via lsblk"             grep -q 'has 40 GB unallocated (lsblk' "$TMP/lv.out"
lv lsblk-full
t  "lvm: full PV via lsblk"                      grep -q 'fully allocated (lsblk' "$TMP/lv.out"

# ── the instance's user: own, not root, no sudo (E8, F1) ─────────────────────
UB="$TMP/ubin"; mkdir -p "$UB" "$TMP/uhome"
cat >"$UB/id" <<'EOF'
#!/bin/sh
# fake id: uid, name and groups from FAKE_*, the rest from the real one
case "$*" in
  -u)  echo "${FAKE_UID-$(/usr/bin/id -u)}" ;;
  -un) echo "${FAKE_USER-$(/usr/bin/id -un)}" ;;
  -nG) echo "${FAKE_GROUPS-instuser docker}" ;;
  *)   exec /usr/bin/id "$@" ;;
esac
EOF
cat >"$UB/docker" <<'EOF'
#!/bin/sh
# fake docker ps: one compose working directory per word of FAKE_WD
[ "${FAKE_DOCKER_DOWN:-}" = 1 ] && exit 1
for d in ${FAKE_WD:-}; do echo "$d"; done
EOF
chmod +x "$UB"/*
iu() {  # iu [TARGET] — check_instance_user with the fakes; output in $TMP/iu.out, status in $iurc
  env PATH="$UB:$PATH" HOME="$TMP/uhome" \
    bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/checks.sh'; check_instance_user '${1:-}'" >"$TMP/iu.out" 2>&1
  iurc=$?
}
iu
t  "user: own user, docker, no sudo, nothing else: passes" bash -c "test $iurc = 0 && grep -q 'no other instance$' '$TMP/iu.out'"
FAKE_UID=0 iu
t  "user: root is refused"                       bash -c "test $iurc != 0 && grep -q 'never root$' '$TMP/iu.out'"
FAKE_GROUPS="instuser docker sudo" iu
t  "user: a sudo group is refused, by name"      bash -c "test $iurc != 0 && grep -q 'is in group sudo' '$TMP/iu.out'"
FAKE_GROUPS="instuser wheel" iu
t  "user: wheel counts as sudo"                  bash -c "test $iurc != 0 && grep -q 'is in group wheel' '$TMP/iu.out'"
mkdir -p "$TMP/uhome/erp-one" "$TMP/uhome/erp-one/erp" "$TMP/uhome/stack-a"
printf 'one\n' >"$TMP/uhome/erp-one/.sovereign-erp"
iu
t  "user: already holds an instance, plain check refuses" bash -c "test $iurc != 0 && grep -q \"instance one in $TMP/uhome/erp-one\" '$TMP/iu.out'"
iu "$TMP/uhome/erp-one"
t  "user: ... the check FOR that instance passes" test "$iurc" = 0
FAKE_WD="$TMP/uhome/erp-one/erp" iu "$TMP/uhome/erp-one/"
t  "user: its own stack is not another one"      test "$iurc" = 0
FAKE_WD="$TMP/uhome/erp-one/erp" iu "$TMP/uhome/erp-two"
t  "user: a stack inside another marked instance is that instance" \
  bash -c "test $iurc != 0 && grep -q 'instance one in' '$TMP/iu.out' && ! grep -q 'a compose stack in' '$TMP/iu.out'"
FAKE_WD="$TMP/uhome/stack-a" iu "$TMP/uhome/erp-one"
t  "user: a stack without a marker (instance A's kind) is refused" bash -c "test $iurc != 0 && grep -q \"a compose stack in $TMP/uhome/stack-a\" '$TMP/iu.out'"
FAKE_WD="/" iu "$TMP/uhome/erp-one"
t  "user: a stack in another user's directory is theirs" test "$iurc" = 0
FAKE_DOCKER_DOWN=1 iu "$TMP/uhome/erp-one"
t  "user: docker unreachable is said, not hidden" bash -c "test $iurc = 0 && grep -q 'NOT measured' '$TMP/iu.out'"

# ── vpn ──────────────────────────────────────────────────────────────────────
t  "secondary has no routes"       bash -c ". '$ROOT/lib/common.sh'; . '$ROOT/lib/net.sh'; ! vpn_up_command secondary h | grep -q advertise-routes"
tn "primary without routes refused" vpn_up_command primary h

# ── egress lock with a fake iptables (state in a file) ───────────────────────
cat >"$TMP/ipt" <<'EOF'
#!/usr/bin/env bash
# fake iptables: $1 = state file, then iptables args (-w ignored)
state="$1"; shift
[ "${1:-}" = -w ] && shift
op="$1"; chain="$2"; shift 2
[ "$chain" = DOCKER-USER ] || exit 1
[ -e "$state.nochain" ] && exit 1
touch "$state"
case "$op" in
  -S) cat "$state" ;;
  -C) grep -qxF -- "$*" "$state" ;;
  -I) [ "${1:-}" = 1 ] && shift; printf '%s\n' "$*" >>"$state" ;;
  -D) grep -vxF -- "$*" "$state" >"$state.tmp" || true; mv "$state.tmp" "$state" ;;
  *) exit 2 ;;
esac
EOF
chmod +x "$TMP/ipt"
EGRESS_IPT="$TMP/ipt $TMP/v4 -w"; EGRESS_IPT6="$TMP/ipt $TMP/v6 -w"
egress_check >/dev/null 2>&1; rc=$?
t  "egress absent at start (rc 1)" test "$rc" = 1
t  "egress set"                    egress_set
t  "egress check after set (rc 0)" egress_check
egress_set >/dev/null 2>&1
t  "egress set is idempotent"      test "$(wc -l <"$TMP/v4")" = 2
t  "egress v6 set too"             test "$(wc -l <"$TMP/v6")" = 2
t  "egress rules are NEW-only REJECT" grep -q -- '--ctstate NEW .* -j REJECT' "$TMP/v4"
sed -i 1d "$TMP/v6"
egress_check >/dev/null 2>&1; rc=$?
t  "egress partial detected (rc 2)" test "$rc" = 2
t  "egress lift"                   egress_lift
egress_check >/dev/null 2>&1; rc=$?
t  "egress absent after lift"      test "$rc" = 1
touch "$TMP/v4.nochain"
tn "egress set fails closed without DOCKER-USER" egress_set

# ── answers ──────────────────────────────────────────────────────────────────
# shellcheck disable=SC2016  # the $( ) must reach the file unexpanded
printf '# c\nINSTANCE_NAME=$(touch %s/pwned)\r\nERP_SITE_HOST=a=b\n' "$TMP" >"$TMP/ans-inject"
answers_load "$TMP/ans-inject" >/dev/null 2>&1
t  "answers: a value is text, never executed"    test ! -e "$TMP/pwned"
t  "answers: CR stripped, value verbatim"        test "${ANSWER[INSTANCE_NAME]}" = "\$(touch $TMP/pwned)"
t  "answers: value keeps everything after the first =" test "${ANSWER[ERP_SITE_HOST]}" = a=b
tn "answers: that value is no slug"              answer_get INSTANCE_NAME q slug
printf 'lower=x\n' >"$TMP/ans-badkey"
tn "answers: lower-case key refused"             answers_load "$TMP/ans-badkey"
ANSWER=(); ANSWERS_FILE="$TMP/ans-inject"
tn "answers: missing key with a file stops"      answer_get TARGET_DIR q abspath
t  "valid: host name"                            answer_valid host erp-test
tn "valid: host with scheme"                     answer_valid host https://erp-test
tn "valid: host with port"                       answer_valid host erp-test:9443
tn "valid: host localhost (second site slot)"    answer_valid host localhost
tn "valid: relative path"                        answer_valid abspath srv/x
tn "valid: path with .."                         answer_valid abspath /srv/../etc
tn "valid: url placeholder"                      answer_valid url '<erp-repository-url>'
tn "valid: empty"                                answer_valid slug ''
t  "valid: tz Area/City"                         answer_valid tz Europe/Zurich
t  "valid: tz three parts"                       answer_valid tz America/Argentina/Buenos_Aires
t  "valid: tz UTC"                               answer_valid tz UTC
tn "valid: tz unknown to tzdata"                 answer_valid tz Mars/Olympus
tn "valid: tz with a path in it"                 answer_valid tz Europe/../../etc/passwd
ANSWER=(); ANSWERS_FILE=""

# ── install.sh new --prepare-only against a fixture ERP repository ───────────
# The fixture is the ERP's shape as env.map assumes it: one compose file that
# reads every mapped name, prefix ZZ. The real ERP is checked on the drill host.
ERP_TAG="$(. "$ROOT/services/erp/service.conf"; printf '%s' "$ERP_TAG")"
G=(git -c user.name=t -c user.email=t@localhost -c init.defaultBranch=main -c advice.detachedHead=false)
fixture() {  # fixture DIR [NAME-TO-OMIT]
  local dir="$1" omit="${2:-}" n
  "${G[@]}" init -q "$dir"
  { printf 'services:\n  web:\n    environment:\n'
    grep -vE '^[[:space:]]*(#|$)' "$ROOT/services/erp/env.map" | cut -d'|' -f2 | tr -d ' ' | sed 's/<P>/ZZ/' \
      | while IFS= read -r n; do
          [ "$n" = "$omit" ] && continue
          # shellcheck disable=SC2016
          printf '      %s: ${%s:-x}\n' "$n" "$n"
        done
  } >"$dir/docker-compose.prod.yml"
  printf '/data/\n' >"$dir/.gitignore"
  "${G[@]}" -C "$dir" add -A && "${G[@]}" -C "$dir" commit -qm fixture
}
fixture "$TMP/erp-src" && "${G[@]}" -C "$TMP/erp-src" tag -a "$ERP_TAG" -m t
answers() {  # answers FILE TARGET URL [omit-key]
  { printf 'INSTANCE_NAME=testinst\nERP_SITE_HOST=erp-test\n'
    printf 'TARGET_DIR=%s\nERP_REPO_URL=%s\n' "$2" "$3"; } | grep -v "^${4:-NONE}=" >"$1"
}
inst() {  # inst ANSWERS — output in $TMP/inst.out, status in $irc
  SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" \
    "$ROOT/install.sh" new --answers "$1" --prepare-only >"$TMP/inst.out" 2>&1
  irc=$?
}
D="$TMP/inst"; E="$D/.env"
answers "$TMP/ans" "$D" "$TMP/erp-src"
inst "$TMP/ans"
t  "new: prepare-only run succeeds"              test "$irc" = 0
t  "new: clone sits at the pinned tag"           bash -c "git -C '$D/erp' tag --points-at HEAD | grep -qxF '$ERP_TAG'"
t  "new: .env is 600"                            test "$(stat -c %a "$E")" = 600
t  "new: instance.yml written, 640"              test "$(stat -c %a "$D/instance.yml")" = 640
t  "new: instance.yml records the tag"           grep -q "tag: $ERP_TAG" "$D/instance.yml"
t  "new: one .env line per env.map row (ERP and bot)" test "$(wc -l <"$E")" = "$(cat "$ROOT/services/erp/env.map" "$ROOT/services/bot/env.map" | grep -cvE '^[[:space:]]*(#|$)')"
tn "new: no .env value left empty"               grep -qE '^[A-Z0-9_]+=$' "$E"
t  "new: prefix read from the compose file"      grep -qx 'ZZ_SITE_ADDRESS=https://erp-test:9443' "$E"
t  "new: second site slot is localhost"          grep -qx 'ZZ_EXTERNAL_SITE_ADDRESS=https://localhost:9443' "$E"
t  "new: no mesh answer, instance.yml mesh_host empty" test -z "$(erp_yml_get mesh_host "$D/instance.yml")"
t  "new: arming enforced (E70)"                  grep -qx 'ARMING_ENFORCE=true' "$E"
t  "new: paths under the target"                 grep -qx "KB_HOST_PATH=$D/knowledge" "$E"
t  "new: data key is 64 hex"                     grep -qE '^SECRET_KEY=[0-9a-f]{64}$' "$E"
t  "new: db password is 64 hex"                  grep -qE '^POSTGRES_PASSWORD=[0-9a-f]{64}$' "$E"
t  "new: no plaintext left in shm"               test -z "$(ls -A "$TMP/shm")"
t  "new: bind sources exist"                     bash -c "cd '$D' && test -d erp/data && test -d ai-state/keys && test -d outbox && test -d hf-cache"
t  "new: says backup is a step of its own"        grep -q "backup: not set up by new" "$TMP/inst.out"
t  "new: instance.yml says the same"             grep -q "^# backup: install.sh backup init, then the daily timer" "$D/instance.yml"

# ── the messenger bot (services/bot/, lib/bot.sh) ────────────────────────────
t  "bot: shared secret generated, 64 hex"        grep -qE '^MESSENGER_BOT_SECRET=[0-9a-f]{64}$' "$E"
t  "bot: no messenger token until the operator sets one" bash -c "! grep -q '^BOT_TELEGRAM_TOKEN=' '$E'"
t  "bot: image pinned by digest"                 grep -qE '^BOT_IMAGE=[^@]+@sha256:[0-9a-f]{64}$' "$E"
t  "bot: code hash matches the copied code"      grep -qx "BOT_CODE_HASH=$(bot_code_hash)" "$E"
t  "bot: code copied into the instance"          test -f "$D/bot/app/bot/core.py"
t  "bot: state directory 700"                    test "$(stat -c %a "$D/bot/state")" = 700
t  "bot: copied code is not world-readable"      test "$(stat -c %a "$D/bot/app/bot/core.py")" = 640
# every name the bot's env.map writes is read by its compose file, and the
# compose file keeps the stack's restart policy and runs read-only
bot_names="$(grep -vE '^[[:space:]]*(#|$)' "$ROOT/services/bot/env.map" | cut -d'|' -f2 | tr -d ' ')"
bmiss=""; for n in $bot_names; do grep -qE "\\\$\\{$n(:|\\})" "$ROOT/services/bot/compose.yml" || bmiss+=" $n"; done
t  "bot: compose reads every env.map row"        test -z "$bmiss"
t  "bot: restart policy unless-stopped"          grep -qE '^[[:space:]]+restart: unless-stopped$' "$ROOT/services/bot/compose.yml"
t  "bot: container read-only, no capabilities"   bash -c "grep -q 'read_only: true' '$ROOT/services/bot/compose.yml' && grep -q 'cap_drop: \[ALL\]' '$ROOT/services/bot/compose.yml'"
t  "bot: no model call in the bot (the ERP's AI path only)" bash -c "! grep -rqiE 'openai|anthropic|chat/completions|ollama' '$ROOT/services/bot/bot'"
# bot token: hidden input, validated, kept by a second new, never printed
btok="1234567:$(printf 'A%.0s' $(seq 1 35))"
printf '%s\n' "$btok" | SOVEREIGN_SKIP_COMPOSE=1 SOVEREIGN_SHM="$TMP/shm" "$ROOT/install.sh" bot token "$D" >"$TMP/bt.out" 2>&1; btrc=$?
t  "bot token: stored"                           test "$btrc" = 0
t  "bot token: in the .env, 600"                 bash -c "grep -qx 'BOT_TELEGRAM_TOKEN=$btok' '$E' && test \"\$(stat -c %a '$E')\" = 600"
tn "bot token: never printed"                    grep -qF "$btok" "$TMP/bt.out"
printf 'not-a-token\n' | SOVEREIGN_SKIP_COMPOSE=1 SOVEREIGN_SHM="$TMP/shm" "$ROOT/install.sh" bot token "$D" >"$TMP/bt2.out" 2>&1; bt2=$?
t  "bot token: a wrong shape is refused"         test "$bt2" != 0
t  "bot token: ... and the stored one stays"     grep -qx "BOT_TELEGRAM_TOKEN=$btok" "$E"
inst "$TMP/ans"
t  "bot token: a second new keeps it"            grep -qx "BOT_TELEGRAM_TOKEN=$btok" "$E"
t  "bot token: ... and says so, without the value" bash -c "grep -q 'messenger token kept' '$TMP/inst.out' && ! grep -qF '$btok' '$TMP/inst.out'"
SOVEREIGN_SKIP_COMPOSE=1 SOVEREIGN_SHM="$TMP/shm" "$ROOT/install.sh" bot token "$D" --clear >/dev/null 2>&1
t  "bot token: --clear removes it"               bash -c "! grep -q '^BOT_TELEGRAM_TOKEN=' '$E'"
t  "bot token: the rest of the .env survives"    grep -qE '^SECRET_KEY=[0-9a-f]{64}$' "$E"
# an instance from before the bot gets the shared secret, and keeps its data key
sed -i '/^MESSENGER_BOT_SECRET=/d' "$E"; keyb="$(grep '^SECRET_KEY=' "$E")"
inst "$TMP/ans"
t  "bot: an older instance gets the shared secret on its next run" grep -qE '^MESSENGER_BOT_SECRET=[0-9a-f]{64}$' "$E"
t  "bot: ... and its data key is untouched"      grep -qxF "$keyb" "$E"
# erp_compose: the bot's file joins only once the .env carries its rows; an
# instance from before the bot would otherwise fail every compose call
cargs() { ( E_CLONE=/x E_ENV="$1" E_NAME=t; docker() { printf '%s\n' "$@"; }; erp_conf; erp_compose ps ) >"$TMP/ca.out" 2>&1; }
printf 'SECRET_KEY=x\n' >"$TMP/env-old"
cargs "$TMP/env-old"
tn "compose: an instance from before the bot leaves the bot's file out" grep -q 'services/bot/compose.yml' "$TMP/ca.out"
t  "compose: ... and still names the ERP's files"   grep -q 'compose.override.yml' "$TMP/ca.out"
cargs "$E"
t  "compose: with the bot's rows in the .env it joins" grep -q 'services/bot/compose.yml' "$TMP/ca.out"
# the bot's own tests, standard library only
if command -v python3 >/dev/null 2>&1; then
  (cd "$ROOT/services/bot" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests) >"$TMP/py.out" 2>&1; pyrc=$?
  t  "bot: python unit tests ($(grep -oE '^Ran [0-9]+ tests' "$TMP/py.out"))" test "$pyrc" = 0
  [ "$pyrc" = 0 ] || sed 's/^/     /' "$TMP/py.out" | tail -30
else
  nok "bot: python3 missing, the bot's unit tests did not run"
fi
key1="$(grep '^SECRET_KEY=' "$E" | md5sum)"; db1="$(grep '^POSTGRES_PASSWORD=' "$E" | md5sum)"
inst "$TMP/ans"
t  "new again: succeeds"                         test "$irc" = 0
t  "new again: data key unchanged (md5)"         test "$(grep '^SECRET_KEY=' "$E" | md5sum)" = "$key1"
t  "new again: db password unchanged (md5)"      test "$(grep '^POSTGRES_PASSWORD=' "$E" | md5sum)" = "$db1"
t  "new again: says it kept the key"             grep -q 'SECRET_KEY kept' "$TMP/inst.out"
# the optional mesh address (INST-B-2): a second name in the second site slot
cp "$TMP/ans" "$TMP/ans-mesh"; printf 'ERP_MESH_HOST=mesh-test\n' >>"$TMP/ans-mesh"
inst "$TMP/ans-mesh"
t  "new mesh: succeeds on the existing instance"  test "$irc" = 0
t  "new mesh: second slot is localhost AND the mesh address" grep -qx 'ZZ_EXTERNAL_SITE_ADDRESS=https://localhost:9443, https://mesh-test:9443' "$E"
t  "new mesh: first slot unchanged"               grep -qx 'ZZ_SITE_ADDRESS=https://erp-test:9443' "$E"
t  "new mesh: data key unchanged (md5)"           test "$(grep '^SECRET_KEY=' "$E" | md5sum)" = "$key1"
t  "new mesh: instance.yml records mesh_host"     test "$(erp_yml_get mesh_host "$D/instance.yml")" = mesh-test
t  "new mesh: says the mesh address is there, not 'not yet' (F22)" \
  bash -c "grep -q 'vpn: mesh address mesh-test' '$TMP/inst.out' && ! grep -q 'vpn: not yet' '$TMP/inst.out'"
tn "new: instance.yml says no 'no VPN yet' (F22)" grep -q 'no VPN yet' "$D/instance.yml"
sed -i 's/^ERP_MESH_HOST=.*/ERP_MESH_HOST=erp-test/' "$TMP/ans-mesh"; envsum="$(md5sum <"$E")"
inst "$TMP/ans-mesh"
t  "new mesh: same as the site host is refused"   grep -q 'ERP_MESH_HOST: same as ERP_SITE_HOST' "$TMP/inst.out"
t  "new mesh: ... and the .env is left alone"     test "$(md5sum <"$E")" = "$envsum"
sed -i 's|^ERP_MESH_HOST=.*|ERP_MESH_HOST=https://mesh-test:9443|' "$TMP/ans-mesh"
inst "$TMP/ans-mesh"
t  "new mesh: an address with scheme is refused"  grep -q 'ERP_MESH_HOST: host name or address only' "$TMP/inst.out"
inst "$TMP/ans"
t  "new mesh: answer removed, slot back to localhost" grep -qx 'ZZ_EXTERNAL_SITE_ADDRESS=https://localhost:9443' "$E"
sed -i '/^SECRET_KEY=/d' "$E"; envsum="$(md5sum <"$E")"
inst "$TMP/ans"
t  "new: .env without data key is refused"      test "$irc" != 0
t  "new: ... with the reason"                    grep -q 'holds no SECRET_KEY' "$TMP/inst.out"
t  "new: ... and the .env is left alone"         test "$(md5sum <"$E")" = "$envsum"
# a branch named like the tag must not pass for it (E14)
fixture "$TMP/erp-branch" && "${G[@]}" -C "$TMP/erp-branch" branch "$ERP_TAG"
answers "$TMP/ans-br" "$TMP/inst-br" "$TMP/erp-branch"
inst "$TMP/ans-br"
t  "new: wrong tag stops, exit != 0"             test "$irc" != 0
t  "new: ... with the reason"                    grep -q "tag $ERP_TAG not found" "$TMP/inst.out"
t  "new: ... before writing anything"            test ! -e "$TMP/inst-br"
answers "$TMP/ans-miss" "$TMP/inst-miss" "$TMP/erp-src" ERP_SITE_HOST
inst "$TMP/ans-miss"
t  "new: missing answer stops, exit != 0"        test "$irc" != 0
t  "new: ... naming the key"                     grep -q 'answer file has no ERP_SITE_HOST' "$TMP/inst.out"
fixture "$TMP/erp-drift" ZZ_PUBLIC_URL && "${G[@]}" -C "$TMP/erp-drift" tag -a "$ERP_TAG" -m t
answers "$TMP/ans-drift" "$TMP/inst-drift" "$TMP/erp-drift"
inst "$TMP/ans-drift"
t  "new: env.map row the ERP does not read stops" grep -q 'is not read by' "$TMP/inst.out"
# the other direction: upstream adds a host path with a default env.map does not set
fixture "$TMP/erp-newpath"
# shellcheck disable=SC2016
printf '      NEW_HOST_PATH: ${NEW_HOST_PATH:-/srv/elsewhere/new}\n' >>"$TMP/erp-newpath/docker-compose.prod.yml"
"${G[@]}" -C "$TMP/erp-newpath" commit -qam newpath && "${G[@]}" -C "$TMP/erp-newpath" tag -a "$ERP_TAG" -m t
answers "$TMP/ans-newpath" "$TMP/inst-newpath" "$TMP/erp-newpath"
inst "$TMP/ans-newpath"
t  "new: a host-path default env.map does not set stops" bash -c "test $irc != 0 && grep -q 'reads NEW_HOST_PATH with a default host path, and env.map does not set it' '$TMP/inst.out'"
t  "new: ... before any .env or bind source is written" bash -c "test ! -e '$TMP/inst-newpath/.env' && test ! -e '$TMP/inst-newpath/updates'"
t  "new: every bind source of the pinned ERP is under the target" grep -qx "UPDATES_HOST_PATH=$D/updates" "$E"
# ... and a variable upstream requires (`${NAME:?}`, ERP v1.3.0 / ID-1) that env.map does not set
fixture "$TMP/erp-newreq"
# shellcheck disable=SC2016
printf '      NEW_REQUIRED: ${NEW_REQUIRED:?NEW_REQUIRED must be set in .env}\n' >>"$TMP/erp-newreq/docker-compose.prod.yml"
"${G[@]}" -C "$TMP/erp-newreq" commit -qam newreq && "${G[@]}" -C "$TMP/erp-newreq" tag -a "$ERP_TAG" -m t
answers "$TMP/ans-newreq" "$TMP/inst-newreq" "$TMP/erp-newreq"
inst "$TMP/ans-newreq"
t  "new: a required variable env.map does not set stops" bash -c "test $irc != 0 && grep -q 'requires NEW_REQUIRED, and env.map does not set it' '$TMP/inst.out'"
t  "new: ... before any .env is written"         test ! -e "$TMP/inst-newreq/.env"
t  "new: the proxy's external host name is set (ERP v1.3.0)" grep -qx 'ZZ_EXTERNAL_HOSTNAME=localhost' "$E"

# ── PUB-1: a public certificate, and the four values that move with it ───────
# One answer changes four lines of the .env, and getting any of them wrong is
# either a certificate warning that stays or — for the external host name — the
# kiosk's unauthenticated write answered for the whole internet. They are
# asserted one by one so a future change cannot quietly drop one of them.
pubans() {  # pubans FILE TARGET HOST [CERT]
  { printf 'INSTANCE_NAME=pubinst\nERP_SITE_HOST=%s\n' "$3"
    printf 'TARGET_DIR=%s\nERP_REPO_URL=%s\n' "$2" "$TMP/erp-src"
    printf 'ERP_PUBLIC_CERT=%s\n' "${4:-yes}"; } >"$1"
}
pubans "$TMP/ans-pub" "$TMP/inst-pub" example.com
inst "$TMP/ans-pub"
P="$TMP/inst-pub/.env"
t  "pub: prepare-only run succeeds"               test "$irc" = 0
t  "pub: the site address loses its port"         grep -qx 'ZZ_SITE_ADDRESS=https://example.com' "$P"
t  "pub: the tls directive is EMPTY (that is what fetches a public certificate)" grep -qx 'ZZ_TLS_DIRECTIVE=' "$P"
t  "pub: the proxy is told which port is its own HTTPS port" grep -qx 'ZZ_HTTPS_PORT=9443' "$P"
t  "pub: the kiosk API is refused on the PUBLIC name, not on localhost" grep -qx 'ZZ_EXTERNAL_HOSTNAME=example.com' "$P"
t  "pub: links in mail use the public address"    grep -qx 'ZZ_PUBLIC_URL=https://example.com' "$P"
t  "pub: the one allowed origin is the public address" grep -qx 'ZZ_CORS_ORIGINS=https://example.com' "$P"
t  "pub: localhost keeps the second slot, with its port" grep -qx 'ZZ_EXTERNAL_SITE_ADDRESS=https://localhost:9443' "$P"
t  "pub: the tls directive is the ONLY empty value"  test "$(grep -cE '^[A-Z0-9_]+=$' "$P")" = 1

# What was answered once has to survive every later run that asks nothing.
t  "pub: instance.yml records the answer"         test "$(erp_yml_get public_cert "$TMP/inst-pub/instance.yml")" = yes
t  "pub: ... and the address without a port"      test "$(erp_yml_get site_address "$TMP/inst-pub/instance.yml")" = https://example.com
t  "new: without the answer instance.yml says no" test "$(erp_yml_get public_cert "$D/instance.yml")" = no
cp "$P" "$TMP/pub.env"; sed -i 's/^BOT_CODE_HASH=.*/BOT_CODE_HASH=old/' "$P"
SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" "$ROOT/install.sh" upgrade "$TMP/inst-pub" --prepare-only >"$TMP/inst.out" 2>&1
t  "pub: upgrade renders the .env again and keeps every line" bash -c "grep -q 'prepared, bot not restarted' '$TMP/inst.out' && cmp -s '$P' '$TMP/pub.env'"

# The site host must be a name a public authority can issue for. Each refusal
# names its own reason, because all three look like "it just does not work".
pubans "$TMP/ans-pubip" "$TMP/inst-pubip" 127.0.0.1
inst "$TMP/ans-pubip"
t  "pub: an IP as the site host stops"            bash -c "test $irc != 0 && grep -q 'needs a NAME as ERP_SITE_HOST' '$TMP/inst.out'"
pubans "$TMP/ans-pubts" "$TMP/inst-pubts" example.ts.net
inst "$TMP/ans-pubts"
t  "pub: a mesh provider's own name stops"        bash -c "test $irc != 0 && grep -q 'from inside a container' '$TMP/inst.out'"
pubans "$TMP/ans-pubdot" "$TMP/inst-pubdot" erp-test
inst "$TMP/ans-pubdot"
t  "pub: a name without a dot stops"              bash -c "test $irc != 0 && grep -q 'not a domain name' '$TMP/inst.out'"
pubans "$TMP/ans-pubmaybe" "$TMP/inst-pubmaybe" example.com maybe
inst "$TMP/ans-pubmaybe"
t  "pub: anything but yes or no stops"            bash -c "test $irc != 0 && grep -q 'yes or no' '$TMP/inst.out'"
t  "pub: a refused answer writes no .env"         test ! -e "$TMP/inst-pubmaybe/.env"

# A row that leaves itself out: an older ERP tag does not read the directive.
# Then the capability must be absent, not broken — and asking for it anyway
# must name the tag rather than fail somewhere further down.
fixture "$TMP/erp-nopub" ZZ_TLS_DIRECTIVE && "${G[@]}" -C "$TMP/erp-nopub" tag -a "$ERP_TAG" -m t
answers "$TMP/ans-nopub" "$TMP/inst-nopub" "$TMP/erp-nopub"
inst "$TMP/ans-nopub"
t  "pub: a tag that cannot do it still installs"  test "$irc" = 0
tn "pub: ... and writes no directive line"        grep -qE '^ZZ_TLS_DIRECTIVE=' "$TMP/inst-nopub/.env"
pubans "$TMP/ans-nopub2" "$TMP/inst-nopub2" example.com
sed -i "s|^ERP_REPO_URL=.*|ERP_REPO_URL=$TMP/erp-nopub|" "$TMP/ans-nopub2"
inst "$TMP/ans-nopub2"
t  "pub: asking for it on such a tag stops"       bash -c "test $irc != 0 && grep -q 'needs an ERP tag that reads' '$TMP/inst.out'"
t  "pub: ... naming the pinned tag"               grep -q "$ERP_TAG does not" "$TMP/inst.out"
mkdir -p "$TMP/foreign" && touch "$TMP/foreign/keep"
answers "$TMP/ans-foreign" "$TMP/foreign" "$TMP/erp-src"
inst "$TMP/ans-foreign"
t  "new: foreign non-empty target refused"       grep -q 'not set up by this installer' "$TMP/inst.out"
t  "new: ... and left untouched"                 test "$(ls -A "$TMP/foreign")" = keep

# ── install.sh upgrade (F32, ID-2) ───────────────────────────────────────────
# An instance set up at an older tag by a copy of this checkout that pins it,
# then moved to the pinned tag. backup_now is a fake that records its
# arguments AND the clone's commit when it was called, so "backup first" is a
# measured order, not a reading of the code.
OLD_TAG="v0.0.1-old"
uprepo() {  # uprepo DIR [NAME-TO-OMIT-AT-THE-NEW-TAG]
  fixture "$1" && "${G[@]}" -C "$1" tag -a "$OLD_TAG" -m old || return 1
  if [ -n "${2:-}" ]; then
    grep -v "  $2:" "$1/docker-compose.prod.yml" >"$1/c.tmp" && mv "$1/c.tmp" "$1/docker-compose.prod.yml"
  fi
  printf 'new\n' >"$1/NEW_IN_THIS_TAG"
  "${G[@]}" -C "$1" add -A && "${G[@]}" -C "$1" commit -qm newer && "${G[@]}" -C "$1" tag -a "$ERP_TAG" -m t
}
uprepo "$TMP/erp-up"
OLDROOT="$TMP/ss-old"; mkdir -p "$OLDROOT"
cp -a "$ROOT/install.sh" "$ROOT/lib" "$ROOT/services" "$OLDROOT/"
sed -i "s/^ERP_TAG=\"[^\"]*\"/ERP_TAG=\"$OLD_TAG\"/" "$OLDROOT/services/erp/service.conf"
UD="$TMP/inst-up"; UE="$UD/.env"
answers "$TMP/ans-up" "$UD" "$TMP/erp-up"
SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" \
  "$OLDROOT/install.sh" new --answers "$TMP/ans-up" --prepare-only >"$TMP/inst.out" 2>&1
t  "upgrade: fixture instance sits at the old tag" bash -c "git -C '$UD/erp' tag --points-at HEAD | grep -qxF '$OLD_TAG'"
OLDHEAD="$(git -C "$UD/erp" rev-parse HEAD)"; ukey="$(grep '^SECRET_KEY=' "$UE" | md5sum)"
up() {  # up ARGS… — upgrade_main with the fake backup; output $TMP/up.out, status $urc
  : >"$TMP/bk.calls"
  ( backup_now() { printf 'args %s\nhead %s\n' "$*" "$(git -C "$1/erp" rev-parse HEAD)" >>"$TMP/bk.calls"; return "${FAKE_BK_RC:-0}"; }
    SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" upgrade_main "$@" ) >"$TMP/up.out" 2>&1
  urc=$?
}
envsum="$(md5sum <"$UE")"
up "$UD" --prepare-only
t  "upgrade: no backup set up is a stop"          bash -c "test $urc != 0 && grep -q 'has no backup set up' '$TMP/up.out'"
t  "upgrade: ... clone, .env unchanged"           bash -c "test \"\$(git -C '$UD/erp' rev-parse HEAD)\" = '$OLDHEAD' && test \"\$(md5sum <'$UE')\" = '$envsum'"
touch "$UD/backup.conf"
FAKE_BK_RC=1 up "$UD" --prepare-only
t  "upgrade: a failed backup is a stop"           bash -c "test $urc != 0 && grep -q 'no backup, so no upgrade' '$TMP/up.out'"
t  "upgrade: ... clone still at the old commit"   test "$(git -C "$UD/erp" rev-parse HEAD)" = "$OLDHEAD"
t  "upgrade: ... .env unchanged"                  test "$(md5sum <"$UE")" = "$envsum"
printf 'local edit\n' >>"$UD/erp/docker-compose.prod.yml"
up "$UD" --prepare-only
t  "upgrade: local changes in the clone stop it"  bash -c "test $urc != 0 && grep -q 'has local changes to tracked files' '$TMP/up.out'"
t  "upgrade: ... before any backup is taken"      test ! -s "$TMP/bk.calls"
git -C "$UD/erp" checkout --quiet -- docker-compose.prod.yml
up "$UD" --prepare-only
t  "upgrade: runs"                                test "$urc" = 0
t  "upgrade: backup labelled with the tag"        grep -qx "args $UD --label pre-$(printf '%s' "$ERP_TAG" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9' '-')" "$TMP/bk.calls"
t  "upgrade: backup taken BEFORE the checkout"    grep -qx "head $OLDHEAD" "$TMP/bk.calls"
t  "upgrade: clone at the pinned tag"             bash -c "git -C '$UD/erp' tag --points-at HEAD | grep -qxF '$ERP_TAG' && test -f '$UD/erp/NEW_IN_THIS_TAG'"
t  "upgrade: instance.yml records the new tag"    grep -q "tag: $ERP_TAG" "$UD/instance.yml"
t  "upgrade: data key kept (md5)"                 test "$(grep '^SECRET_KEY=' "$UE" | md5sum)" = "$ukey"
t  "upgrade: ... and says so"                     grep -q 'SECRET_KEY kept' "$TMP/up.out"
up "$UD" --prepare-only
t  "upgrade again: nothing to do, exit 0"         bash -c "test $urc = 0 && grep -q 'already at $ERP_TAG' '$TMP/up.out'"
t  "upgrade again: ... and no second backup"      test ! -s "$TMP/bk.calls"
# same ERP, newer bot code in the checkout (F64): the bot's copy and hash follow
sed -i 's/^BOT_CODE_HASH=.*/BOT_CODE_HASH=old/' "$UE"
up "$UD" --prepare-only
t  "upgrade, same ERP, newer bot code: the bot is refreshed" bash -c "test $urc = 0 && grep -qx 'BOT_CODE_HASH=$(bot_code_hash)' '$UE' && grep -q 'bot.s code changed' '$TMP/up.out'"
t  "upgrade, same ERP, newer bot code: ... without a backup" test ! -s "$TMP/bk.calls"
t  "upgrade, same ERP, newer bot code: ... data key kept (md5)" test "$(grep '^SECRET_KEY=' "$UE" | md5sum)" = "$ukey"
up "$UD" --prepare-only
t  "upgrade again, same bot code: nothing at all" bash -c "test $urc = 0 && ! grep -q 'bot.s code changed' '$TMP/up.out'"
inst "$TMP/ans-up"
t  "new on the upgraded instance passes"          test "$irc" = 0
# The new tag no longer reads a name env.map maps: stop, clone back, .env untouched.
uprepo "$TMP/erp-up-drift" ZZ_PUBLIC_URL
UD2="$TMP/inst-up-drift"; answers "$TMP/ans-up2" "$UD2" "$TMP/erp-up-drift"
SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" \
  "$OLDROOT/install.sh" new --answers "$TMP/ans-up2" --prepare-only >"$TMP/inst.out" 2>&1
touch "$UD2/backup.conf"; head2="$(git -C "$UD2/erp" rev-parse HEAD)"; envsum2="$(md5sum <"$UD2/.env")"
up "$UD2" --prepare-only
t  "upgrade: a tag the installer cannot map stops" bash -c "test $urc != 0 && grep -q 'is not read by' '$TMP/up.out'"
t  "upgrade: ... clone back at the old commit"    test "$(git -C "$UD2/erp" rev-parse HEAD)" = "$head2"
t  "upgrade: ... .env unchanged"                  test "$(md5sum <"$UD2/.env")" = "$envsum2"
# An off-site copy that failed (backup now exit 3) leaves a local snapshot: go on, and say so.
git -C "$UD/erp" -c advice.detachedHead=false checkout --quiet "$OLDHEAD"
FAKE_BK_RC=3 up "$UD" --prepare-only
t  "upgrade: local-only snapshot goes on, with a warning" bash -c "test $urc = 0 && grep -q 'snapshot is local only' '$TMP/up.out'"
t  "install.sh: usage names upgrade"              bash -c "'$ROOT/install.sh' --help | grep -q 'install.sh upgrade DIR'"

# ── tree mode: the ERP from this checkout's own tree (the extract, E88, EX-1) ─
# The fixture ERP as a plain directory, as the extract carries it under
# services/erp/app/. No repository URL is asked, none is cloned.
treefix() { fixture "$1" "${2:-}" && rm -rf "$1/.git"; }  # treefix DIR [NAME-TO-OMIT]
tinst() {  # tinst TREE ANSWERS — output $TMP/inst.out, status $irc
  SOVEREIGN_ERP_SOURCE=tree SOVEREIGN_ERP_TREE="$1" SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" \
    "$ROOT/install.sh" new --answers "$2" --prepare-only >"$TMP/inst.out" 2>&1
  irc=$?
}
treefix "$TMP/tree-a"
TD="$TMP/inst-tree"; TE="$TD/.env"; TV="$TD/erp/$ERP_TREE_MARK"
answers "$TMP/ans-tree" "$TD" unused ERP_REPO_URL
tinst "$TMP/tree-a" "$TMP/ans-tree"
t  "tree: new without ERP_REPO_URL succeeds"        test "$irc" = 0
t  "tree: the copy carries the ERP"                 test -f "$TD/erp/docker-compose.prod.yml"
t  "tree: ... and says its version"                 test "$(cat "$TV")" = "$ERP_TAG"
t  "tree: ... and is no clone"                      test ! -e "$TD/erp/.git"
t  "tree: instance.yml says source tree"            grep -q '^  source: tree$' "$TD/instance.yml"
t  "tree: .env from env.map"                        grep -qx 'ZZ_SITE_ADDRESS=https://erp-test:9443' "$TE"
tkey="$(grep '^SECRET_KEY=' "$TE" | md5sum)"
tinst "$TMP/tree-a" "$TMP/ans-tree"
t  "tree: new again succeeds, data key kept (md5)"  bash -c "test $irc = 0 && test \"\$(grep '^SECRET_KEY=' '$TE' | md5sum)\" = '$tkey'"
printf 'v0.0.1-old\n' >"$TV"
tinst "$TMP/tree-a" "$TMP/ans-tree"
t  "tree: new on a copy at another version stops"   bash -c "test $irc != 0 && grep -q 'changing the ERP version is: ./install.sh upgrade' '$TMP/inst.out'"
answers "$TMP/ans-tree2" "$TMP/inst-tree2" unused ERP_REPO_URL
tinst "$TMP/no-such-tree" "$TMP/ans-tree2"
t  "tree: no ERP in the checkout stops"             bash -c "test $irc != 0 && grep -q 'carries no ERP' '$TMP/inst.out'"
t  "tree: ... before writing anything"              test ! -e "$TMP/inst-tree2"
# upgrade in tree mode: $TD's copy says v0.0.1-old now and holds data of its own
treefix "$TMP/tree-b"; printf 'new\n' >"$TMP/tree-b/NEW_IN_THIS_TAG"
mkdir -p "$TD/erp/data/sub" && printf 'kept\n' >"$TD/erp/data/sub/file"
tup() {  # tup TREE ARGS… — upgrade_main in tree mode with the fake backup
  local tree="$1"; shift
  : >"$TMP/bk.calls"
  ( backup_now() { printf 'args %s\nversion %s\n' "$*" "$(cat "$1/erp/$ERP_TREE_MARK")" >>"$TMP/bk.calls"; return "${FAKE_BK_RC:-0}"; }
    SOVEREIGN_ERP_SOURCE=tree SOVEREIGN_ERP_TREE="$tree" SOVEREIGN_SKIP_PREFLIGHT=1 SOVEREIGN_SHM="$TMP/shm" \
      upgrade_main "$@" ) >"$TMP/up.out" 2>&1
  urc=$?
}
envsum="$(md5sum <"$TE")"
tup "$TMP/tree-b" "$TD" --prepare-only
t  "tree upgrade: no backup set up is a stop"       bash -c "test $urc != 0 && grep -q 'has no backup set up' '$TMP/up.out'"
t  "tree upgrade: ... copy, data, .env unchanged"   bash -c "test \"\$(cat '$TV')\" = v0.0.1-old && test -f '$TD/erp/data/sub/file' && test \"\$(md5sum <'$TE')\" = '$envsum' && test ! -e '$TD/erp.next'"
touch "$TD/backup.conf"
tup "$TMP/tree-b" "$TD" --prepare-only
t  "tree upgrade: runs"                             test "$urc" = 0
t  "tree upgrade: backup taken BEFORE the swap"     grep -qx 'version v0.0.1-old' "$TMP/bk.calls"
t  "tree upgrade: copy at the new version"          bash -c "test \"\$(cat '$TV')\" = '$ERP_TAG' && test -f '$TD/erp/NEW_IN_THIS_TAG'"
t  "tree upgrade: the instance's data moved along"  grep -qx kept "$TD/erp/data/sub/file"
t  "tree upgrade: data key kept (md5)"              test "$(grep '^SECRET_KEY=' "$TE" | md5sum)" = "$tkey"
t  "tree upgrade: old copy kept while not started"  test -f "$TD/erp.prev/$ERP_TREE_MARK"
tup "$TMP/tree-b" "$TD" --prepare-only
t  "tree upgrade again: nothing to do, no backup"   bash -c "test $urc = 0 && grep -q 'already at $ERP_TAG' '$TMP/up.out' && test ! -s '$TMP/bk.calls'"
# a new tree the installer cannot map: stop, old copy and data in place, .env untouched
treefix "$TMP/tree-drift" ZZ_PUBLIC_URL
TD3="$TMP/inst-tree3"; answers "$TMP/ans-tree3" "$TD3" unused ERP_REPO_URL
tinst "$TMP/tree-a" "$TMP/ans-tree3"
printf 'v0.0.1-old\n' >"$TD3/erp/$ERP_TREE_MARK"; mkdir -p "$TD3/erp/data" && printf 'kept\n' >"$TD3/erp/data/file"
touch "$TD3/backup.conf"; envsum3="$(md5sum <"$TD3/.env")"
tup "$TMP/tree-drift" "$TD3" --prepare-only
t  "tree upgrade: a tree the installer cannot map stops" bash -c "test $urc != 0 && grep -q 'is not read by' '$TMP/up.out'"
t  "tree upgrade: ... old copy and its data in place" bash -c "test \"\$(cat '$TD3/erp/$ERP_TREE_MARK')\" = v0.0.1-old && grep -qx kept '$TD3/erp/data/file'"
t  "tree upgrade: ... no copy left over, .env unchanged" bash -c "test ! -e '$TD3/erp.next' && test ! -e '$TD3/erp.prev' && test \"\$(md5sum <'$TD3/.env')\" = '$envsum3'"
# restore in tree mode: below, with the backup fakes (F34)
SOVEREIGN_ERP_SOURCE=bogus SOVEREIGN_SKIP_PREFLIGHT=1 "$ROOT/install.sh" new --answers "$TMP/ans-tree" --prepare-only >"$TMP/r.out" 2>&1; rrc=$?
t  "an unknown ERP_SOURCE stops"                    bash -c "test $rrc != 0 && grep -q \"neither clone nor tree\" '$TMP/r.out'"

# ── backup and restore, with a fake docker and a fake rclone ─────────────────
# age is real: the encryption is what these tests are about. Without it they
# cannot run, and that is a failure, never a skip.
t  "backup: age is installed (the backup tests need it)" command -v age
FB="$TMP/bin"; mkdir -p "$FB" "$TMP/app/data/logos" "$TMP/app/data/meetings" "$TMP/rc"
printf 'logo\n'  >"$TMP/app/data/logos/a.png"
printf 'audio\n' >"$TMP/app/data/meetings/m.ogg"
printf 'one\n' >"$TMP/mid-here"; printf 'two\n' >"$TMP/mid-other"
cat >"$TMP/dump.sql" <<'EOF'
-- PostgreSQL database dump
COPY public.tenants (id, slug) FROM stdin;
1	first
2	second
\.
-- PostgreSQL database dump complete
EOF
cat >"$FB/docker" <<'EOF'
#!/usr/bin/env bash
# fake docker: compose exec/ps/up for one stack, `run` for the egress probe
case "$1" in
  run)
    case "${FAKE_EGRESS:-locked}" in
      locked) m='Connection refused' ;;
      open)   m='expected authentication request from server, but received H' ;;
      *)      m='timeout expired' ;;
    esac
    echo "psql: error: connection to server at \"example.com\" (127.0.0.1), port 443 failed: $m" >&2; exit 2 ;;
  volume) exit 1 ;;
  compose) shift ;;
  *) exit 0 ;;
esac
while [ $# -gt 0 ]; do
  case "$1" in exec|ps|up) break ;; --project-directory|-f|--env-file|-p) shift 2 ;; *) shift ;; esac
done
sub="${1:-}"; shift
case "$sub" in
  ps) echo fakecid ;;
  exec)
    [ "$1" = -T ] && shift
    svc="$1"; shift
    case "$svc" in
      postgres)
        [ "${FAKE_PG_FAIL:-}" = 1 ] && { echo 'pg_dump: error: connection failed' >&2; exit 1; }
        # a restore: readiness, loading a dump (kept in $FAKE_PG_LOADED), and the
        # row counts of what was loaded, read back as restore.sh's query would
        case "$*" in
          *pg_isready*)    exit 0 ;;
          *ON_ERROR_STOP*) cat >"$FAKE_PG_LOADED"; echo "pg load" >>"$FAKE_LOG" ;;
          *'psql -qtAX -F'*)  # filing: the companies and their folders, the failed filings
                           case "$(cat)" in
                             *accounting_root*)    cat "${FAKE_TENANTS:-/dev/null}" ;;
                             *accounting_filings*) echo "${FAKE_FILINGS_FAILED:-0}" ;;
                           esac ;;
          *'psql -qtAX'*)  cat >/dev/null
                           awk '/^COPY .* FROM stdin;$/ { t = $2; sub(/^public\./, "", t); n = 0; inc = 1; next }
                                inc && /^\\\.$/ { print t "=" n; inc = 0; next } inc { n++ }' "$FAKE_PG_LOADED" 2>/dev/null ;;
          *)               cat "$FAKE_DUMP" ;;
        esac ;;
      backend)
        case "$1" in
          alembic)  echo 'f00dfeed0001 (head)'; exit 0 ;;
          printenv) echo "${FAKE_ENFORCE-true}"; exit 0 ;;
        esac
        a=(); for x in "$@"; do [ "$x" = /app ] && x="$FAKE_APP"; a+=("$x"); done
        exec "${a[@]}" ;;
    esac ;;
  up) echo "up $*" >>"$FAKE_LOG" ;;
esac
EOF
cat >"$FB/rclone" <<'EOF'
#!/usr/bin/env bash
# fake rclone: the remote "fake:" (a drive) is the directory $FAKE_RC, any other
# remote NAME: is $FAKE_RC/_NAME. `config create` plays rclone's browser step:
# it announces its consent link, waits for the address the fake curl hands
# over, then records the remote and prints a token, as rclone does.
m() { case "$1" in fake:*) printf '%s/%s' "$FAKE_RC" "${1#fake:}" ;;
                   [A-Za-z]*:*) printf '%s/_%s/%s' "$FAKE_RC" "${1%%:*}" "${1#*:}" ;;
                   *) printf '%s' "$1" ;; esac; }
c="$1"; shift
case "$c" in
  version)     echo 'rclone v0.0-fake' ;;
  help)        printf 'All rclone backends:\n\n  drive        Google Drive\n  onedrive     Microsoft OneDrive\n  sftp         SSH/SFTP\n' ;;
  purge)       rm -rf "$(m "$1")" ;;
  config)      case "$1" in
                 show)   cat "$FAKE_RC/.conf-$2" 2>/dev/null; exit 0 ;;
                 update) shift; n="$1"; shift; for a in "$@"; do case "$a" in *=*) echo "${a%%=*} = ${a#*=}" >>"$FAKE_RC/.conf-$n" ;; esac; done; exit 0 ;;
                 create) ;;
                 *) exit 2 ;;
               esac
               echo "NOTICE: go to the following link: http://127.0.0.1:53682/auth?state=fakestate1"
               for _ in $(seq 1 40); do [ -f "$FAKE_RC/.callback" ] && break; sleep 0.1; done
               grep 'state=fakestate1' "$FAKE_RC/.callback" 2>/dev/null | grep -q 'code=' || exit 1
               echo "$2: $3" >>"$FAKE_RC/.remotes"
               printf 'type = %s\ntoken = {"access_token":"FAKE-ACCESS-b2","token_type":"Bearer"}\n' "$3" >"$FAKE_RC/.conf-$2"
               # The real one, unless told to stop after the sign-in, tries the first
               # drive Microsoft lists, over and over.
               case "$*" in *onedrive*--non-interactive*) ;; *onedrive*) sleep 300 ;; esac
               echo 'token = {"refresh_token":"FAKE-REFRESH-TOKEN-b1"}' ;;
  listremotes) if [ "${1:-}" = --long ]; then echo "fake: drive"; cat "$FAKE_RC/.remotes" 2>/dev/null
               else echo fake:; sed "s/ .*//" "$FAKE_RC/.remotes" 2>/dev/null; fi ;;
  rcat)        mkdir -p "$(dirname "$(m "$1")")"; cat >"$(m "$1")" ;;
  cat)         cat "$(m "$1")" ;;
  deletefile)  rm -f "$(m "$1")" ;;
  copy)        [ "${FAKE_RC_FAIL:-}" = copy ] && { echo 'ERROR : quota exceeded' >&2; exit 1; }
               ex=""; [ "$1" = --exclude ] && { ex="$2"; shift 2; }
               s="$(m "$1")"; d="$(m "$2")"; mkdir -p "$d"
               for f in "$s"/*; do [ "/${f##*/}" = "$ex" ] || cp "$f" "$d/"; done ;;
  copyto)      mkdir -p "$(dirname "$(m "$2")")"; cp "$(m "$1")" "$(m "$2")" ;;
  check)       [ "$1" = --one-way ] && shift; diff -r "$(m "$1")" "$(m "$2")" >/dev/null ;;
  lsf)         if [ "$1" = -R ]; then
                 [ -d "$(m "$3")" ] || exit 3
                 (cd "$(m "$3")" && find . -type f | sed 's:^\./::' | sort)
               elif [ "$1" = --dirs-only ]; then
                 [ -d "$(m "$2")" ] || { echo 'ERROR : error listing: directory not found' >&2; exit 3; }
                 for d in "$(m "$2")"/*/; do [ -d "$d" ] && printf '%s/\n' "$(basename "$d")"; done; true
               else ls -1 "$(m "$1")"; fi ;;
esac
EOF
cat >"$FB/curl" <<'EOF'
#!/usr/bin/env bash
# fake curl for the browser step: rclone's /auth answers with the consent link;
# a config on stdin (-K -) is the browser's address, handed to "rclone".
case " $* " in
  *graph.microsoft.com/v1.0/me/drive*)
    grep -qx 'header = "Authorization: Bearer FAKE-ACCESS-b2"' || exit 22
    [ -n "${FAKE_NO_DRIVE:-}" ] && { printf '{"error":{"code":"InvalidAuthenticationToken"}}'; exit 0; }
    printf '{"@odata.context":"https://graph.microsoft.com/v1.0/$metadata#drives","id":"E9FAKE","driveType":"personal"}' ;;
  # the DNS host's update address: records the config, answers as cPanel does
  *' --max-filesize '*)
    cat >>"$FAKE_RC/.dyn"; echo "$*" >>"$FAKE_RC/.dynargs"
    [ -z "${FAKE_DYN_DOWN:-}" ] || exit 6
    printf '%b\n%s' "${FAKE_DYN_BODY-ipv4: 127.0.0.1\\n}" "${FAKE_DYN_CODE:-200}" ;;
  *' -K - '*) sed -n 's/^url = "\(.*\)"$/\1/p' >"$FAKE_RC/.callback" ;;
  *'/auth?state='*) printf 'https://example.com/consent?state=fakestate1' ;;
  # the ERP behind its proxy, for a restore run
  *'/health '*)       printf '{"status":"ok"}' ;;
  *'/api/v1/setup '*) printf '{"needed":%s}' "${FAKE_SETUP_NEEDED:-false}" ;;
  *) exit 7 ;;
esac
EOF
cat >"$FB/systemctl" <<'EOF'
#!/usr/bin/env bash
# fake systemctl: unit state in $FAKE_SYSD; unit properties are READ from the
# files timer-install.sh wrote into $SOVEREIGN_UNIT_DIR (template, then drop-ins),
# so a wrong drop-in shows up as a wrong property, as with the real one.
S="$FAKE_SYSD"; U="$SOVEREIGN_UNIT_DIR"; mkdir -p "$S"
c="$1"; shift
case "$c" in
  daemon-reload) ;;
  enable)  touch "$S/$1.enabled" ;;
  disable) now=""; [ "$1" = --now ] && { now=1; shift; }
           rm -f "$S/$1.enabled"; [ -z "$now" ] || rm -f "$S/$1.active" ;;
  restart|start) touch "$S/$1.active" ;;
  is-enabled) if [ -f "$S/$1.enabled" ]; then echo enabled; else echo disabled; exit 1; fi ;;
  is-active)  if [ -f "$S/$1.active" ]; then echo active; else echo inactive; exit 3; fi ;;
  show)
    [ "${FAKE_SYSD_DOWN:-}" = 1 ] && { echo 'System has not been booted with systemd' >&2; exit 1; }
    p=""; unit=""
    while [ $# -gt 0 ]; do case "$1" in -p) p="$2"; shift 2 ;; --value) shift ;; *) unit="$1"; shift ;; esac; done
    val() { cat "$U/${unit%%@*}@.${unit##*.}" "$U/$unit.d"/*.conf 2>/dev/null | sed -n "s/^$1=//p" | tail -n1; }
    case "$p" in
      Version) echo 255 ;;
      Result) echo "${FAKE_RESULT:-success}" ;;
      NextElapseUSecRealtime) echo 'Fri 2026-11-13 00:00:00 UTC' ;;
      LastTriggerUSec) if [ -f "$S/$unit.triggered" ] && [ -f "$S/$unit.active" ]; then echo "Thu 2026-11-12 00:00:01 UTC"; fi ;;
      TimersCalendar) v="$(val OnCalendar)"; [ -z "$v" ] || echo "{ OnCalendar=$v ; next_elapse=Fri 2026-11-13 00:00:00 UTC }" ;;
      Persistent) if [ "$(val Persistent)" = true ]; then echo yes; else echo no; fi ;;
      *) val "$p" ;;
    esac ;;
  *) exit 1 ;;
esac
EOF
cat >"$FB/timedatectl" <<'EOF'
#!/bin/sh
# fake timedatectl: the site's zone unless a test sets another
echo "${FAKE_TZ-Europe/Zurich}"
EOF
chmod +x "$FB/docker" "$FB/rclone" "$FB/curl" "$FB/systemctl" "$FB/timedatectl"
age-keygen -o "$TMP/key.txt" 2>/dev/null; PUB="$(age-keygen -y "$TMP/key.txt" 2>/dev/null)"
age-keygen -o "$TMP/key-wrong.txt" 2>/dev/null
BI="$TMP/binst"; BD="$TMP/backups"
answers "$TMP/ans-b" "$BI" "$TMP/erp-src"
inst "$TMP/ans-b"
t  "backup: an instance to back up"              test "$irc" = 0
bk() {  # bk ARGS... — install.sh with the fakes, no terminal; output in $TMP/bk.out, status in $brc
  env PATH="$FB:$PATH" FAKE_DUMP="$TMP/dump.sql" FAKE_APP="$TMP/app" FAKE_RC="$TMP/rc" \
    FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" \
    FAKE_PG_LOADED="$TMP/pg-loaded.sql" FAKE_LOG="$TMP/fake.log" \
    MACHINE_ID="${MID:-$TMP/mid-here}" SOVEREIGN_SHM="$TMP/shm" SOVEREIGN_SKIP_PREFLIGHT=1 \
    "$ROOT/install.sh" "$@" </dev/null >"$TMP/bk.out" 2>&1
  brc=$?
}
binit() {  # binit DIR TARGET REMOTE [RECIPIENT]
  { printf 'BACKUP_DIR=%s\nBACKUP_TARGET=%s\n' "$1" "$2"
    [ -z "$3" ] || printf 'BACKUP_REMOTE=%s\n' "$3"
    [ -z "${4:-}" ] || printf 'BACKUP_RECIPIENT=%s\n' "$4"; } >"$TMP/ans-bi"
  bk backup init "$BI" --answers "$TMP/ans-bi"
}
t  "valid: target drive"                         answer_valid target drive
tn "valid: plain ftp is no target (clear text)"  answer_valid target ftp
t  "valid: remote:path"                          answer_valid remote offsite:backups/x
tn "valid: remote without a colon"               answer_valid remote backups
tn "valid: truncated age key"                    answer_valid agepub age1abc
t  "valid: real age key"                         answer_valid agepub "$PUB"

binit "$BI/backups" none "" "$PUB"
t  "init: backup dir inside the instance refused" grep -q 'must be outside the instance directory' "$TMP/bk.out"
binit "$BD" sftp nope:x "$PUB"
t  "init: missing rclone remote stops"           test "$brc" != 0
t  "init: ... and names the step for that type"  grep -q 'HUMAN rclone config create nope sftp host=HOST' "$TMP/bk.out"
binit "$BD" drive nope:x "$PUB"
t  "init: consent type without a terminal stops" grep -q 'its browser consent needs a terminal' "$TMP/bk.out"
binit "$BD" icloud nope:x "$PUB"
t  "init: backend this rclone lacks is named"    grep -q "has no 'iclouddrive' backend" "$TMP/bk.out"
t  "init: ... with what that type needs"         grep -q 'HUMAN .*rclone 1.69 or newer' "$TMP/bk.out"

# The led browser consent, under a pseudo-terminal: what the operator pastes
# comes in on stdin. A second instance, because the first gets its backup.conf
# below.
OI="$TMP/oinst"
answers "$TMP/ans-o" "$OI" "$TMP/erp-src"; inst "$TMP/ans-o"
printf 'BACKUP_DIR=%s\nBACKUP_TARGET=drive\nBACKUP_REMOTE=offsite:bk\nBACKUP_RECIPIENT=%s\n' "$TMP/obackups" "$PUB" >"$TMP/ans-oa"
oa() {  # oa PASTED... — one line per paste; output in $TMP/oa.out, status in $orc
  rm -f "$TMP/rc/.callback"
  # The paste comes after the prompt, as a person's does: typed ahead of it,
  # the terminal would echo it before `read -s` turns echo off.
  { sleep 2; printf '%s\n' "$@"; } | env PATH="$FB:$PATH" FAKE_RC="$TMP/rc" SOVEREIGN_SHM="$TMP/shm" \
    script -qec "'$ROOT/install.sh' backup init '$OI' --answers '$TMP/ans-oa'" /dev/null >"$TMP/oa.out" 2>&1
  orc=$?
}
oa 'http://127.0.0.1:53682/?state=otherstate&code=4/x' ''
t  "consent: an address of another run is refused" grep -q 'not the address this consent ends on' "$TMP/oa.out"
t  "consent: ... nothing created, exit != 0"     bash -c "test $orc != 0 && ! grep -q offsite '$TMP/rc/.remotes' 2>/dev/null && test ! -e '$OI/backup.conf'"
oa 'http://127.0.0.1:53682/?state=fakestate1&iss=x&code=4/abc&scope=drive.file'
t  "consent: the link from rclone's /auth is shown" grep -q 'https://example.com/consent?state=fakestate1' "$TMP/oa.out"
t  "consent: completes, remote created"          bash -c "test $orc = 0 && grep -qx 'offsite: drive' '$TMP/rc/.remotes'"
t  "consent: then the probe and backup.conf"     bash -c "grep -q 'probe written, read back, deleted' '$TMP/oa.out' && test -f '$OI/backup.conf'"
tn "consent: the token is never shown"           grep -q FAKE-REFRESH-TOKEN "$TMP/oa.out"
tn "consent: the pasted address is never echoed" grep -q 'code=4/abc' "$TMP/oa.out"
t  "consent: rclone's output shredded from shm"  test -z "$(ls -A "$TMP/shm")"
# OneDrive and Dropbox end on localhost instead; the same consent, again
: >"$TMP/rc/.remotes"
oa 'http://localhost:53682/?code=M.C5/abc&state=fakestate1'
t  "consent: an address on localhost (OneDrive, Dropbox) completes too" bash -c "test $orc = 0 && grep -qx 'offsite: drive' '$TMP/rc/.remotes'"
t  "consent: ... handed to rclone's own listener on 127.0.0.1" grep -q '^http://127.0.0.1:53682/?code=M.C5/abc' "$TMP/rc/.callback"
t  "consent: says that the address was received" grep -q 'address received; finishing' "$TMP/oa.out"
# OneDrive: the account's own drive, not the first one rclone is offered
sed -i 's/^BACKUP_TARGET=.*/BACKUP_TARGET=onedrive/; s/^BACKUP_REMOTE=.*/BACKUP_REMOTE=od:bk/' "$TMP/ans-oa"
mv "$OI/backup.conf" "$TMP/oa-kept.conf"
oa 'http://localhost:53682/?code=M.C5/abc&state=fakestate1'
t  "onedrive: the consent completes"             bash -c "test $orc = 0 && test -f '$OI/backup.conf'"
t  "onedrive: the account's own drive is set"    bash -c "grep -qx 'drive_id = E9FAKE' '$TMP/rc/.conf-od' && grep -qx 'drive_type = personal' '$TMP/rc/.conf-od'"
tn "onedrive: the token is never shown"          grep -q FAKE-ACCESS "$TMP/oa.out"
sed -i '/^drive_/d' "$TMP/rc/.conf-od"; rm -f "$OI/backup.conf"
odinit() {  # the same without a terminal: the remote exists, so nobody is asked
  orc=0; env PATH="$FB:$PATH" FAKE_RC="$TMP/rc" SOVEREIGN_SHM="$TMP/shm" "$@" \
    "$ROOT/install.sh" backup init "$OI" --answers "$TMP/ans-oa" </dev/null >"$TMP/oa.out" 2>&1 || orc=$?
}
odinit
t  "onedrive: an interrupted connection is completed without a new sign-in" bash -c "test $orc = 0 && grep -qx 'drive_id = E9FAKE' '$TMP/rc/.conf-od' && ! grep -q 'Open this link' '$TMP/oa.out'"
sed -i '/^drive_/d' "$TMP/rc/.conf-od"; rm -f "$OI/backup.conf"
odinit FAKE_NO_DRIVE=1
t  "onedrive: no drive named stops, with the way out" bash -c "test $orc != 0 && grep -q 'rclone config delete od' '$TMP/oa.out' && test ! -e '$OI/backup.conf'"
mv "$TMP/oa-kept.conf" "$OI/backup.conf"
binit "$BD" none ""
t  "init: no key and no terminal stops"          grep -q 'making a key needs a terminal' "$TMP/bk.out"
t  "init: ... and writes no backup.conf"         test ! -e "$BI/backup.conf"
mkdir -p "$TMP/usb"
binit "$BD" local "$TMP/usb"
t  "init: untested target type says so"          grep -q "target type 'local': no restore from it proven" "$TMP/bk.out"
binit "$BD" drive fake:bk "$PUB"
t  "init: with an existing recipient succeeds"   test "$brc" = 0
t  "init: probe on the remote, cleaned up"       bash -c "grep -q 'probe written, read back, deleted' '$TMP/bk.out' && test -z \"\$(ls -A '$TMP/rc/bk')\""
tn "init: a tested target type gets no warning"  grep -q "no restore from it proven" "$TMP/bk.out"
t  "init: backup.conf is 640"                    test "$(stat -c %a "$BI/backup.conf")" = 640
t  "init: says nothing runs before the timer"    grep -q "nothing runs on its own until the timer" "$TMP/bk.out"
t  "init: backup dir is 700"                     test "$(stat -c %a "$BD")" = 700
t  "init: says it probes before the probe (F8)"  bash -c "awk '/probing fake:bk: write, read back, delete \\(can take minutes/ {p=NR} /probe written, read back, deleted/ {w=NR} END {exit !(p && w && p < w)}' '$TMP/bk.out'"
t  "init: site zone from the machine, written (F4)" grep -qx 'SITE_TIMEZONE=Europe/Zurich' "$BI/backup.conf"
inst "$TMP/ans-b"
t  "new again: says the backup is there (F10)"   bash -c "grep -q 'backup: set up (backup.conf), its timer' '$TMP/inst.out' && ! grep -q 'backup: not set up by new' '$TMP/inst.out'"
# F4: the site's zone. A UTC machine offers no default; a typed UTC counts.
TZI="$TMP/tzinst"; answers "$TMP/ans-tz" "$TZI" "$TMP/erp-src"; inst "$TMP/ans-tz"
tzi() {  # tzi [SITE_TIMEZONE] — backup init of $TZI without off-site target
  { printf 'BACKUP_DIR=%s\nBACKUP_TARGET=none\nBACKUP_RECIPIENT=%s\n' "$TMP/tzbk" "$PUB"
    [ -z "${1:-}" ] || printf 'SITE_TIMEZONE=%s\n' "$1"; } >"$TMP/ans-tzb"
  rm -f "$TZI/backup.conf"; bk backup init "$TZI" --answers "$TMP/ans-tzb"
}
FAKE_TZ=Etc/UTC tzi
t  "init: UTC machine, no zone given: stops (F4)" bash -c "test $brc != 0 && grep -q 'SITE_TIMEZONE not given, and the machine runs Etc/UTC' '$TMP/bk.out' && test ! -e '$TZI/backup.conf'"
FAKE_TZ=Etc/UTC tzi UTC
t  "init: UTC machine, UTC typed: written"       bash -c "test $brc = 0 && grep -qx 'SITE_TIMEZONE=UTC' '$TZI/backup.conf'"
tzi Mars/Olympus
t  "init: a zone tzdata does not know stops"     bash -c "test $brc != 0 && grep -q 'SITE_TIMEZONE: a time zone as Area/City' '$TMP/bk.out'"
tzi America/New_York
t  "init: a site zone other than the machine's: written, warned, with the command" \
  bash -c "test $brc = 0 && grep -qx 'SITE_TIMEZONE=America/New_York' '$TZI/backup.conf' && grep -q 'the machine runs Europe/Zurich' '$TMP/bk.out' && grep -q 'HUMAN sudo timedatectl set-timezone America/New_York' '$TMP/bk.out'"

# The instance tree (BACKUP-2): test values in the bind sources, a directory
# no list names, a nested directory named like an exclude, and something in
# each excluded place.
mkdir -p "$BI/intake/erp" "$BI/newdir"
printf 'invoice\n' >"$BI/intake/r.pdf"; printf 'nested\n' >"$BI/intake/erp/n.txt"
printf 'filed\n' >"$BI/outbox/o.pdf"; printf 'TEST-ONLY-KEY\n' >"$BI/ai-state/keys/k.key"; chmod 600 "$BI/ai-state/keys/k.key"
printf 'note\n' >"$BI/knowledge/n.md"; printf 'z\n' >"$BI/newdir/z"
printf 'model\n' >"$BI/hf-cache/m.bin"; printf '{}\n' >"$BI/status/old.json"; printf 'e\n' >"$BI/kb-export/e.md"
bk backup now "$BI"
S="$(cd "$BD" && printf '%s\n' * | head -n1)"
t  "now: succeeds"                               test "$brc" = 0
t  "now: says it writes no status file, and why (F11)" grep -q 'backup now writes no status file' "$TMP/bk.out"
t  "now: one snapshot, named by UTC time"        bash -c "ls -1 '$BD' | grep -cE '^[0-9]{8}T[0-9]{6}Z$' | grep -qx 1"
t  "now: SHA256SUMS written"                     test -f "$BD/$S/SHA256SUMS"
t  "now: no plain text names the instance"       bash -c "! grep -q testinst '$BD/$S/manifest' '$BD/$S/SHA256SUMS'"
t  "now: no unencrypted dump"                    bash -c "! grep -qa 'COPY public' '$BD/$S/db.sql.gz.age'"
t  "now: off-site copy complete"                 test -f "$TMP/rc/bk/$S/SHA256SUMS"
age -d -i "$TMP/key.txt" "$BD/$S/data.tar.gz.age" | tar -tzf - >"$TMP/data.list"
t  "now: data archive holds the logos"           grep -q 'data/logos/a.png' "$TMP/data.list"
tn "now: ... and not the excluded directory"     grep -q meetings "$TMP/data.list"
age -d -i "$TMP/key.txt" "$BD/$S/instance.tar.gz.age" | tar -xzOf - .env >"$TMP/env.back"
t  "now: the data key is in the snapshot (md5)"  test "$(grep '^SECRET_KEY=' "$TMP/env.back" | md5sum)" = "$(grep '^SECRET_KEY=' "$BI/.env" | md5sum)"
: >"$TMP/env.back"
t  "now: format 2, four archives in the manifest" grep -qx 'files=db.sql.gz.age data.tar.gz.age instance.tar.gz.age tree.tar.gz.age' "$BD/$S/manifest"
age -d -i "$TMP/key.txt" "$BD/$S/tree.tar.gz.age" | tar -tzf - >"$TMP/tree.list"
t  "tree: intake, outbox, ai keys, knowledge"    bash -c "for f in intake/r.pdf outbox/o.pdf ai-state/keys/k.key knowledge/n.md; do grep -qx \"./\$f\" '$TMP/tree.list' || exit 1; done"
t  "tree: a directory no list names is in (E20)" grep -qx './newdir/z' "$TMP/tree.list"
t  "tree: excludes are anchored (intake/erp is in)" grep -qx './intake/erp/n.txt' "$TMP/tree.list"
tn "tree: no ERP clone"                          grep -q '^\./erp/' "$TMP/tree.list"
tn "tree: no cache, status or derived export"    grep -qE '^\./(hf-cache|status|kb-export)/.' "$TMP/tree.list"
tn "tree: no copied bot code (it comes from the checkout)" grep -qE '^./bot/app/.' "$TMP/tree.list"
tn "tree: no instance file (they are in the instance archive)" grep -qxE '\./(\.env|instance\.yml|\.sovereign-erp|backup\.conf)' "$TMP/tree.list"
if [ "$(id -u)" -ne 0 ]; then
  sleep 1; chmod 000 "$BI/outbox/o.pdf"
  bk backup now "$BI"
  t  "tree: an unreadable file stops the run, by name" bash -c "test $brc != 0 && grep -q 'outbox/o.pdf' '$TMP/bk.out' && grep -q 'NO snapshot this run' '$TMP/bk.out'"
  chmod 644 "$BI/outbox/o.pdf"
fi

bk backup verify "$BI" --key-file "$TMP/key.txt"
t  "verify: with the key"                        bash -c "test $brc = 0 && grep -q 'contents: complete dump' '$TMP/bk.out'"
t  "verify: ... opens the instance tree too"     grep -q 'instance tree with 6 files' "$TMP/bk.out"
t  "verify: ... and records the key probe"       grep -q "^$S [0-9]* local\$" "$BD/.verified"
t  "verify: the record is 600"                   test "$(stat -c %a "$BD/.verified")" = 600
bk backup verify "$BI"
t  "verify: without a key, says contents NOT checked" bash -c "test $brc = 0 && grep -q 'contents NOT checked' '$TMP/bk.out'"
t  "verify: ... and records no key probe"        test "$(wc -l <"$BD/.verified")" = 1
bk backup verify "$BI" --key-file "$TMP/key-wrong.txt"
t  "verify: wrong key, exit != 0"                test "$brc" != 0
t  "verify: ... says wrong key in clear text"    grep -q 'wrong key: it belongs to age1' "$TMP/bk.out"
bk backup verify "$BI" --remote --key-file "$TMP/key.txt"
t  "verify: the off-site copy, with the key"     test "$brc" = 0
bk backup list "$BI"
t  "list: local snapshot intact"                 grep -q "$S .*intact" "$TMP/bk.out"
t  "list: off-site snapshot complete"            grep -q "$S  complete" "$TMP/bk.out"

# Snapshots are named by the second, and with fakes two runs fit into one: the
# second would be refused for that reason, not for the one under test.
sleep 1
FAKE_PG_FAIL=1 bk backup now "$BI"
t  "now: failing pg_dump, exit != 0"             test "$brc" != 0
t  "now: ... no snapshot counts"                 grep -q 'NO snapshot this run' "$TMP/bk.out"
t  "now: ... and nothing left behind"            test "$(ls "$BD")" = "$S"
sleep 1
bk backup now "$BI"

X=19990101T000000Z
cp -r "$BD/$S" "$BD/$X"
printf 'x' >>"$BD/$X/data.tar.gz.age"
bk backup verify "$BI" --snapshot "$X" --key-file "$TMP/key.txt"
t  "verify: damaged archive found by checksum"   bash -c "test $brc != 0 && grep -q 'checksum mismatch' '$TMP/bk.out'"
rm -f "$BD/$X/SHA256SUMS"
bk backup verify "$BI" --snapshot "$X"
t  "verify: no SHA256SUMS is no snapshot"        grep -q 'an interrupted run and not a snapshot' "$TMP/bk.out"

RT="$TMP/restored"
printf 'TARGET_DIR=%s\nERP_REPO_URL=%s\n' "$RT" "$TMP/erp-src" >"$TMP/ans-r"
cp -r "$BD/$S" "$BD/$X"; printf 'x' >>"$BD/$X/data.tar.gz.age"
bk restore --from "$BD" --snapshot "$X" --key-file "$TMP/key.txt" --answers "$TMP/ans-r"
t  "restore: damaged snapshot refused"           bash -c "test $brc != 0 && grep -q 'no restore from a damaged' '$TMP/bk.out'"
t  "restore: ... nothing written"                test ! -e "$RT"
rm -rf "${BD:?}/$X"
bk restore --from "$BD" --key-file "$TMP/key-wrong.txt" --answers "$TMP/ans-r"
t  "restore: wrong key, exit != 0, in clear text" bash -c "test $brc != 0 && grep -q 'wrong key' '$TMP/bk.out'"
t  "restore: ... nothing written"                test ! -e "$RT"
bk restore --from "$BD" --answers "$TMP/ans-r"
t  "restore: no key and no terminal stops"       grep -q 'restore needs the private key' "$TMP/bk.out"
MID="$TMP/mid-other" FAKE_EGRESS=open bk restore --from fake:bk --key-file "$TMP/key.txt" --answers "$TMP/ans-r"
t  "restore: foreign machine, egress open, stops" bash -c "test $brc != 0 && grep -q 'egress lock NOT set' '$TMP/bk.out'"
t  "restore: ... from the off-site copy, checked first" grep -q 'checksums match' "$TMP/bk.out"
t  "restore: ... before writing anything"        test ! -e "$RT"
MID="$TMP/mid-other" FAKE_EGRESS=timeout bk restore --from fake:bk --key-file "$TMP/key.txt" --answers "$TMP/ans-r"
t  "restore: egress probe inconclusive stops too" bash -c "test $brc != 0 && grep -q 'egress lock NOT measured' '$TMP/bk.out' && test ! -e '$RT'"
mkdir -p "$RT"; touch "$RT/keep"
bk restore --from "$BD" --key-file "$TMP/key.txt" --answers "$TMP/ans-r"
t  "restore: non-empty target refused"           bash -c "test $brc != 0 && grep -q 'is not empty' '$TMP/bk.out' && test \"\$(ls -A '$RT')\" = keep"
t  "restore: no key material left in shm"        test -z "$(ls -A "$TMP/shm")"
FAKE_EGRESS=locked PATH="$FB:$PATH" egress_probe >"$TMP/probe.out"
t  "egress probe: refused reads as locked"       grep -qx locked "$TMP/probe.out"
FAKE_EGRESS=open PATH="$FB:$PATH" egress_probe >"$TMP/probe.out"
t  "egress probe: a reached server reads as open" grep -qx open "$TMP/probe.out"

# ── restore of the instance tree (format 2) and of a format 1 snapshot ───────
backup_conf
rtree() {  # rtree SNAPDIR TARGET — _restore_tree into TARGET; output in $TMP/rt.out
  ( erp_conf; backup_conf; E_TARGET="$2"; _erp_paths; B_KEY="$TMP/key.txt"
    _restore_tree "$1" ) >"$TMP/rt.out" 2>&1
}
RTT="$TMP/rtree"; mkdir -p "$RTT"; printf 'WRITTEN-BY-RESTORE\n' >"$RTT/.env"
rtree "$BD/$S" "$RTT"
t  "restore tree: intake, outbox, ai key, knowledge back (md5)" bash -c "for f in intake/r.pdf intake/erp/n.txt outbox/o.pdf ai-state/keys/k.key knowledge/n.md newdir/z; do cmp -s '$BI'/\$f '$RTT'/\$f || exit 1; done"
t  "restore tree: the key file keeps mode 600"   test "$(stat -c %a "$RTT/ai-state/keys/k.key")" = 600
t  "restore tree: bind sources 750, as new sets them" bash -c "for d in intake outbox ai-state ai-state/keys knowledge status hf-cache; do test \"\$(stat -c %a '$RTT'/\$d)\" = 750 || exit 1; done"
t  "restore tree: the .env the restore wrote stays" grep -qx WRITTEN-BY-RESTORE "$RTT/.env"
# An archive that does carry a .env must still not overwrite it: the excludes
# hold on extraction, not only on creation.
EV="$TMP/evil"; mkdir -p "$EV/src" "$EV/snap"; printf 'EVIL\n' >"$EV/src/.env"; mkdir -p "$EV/src/erp"; printf 'x\n' >"$EV/src/erp/planted"
tar -C "$EV/src" -czf - . | age -r "$PUB" -o "$EV/snap/tree.tar.gz.age"
printf 'format=2\n' >"$EV/snap/manifest"
rtree "$EV/snap" "$RTT"
t  "restore tree: a .env inside the archive is refused" grep -qx WRITTEN-BY-RESTORE "$RTT/.env"
t  "restore tree: ... and so is an erp/ inside it" test ! -e "$RTT/erp/planted"
F1="$TMP/f1/$S"; mkdir -p "$TMP/f1"; cp -r "$BD/$S" "$F1"; rm -f "$F1/tree.tar.gz.age"
sed -i 's/^format=2$/format=1/; s/^files=.*/files=db.sql.gz.age data.tar.gz.age instance.tar.gz.age/' "$F1/manifest"
(cd "$F1" && sha256sum db.sql.gz.age data.tar.gz.age instance.tar.gz.age manifest >SHA256SUMS)
t  "format 1: a BACKUP-1 snapshot still checks as intact" snap_intact "$F1"
mkdir -p "$TMP/rt1"; rtree "$F1" "$TMP/rt1"
t  "format 1: restore says the tree is not in it" grep -q 'holds no instance tree' "$TMP/rt.out"

# ── restore in tree mode: an instance from the extract (F34) ─────────────────
# A whole run through the fakes: copy of the tree, .env, data, database loaded,
# the tree's arming script, stack, health, verify. The fake arming script and
# the fake docker write one log, so the ORDER is measured: load, disarm, start.
treefix "$TMP/tree-r"; mkdir -p "$TMP/tree-r/deploy"
cat >"$TMP/tree-r/deploy/zz-arm.sh" <<'EOF'
#!/usr/bin/env bash
# fake arming script of the ERP: logs its arguments and the database container
echo "arm $* db=${ZZ_DB_CONTAINER:-}" >>"$FAKE_LOG"
[ "${1:-}" != --status ] || echo '  mail       unarmed'
EOF
treefix "$TMP/tree-noarm"
resnap() {  # resnap SRC DST TAG SOURCE — a copy of snapshot SRC whose instance archive says ERP TAG, source SOURCE
  local w="$TMP/resnap"; rm -rf "$2" "$w"; mkdir -p "$(dirname "$2")" "$w"; cp -r "$1" "$2"
  age -d -i "$TMP/key.txt" "$2/instance.tar.gz.age" | tar -xzf - -C "$w"
  sed -i "s/^erp_tag=.*/erp_tag=$3/" "$w/origin"
  sed -i "s/^  tag: .*/  tag: $3/; s/^  source: .*/  source: $4/" "$w/instance.yml"
  [ -z "${RS_NET:-}" ] || sed -i 's/^  site_host: .*/  site_host: example.com/; s/^  mesh_host:.*/  mesh_host: mesh-test/; s/^  public_cert: .*/  public_cert: yes/' "$w/instance.yml"
  tar -czf - -C "$w" . | age -r "$PUB" -o "$2/instance.tar.gz.age"
  # shellcheck disable=SC2046  # the manifest's file list, word by word
  (cd "$2" && sha256sum $(sed -n 's/^files=//p' manifest) manifest >SHA256SUMS)
  rm -rf "$w"
}
trs() {  # trs TREE FROM SNAPSHOT — restore in tree mode with the fakes; $TMP/bk.out, $brc
  : >"$TMP/fake.log"; rm -f "$TMP/pg-loaded.sql"
  SOVEREIGN_ERP_SOURCE=tree SOVEREIGN_ERP_TREE="$1" \
    bk restore --from "$2" --snapshot "$3" --key-file "$TMP/key.txt" --answers "$TMP/ans-rt"
}
resnap "$BD/$S" "$TMP/snap-old/$S" v0.0.9-other tree
resnap "$BD/$S" "$TMP/snap-tree/$S" "$ERP_TAG" tree
t  "tree restore: the forged snapshot (old) checks as intact" snap_intact "$TMP/snap-old/$S"
t  "tree restore: the forged snapshot (same) checks as intact" snap_intact "$TMP/snap-tree/$S"
RTR="$TMP/restored-tree"; printf 'TARGET_DIR=%s\n' "$RTR" >"$TMP/ans-rt"   # no ERP_REPO_URL: not asked in tree mode
trs "$TMP/tree-r" "$TMP/snap-old" "$S"
t  "tree restore: another version stops, naming both" bash -c "test $brc != 0 && grep -q 'taken at version v0.0.9-other, this checkout carries $ERP_TAG' '$TMP/bk.out'"
t  "tree restore: ... says how to find that version" grep -qF "Extract v0.0.9-other" "$TMP/bk.out"
t  "tree restore: ... nothing written, no key left" bash -c "test ! -e '$RTR' && test -z \"\$(ls -A '$TMP/shm')\""
trs "$TMP/tree-noarm" "$TMP/snap-tree" "$S"
t  "tree restore: no arming script in the tree stops" bash -c "test $brc != 0 && grep -q 'has no zz-arm.sh' '$TMP/bk.out' && grep -q 'backend is NOT started' '$TMP/bk.out'"
tn "tree restore: ... before the stack is built"    grep -q '^up -d --build' "$TMP/fake.log"
rm -rf "$RTR"
trs "$TMP/tree-r" "$TMP/snap-tree" "$S"
t  "tree restore: runs to the end without a repository URL" bash -c "test $brc = 0 && grep -q 'restored from $S, unarmed' '$TMP/bk.out'"
t  "tree restore: the ERP is a copy of this checkout's tree" bash -c "test \"\$(cat '$RTR/erp/$ERP_TREE_MARK')\" = '$ERP_TAG' && test ! -e '$RTR/erp/.git' && test -f '$RTR/erp/deploy/zz-arm.sh'"
t  "tree restore: instance.yml says source tree"    grep -q '^  source: tree$' "$RTR/instance.yml"
t  "tree restore: data key and db password from the snapshot (md5)" \
  bash -c "test \"\$(grep -E '^(SECRET_KEY|POSTGRES_PASSWORD)=' '$BI/.env' | md5sum)\" = \"\$(grep -E '^(SECRET_KEY|POSTGRES_PASSWORD)=' '$RTR/.env' | md5sum)\" && test \"\$(grep -cE '^(SECRET_KEY|POSTGRES_PASSWORD)=.' '$RTR/.env')\" = 2"
t  "tree restore: the data directory is back (md5)" cmp -s "$TMP/app/data/logos/a.png" "$RTR/erp/data/logos/a.png"
t  "tree restore: the instance tree is back (md5)"  cmp -s "$BI/ai-state/keys/k.key" "$RTR/ai-state/keys/k.key"
t  "tree restore: the dump was loaded whole"        bash -c "age -d -i '$TMP/key.txt' '$BD/$S/db.sql.gz.age' | gunzip | cmp -s - '$TMP/pg-loaded.sql'"
t  "tree restore: the tree's arming script, this stack's database" grep -qx 'arm --disarm all db=fakecid' "$TMP/fake.log"
t  "tree restore: order is load, disarm, then the stack" \
  awk '/^pg load$/ && !l {l=NR} /^arm --disarm all/ && !a {a=NR} /^up -d --build$/ && !u {u=NR} END {exit !(l && a && u && l < a && a < u)}' "$TMP/fake.log"
rm -rf "$RTR"
trs "$TMP/tree-r" "$BD" "$S"
t  "tree restore: a cloning instance's snapshot of the same version restores" bash -c "test $brc = 0 && grep -q 'from an instance that cloned the ERP at that tag' '$TMP/bk.out'"
rm -rf "$RTR"
# F117: the answers that shape the .env come back from the snapshot too.
rm -rf "$RTR"; RS_NET=1 resnap "$BD/$S" "$TMP/snap-net/$S" "$ERP_TAG" tree
trs "$TMP/tree-r" "$TMP/snap-net" "$S"
t  "restore: the mesh address comes back"          bash -c "test $brc = 0 && grep -q '^ZZ_EXTERNAL_SITE_ADDRESS=.*https://mesh-test:9443' '$RTR/.env' && grep -q '^  mesh_host: mesh-test$' '$RTR/instance.yml'"
t  "restore: the public certificate comes back"    bash -c "grep -qx 'ZZ_TLS_DIRECTIVE=' '$RTR/.env' && grep -qx 'ZZ_EXTERNAL_HOSTNAME=example.com' '$RTR/.env' && grep -q '^  public_cert: yes$' '$RTR/instance.yml'"
rm -rf "$RTR"
MID="$TMP/mid-other" trs "$TMP/tree-r" "$TMP/snap-net" "$S"
t  "restore: on another machine it starts on its own certificate, and says so" bash -c "test $brc = 0 && grep -qx 'ZZ_TLS_DIRECTIVE=tls internal' '$RTR/.env' && grep -q 'takes over for good: point the name' '$TMP/bk.out'"
rm -rf "$RTR"
SOVEREIGN_ERP_SOURCE=clone bk restore --from "$TMP/snap-tree" --snapshot "$S" --key-file "$TMP/key.txt" --answers "$TMP/ans-rt"
t  "clone restore: still asks for the repository URL" bash -c "test $brc != 0 && grep -q 'ERP_REPO_URL' '$TMP/bk.out' && test ! -e '$RTR'"

# ── retention ────────────────────────────────────────────────────────────────
lsn() { find "$1" -mindepth 1 -maxdepth 1 -not -name '.*' -printf '%f\n' | LC_ALL=C sort; }  # names, no dotfiles
t  "retain: keeps the newest N, never the verified, never a label" \
  test "$(printf '%s\n' 20260101T000000Z 20260102T000000Z-premigration 20260103T000000Z 20260104T000000Z 20260105T000000Z \
         | _retain_pick 2 20260101T000000Z | tr '\n' ' ')" = "20260103T000000Z "
t  "retain: nothing to delete within N"         test -z "$(printf '%s\n' 20260101T000000Z 20260102T000000Z | _retain_pick 7 '')"
RB="$TMP/retain"; mkdir -p "$RB"
for i in 01 02 03 04 05 06 07 08 09 10; do mkdir -p "$RB/202601${i}T000000Z"; : >"$RB/202601${i}T000000Z/SHA256SUMS"; done
mkdir -p "$RB/20260102T000000Z-premigration" "$RB/20260111T000000Z" "$RB/20260112T000000Z.partial"
: >"$RB/20260102T000000Z-premigration/SHA256SUMS"
printf '20260103T000000Z 1 local\n' >"$RB/.verified"
B_DIR="$RB" B_KEEP_LOCAL=3 _retain_local >"$TMP/ret.out" 2>&1
t  "retain local: newest 3, the verified, the labelled stay" \
  test "$(lsn "$RB" | tr '\n' ' ')" = "20260102T000000Z-premigration 20260103T000000Z 20260108T000000Z 20260109T000000Z 20260110T000000Z 20260111T000000Z "
t  "retain local: ... 6 removed, the interrupted run too" grep -q 'removed 6$' "$TMP/ret.out"
t  "retain local: a damaged one is left for a person" test -d "$RB/20260111T000000Z"
RR="$TMP/rc/ret"
for i in 01 02 03 04 05; do mkdir -p "$RR/202601${i}T000000Z"; : >"$RR/202601${i}T000000Z/x.age"; : >"$RR/202601${i}T000000Z/SHA256SUMS"; done
mkdir -p "$RR/20260101T060000Z-keepme" "$RR/20260102T120000Z" "$RR/20260106T000000Z"
: >"$RR/20260101T060000Z-keepme/SHA256SUMS"; : >"$RR/20260102T120000Z/x.age"; : >"$RR/20260106T000000Z/x.age"
PATH="$FB:$PATH" FAKE_RC="$TMP/rc" B_DIR="$RB" B_REMOTE=fake:ret B_KEEP_OFFSITE=2 _retain_offsite >"$TMP/ret.out" 2>&1
t  "retain off-site: newest 2, the verified, the labelled stay; an old interrupted copy goes" \
  test "$(lsn "$RR" | tr '\n' ' ')" = "20260101T060000Z-keepme 20260103T000000Z 20260104T000000Z 20260105T000000Z 20260106T000000Z "

# ── backup run: snapshot, retention, status ─────────────────────────────────
SJ="$BI/status/backup-status.json"
sleep 1
bk backup run "$BI"
t  "run: complete, exit 0"                       test "$brc" = 0
t  "run: status file written, 640"               test "$(stat -c %a "$SJ")" = 640
t  "run: status schema 1, outcome ok"            grep -q '^{"schema":1,"ran_at":[0-9]*,"outcome":"ok","warnings":0,' "$SJ"
t  "run: all four chains present, encrypted"     test "$(grep -o '"present":true,"at":[0-9]*,"bytes":[0-9]*,"encrypted":true' "$SJ" | wc -l)" = 4
t  "run: the key probe date is in it"            grep -q '"key_verified_at":[0-9]' "$SJ"
tn "run: status names no path and no location"  grep -qF -e "$BD" -e "$TMP" -e 'fake:' -e "$S" "$SJ"
if command -v python3 >/dev/null 2>&1; then
  t "run: status is valid JSON"                  python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$SJ"
else
  nok "run: status is valid JSON (python3 missing: NOT measured)"
fi
printf 'BACKUP_KEEP_LOCAL=2\nBACKUP_KEEP_OFFSITE=2\n' >>"$BI/backup.conf"
sleep 1; bk backup run "$BI"; sleep 1; bk backup run "$BI"
t  "run: retention keeps 2 here plus the verified one" \
  test "$(lsn "$BD" | grep -cE "$SNAP_PLAIN_RE")" = 3
t  "run: ... the verified one is still here"     test -f "$BD/$S/SHA256SUMS"
t  "run: ... and off-site the same"              test "$(lsn "$TMP/rc/bk" | grep -cE "$SNAP_PLAIN_RE")" = 3
# Keep lowered to 1 for this run, so a rotation WOULD remove something: at 2
# there is nothing to rotate, and the test could not fail (mutation M10).
n0="$(lsn "$BD" | wc -l)"; sed -i 's/^BACKUP_KEEP_LOCAL=2$/BACKUP_KEEP_LOCAL=1/' "$BI/backup.conf"; sleep 1
FAKE_PG_FAIL=1 bk backup run "$BI"
t  "run: failing dump, exit 1"                   test "$brc" = 1
t  "run: status says failed"                     grep -q '"outcome":"failed"' "$SJ"
t  "run: ... still shows the last good copy"     test "$(grep -o '"present":true' "$SJ" | wc -l)" = 4
t  "run: a failed run rotates nothing"           test "$(lsn "$BD" | wc -l)" = "$n0"
sed -i 's/^BACKUP_KEEP_LOCAL=1$/BACKUP_KEEP_LOCAL=2/' "$BI/backup.conf"
sleep 1; FAKE_RC_FAIL=copy bk backup run "$BI"
t  "run: off-site copy failing, exit 3 (partial)" test "$brc" = 3
t  "run: status says partial"                    grep -q '"outcome":"partial","warnings":1,' "$SJ"
t  "run: ... and off-site copy failed"           grep -q '"copy":"failed"' "$SJ"
exec 9>>"$BD/.lock"; flock 9
bk backup run "$BI"
t  "run: a second run at the same time is refused" bash -c "test $brc != 0 && grep -q 'another backup run of this instance is active' '$TMP/bk.out'"
exec 9>&-
t  "run: ... and does not touch the status"      grep -q '"outcome":"partial"' "$SJ"

# ── the timer: install script and `backup status` ────────────────────────────
TI_NAME=testinst   # the instance name of $BI; kept out of literal unit names (the gate reads a literal unit name as a mail address)
ti() {  # ti ARGS... — timer-install.sh with fakes; output in $TMP/ti.out, status in $tirc
  env PATH="$FB:$PATH" FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" FAKE_RC="$TMP/rc" \
    SOVEREIGN_TIMER_STAMPS="$TMP/stamps" LOCALTIME_LINK="$TMP/no-link" bash "$ROOT/services/backup/timer-install.sh" "$@" >"$TMP/ti.out" 2>&1
  tirc=$?
}
ingrp=0; id -nG | tr ' ' '\n' | grep -qx docker || ingrp=1
bk backup status "$BI"
t  "status: before the timer is installed, red"  bash -c "test $brc != 0 && grep -q 'is not installed in' '$TMP/bk.out' && grep -q 'not enabled' '$TMP/bk.out'"
ti "$BI"
t  "timer: installed, every assertion holds (bar docker group)" test "$tirc" = "$ingrp"
t  "timer: units are the repository's, verbatim" bash -c "cmp '$ROOT/services/backup/sovereign-backup@.service' '$TMP/units/sovereign-backup@.service' && cmp '$ROOT/services/backup/sovereign-backup@.timer' '$TMP/units/sovereign-backup@.timer'"
t  "timer: drop-in with user and directories"    grep -qx "Environment=SOVEREIGN_CHECKOUT=$ROOT SOVEREIGN_INSTANCE=$BI" "$TMP/units/${BACKUP_UNIT}@${TI_NAME}.service.d/50-instance.conf"
t  "timer: schedule from backup.conf (default 00:00)" grep -qx 'OnCalendar=\*-\*-\* 00:00:00' "$TMP/units/${BACKUP_UNIT}@${TI_NAME}.timer.d/50-schedule.conf"
t  "timer: says each end state"                  bash -c "grep -q 'ok    timer enabled' '$TMP/ti.out' && grep -q 'ok    Persistent' '$TMP/ti.out' && grep -q 'ok    schedule: daily at 00:00' '$TMP/ti.out'"
ti "$BI"
t  "timer: a second run changes nothing"         test "$(grep -c '^\[sovereign\] unchanged:' "$TMP/ti.out")" = 4
t  "timer: the zone backup init wrote is the site's (F4)" grep -q "ok    time zone Europe/Zurich is the site's" "$TMP/ti.out"
# the zone tests below are about a backup.conf without SITE_TIMEZONE (older files)
sed -i '/^SITE_TIMEZONE=/d' "$BI/backup.conf"; ti "$BI"
t  "timer: names the machine's zone as the site's" grep -q 'ok    time zone Europe/Zurich, taken as the site' "$TMP/ti.out"
t  "timer: ... and says how to confirm it, not that it is confirmed (F41)" \
  bash -c "grep -q 'set SITE_TIMEZONE=Europe/Zurich in backup.conf to confirm' '$TMP/ti.out' && ! grep -q 'confirms it' '$TMP/ti.out'"
FAKE_TZ=Etc/UTC ti "$BI"
t  "timer: a UTC machine is one assertion that does not hold" test "$tirc" = "$((ingrp + 1))"
t  "timer: ... and says the zone is not the site's" grep -q "FAIL  time zone not set to the site's: the machine runs Etc/UTC" "$TMP/ti.out"
cp "$BI/backup.conf" "$TMP/bconf-tz.keep"
printf 'SITE_TIMEZONE=UTC\n' >>"$BI/backup.conf"
FAKE_TZ=Etc/UTC ti "$BI"
t  "timer: UTC holds when backup.conf says SITE_TIMEZONE=UTC" test "$tirc" = "$ingrp"
cp "$TMP/bconf-tz.keep" "$BI/backup.conf"; printf 'SITE_TIMEZONE=Europe/Zurich\n' >>"$BI/backup.conf"
FAKE_TZ=Africa/Johannesburg ti "$BI"
t  "timer: a zone other than the site's does not hold" bash -c "test $tirc = $((ingrp + 1)) && grep -q 'backup.conf says Europe/Zurich' '$TMP/ti.out'"
ti "$BI"
t  "timer: the site's zone, confirmed, holds"     bash -c "test $tirc = $ingrp && grep -q \"ok    time zone Europe/Zurich is the site's\" '$TMP/ti.out'"
FAKE_TZ='' ti "$BI"
t  "timer: no zone measured does not hold"        bash -c "test $tirc = $((ingrp + 1)) && grep -q 'time zone NOT measured' '$TMP/ti.out'"
cp "$TMP/bconf-tz.keep" "$BI/backup.conf"; ti "$BI"
sleep 1; bk backup run "$BI"
bk backup status "$BI"
t  "status red: only manual runs, the timer never started one" bash -c "test $brc -ge 1 && grep -q 'the timer has never started a run' '$TMP/bk.out'"
t  "run: a run by hand says so in the status"    grep -q '"started_by":"manual","timer_ran_at":null,' "$SJ"
# F7 (FIX-1): what a freshly installed Persistent timer leaves WITHOUT any run:
# systemd's LastTriggerUSec and its stamp file. Before FIX-1 these two plus a
# run by hand made 0 findings. Neither may count.
touch "$TMP/sysd/${BACKUP_UNIT}@${TI_NAME}.timer.triggered"
mkdir -p "$TMP/stamps"; touch "$TMP/stamps/stamp-${BACKUP_UNIT}@${TI_NAME}.timer"
sleep 1; bk backup run "$BI"
bk backup status "$BI"
t  "status red (F7): fresh timer's stamp + a run by hand is exactly one finding" \
  bash -c "test $brc = 1 && grep -q 'FINDING      the timer has never started a run' '$TMP/bk.out'"
sleep 1; TRIGGER_UNIT="${BACKUP_UNIT}@other.timer" bk backup run "$BI"
t  "run: another instance's timer counts as by hand" grep -q '"started_by":"manual","timer_ran_at":null,' "$SJ"
sleep 1; TRIGGER_UNIT="${BACKUP_UNIT}@${TI_NAME}.timer" bk backup run "$BI"
t  "run: started by its own timer, says so"      grep -q '"started_by":"timer","timer_ran_at":[0-9][0-9]*,' "$SJ"
bk backup status "$BI"
t  "status: timer, run, snapshots, key probe: 0 findings" test "$brc" = 0
t  "status: ... and says so"                     grep -q '0 findings' "$TMP/bk.out"
TRA="$(sed -n 's/.*"timer_ran_at":\([0-9]*\).*/\1/p' "$SJ")"
sleep 1; bk backup run "$BI"
t  "run: a later run by hand keeps the timer's time" grep -q "\"started_by\":\"manual\",\"timer_ran_at\":$TRA," "$SJ"
bk backup status "$BI"
t  "status: ... still 0 findings, and says the latest was by hand" \
  bash -c "test $brc = 0 && grep -q 'the latest run was by hand' '$TMP/bk.out'"
st() { bk backup status "$BI"; test "$brc" -ge 1 && grep -q "$1" "$TMP/bk.out"; }
cp "$SJ" "$TMP/sj-tra.keep"
sed -i "s/\"timer_ran_at\":[0-9]*/\"timer_ran_at\":$(( $(date +%s) - 49 * 3600 ))/" "$SJ"
t  "status red: runs by hand fresh, the timer's last run older than 48 h" \
  st 'the timer last started a run .*older than 48 h'
sed 's/"started_by":"[a-z]*","timer_ran_at":[0-9]*,//' "$TMP/sj-tra.keep" >"$SJ"
t  "status red: a status file from before FIX-1 does not say who ran it" st 'written by an older version of this installer'
cp "$TMP/sj-tra.keep" "$SJ"
ti "$BI" --disable
t  "status red: timer disabled"                  st 'not enabled: nothing runs after the next restart'
t  "status: a stopped timer's last run still comes from the status file" bash -c "grep -q 'ok           the timer last started a run' '$TMP/bk.out' && ! grep -q 'never started a run' '$TMP/bk.out'"
ti "$BI"
printf '# local edit\n' >>"$TMP/units/sovereign-backup@.service"
t  "status red: installed unit differs from the repository" st 'differs from this repository'
ti "$BI"
sed -i 's/^BACKUP_TIME=.*//' "$BI/backup.conf"; printf 'BACKUP_TIME=03:15\n' >>"$BI/backup.conf"
t  "status red: backup.conf time and timer disagree" st "backup.conf says 03:15"
ti "$BI"
t  "timer: picks up the new time"                grep -qx 'OnCalendar=\*-\*-\* 03:15:00' "$TMP/units/${BACKUP_UNIT}@${TI_NAME}.timer.d/50-schedule.conf"
cp "$SJ" "$TMP/sj.keep"
sed -i "s/\"ran_at\":[0-9]*/\"ran_at\":$(( $(date +%s) - 49 * 3600 ))/" "$SJ"
t  "status red: last run older than 48 h"        st 'older than 48 h'
sed -i 's/"outcome":"ok"/"outcome":"failed"/' "$TMP/sj.keep"; cp "$TMP/sj.keep" "$SJ"
t  "status red: last run failed"                 st 'last run failed'
sleep 1; bk backup run "$BI"
mv "$BD/.verified" "$TMP/verified.keep"
t  "status red: key probe never ran"             st 'key probe never ran'
mv "$TMP/verified.keep" "$BD/.verified"
NEW="$(lsn "$BD" | grep -E "$SNAP_PLAIN_RE" | tail -n1)"; mv "$TMP/rc/bk/$NEW" "$TMP/offsite.keep"
t  "status red: off-site copy of the newest missing" st "off-site copy of $NEW missing"
mv "$TMP/offsite.keep" "$TMP/rc/bk/$NEW"
cp "$BI/backup.conf" "$TMP/bconf.keep"; sed -i 's/^BACKUP_TARGET=.*/BACKUP_TARGET=none/' "$BI/backup.conf"
t  "status red: no off-site target"              st 'no off-site target'
cp "$TMP/bconf.keep" "$BI/backup.conf"
FAKE_SYSD_DOWN=1 bk backup status "$BI"
t  "status: no systemd to ask is NOT measured, and counts" bash -c "test $brc != 0 && grep -q 'NOT measured timer' '$TMP/bk.out'"
bk backup status "$BI"
t  "status: everything put back, 0 findings again" test "$brc" = 0

# ── filing: documents into the companies' accounting folders ─────────────────
# The ERP's script is played by one that records what it was given; the real one
# has its own tests in the ERP. What is tested here is who may be written to.
FILING_UNIT_NAME=sovereign-filing; FLC="$BI/filing.conf"; FT="$TMP/tenants.tsv"; export FAKE_TENANTS="$FT"
fi_() { printf 'FILING_TARGET=%s\n' "${1:-drive}" >"$TMP/ans-fi"; bk filing init "$BI" --answers "$TMP/ans-fi"; }
fti() {  # fti ARGS... — the filing timer's install script with fakes
  env PATH="$FB:$PATH" FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" FAKE_RC="$TMP/rc" \
    bash "$ROOT/services/filing/timer-install.sh" "$@" >"$TMP/ti.out" 2>&1
  tirc=$?
}
printf 'First Co\t\nSecond Co\t\n' >"$FT"
bk filing status "$BI"
t  "filing status: no folder named anywhere is 'not in use', 0 findings" bash -c "test $brc = 0 && grep -q 'filing is not in use' '$TMP/bk.out'"
fi_
t  "filing init: an ERP copy without the script stops" bash -c "test $brc != 0 && grep -q 'brings no filing script' '$TMP/bk.out'"
mkdir -p "$BI/erp/deploy"
cat >"$BI/erp/deploy/zz-accounting-filing.sh" <<'EOS'
printf 'outbox=%s\n%s\n' "$ZZ_OUTBOX_DIR" "$ZZ_FILING_ALLOWED_FOLDERS" >>"$FAKE_FILED"
EOS
fi_
t  "filing init: no company names a folder: stops, says where to" bash -c "test $brc != 0 && grep -q \"HUMAN in the ERP: Settings, Company, 'Accounting folder'\" '$TMP/bk.out' && test ! -e '$FLC'"
printf 'First Co\tfake:\n' >"$FT"; fi_
t  "filing init: a whole storage is no folder"   bash -c "test $brc != 0 && grep -q 'is a whole storage' '$TMP/bk.out' && test ! -e '$FLC'"
printf 'First Co\tfake:Books/First Co\nSecond Co\t\nThird Co\t%s\nFourth Co\tfake:Books/First Co/\n' "$TMP/books" >"$FT"; fi_
t  "filing init: a folder that is not there is not made, nothing written" \
  bash -c "test $brc != 0 && grep -q 'fake:Books/First Co cannot be opened: .*not found' '$TMP/bk.out' && test ! -e '$TMP/rc/Books' && test ! -e '$FLC'"
bk filing status "$BI"
t  "filing status red: folders named, never connected" bash -c "test $brc -ge 2 && grep -q 'not set up: ./install.sh filing init' '$TMP/bk.out' && grep -q 'First Co: .*not connected here' '$TMP/bk.out'"
mkdir -p "$TMP/rc/Books/First Co"; fi_
t  "filing init: a local folder that is not there stops" bash -c "test $brc != 0 && grep -q '$TMP/books does not exist on this machine' '$TMP/bk.out'"
mkdir -p "$TMP/books"; fi_
t  "filing init: two storages, done"             test "$brc" = 0
t  "filing init: each folder once, with its machine and disk" \
  bash -c "test \$(grep -c '^FILING_FOLDER=' '$FLC') = 2 && grep -qx 'FILING_FOLDER=fake:Books/First Co' '$FLC' && grep -qx 'FILING_MOUNT=$(stat -c %m "$TMP/books")' '$FLC' && grep -qE '^FILING_MACHINE=[0-9a-f]{64}\$' '$FLC'"
t  "filing init: the probe left nothing behind"  bash -c "test -z \"\$(ls -A '$TMP/rc/Books/First Co' '$TMP/books' | grep sovereign)\""
t  "filing init: says that nothing is filed yet, with root's command" grep -q "HUMAN sudo .*services/filing/timer-install.sh $BI" "$TMP/bk.out"
cp "$FLC" "$TMP/flc.keep"
printf 'First Co\tnewone:Books\n' >"$FT"; fi_ local
t  "filing init: a storage needs a kind that is one" bash -c "test $brc != 0 && grep -q \"'local' is no kind of storage\" '$TMP/bk.out'"
fi_ drive
t  "filing init: an unknown storage leads its consent, which needs a terminal" bash -c "test $brc != 0 && grep -q \"storage 'newone' is not connected\" '$TMP/bk.out' && grep -q 'consent needs a terminal' '$TMP/bk.out'"
t  "filing init: a failed one leaves the old list" cmp -s "$FLC" "$TMP/flc.keep"
printf 'First Co\tfake:Books/First Co\nThird Co\t%s\n' "$TMP/books" >"$FT"

export FAKE_FILED="$TMP/filed"; : >"$FAKE_FILED"
bk filing run "$BI"
t  "filing run: no document waiting: silent, nothing started" bash -c "test $brc = 0 && test ! -s '$TMP/bk.out' && test ! -s '$FAKE_FILED'"
mkdir -p "$BI/outbox/jobs"; echo '{}' >"$BI/outbox/jobs/7.json"
bk filing run "$BI"
t  "filing run: the ERP's script gets the outbox and exactly the folders" \
  bash -c "test $brc = 0 && printf 'outbox=%s\n%s\n%s\n' '$BI/outbox' 'fake:Books/First Co' '$TMP/books' | cmp -s - '$FAKE_FILED'"
: >"$FAKE_FILED"; MID="$TMP/mid-other" bk filing run "$BI"
t  "filing run: another machine files nothing"   bash -c "test $brc != 0 && test ! -s '$FAKE_FILED' && grep -q 'written on another machine' '$TMP/bk.out'"
mv "$TMP/books" "$TMP/books.off"; bk filing run "$BI"
t  "filing run: a disk that is gone files nothing" bash -c "test $brc != 0 && test ! -s '$FAKE_FILED' && grep -q 'is not mounted' '$TMP/bk.out'"
mv "$TMP/books.off" "$TMP/books"
sed -i 's|^FILING_MOUNT=.*|FILING_MOUNT=/mnt/elsewhere|' "$FLC"; bk filing run "$BI"
t  "filing run: the folder on another disk than at init files nothing" bash -c "test $brc != 0 && test ! -s '$FAKE_FILED'"
cp "$TMP/flc.keep" "$FLC"
mv "$FLC" "$TMP/flc.off"; bk filing run "$BI"
t  "filing run: no list, nothing filed"          bash -c "test $brc != 0 && test ! -s '$FAKE_FILED'"
fti "$BI"
t  "filing timer: refused without a list"        bash -c "test $tirc != 0 && grep -q 'filing init' '$TMP/ti.out'"
mv "$TMP/flc.off" "$FLC"

fti "$BI"
t  "filing timer: installed, every assertion holds" test "$tirc" = 0
t  "filing timer: units are the repository's, verbatim" bash -c "cmp '$ROOT/services/filing/sovereign-filing@.service' '$TMP/units/sovereign-filing@.service' && cmp '$ROOT/services/filing/sovereign-filing@.timer' '$TMP/units/sovereign-filing@.timer'"
t  "filing timer: drop-in with user and directories" grep -qx "Environment=SOVEREIGN_CHECKOUT=$ROOT SOVEREIGN_INSTANCE=$BI" "$TMP/units/${FILING_UNIT_NAME}@${TI_NAME}.service.d/50-instance.conf"
fti "$BI"
t  "filing timer: a second run changes nothing"  test "$(grep -c '^\[sovereign\] unchanged:' "$TMP/ti.out")" = 3
bk filing status "$BI"
t  "filing status red: the timer has not started a run yet" bash -c "test $brc = 1 && grep -q 'FINDING      the timer has not started a run' '$TMP/bk.out'"
touch "$TMP/sysd/$FILING_UNIT_NAME@${TI_NAME}.timer.triggered"
bk filing status "$BI"
t  "filing status: 0 findings"                   bash -c "test $brc = 0 && grep -q '0 findings' '$TMP/bk.out'"
fst() { bk filing status "$BI"; test "$brc" -ge 1 && grep -q "$1" "$TMP/bk.out"; }
touch -d '4 hours ago' "$BI/outbox/jobs/7.json"
t  "filing status red: a document nobody picked up" fst '1 document(s) waiting for more than 3 hours'
rm "$BI/outbox/jobs/7.json"
export FAKE_FILINGS_FAILED=2
t  "filing status red: failed filings in the ERP" fst '2 failed filing(s) open in the ERP'
export FAKE_FILINGS_FAILED=0 FAKE_RESULT=exit-code
t  "filing status red: the last run failed"      fst 'last run: exit-code'
unset FAKE_RESULT; export FAKE_PG_FAIL=1
t  "filing status: a silent database is NOT measured, and counts" fst 'NOT measured the companies'
unset FAKE_PG_FAIL
printf 'First Co\tfake:Books/Renamed\nThird Co\t%s\n' "$TMP/books" >"$FT"
t  "filing status red: a folder changed in the ERP" fst 'fake:Books/Renamed is named in the ERP and not connected here'
printf 'First Co\tfake:Books/First Co\nThird Co\t%s\n' "$TMP/books" >"$FT"
mv "$TMP/rc/Books" "$TMP/rc/Books.off"
t  "filing status red: a folder that no longer opens" fst 'cannot be opened: fake:Books/First Co'
mv "$TMP/rc/Books.off" "$TMP/rc/Books"
bk filing status "$BI"
t  "filing status: everything put back, 0 findings again" test "$brc" = 0

# ── dyndns: a public name that follows the line ──────────────────────────────
DYU=sovereign-dyndns; DYURL="https://example.com/update/FAKESECRET1"
cat >"$FB/getent" <<'EOS'
#!/bin/sh
# fake getent: ahostsv4 answers what the test says the name points at
[ "$1" = ahostsv4 ] || exec /usr/bin/getent "$@"
[ -n "${FAKE_A-127.0.0.1}" ] || exit 2
for k in STREAM DGRAM RAW; do echo "${FAKE_A-127.0.0.1}  $k $2"; done
EOS
chmod +x "$FB/getent"
printf 'DYNDNS_HOST=example.com\n' >"$TMP/ans-dy"
dyi() {  # dyi URL ARGS... — dyndns init with the update address on stdin
  local u="$1"; shift
  printf '%s\n' "$u" | env PATH="$FB:$PATH" FAKE_RC="$TMP/rc" FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" \
    MACHINE_ID="$TMP/mid-here" SOVEREIGN_SHM="$TMP/shm" \
    "$ROOT/install.sh" dyndns init "$BI" --answers "$TMP/ans-dy" "$@" >"$TMP/bk.out" 2>&1
  brc=$?
}
dti() {  # dti ARGS... — its timer's install script with fakes
  env PATH="$FB:$PATH" FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" \
    bash "$ROOT/services/dyndns/timer-install.sh" "$@" >"$TMP/dti.out" 2>&1
  dtirc=$?
}
bk dyndns status "$BI"
t  "dyndns status: never set up is 'not in use', 0 findings" bash -c "test $brc = 0 && grep -q 'dyndns is not in use' '$TMP/bk.out'"
dti "$BI"
t  "dyndns timer: refused before init"           bash -c "test $dtirc != 0 && grep -q 'dyndns init' '$TMP/dti.out'"
dyi "http://example.com/update/FAKESECRET1"
t  "dyndns init: an address without https is refused, nothing stored" bash -c "test $brc != 0 && test ! -e '$BI/dyndns.url' && test ! -e '$BI/dyndns.conf'"
printf 'DYNDNS_HOST=127.0.0.1\n' >"$TMP/ans-dy"; dyi "$DYURL"
t  "dyndns init: an address is no public name"   bash -c "test $brc != 0 && grep -q 'is no public name' '$TMP/bk.out' && test ! -e '$BI/dyndns.url'"
printf 'DYNDNS_HOST=example.com\n' >"$TMP/ans-dy"
FAKE_DYN_CODE=404 FAKE_DYN_BODY='<html>' dyi "$DYURL"
t  "dyndns init: an address the DNS host does not know is not stored" bash -c "test $brc != 0 && grep -q '(404)' '$TMP/bk.out' && test ! -e '$BI/dyndns.url' && test ! -e '$BI/dyndns.url.new'"
FAKE_DYN_BODY='<html>welcome</html>' dyi "$DYURL"
t  "dyndns init: 200 without the address is no confirmation" bash -c "test $brc != 0 && grep -q 'not confirmed' '$TMP/bk.out' && test ! -e '$BI/dyndns.url'"
: >"$TMP/rc/.dyn"; : >"$TMP/rc/.dynargs"; dyi "$DYURL"
t  "dyndns init: done, says the timer is missing" bash -c "test $brc = 0 && grep -q 'HUMAN sudo .*services/dyndns/timer-install.sh $BI' '$TMP/bk.out'"
t  "dyndns init: the secret is stored, mode 600" bash -c "test \"\$(stat -c %a '$BI/dyndns.url')\" = 600 && grep -qxF '$DYURL' '$BI/dyndns.url'"
t  "dyndns: the secret reaches curl on stdin, never its command line" bash -c "grep -q FAKESECRET1 '$TMP/rc/.dyn' && test -s '$TMP/rc/.dynargs' && ! grep -q FAKESECRET1 '$TMP/rc/.dynargs'"
t  "dyndns: IPv4 only, no redirect followed"     bash -c "grep -q -- '^-4 ' '$TMP/rc/.dynargs' && ! grep -qE -- '-L|--location' '$TMP/rc/.dynargs'"
t  "dyndns: the secret is in no message"         bash -c "! grep -q FAKESECRET1 '$TMP/bk.out'"
FAKE_DYN_CODE=404 dyi "https://example.com/update/FAKESECRET2" --replace
t  "dyndns init --replace: a wrong new address leaves the old one" bash -c "test $brc != 0 && grep -qxF '$DYURL' '$BI/dyndns.url'"
dyi "https://example.com/update/FAKESECRET3" --replace
t  "dyndns init --replace: a working one takes its place" bash -c "test $brc = 0 && grep -q FAKESECRET3 '$BI/dyndns.url'"
bk dyndns run "$BI"
t  "dyndns run: unchanged address, silent"       bash -c "test $brc = 0 && test ! -s '$TMP/bk.out'"
: >"$TMP/rc/.dyn"; MID="$TMP/mid-other" bk dyndns run "$BI"
t  "dyndns run: another machine does not pull the name to itself" bash -c "test $brc != 0 && grep -q 'another machine' '$TMP/bk.out' && test ! -s '$TMP/rc/.dyn'"
cp "$BI/dyndns.last" "$TMP/dl.keep"
FAKE_DYN_DOWN=1 bk dyndns run "$BI"
t  "dyndns run: DNS host not reached: fails, last update kept" bash -c "test $brc != 0 && grep -q 'curl exit 6' '$TMP/bk.out' && cmp -s '$BI/dyndns.last' '$TMP/dl.keep'"
bk dyndns status "$BI"
t  "dyndns status red: set up, no timer"         bash -c "test $brc -ge 3 && grep -q 'is not installed' '$TMP/bk.out' && grep -q 'not enabled' '$TMP/bk.out'"
dti "$BI"
t  "dyndns timer: installed, every assertion holds" test "$dtirc" = 0
t  "dyndns timer: units are the repository's, verbatim" bash -c "cmp '$ROOT/services/dyndns/$DYU@.service' '$TMP/units/$DYU@.service' && cmp '$ROOT/services/dyndns/$DYU@.timer' '$TMP/units/$DYU@.timer'"
dti "$BI"
t  "dyndns timer: a second run changes nothing"  test "$(grep -c '^\[sovereign\] unchanged:' "$TMP/dti.out")" = 3
bk dyndns status "$BI"
t  "dyndns status red: the timer has not started a run yet" bash -c "test $brc = 1 && grep -q 'FINDING      the timer has not started a run' '$TMP/bk.out'"
touch "$TMP/sysd/${DYU}@${TI_NAME}.timer.triggered"
bk dyndns status "$BI"
t  "dyndns status: 0 findings"                   bash -c "test $brc = 0 && grep -q '0 findings' '$TMP/bk.out'"
dst() { bk dyndns status "$BI"; test "$brc" -ge 1 && grep -q "$1" "$TMP/bk.out"; }
now="$(date +%s)"
printf '%s 127.0.0.1 %s\n' "$((now - 3600))" "$((now - 7200))" >"$BI/dyndns.last"
t  "dyndns status red: no confirmed update for an hour" dst 'last confirmed update is 60 minutes old'
printf '%s 127.0.0.1 %s\n' "$now" "$((now - 7200))" >"$BI/dyndns.last"
export FAKE_A="127.0.0.$((1 + 1))"   # any other address; the identity gate knows loopback only
t  "dyndns status red: the name points elsewhere, long after the change" dst 'points somewhere else than this line'
printf '%s 127.0.0.1 %s\n' "$now" "$((now - 60))" >"$BI/dyndns.last"
bk dyndns status "$BI"
t  "dyndns status: right after a change that is not a finding" bash -c "test $brc = 0 && grep -q 'does not show the new address yet' '$TMP/bk.out'"
printf '%s 127.0.0.1 %s\n' "$now" "$((now - 7200))" >"$BI/dyndns.last"; export FAKE_A=
t  "dyndns status red: the record is gone"       dst 'example.com has no address'
unset FAKE_A; chmod 644 "$BI/dyndns.url"
t  "dyndns status red: the secret readable by others" dst "dyndns.url is '644"
chmod 600 "$BI/dyndns.url"; bk dyndns status "$BI"
t  "dyndns status: everything put back, 0 findings again" test "$brc" = 0

# ── remove: retire an instance (F2/F3, FIX-1) ────────────────────────────────
# Last in the backup section: it removes the instances the tests above built.
RB="$TMP/rbin"; mkdir -p "$RB" "$TMP/dk"
cat >"$RB/docker" <<'EOF'
#!/usr/bin/env bash
# fake docker for remove: the project's containers and volumes are lines in
# files; `run` hands the mounted directory back, as chown in a root container would
L="$FAKE_DK"; echo "$*" >>"$L/log"
case "$1" in
  ps)      cat "$L/containers" 2>/dev/null ;;
  volume)  cat "$L/volumes" 2>/dev/null ;;
  compose) case " $* " in *" down "*) [ "${FAKE_DOWN_FAIL:-}" = 1 ] && exit 1; rm -f "$L/containers" "$L/volumes" ;; esac ;;
  run)     [ "${FAKE_RUN_FAIL:-}" = 1 ] && exit 1
           while [ $# -gt 0 ]; do [ "$1" = -v ] && { chmod -R u+rwX "${2%%:*}"; shift 2; continue; }; shift; done ;;
esac
EOF
chmod +x "$RB/docker"
rmv() {  # rmv ARGS... — install.sh remove with the fakes; output in $TMP/rm.out, status in $rrc
  env PATH="$RB:$FB:$PATH" FAKE_DK="$TMP/dk" FAKE_SYSD="$TMP/sysd" SOVEREIGN_UNIT_DIR="$TMP/units" \
    "$ROOT/install.sh" remove "$@" </dev/null >"$TMP/rm.out" 2>&1
  rrc=$?
}
printf 'testinst-backend\n' >"$TMP/dk/containers"; printf 'testinst_pgdata\n' >"$TMP/dk/volumes"
mkdir -p "$BI/erp/data/byroot"; printf 'x\n' >"$BI/erp/data/byroot/f"; chmod 500 "$BI/erp/data/byroot"
rmv "$BI" --confirm testinst
t  "remove: refused while the timer is installed, with root's command" \
  bash -c "test $rrc != 0 && grep -q 'HUMAN sudo .*timer-install.sh $BI --remove' '$TMP/rm.out' && test -f '$BI/.sovereign-erp' && test -s '$TMP/dk/containers'"
mkdir -p "$TMP/units/${BACKUP_UNIT}@other.service.d"
ti "$BI" --remove
t  "remove, root's part: drop-ins and stamp gone, exit 0" \
  bash -c "test $tirc = 0 && test ! -e '$TMP/units/${BACKUP_UNIT}@${TI_NAME}.timer.d' && test ! -e '$TMP/units/${BACKUP_UNIT}@${TI_NAME}.service.d' && test ! -e '$TMP/stamps/stamp-${BACKUP_UNIT}@${TI_NAME}.timer'"
rmv "$BI" --confirm testinst
t  "remove: refused while the filing timer is installed, with root's command" \
  bash -c "test $rrc != 0 && grep -q 'HUMAN sudo .*services/filing/timer-install.sh $BI --remove' '$TMP/rm.out' && test -f '$BI/.sovereign-erp'"
cp "$TMP/ti.out" "$TMP/ti-backup.out"; fti "$BI" --remove
t  "remove, root's part for filing: units and drop-in gone, exit 0" \
  bash -c "test $tirc = 0 && ! ls '$TMP/units' | grep -q sovereign-filing"
cp "$TMP/ti-backup.out" "$TMP/ti.out"
rmv "$BI" --confirm testinst
t  "remove: refused while the public-name timer is installed, with root's command" \
  bash -c "test $rrc != 0 && grep -q 'HUMAN sudo .*services/dyndns/timer-install.sh $BI --remove' '$TMP/rm.out' && test -f '$BI/.sovereign-erp'"
dti "$BI" --remove
t  "remove, root's part for the public name: units and drop-in gone, exit 0" \
  bash -c "test $dtirc = 0 && ! ls '$TMP/units' | grep -q sovereign-dyndns"
t  "remove, root's part: timer no longer enabled"  grep -q 'ok    timer .* is disabled, not enabled' "$TMP/ti.out"
t  "remove, root's part: templates kept while another instance uses them" \
  bash -c "test -f '$TMP/units/sovereign-backup@.service' && grep -q 'templates kept: 1 other' '$TMP/ti.out'"
rmdir "$TMP/units/${BACKUP_UNIT}@other.service.d"
rmv "$BI"
t  "remove: no terminal and no --confirm: nothing removed" \
  bash -c "test $rrc != 0 && grep -q -- '--confirm testinst' '$TMP/rm.out' && test -f '$BI/.sovereign-erp' && test -s '$TMP/dk/containers'"
rmv "$BI" --confirm other
t  "remove: another name: nothing removed"       bash -c "test $rrc != 0 && test -f '$BI/.sovereign-erp' && test -s '$TMP/dk/containers'"
FAKE_DOWN_FAIL=1 rmv "$BI" --confirm testinst
t  "remove: compose down failing leaves the directory" bash -c "test $rrc != 0 && test -f '$BI/.sovereign-erp'"
rmv "$BI" --confirm testinst
t  "remove: done, exit 0"                         test "$rrc" = 0
t  "remove: compose down -v, this project only"   grep -q -- '-p testinst down -v --remove-orphans' "$TMP/dk/log"
t  "remove: undeletable files handed back through the stack's image, without network" \
  grep -q 'run --rm --network none --user 0 -v .* --entrypoint chown testinst-backend' "$TMP/dk/log"
t  "remove: the instance directory is gone"       test ! -e "$BI"
t  "remove: local backups kept and named"         bash -c "test -d '$BD' && grep -q 'NOT removed: local backups in $BD' '$TMP/rm.out'"
t  "remove: off-site copies kept and named, with the command" \
  bash -c "test -n \"\$(ls -A '$TMP/rc/bk')\" && grep -q 'HUMAN rclone purge fake:bk' '$TMP/rm.out'"
rm -f "$TMP/dk/containers"
mkdir -p "$OI/byroot"; printf 'x\n' >"$OI/byroot/f"; chmod 500 "$OI/byroot"
rmv "$OI" --confirm testinst
t  "remove: undeletable files and no image left: refused, directory whole" \
  bash -c "test $rrc != 0 && grep -q 'no image of the stack is left' '$TMP/rm.out' && test -f '$OI/byroot/f' && test -f '$OI/.sovereign-erp'"
chmod 700 "$OI/byroot"
mkdir -p "$TMP/obackups"; printf 'x\n' >"$TMP/obackups/notes.txt"
rmv "$OI" --confirm testinst --with-local-backups
t  "remove: a backup directory with foreign files: refused, nothing removed" \
  bash -c "test $rrc != 0 && grep -q 'holds notes.txt' '$TMP/rm.out' && test -f '$OI/.sovereign-erp' && test -f '$TMP/obackups/notes.txt'"
rm "$TMP/obackups/notes.txt"; mkdir -p "$TMP/obackups/20260101T000000Z"; : >"$TMP/obackups/.lock"
rmv "$OI" --confirm testinst --with-local-backups
t  "remove: with --with-local-backups both go"   bash -c "test $rrc = 0 && test ! -e '$OI' && test ! -e '$TMP/obackups'"

# ── mesh VPN: `install.sh vpn status` (INST-B-2) ─────────────────────────────
# Fakes for every command it asks; the state comes from FAKE_* variables. The
# mesh address is a name here: the gate reads any literal address as identity.
VB="$TMP/vbin"; mkdir -p "$VB" "$TMP/vunits"
NV="$(. "$ROOT/services/vpn/nvpn.conf"; printf '%s' "$NVPN_VERSION")"
cat >"$VB/nvpn" <<EOF
#!/bin/sh
echo "nvpn \${FAKE_NVPN_VER:-$NV}"
EOF
cat >"$VB/systemctl" <<'EOF'
#!/bin/sh
case "$1" in
  show) echo 259 ;;
  is-enabled) case " ${FAKE_DISABLED:-} " in *" $2 "*) echo disabled; exit 1 ;; *) echo enabled ;; esac ;;
  is-active)  echo active ;;
esac
EOF
cat >"$VB/ip" <<'EOF'
#!/bin/sh
case "$*" in
  *"addr show dev"*) [ -n "${FAKE_MESH:-}" ] && echo "68: utun100    inet $FAKE_MESH/32 scope global utun100" ;;
  "-4 route show dev"*) echo "peer-pc scope link src $FAKE_MESH" ;;
  "route show default") echo "default via gw dev ${FAKE_DEFAULT_DEV:-eth0} proto dhcp" ;;
esac
EOF
cat >"$VB/ss" <<'EOF'
#!/bin/sh
printf '%s\n' "${FAKE_SS:-UNCONN 0 0 127.0.0.1%lo:53 *:*}"
EOF
cat >"$VB/tailscale" <<'EOF'
#!/bin/sh
exit "${FAKE_TS_RC:-0}"
EOF
cat >"$VB/curl" <<'EOF'
#!/bin/sh
if [ -n "${FAKE_BODY+set}" ]; then printf '%s' "$FAKE_BODY"; else printf '%s' '{"needed":false}'; fi
EOF
chmod +x "$VB"/*
printf 'ExecStart="/usr/local/bin/nvpn" daemon --service --config "/etc/nvpn/node.toml" --iface "utun100"\n' >"$TMP/vunits/nvpn.service"
printf 'nameserver 127.0.0.1\n' >"$TMP/resolv"
answers "$TMP/ans-v" "$TMP/inst-v" "$TMP/erp-src"; printf 'ERP_MESH_HOST=mesh-test\n' >>"$TMP/ans-v"
inst "$TMP/ans-v"
vs() {  # vs [DIR] — vpn status with the fakes; output in $TMP/vs.out, status in $vrc
  env PATH="$VB:$PATH" FAKE_MESH="${FAKE_MESH-mesh-test}" SOVEREIGN_NVPN_BIN="$VB/nvpn" \
    SOVEREIGN_UNIT_DIR="$TMP/vunits" SOVEREIGN_RESOLV_CONF="$TMP/resolv" \
    "$ROOT/install.sh" vpn status "$@" >"$TMP/vs.out" 2>&1
  vrc=$?
}
vsr() { vs "$TMP/inst-v"; test "$vrc" -ge 1 && grep -q "$1" "$TMP/vs.out"; }
vs "$TMP/inst-v"
t  "vpn status: everything in place, 0 findings" test "$vrc" = 0
t  "vpn status: ... reads the config from the unit" grep -q 'config /etc/nvpn/node.toml' "$TMP/vs.out"
vs
t  "vpn status without an instance: machine only, 0" bash -c "test $vrc = 0 && ! grep -q 'instance' '$TMP/vs.out'"
export FAKE_NVPN_VER=9.9.9
t  "vpn red: other binary version"                 vsr 'nvpn.conf pins'
unset FAKE_NVPN_VER
FAKE_DISABLED=nvpn.service; export FAKE_DISABLED
t  "vpn red: daemon unit not enabled"              vsr 'nvpn.service is disabled, not enabled'
FAKE_DISABLED=nvpn-egress-guard.service
t  "vpn red: guard unit not enabled"               vsr 'nvpn-egress-guard.service is disabled'
unset FAKE_DISABLED
FAKE_MESH='' vs "$TMP/inst-v"
t  "vpn red: no mesh address"                      bash -c "test $vrc -ge 1 && grep -q 'no address on utun100' '$TMP/vs.out'"
FAKE_MESH=mesh-other vs "$TMP/inst-v"
t  "vpn red: instance names another mesh address"  bash -c "test $vrc -ge 1 && grep -q 'names mesh-test, the mesh address is mesh-other' '$TMP/vs.out'"
export FAKE_DEFAULT_DEV=utun100
t  "vpn red: default route over the mesh (exit)"   vsr 'an exit is in use'
unset FAKE_DEFAULT_DEV
printf 'nameserver mesh-test\n' >"$TMP/resolv"
t  "vpn red: resolv.conf points at the mesh"       vsr 'the mesh took over the host'
printf 'nameserver 127.0.0.1\n' >"$TMP/resolv"
export FAKE_SS='UNCONN 0 0 *:53 *:*'
t  "vpn red: a :53 listener besides the stub"      vsr 'DNS listener on :53 at *'
unset FAKE_SS
export FAKE_TS_RC=1
t  "vpn red: tailscale down (no way back)"         vsr 'tailscale not up'
unset FAKE_TS_RC
export FAKE_BODY=''
t  "vpn red: empty answer from the proxy"          vsr 'an empty 200 means no site'
unset FAKE_BODY
vs "$TMP/inst"
t  "vpn red: instance without mesh_host"           bash -c "test $vrc -ge 1 && grep -q 'names no mesh address' '$TMP/vs.out'"
vs "$TMP/inst-v"
t  "vpn status: everything put back, 0 findings again" test "$vrc" = 0

# ── local model server: `install.sh ai status` (BOT-1b, E102) ────────────────
# systemctl as for the VPN; docker answers the probe the ERP's backend would
# print (lib/ai.sh, _ai_probe_py). Model names are the catalog's, not identity.
AB="$TMP/abin"; mkdir -p "$AB"
cp "$VB/systemctl" "$AB/systemctl"
cat >"$AB/docker" <<'EOF'
#!/bin/sh
[ "${FAKE_AI_RC:-0}" = 0 ] || exit "$FAKE_AI_RC"
case "$*" in *"exec -T backend python -c"*) ;; *) exit 0 ;; esac
printf 'URL http://host.docker.internal:11434/v1\n'
printf 'REACH %s\n' "${FAKE_AI_REACH:-ok}"
printf 'MODELS %s\n' "${FAKE_AI_MODELS-qwen3:4b gemma3:4b:latest}"
printf 'LANE plan.local %s\n' "${FAKE_AI_PLAN:-qwen3:4b}"
printf 'LANE distill.local qwen3:4b\n'
printf 'LANE chat.local gemma3:4b\n'
[ "${FAKE_AI_VOICE-small ok}" = none ] || printf 'VOICE %s\n' "${FAKE_AI_VOICE-small ok}"
EOF
chmod +x "$AB"/*
as() {  # as [DIR] — ai status with the fakes; output in $TMP/as.out, status in $arc
  env PATH="$AB:$PATH" "$ROOT/install.sh" ai status "$@" >"$TMP/as.out" 2>&1
  arc=$?
}
asr() { as "$TMP/inst-v"; test "$arc" -ge 1 && grep -q "$1" "$TMP/as.out"; }
as "$TMP/inst-v"
t  "ai status: forwarder, reach and every model, 0 findings" test "$arc" = 0
t  "ai status: ... names the address the ERP calls" grep -q 'reaches the local model server at http://host.docker.internal:11434/v1' "$TMP/as.out"
t  "ai status: ... a :latest tag counts as installed" grep -q 'lane chat.local -> gemma3:4b installed' "$TMP/as.out"
as
t  "ai status without an instance: machine only, 0" bash -c "test $arc = 0 && grep -q 'Name an instance directory' '$TMP/as.out'"
FAKE_DISABLED=sovereign-ai-proxy.socket; export FAKE_DISABLED
t  "ai red: forwarder not enabled (gone after a restart)" asr 'sovereign-ai-proxy.socket is disabled, not enabled'
unset FAKE_DISABLED
export FAKE_AI_REACH=URLError
t  "ai red: the ERP does not reach the model server" asr 'does not reach http://host.docker.internal:11434/v1 (URLError)'
t  "ai red: ... and the models count as not measured" grep -q 'NOT measured lane plan.local' "$TMP/as.out"
unset FAKE_AI_REACH
export FAKE_AI_MODELS='gemma3:4b'
t  "ai red: a model a stage asks for is missing"   asr 'lane plan.local -> qwen3:4b is NOT installed'
unset FAKE_AI_MODELS
export FAKE_AI_PLAN=-
t  "ai red: a lane resolves to no model"           asr 'lane plan.local resolves to no model'
unset FAKE_AI_PLAN
export FAKE_AI_RC=1
t  "ai red: the backend did not run the probe"     asr 'NOT measured the ERP.s backend did not run the probe'
unset FAKE_AI_RC
# BOT-1c (E104): the speech model for voice messages is a file on the machine.
export FAKE_AI_VOICE='medium missing'
t  "ai red: no speech model for voice messages"   asr 'voice messages: no speech model in the instance.s hf-cache'
export FAKE_AI_VOICE=none
t  "ai red: the ERP named no speech model"        asr 'NOT measured voice messages: the ERP named no speech model'
export FAKE_AI_VOICE='- n/a'
as "$TMP/inst-v"
t  "ai status: an ERP from before voice drafts is no finding" bash -c "test $arc = 0 && grep -q 'makes no voice drafts' '$TMP/as.out'"
unset FAKE_AI_VOICE
as "$TMP/inst-v"
t  "ai status: ... the speech model is named when it is there" grep -q 'voice messages: speech model small is in the cache' "$TMP/as.out"
as "$TMP/inst-v"
t  "ai status: everything put back, 0 findings again" test "$arc" = 0
t  "ai: the forwarder's units ship verbatim, the address from a drop-in" bash -c "! grep -q '^ListenStream=.' '$ROOT/services/ai/sovereign-ai-proxy.socket' && grep -q 'ListenStream=%s:%s' '$ROOT/services/ai/ai-proxy-install.sh'"
t  "ai: the forwarder goes to loopback only"       grep -qx 'ExecStart=/usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:11434' "$ROOT/services/ai/sovereign-ai-proxy.service"
t  "ai: the install script pulls no model"         bash -c "! grep -qE 'ollama (pull|run)' '$ROOT/services/ai/ai-proxy-install.sh'"

# ── identity gate, rule 3 (denylist) ─────────────────────────────────────────
# No real term ever appears here (E63): the placeholder is random, so this file
# cannot contain it, and so is the hit term, planted in a probe file of its own
# (it used to be a word of the README, which the generated extract replaces, EX-1).
gate() {  # gate [VAR=value ...] [--flag ...]; output in $TMP/gate.out, status in $grc
  local envs=() args=() a
  for a in "$@"; do case "$a" in --*) args+=("$a") ;; *) envs+=("$a") ;; esac; done
  env -u IDENTITY_DENYLIST_FILE -u IDENTITY_DENYLIST "${envs[@]}" \
    "$ROOT/tools/identity-gate.sh" "${args[@]}" >"$TMP/gate.out" 2>&1
  grc=$?
}
printf '# placeholder only\n%s\n' "zq$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')" >"$TMP/deny-ph"
printf '# comment\n\n   \n  # indented comment\n\r\n' >"$TMP/deny-blank"
hitword="zq$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')hit"
printf '  %s \r\n' "$hitword" >"$TMP/deny-hit"   # padded, with a CR, as pasted
gate --require-denylist
t  "gate: required, no denylist is red"         test "$grc" = 1
t  "gate: required, says what is missing"       grep -q 'DENYLIST REQUIRED: no denylist configured' "$TMP/gate.out"
gate IDENTITY_DENYLIST= --require-denylist
t  "gate: required, empty CI secret is red"     test "$grc" = 1
gate IDENTITY_DENYLIST_FILE="$TMP/deny-blank" --require-denylist
t  "gate: required, comments and blanks only is red" test "$grc" = 1
t  "gate: comments and blanks are not terms"    grep -q 'denylist has no terms' "$TMP/gate.out"
gate IDENTITY_DENYLIST_FILE="$TMP/absent" --require-denylist
t  "gate: required, unreadable file is red"     grep -q 'IDENTITY_DENYLIST_FILE is set but not readable' "$TMP/gate.out"
gate IDENTITY_DENYLIST_FILE="$TMP/deny-ph" --require-denylist
t  "gate: required, placeholder denylist is green (rules 1+2 green too)" test "$grc" = 0
printf 'a line with %s in it\n' "$hitword" >"$ROOT/zz-gate-probe.tmp"
gate IDENTITY_DENYLIST_FILE="$TMP/deny-hit" --require-denylist
rm -f "$ROOT/zz-gate-probe.tmp"
t  "gate: padded term is red at file:line"      grep -q '^\[gate\] DENYLIST term #1 at zz-gate-probe\.tmp:1$' "$TMP/gate.out"
tn "gate: the term itself is never printed"     grep -qi "$hitword" "$TMP/gate.out"
gate --require-denylst
t  "gate: misspelled flag stops it (exit 2)"    test "$grc" = 2
gate
t  "gate: without the flag a missing denylist only warns" grep -q 'only rules 1 and 2 ran' "$TMP/gate.out"
tn "gate: without the flag nothing is required" grep -q 'REQUIRED' "$TMP/gate.out"
# A probe file in the checkout: the gate scans untracked files too.
printf 'see http://127.0.0.1:1/\n' >"$ROOT/zz-gate-probe.tmp"
gate IDENTITY_DENYLIST_FILE="$TMP/deny-ph" --require-denylist
t  "gate: loopback inside a URL is its allowlist entry" test "$grc" = 0
# The locale bug hid a new value only when the allowed one came FIRST, because
# `sort -u` keeps the first of two lines it takes as equal; on the same line
# that order holds whatever order the files are scanned in. The new value is
# assembled at run time: written out here, it would sit in this file and keep
# every other gate test red.
printf 'example.com, mirror at ex-ample.%s\n' com >"$ROOT/zz-gate-probe.tmp"
gate LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 IDENTITY_DENYLIST_FILE="$TMP/deny-ph" --require-denylist
t  "gate: one punctuation mark off an allowed value is red, in any locale" grep -q 'NEW domain: ex-ample.co[m]' "$TMP/gate.out"
rm -f "$ROOT/zz-gate-probe.tmp"

# ── only a fork's run may skip the denylist (E68) ────────────────────────────
# The step of gates.yml itself, with a stand-in for the gate: what would it call?
awk '/name: identity and secret gate/ {s=1} s && /run: \|/ {r=1; next} r {sub(/^          /, ""); print}' \
  "$ROOT/.github/workflows/gates.yml" | sed 's#tools/identity-gate.sh#echo GATE#' >"$TMP/gatestep"
t "ci: outside a fork the denylist is required" test "$(FROM_FORK=false bash "$TMP/gatestep")" = "GATE --require-denylist"
t "ci: an unset fork flag counts as no fork" test "$(FROM_FORK='' bash "$TMP/gatestep")" = "GATE --require-denylist"
t "ci: a fork's run checks rules 1 and 2" test "$(FROM_FORK=true bash "$TMP/gatestep" | tail -n1)" = "GATE"

# ── shipped texts point only at what ships (F35) ─────────────────────────────
# The guide, ARCHITECTURE, the READMEs and what the installer prints reach a
# newcomer through the generated extract, which carries none of the working
# notes: a decision or finding number, a session name, ROADMAP or DECISIONS
# resolves nowhere there. Code COMMENTS may keep their numbers; text a person
# reads may not. The same test runs in the extract's own CI.
REFS='\b([EFH][0-9]{1,3}|K[12])\b|ROADMAP|DECISIONS|[Rr]oadmap|\b(FIX|EX|ID|NUC|BACKUP|INST-B|DRILL|BOT|UPD|MK|SEC|D)-[0-9]+\b'
shipped_docs() {  # the documents of the extract, relative to $ROOT
  local readme=README.md
  # in this repository the extract's README is a template; in the extract it is README.md
  [ ! -f "$ROOT/tools/extract/README.extract.md" ] || readme=tools/extract/README.extract.md
  [ ! -f "$ROOT/CONTRIBUTING.md" ] || printf '%s\n' CONTRIBUTING.md  # in the extract only
  printf '%s\n' "$readme" docs/operator-guide.md docs/ARCHITECTURE.md backup/targets/README.md \
    services/erp/README.md services/backup/README.md services/vpn/README.md services/bot/README.md
}
shipped_code() {  # what prints messages, relative to $ROOT
  (cd "$ROOT" && printf '%s\n' install.sh lib/*.sh services/*/*.sh services/erp/service.conf services/bot/bot/*.py)
}
docrefs() {  # docrefs → $TMP/docrefs: every forbidden reference in a shipped document
  (cd "$ROOT" && shipped_docs | xargs grep -nE "$REFS") >"$TMP/docrefs" 2>/dev/null || true
}
coderefs() {  # coderefs → $TMP/coderefs: a forbidden reference inside a quoted string, outside comments
  (cd "$ROOT" && shipped_code | xargs grep -nE "\"[^\"]*($REFS)[^\"]*\"" | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#') \
    >"$TMP/coderefs" 2>/dev/null || true
}
docpaths() {  # docpaths → $TMP/docpaths: a repository path or relative link a shipped document names that does not exist
  local f p tree base
  tree="$(. "$ROOT/services/erp/service.conf"; printf '%s' "$ERP_TREE")"
  : >"$TMP/docpaths"
  while IFS= read -r f; do
    # a relative link resolves where the file is shipped: the README template becomes README.md
    base="$(dirname "$f")"; [ "$f" != tools/extract/README.extract.md ] || base=.
    { grep -oE '(^|[^A-Za-z0-9_./~<-])(docs|services|lib|tools|tests|backup)/[A-Za-z0-9_.@/-]*' "$ROOT/$f" \
        | sed -E 's/^[^a-z]//; s/[.,:;)]+$//'
      grep -oE '\]\([^)#:]+\)' "$ROOT/$f" | sed -E 's/^\]\(//; s/\)$//' | sed "s|^|$base/|"
    } | sed 's|^\./||' | while IFS= read -r p; do
      # the ERP's tree exists in the extract only; in this repository it is cloned
      case "$p/" in "$tree"/*) [ -d "$ROOT/$tree" ] || { shipped_path "$p" && continue; } ;; esac
      # these at the top come from the ERP part: extract.sh puts them there and stops without them
      case "$p" in LICENSE|NOTICE|CONTRIBUTING.md) ! grep -qF "\"\$X/$p\"" "$ROOT/tools/extract/extract.sh" 2>/dev/null || continue ;; esac
      [ -e "$ROOT/$p" ] && shipped_path "$p" && continue
      printf '%s: %s\n' "$f" "$p"
    done
  done < <(shipped_docs) >>"$TMP/docpaths"
}
# shipped_path PATH — true when the extract carries PATH. In the extract every
# file is shipped; here a path must also pass tools/extract/include.txt, or a
# document could name docs/ROADMAP.md, which exists here and nowhere else.
# Rules understood: `dir/`, `exact/path`, `-dir/*` (what include.txt uses).
shipped_path() {
  local inc="$ROOT/tools/extract/include.txt" r ok=1
  [ -f "$inc" ] || return 0
  while IFS= read -r r; do
    r="${r%%#*}"; r="${r%"${r##*[![:space:]]}"}"
    case "$r" in
      '') ;;
      -*/\*) r="${r#-}"; case "$1" in "${r%\*}"*) return 1 ;; esac ;;
      -*)    [ "$1" != "${r#-}" ] || return 1 ;;
      *)     # the rule covers the path, or the path is a directory something under it ships from
             case "$1/" in "${r%/}/"*) ok=0 ;; esac
             case "$r" in "${1%/}/"*) ok=0 ;; esac ;;
    esac
  done <"$inc"
  return "$ok"
}
guidetitles() {  # guidetitles → $TMP/guidetitles: a guide section the code names that the guide lacks
  local title
  : >"$TMP/guidetitles"
  while IFS= read -r title; do
    grep -qE "^#+ ([0-9]+\. )?$title\$" "$ROOT/docs/operator-guide.md" || printf '%s\n' "$title" >>"$TMP/guidetitles"
  done < <(cd "$ROOT" && shipped_code | xargs grep -ohE "docs/operator-guide\.md, '[^']+'" | sed -E "s/^[^']*'//; s/'\$//" | sort -u)
}
docrefs
t  "shipped docs: no number, session or working note that resolves nowhere" test ! -s "$TMP/docrefs"
[ ! -s "$TMP/docrefs" ] || sed 's/^/     /' "$TMP/docrefs"
sdmiss=""; while IFS= read -r sdf; do [ -f "$ROOT/$sdf" ] || sdmiss+=" $sdf"; done < <(shipped_docs)
t  "shipped docs: the list is real (every file exists)" test -z "$sdmiss"
coderefs
t  "printed messages: no number, session or working note" test ! -s "$TMP/coderefs"
[ ! -s "$TMP/coderefs" ] || sed 's/^/     /' "$TMP/coderefs"
# --help prints comment lines of install.sh, which the check above skips
bash "$ROOT/install.sh" --help >"$TMP/help.out" 2>&1
t  "install.sh --help: no number, session or working note" bash -c "! grep -nE '$REFS' '$TMP/help.out'"
t  "install.sh --help: ... and it printed the usage (the check is not empty)" grep -q 'install.sh upgrade DIR' "$TMP/help.out"
docpaths
t  "shipped docs: every path and link they name exists" test ! -s "$TMP/docpaths"
[ ! -s "$TMP/docpaths" ] || sed 's/^/     /' "$TMP/docpaths"
guidetitles
t  "messages: every guide section they name is a heading of the guide" test ! -s "$TMP/guidetitles"
[ ! -s "$TMP/guidetitles" ] || sed 's/^/     /' "$TMP/guidetitles"
t  "messages: ... and they name at least one (the check is not empty)" \
  bash -c "cd '$ROOT' && grep -qE \"docs/operator-guide\\.md, '\" lib/checks.sh"

printf '\n%d passed, %d failed\n' "$pass" "$failn"
[ "$failn" -eq 0 ]
