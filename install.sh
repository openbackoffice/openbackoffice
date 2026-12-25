#!/usr/bin/env bash
# sovereign-server installer.
#
#   ./install.sh check [DIR]             pre-flight only, read-only; DIR: the instance the
#                                        check is for (its user holds no other one)
#   ./install.sh new [--answers FILE] [--prepare-only]
#                                        new ERP instance: empty, unarmed, first run at /setup
#   ./install.sh upgrade DIR [--prepare-only]
#                                        move one instance to this checkout's ERP version:
#                                        labelled backup first, then the new ERP
#   ./install.sh backup init|now|run|status|list|verify DIR
#                                        backup of one instance; daily by a timer
#                                        (sudo services/backup/timer-install.sh DIR)
#   ./install.sh restore --from SOURCE [--snapshot ID] [--key-file FILE] [--answers FILE]
#                                        restore one instance from a snapshot
#   ./install.sh site status DIR         the site's certificate: own CA or public,
#                                        and how many days it still has; read-only
#   ./install.sh dyndns init|run|status DIR
#                                        a public name that follows this line's address;
#                                        every 5 minutes by a timer
#                                        (sudo services/dyndns/timer-install.sh DIR)
#   ./install.sh vpn status [DIR]        mesh VPN in operation, read-only; exit = findings
#                                        (install: sudo services/vpn/nvpn-install.sh)
#   ./install.sh filing init|run|status DIR
#                                        documents into each company's accounting folder;
#                                        every minute by a timer
#                                        (sudo services/filing/timer-install.sh DIR)
#   ./install.sh bot token DIR [--clear] the messenger bot's token, typed hidden or from stdin
#   ./install.sh bot status DIR          messenger bot container, read-only; exit = findings
#   ./install.sh ai status [DIR]         local model server reachable for the ERP, read-only
#                                        (install: sudo services/ai/ai-proxy-install.sh)
#   ./install.sh remove DIR [--confirm NAME] [--with-local-backups]
#                                        retire one instance; root's part first:
#                                        sudo services/backup/timer-install.sh DIR --remove
#   ./install.sh add-service <name>      add one service      (not implemented yet)
#   ./install.sh egress set|check|lift   egress lock (root)
#
# `new` asks machine-level questions only (or reads them from FILE, one
# KEY=value per line, see services/erp/service.conf), generates the secrets,
# copies the ERP from this checkout (or clones it at its pinned tag, see
# ERP_SOURCE in services/erp/service.conf) and starts the stack. --prepare-only stops
# before the first start. The tunnel is not built yet; the mesh VPN is machine
# level (services/vpn/, root) and reaches the instance through the optional
# answer ERP_MESH_HOST; the backup needs its own two steps (backup init, then
# the timer). `new` says so instead of pretending.
# Every instance this installer creates starts UNARMED (E32); arming is the
# last setup step and happens in the application UI, never here.
set -euo pipefail
umask 022

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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
# shellcheck source=lib/filing.sh
. "$ROOT/lib/filing.sh"
# shellcheck source=lib/dyndns.sh
. "$ROOT/lib/dyndns.sh"
# shellcheck source=lib/restore.sh
. "$ROOT/lib/restore.sh"
# shellcheck source=lib/vpn.sh
. "$ROOT/lib/vpn.sh"
# shellcheck source=lib/site.sh
. "$ROOT/lib/site.sh"
# shellcheck source=lib/ai.sh
. "$ROOT/lib/ai.sh"
# shellcheck source=lib/remove.sh
. "$ROOT/lib/remove.sh"
# shellcheck source=lib/upgrade.sh
. "$ROOT/lib/upgrade.sh"

usage() { sed -n '4,36p' "$0" | sed 's/^# \{0,1\}//'; }

not_yet() {
  log "mode '$1' is not implemented yet"
  exit 2
}

# Tests run `new --prepare-only` on machines without the proven stack. Exact
# value only: a misspelled variable leaves the pre-flight ON, never off.
run_preflight() {
  if [ "${SOVEREIGN_SKIP_PREFLIGHT:-}" = 1 ]; then
    warn "pre-flight SKIPPED (SOVEREIGN_SKIP_PREFLIGHT=1)"; return 0
  fi
  preflight || die "pre-flight failed"
}

mode_new() {
  local answers="" prepare=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --answers)      [ -n "${2:-}" ] || die "--answers needs a file"; answers="$2"; shift 2 ;;
      --prepare-only) prepare="prepare-only"; shift ;;
      *)              usage; exit 64 ;;
    esac
  done
  run_preflight
  assert_umask 022
  [ -z "$answers" ] || answers_load "$answers" || die "answer file rejected"
  erp_new "$prepare" || die "new instance NOT finished (see the FAIL lines above)"
}

main() {
  local mode="${1:-}"
  case "$mode" in
    check)
      local crc=0
      preflight "${2:-}" || crc=1
      check_instance_user "${2:-}" || crc=1
      if [ "$crc" -eq 0 ]; then log "pre-flight passed"; else die "pre-flight failed"; fi ;;
    new)
      shift; mode_new "$@" ;;
    upgrade)
      shift
      run_preflight
      assert_umask 022
      upgrade_main "$@" || die "upgrade NOT finished (see the FAIL lines above)" ;;
    backup)
      local sub="${2:-}" rc=0
      case "$sub" in init|now|run|status|list|verify) ;; *) die "backup init|now|run|status|list|verify DIR" ;; esac
      shift 2
      assert_umask 022
      "backup_$sub" "$@" || rc=$?
      # status: the exit code IS the number of findings, not a failure of the command
      [ "$sub" != status ] || exit "$rc"
      [ "$rc" -eq 0 ] || { fail "backup $sub NOT done (see the FAIL lines above)"; exit "$rc"; } ;;
    restore)
      shift
      run_preflight
      assert_umask 022
      restore_main "$@" || die "restore NOT finished (see the FAIL lines above)" ;;
    filing)
      local fsub="${2:-}" frc=0
      case "$fsub" in init|run|status) ;; *) die "filing init|run|status DIR" ;; esac
      shift 2
      assert_umask 022
      "filing_$fsub" "$@" || frc=$?
      # status: the exit code IS the number of findings, as with backup status
      [ "$fsub" != status ] || exit "$frc"
      [ "$frc" -eq 0 ] || { fail "filing $fsub NOT done (see the FAIL lines above)"; exit "$frc"; } ;;
    dyndns)
      local dsub="${2:-}" drc=0
      case "$dsub" in init|run|status) ;; *) die "dyndns init|run|status DIR" ;; esac
      shift 2
      assert_umask 022
      "dyndns_$dsub" "$@" || drc=$?
      # status: the exit code IS the number of findings, as with backup status
      [ "$dsub" != status ] || exit "$drc"
      [ "$drc" -eq 0 ] || { fail "dyndns $dsub NOT done (see the FAIL lines above)"; exit "$drc"; } ;;
    site)
      # PUB-1. Read-only, and the ONLY check of a mechanism in this repository
      # that `systemctl is-enabled` cannot measure, because the proxy renews the
      # certificate itself and there is no unit to enable.
      [ "${2:-}" = status ] || die "site status DIR"
      shift 2
      local srrc=0
      site_status "$@" || srrc=$?
      exit "$srrc" ;;
    vpn)
      [ "${2:-}" = status ] || die "vpn status [DIR] (install: sudo services/vpn/nvpn-install.sh)"
      shift 2
      local vrc=0
      vpn_status "$@" || vrc=$?
      # the exit code IS the number of findings, as with backup status
      exit "$vrc" ;;
    bot)
      local bsub="${2:-}" brc=0
      case "$bsub" in token|status) ;; *) die "bot token DIR [--clear] | bot status DIR" ;; esac
      shift 2
      assert_umask 022
      "bot_$bsub" "$@" || brc=$?
      # status: the exit code IS the number of findings, as with backup status
      [ "$bsub" != status ] || exit "$brc"
      [ "$brc" -eq 0 ] || { fail "bot $bsub NOT done (see the FAIL lines above)"; exit "$brc"; } ;;
    ai)
      [ "${2:-}" = status ] || die "ai status [DIR] (install: sudo services/ai/ai-proxy-install.sh)"
      shift 2
      local arc=0
      ai_status "$@" || arc=$?
      # the exit code IS the number of findings, as with vpn status
      exit "$arc" ;;
    remove)
      shift
      remove_main "$@" || die "instance NOT removed (see the FAIL lines above)" ;;
    add-service)
      [ -n "${2:-}" ] || die "add-service needs a service name"
      [ -d "$ROOT/services/$2" ] || die "unknown service: $2"
      not_yet "add-service $2" ;;
    egress)
      [ "$(id -u)" -eq 0 ] || die "egress needs root"
      case "${2:-}" in
        set)   egress_set ;;
        lift)  egress_lift ;;
        check) egress_check ;;
        *)     die "egress set|check|lift" ;;
      esac ;;
    -h|--help|"") usage ;;
    *) usage; exit 64 ;;
  esac
}

main "$@"
