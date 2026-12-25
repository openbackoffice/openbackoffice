# shellcheck shell=bash
# Filing: documents from the ERP into each company's accounting folder
# (services/filing/). `install.sh filing init|run|status DIR`.
#
# The ERP never holds a credential for the storage. It writes the document and
# a job into <instance>/outbox; a run on this machine carries it into the
# folder with rclone and writes the result back. So the storage can be a cloud
# drive, a server or a disk of this machine, and the ERP does not know which.
#
# WHERE A FOLDER IS NAMED. In the ERP only (Settings, Company, "Accounting
# folder"), one per company, each free to be anywhere. `init` reads them from
# there, connects each storage, proves each folder and writes the list into
# <instance>/filing.conf.
#
# WHY THE LIST, when the ERP has the folders already. A cloud drive's sign-in
# usually covers the whole account. The list is what this machine lets the ERP
# write into; everything else is refused here, also when the ERP asks for it.
# A folder changed in the ERP files nothing until `init` ran again.
#
# THE MACHINE. filing.conf names the machine it was written on, and a run on
# another one files nothing: a copy of an instance, restored elsewhere, must
# not write into the real accounting folders. Documents wait in the meantime.
#
# Sourced by install.sh after erp.sh and backup.sh (it uses the target table,
# rclone's led consent and the probe from there). Needs $ROOT.

FILING_SVC="$ROOT/services/filing"
F_MACHINE=""
F_SCRIPT=""
F_FOLDERS=()
declare -gA F_MOUNT=()

filing_conf() {
  # shellcheck source=services/filing/filing.conf
  . "$FILING_SVC/filing.conf"
}

# filing_script — the path of the ERP's script into F_SCRIPT. Its name and its
# environment names carry the ERP's prefix, as with the arming script.
filing_script() {
  erp_prefix || return 1
  F_SCRIPT="$E_CLONE/${FILING_SCRIPT//<p>/${E_PREFIX,,}}"
  [ -f "$F_SCRIPT" ]
}

# filing_conf_read FILE — parsed, never sourced. FILING_MOUNT belongs to the
# folder above it.
filing_conf_read() {
  local line
  F_MACHINE=""; F_FOLDERS=(); F_MOUNT=()
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      FILING_MACHINE=*) F_MACHINE="${line#*=}" ;;
      FILING_FOLDER=*)  F_FOLDERS+=("${line#*=}") ;;
      FILING_MOUNT=*)   [ "${#F_FOLDERS[@]}" -eq 0 ] || F_MOUNT["${F_FOLDERS[-1]}"]="${line#*=}" ;;
    esac
  done <"$1"
  [ "${#F_FOLDERS[@]}" -gt 0 ] || { fail "$1 names no folder: run filing init again"; return 1; }
}

# The machine and the disks are the ones `init` saw. A local folder whose disk
# is not mounted is an empty directory on the system disk: a run would fill it
# and report "filed".
_filing_here() {
  local f m
  m="$(backup_machine)"
  { [ "$m" != unknown ] && [ "$m" = "$F_MACHINE" ]; } || {
    fail "filing.conf was written on another machine: nothing is filed from here (if this machine takes over, run ./install.sh filing init $E_TARGET)"
    return 1; }
  for f in "${!F_MOUNT[@]}"; do
    m="$(stat -c %m "$f" 2>/dev/null)" || m=""
    [ "$m" = "${F_MOUNT["$f"]}" ] || { fail "$f is not there, or its disk (${F_MOUNT["$f"]}) is not mounted"; return 1; }
  done
}

_filing_sql() {  # a query on stdin; tab between columns
  # shellcheck disable=SC2016  # expanded in the container
  erp_compose exec -T postgres sh -c 'exec psql -qtAX -F "$(printf "\t")" -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
}

_filing_companies() {  # "name TAB folder" for every company, folder may be empty
  _filing_sql <<'SQL'
SELECT display_name, coalesce(settings->>'accounting_root', '') FROM tenants ORDER BY id;
SQL
}

_filing_types() {
  grep -vE '^[[:space:]]*(#|$)' "$BACKUP_TARGETS" | cut -d'|' -f1 | tr -d ' ' \
    | grep -vxE 'none|local|remote' | paste -sd' ' -
}

# ── filing init ──────────────────────────────────────────────────────────────

filing_init() {
  local dir="" answers="" rows name folder type consent backend remote seen="" conf out
  local folders=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --answers) [ -n "${2:-}" ] || { fail "--answers needs a file"; return 64; }; answers="$2"; shift 2 ;;
      -*)        fail "unknown option $1"; return 64 ;;
      *)         [ -z "$dir" ] || { fail "one instance directory only"; return 64; }; dir="$1"; shift ;;
    esac
  done
  erp_conf || return 1; backup_conf; filing_conf
  erp_open "$dir" || return 1
  [ "$(id -u)" -ne 0 ] || { fail "filing init runs as the instance's user, never as root"; return 1; }
  [ "$(backup_machine)" != unknown ] || { fail "this machine has no id ($MACHINE_ID)"; return 1; }
  filing_script || { fail "this instance's ERP brings no filing script: ./install.sh upgrade $E_TARGET first"; return 1; }
  [ -z "$answers" ] || answers_load "$answers" || return 1

  # 1. what the ERP says
  rows="$(_filing_companies)" || { fail "the companies could not be read: is the stack running (docker ps)?"; return 1; }
  while IFS=$'\t' read -r name folder; do
    [ -n "$name" ] || continue
    folder="${folder%/}"
    if [ -z "$folder" ]; then log "$name: no accounting folder, nothing is filed for it"; continue; fi
    case "$folder" in
      /?*|?*:?*) ;;
      *) fail "$name: '$folder' is a whole storage, not a folder in it: correct it in the ERP"; return 1 ;;
    esac
    log "$name: $folder"
    grep -qxF -- "$folder" <<<"$(printf '%s\n' "${folders[@]}")" || folders+=("$folder")
  done <<<"$rows"
  if [ "${#folders[@]}" -eq 0 ]; then
    fail "no company names an accounting folder yet"
    human "in the ERP: Settings, Company, 'Accounting folder', for example mydrive:Accounting or /srv/accounting; then this command again"
    return 1
  fi

  # 2. each storage once, then each folder
  for folder in "${folders[@]}"; do
    case "$folder" in
      /*)
        _remote_ready local "$folder" || return 1
        [ -d "$folder" ] || { fail "$folder does not exist on this machine: mount its disk, or make the folder"; return 1; } ;;
      *)
        remote="${folder%%:*}"
        case " $seen " in *" $remote "*) ;; *)
          seen+=" $remote"; consent=""; backend="$(_remote_backend "$remote" 2>/dev/null)" || backend=""
          if [ -n "$backend" ]; then
            type=remote; log "storage '$remote' is connected already (type $backend)"
          else
            log "storage '$remote' is not connected on this machine yet"
            # asked again for each storage; an answer file holds one answer for all
            [ -n "$answers" ] || unset 'ANSWER[FILING_TARGET]'
            answer_get FILING_TARGET "What kind of storage is '$remote'? ($(_filing_types))" target || return 1
            type="${ANSWER[FILING_TARGET]}"
            case "$type" in none|local|remote) fail "'$type' is no kind of storage for '$remote:' (one of: $(_filing_types))"; return 1 ;; esac
            [ "$type" != drive ] || consent="$FILING_CONSENT_DRIVE"
          fi
          _remote_ready "$type" "$folder" "$consent" || return 1 ;;
        esac
        # The folder has to be there: made on the fly, a typing mistake would
        # become a second, empty set of accounts nobody looks at.
        out="$(rclone lsf --dirs-only "$folder" 2>&1)" || {
          fail "$folder cannot be opened: $(printf '%s\n' "$out" | tail -n1)"
          human "make the folder on the storage, or correct it in the ERP (Settings, Company). A Google Drive connection made for backups sees only its own files: give filing a connection of its own, under another name"
          return 1; } ;;
    esac
    _target_probe "$folder" || return 1
    log "$folder: probe written, read back, deleted"
  done

  # 3. the list
  conf="$E_TARGET/filing.conf"
  {
    printf '# filing.conf, written by install.sh filing init. Parsed, never sourced. Not secret.\n'
    printf '# The folders this machine lets the ERP file into. Named in the ERP (Settings,\n'
    printf '# Company); after a change there run filing init again.\n'
    printf 'FILING_MACHINE=%s\n' "$(backup_machine)"
    for folder in "${folders[@]}"; do
      printf 'FILING_FOLDER=%s\n' "$folder"
      case "$folder" in /*) printf 'FILING_MOUNT=%s\n' "$(stat -c %m "$folder")" ;; esac
    done
  } | write_file_mode 640 "$conf" || { fail "writing $conf failed"; return 1; }
  log "filing set up for $E_NAME: ${#folders[@]} folder(s); everything outside them is refused"
  if [ -d "$UNIT_DIR/$FILING_UNIT@$E_NAME.service.d" ]; then
    log "its timer is installed already and uses the new list from its next run"
  else
    log "nothing is filed until the timer is installed"
    human "sudo $ROOT/services/filing/timer-install.sh $E_TARGET"
  fi
}

# ── filing run ───────────────────────────────────────────────────────────────

# What the timer calls, every minute. Without a waiting job it ends before it
# reads or logs anything.
filing_run() {
  [ $# -eq 1 ] || { fail "filing run DIR"; return 64; }
  compgen -G "${1%/}/outbox/jobs/*.json" >/dev/null || return 0
  erp_conf || return 1; backup_conf; filing_conf
  erp_open "$1" || return 1
  [ -f "$E_TARGET/filing.conf" ] || { fail "no filing.conf: ./install.sh filing init $E_TARGET"; return 1; }
  filing_conf_read "$E_TARGET/filing.conf" || return 1
  _filing_here || return 1
  filing_script || { fail "the ERP's filing script is missing in $E_CLONE/deploy"; return 1; }
  env "${E_PREFIX}_OUTBOX_DIR=$E_TARGET/outbox" \
    "${E_PREFIX}_FILING_ALLOWED_FOLDERS=$(printf '%s\n' "${F_FOLDERS[@]}")" bash "$F_SCRIPT"
}

# ── filing status ────────────────────────────────────────────────────────────

# Read-only, no root; exit code = number of findings. What cannot be measured
# is said and counts, as with backup status.
filing_status() {
  local n=0 f v rows name folder timer svc owner used="" failed jobs old
  [ $# -eq 1 ] || { fail "filing status DIR"; return 64; }
  _fs_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _fs_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  _fs_nm()  { printf '[sovereign] NOT measured %s\n' "$*"; n=$((n + 1)); }
  erp_conf || return 1; backup_conf; filing_conf
  erp_open "$1" || return 1
  timer="$FILING_UNIT@$E_NAME.timer"; svc="$FILING_UNIT@$E_NAME.service"

  # 1. the folders: what the ERP names against what this machine allows
  F_FOLDERS=()
  if ! rows="$(_filing_companies 2>/dev/null)"; then
    _fs_nm "the companies' folders: the database did not answer"; rows=""
  elif [ ! -f "$E_TARGET/filing.conf" ] && [ -z "$(cut -f2 <<<"$rows" | tr -d '[:space:]')" ]; then
    log "filing is not in use: no company names an accounting folder, and filing init never ran"
    return 0
  fi
  if [ ! -f "$E_TARGET/filing.conf" ]; then
    _fs_bad "not set up: ./install.sh filing init $E_TARGET"
  elif ! filing_conf_read "$E_TARGET/filing.conf" 2>/dev/null; then
    _fs_bad "filing.conf names no folder: run filing init again"
  elif v="$(_filing_here 2>&1)"; then
    _fs_ok "set up on this machine, every local disk mounted"
  else
    _fs_bad "${v#*FAIL  }"
  fi
  while IFS=$'\t' read -r name folder; do
    folder="${folder%/}"; [ -n "$folder" ] || continue
    used=1
    if grep -qxF -- "$folder" <<<"$(printf '%s\n' "${F_FOLDERS[@]}")"; then _fs_ok "$name: $folder"
    else _fs_bad "$name: $folder is named in the ERP and not connected here: run filing init again"; fi
  done <<<"$rows"
  [ -n "$used" ] || [ -z "$rows" ] || _fs_bad "no company names an accounting folder in the ERP"
  for f in "${F_FOLDERS[@]}"; do
    if rclone lsf --dirs-only "$f" >/dev/null 2>&1; then _fs_ok "opens: $f"
    else _fs_bad "cannot be opened: $f (sign-in expired, folder moved, or no network)"; fi
  done

  # 2. the timer
  for f in service timer; do
    if [ ! -f "$UNIT_DIR/$FILING_UNIT@.$f" ]; then _fs_bad "unit $FILING_UNIT@.$f is not installed in $UNIT_DIR"
    elif ! cmp -s "$UNIT_DIR/$FILING_UNIT@.$f" "$FILING_SVC/$FILING_UNIT@.$f"; then
      _fs_bad "unit $FILING_UNIT@.$f differs from this repository's: run the timer install script again"
    else _fs_ok "unit $FILING_UNIT@.$f installed, same as this repository's"; fi
  done
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl show -p Version --value >/dev/null 2>&1; then
    _fs_nm "timer: no systemd to ask"
  else
    v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
    if [ "$v" = enabled ]; then _fs_ok "timer $timer enabled (survives a restart)"
    else _fs_bad "timer $timer is ${v:-not installed}, not enabled: nothing is filed after the next restart"; fi
    v="$(systemctl is-active "$timer" 2>/dev/null)" || true
    if [ "$v" = active ]; then _fs_ok "timer active"; else _fs_bad "timer is ${v:-unknown}, not active: nothing is filed"; fi
    owner="$(stat -c %U "$E_TARGET")"
    v="$(systemctl show -p User --value "$svc" 2>/dev/null)" || v=""
    if [ "$v" = "$owner" ]; then _fs_ok "the service runs as $owner, the instance's user"
    else _fs_bad "the service runs as '${v:-root}', the instance belongs to $owner"; fi
    v="$(systemctl show -p Environment --value "$svc" 2>/dev/null)" || v=""
    case " $v " in
      *" SOVEREIGN_INSTANCE=$E_TARGET "*) _fs_ok "the service files for this instance directory" ;;
      *) _fs_bad "the service does not point at $E_TARGET" ;;
    esac
    # The acceptance: a run the timer started. This timer keeps no stamp, so a
    # trigger time here is a real run since the machine started.
    v="$(systemctl show -p LastTriggerUSec --value "$timer" 2>/dev/null)" || v=""
    case "$v" in
      ''|n/a|0) _fs_bad "the timer has not started a run since the machine started" ;;
      *)        _fs_ok "the timer last started a run $v" ;;
    esac
    v="$(systemctl show -p Result --value "$svc" 2>/dev/null)" || v=""
    if [ "$v" = success ]; then _fs_ok "last run ended without an error"
    else _fs_bad "last run: ${v:-unknown}; in the admin terminal: journalctl -u $svc -n 30"; fi
  fi

  # 3. the documents
  jobs="$(find "$E_TARGET/outbox/jobs" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)"
  old="$(find "$E_TARGET/outbox/jobs" -maxdepth 1 -name '*.json' -mmin +$((FILING_STALE_HOURS * 60)) 2>/dev/null | wc -l)"
  if [ "$old" -gt 0 ]; then _fs_bad "$old document(s) waiting for more than $FILING_STALE_HOURS hours"
  else _fs_ok "$jobs document(s) waiting, none for long"; fi
  failed="$(_filing_sql 2>/dev/null <<<"SELECT count(*) FROM accounting_filings WHERE status = 'failed' AND dismissed_at IS NULL;")" || failed=""
  case "$failed" in
    0) _fs_ok "no failed filing open in the ERP" ;;
    ''|*[!0-9]*) _fs_nm "failed filings: the database did not answer" ;;
    *) _fs_bad "$failed failed filing(s) open in the ERP: the Finance page shows why" ;;
  esac

  if [ "$n" -eq 0 ]; then log "filing of $E_NAME in operation: 0 findings"
  else fail "filing of $E_NAME: $n finding(s)"; fi
  return "$n"
}
