# shellcheck shell=bash
# install.sh restore: one ERP instance from one snapshot of lib/backup.sh.
#
#   restore --from SOURCE [--snapshot ID] [--key-file FILE] [--answers FILE]
#
# SOURCE is a local backup directory or an rclone remote:path. Asked, or read
# from the answer file: TARGET_DIR, and ERP_REPO_URL in clone mode. Everything
# else comes from the snapshot: instance name, site host, ERP tag and commit,
# both generated secrets.
#
# Where the ERP code comes from follows ERP_SOURCE (E91), as in `new`:
#   clone  the snapshot's tag is cloned, and its commit must match. A snapshot
#          of an older tag restores at that tag; `upgrade` moves it on.
#   tree   (the extract, F34) the code is copied from this checkout's own tree.
#          The checkout carries exactly one ERP version, so the snapshot's must
#          be the same, else the run stops before writing anything and says
#          which version of the checkout to take. The disarm step uses the
#          ERP's arming script from that tree, as the clone path does.
#
# Order, and why:
#   1. Checksums, then the key, then the instance archive opens. Nothing is
#      written before all three hold: a damaged snapshot or a wrong key leaves
#      no trace.
#   2. A foreign machine (the snapshot was taken elsewhere) needs the egress
#      lock MEASURED as set before anything starts (E36): the database carries
#      another machine's jobs and addresses. On the same machine it is not
#      needed, and the run says so.
#   3. Target, the ERP code (clone at the snapshot's tag and commit, or a copy
#      of this checkout's tree), .env rendered from env.map with the snapshot's
#      secrets, bind sources, data.
#   4. Database only: start, load the dump, compare row counts with the dump's
#      own, disarm every channel. The instance starts unarmed even on its own
#      machine (E32): re-arming is the operator's step, in the UI.
#   5. The whole stack; health; migrations at head; /setup must say "done".
#
# Sourced by install.sh after backup.sh and egress.sh.

R_SHM="" R_STAGE="" R_FOREIGN=""

_restore_cleanup() {
  if [ -n "$R_SHM" ]; then
    find "$R_SHM" -type f -exec shred -u {} + 2>/dev/null || true
    rm -rf "$R_SHM"
  fi
  [ -z "$R_STAGE" ] || rm -rf "$R_STAGE"
  backup_key_drop
  R_SHM="" R_STAGE=""
}

restore_main() {
  local rc=0
  _restore_run "$@" || rc=$?
  _restore_cleanup
  return "$rc"
}

# Rows per non-empty table, as the dump states them itself (pg_dump plain text:
# `COPY t (...) FROM stdin;`, one line per row, a lone `\.`) and as the database
# holds them. Harvested from instance A's restore drill: the dump is compared
# with itself, never with a live database that kept moving.
_dump_counts() {
  awk '
    /^COPY .* FROM stdin;$/ { t = $2; sub(/^public\./, "", t); n = 0; inc = 1; next }
    inc && /^\\\.$/         { print t "=" n; inc = 0; next }
    inc                     { n++ }
  ' | grep -v '=0$' | sort
}

_db_counts() {
  # shellcheck disable=SC2016  # expanded inside the container
  erp_compose exec -T postgres sh -c 'exec psql -qtAX -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL' | grep -v '=0$' | sort
SELECT table_name || '=' ||
       (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name),
        false, true, '')))[1]::text
  FROM information_schema.tables
 WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
SQL
}

_restore_db() {  # _restore_db SNAPDIR
  local d="$1" st want have
  # shellcheck disable=SC2016
  age -d -i "$B_KEY" "$d/db.sql.gz.age" | gunzip \
    | erp_compose exec -T postgres sh -c 'exec psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >/dev/null
  st="${PIPESTATUS[*]}"
  [ "$st" = "0 0 0" ] || { fail "loading the dump failed (age|gunzip|psql exit: $st)"; return 1; }
  want="$(age -d -i "$B_KEY" "$d/db.sql.gz.age" | gunzip | _dump_counts)"
  have="$(_db_counts)"
  if [ -z "$want" ] || [ "$want" != "$have" ]; then
    fail "row counts in the database differ from the dump's own:"
    diff <(printf '%s\n' "$want") <(printf '%s\n' "$have") | head -n 20 >&2
    return 1
  fi
  log "database loaded: every row of the dump arrived ($(printf '%s\n' "$want" | wc -l) non-empty tables, $(printf '%s\n' "$want" | awk -F= '{s += $2} END {print s}') rows)"
}

_restore_egress() {  # _restore_egress ORIGIN-MACHINE
  if [ "$1" != unknown ] && [ "$1" = "$(backup_machine)" ]; then
    log "same machine as the snapshot: no egress lock needed"; return 0
  fi
  R_FOREIGN=1
  log "foreign machine (the snapshot was taken on another one, or that one is unknown): the egress lock must hold before the first start"
  case "$(egress_probe)" in
    locked) log "egress lock measured: a container's new connection to the outside was refused" ;;
    open)
      fail "egress lock NOT set: a container reached the outside"
      human "sudo $ROOT/install.sh egress set   then run this restore again"; return 1 ;;
    *)
      fail "egress lock NOT measured (the probe was inconclusive); not starting on foreign data"
      human "sudo $ROOT/install.sh egress set && sudo $ROOT/install.sh egress check   then run this restore again"; return 1 ;;
  esac
}

# _restore_tree_version TAG COMMIT SOURCE — tree mode (F34): may this checkout
# restore a snapshot of ERP TAG? Only its own version: the extract carries one
# ERP, and a dump of another version against it would either migrate on the
# first start (newer code) or meet a schema it does not know (older code), with
# no way back to the code the data was written by. Runs before any question and
# before anything is written.
_restore_tree_version() {
  local tag="$1" commit="$2" src="$3" here
  if [ "$tag" != "$ERP_TAG" ]; then
    fail "the snapshot was taken at version $tag, this checkout carries $ERP_TAG; a restore needs the same version (nothing written)"
    human "the commit of version $tag in this repository's history: git -C $ROOT log --format='%h %s' | grep -x '[0-9a-f]* Extract $tag'"
    human "clone this repository again, check out that commit there, restore from it; ./install.sh upgrade from this checkout moves the instance on afterwards"
    return 1
  fi
  here="$(erp_commit)"
  case "$src" in
    tree)
      [ "$commit" = "$here" ] || log "version $tag, taken from checkout commit ${commit:0:12}, this checkout is at ${here:0:12}: the same version, another commit of it" ;;
    *)
      log "version $tag, from an instance that cloned the ERP at that tag; its code here is this checkout's tree of the same version" ;;
  esac
}

_restore_run() {
  local from="" id="" keyfile="" answers="" d krc=0 item key q how origin tag commit src line k extra=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --from)     from="${2:-}"; shift 2 ;;
      --snapshot) id="${2:-}"; shift 2 ;;
      --key-file) keyfile="${2:-}"; shift 2 ;;
      --answers)  answers="${2:-}"; shift 2 ;;
      *)          fail "unknown argument $1"; return 64 ;;
    esac
  done
  [ -n "$from" ] || { fail "restore needs --from (a backup directory or remote:path)"; return 64; }
  [ -z "$answers" ] || answers_load "$answers" || return 1
  erp_conf || return 1; backup_conf
  local need=(age age-keygen gunzip tar sha256sum docker curl ss)
  [ "$ERP_SOURCE" = tree ] || need+=(git)
  erp_tools "${need[@]}" || return 1

  # 1. snapshot, checksums, key, instance archive. Nothing written yet.
  if _is_remote "$from"; then
    erp_tools rclone || return 1
    from="${from%/}"
    [ -n "$id" ] || id="$(_snap_ids_remote "$from" | tail -n1)"
    [ -n "$id" ] || { fail "no snapshot at $from"; return 1; }
    R_STAGE="$(mktemp -d)" || return 1
    rclone copy "$from/$id" "$R_STAGE" >/dev/null 2>&1 || { fail "download of $from/$id failed"; return 1; }
    d="$R_STAGE"
  else
    from="${from%/}"
    [ -n "$id" ] || id="$(_snap_ids_local "$from" | tail -n1)"
    [ -n "$id" ] || { fail "no snapshot in $from"; return 1; }
    d="$from/$id"
  fi
  log "restoring snapshot $id from $from"
  snap_intact "$d" || { fail "no restore from a damaged or incomplete snapshot; nothing written"; return 1; }
  log "checksums match"
  backup_key_load "$keyfile" || krc=$?
  [ "$krc" -ne 2 ] || { fail "restore needs the private key: --key-file FILE, or a terminal to paste it into"; return 1; }
  [ "$krc" -eq 0 ] || return 1
  snap_key_matches "$d" || { fail "nothing written"; return 1; }
  R_SHM="$(with_umask 077 mktemp -d -p "${SOVEREIGN_SHM:-/dev/shm}" sovereign-restore.XXXXXX)" || return 1
  age -d -i "$B_KEY" "$d/instance.tar.gz.age" | tar -xzf - -C "$R_SHM" \
    || { fail "the instance archive does not open with this key; nothing written"; return 1; }
  for k in "${BACKUP_INSTANCE_FILES[@]}" origin; do
    [ -f "$R_SHM/$k" ] || { fail "the snapshot's instance archive has no $k"; return 1; }
  done
  origin="$R_SHM/origin"
  E_NAME="$(cat "$R_SHM/.sovereign-erp")"
  _erp_yml_network "$R_SHM/instance.yml"
  tag="$(_kv erp_tag "$origin")"; commit="$(_kv erp_commit "$origin")"
  # Snapshots from before EX-1 carry no source line: those instances cloned.
  src="$(erp_yml_get source "$R_SHM/instance.yml")"; src="${src:-clone}"
  { [ -n "$E_NAME" ] && [ -n "$E_HOST" ] && [ -n "$tag" ] && [ -n "$commit" ]; } \
    || { fail "the snapshot does not say which instance, host or ERP version it holds"; return 1; }
  log "instance $E_NAME, site host $E_HOST, ERP $tag ($commit, $src)"
  # Tree mode: the version is settled before a single question is asked.
  if [ "$ERP_SOURCE" = tree ]; then _restore_tree_version "$tag" "$commit" "$src" || return 1; fi

  # 2. where to, and may it start here?
  for item in "${ERP_ASK[@]}"; do
    IFS='|' read -r key q how <<<"$item"
    case "$key" in
      TARGET_DIR) answer_get "$key" "$q" "$how" || return 1 ;;
      # The extract carries the ERP itself: there is no repository to name.
      ERP_REPO_URL) [ "$ERP_SOURCE" = tree ] || answer_get "$key" "$q" "$how" || return 1 ;;
    esac
  done
  E_TARGET="${ANSWER[TARGET_DIR]%/}"
  # shellcheck disable=SC2034  # read by erp_tag_check and erp_clone
  E_URL="${ANSWER[ERP_REPO_URL]:-}"
  _erp_paths
  if [ -e "$E_TARGET" ] && { [ ! -d "$E_TARGET" ] || [ -n "$(ls -A "$E_TARGET")" ]; }; then
    fail "$E_TARGET exists and is not empty; a restore goes into an empty or new directory"; return 1
  fi
  if docker volume inspect "${E_NAME}_postgres_data" >/dev/null 2>&1; then
    fail "database volume ${E_NAME}_postgres_data exists; remove it on purpose before restoring over it"
    human "docker volume rm ${E_NAME}_postgres_data   (only if that database is meant to go)"
    return 1
  fi
  [ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$E_NAME")" ] \
    || { fail "containers of project $E_NAME exist on this machine"; return 1; }
  if [ "$ERP_SOURCE" = clone ]; then
    [ "$tag" = "$ERP_TAG" ] || warn "the snapshot was taken at ERP $tag, this installer pins $ERP_TAG: restoring at $tag; afterwards ./install.sh upgrade $E_TARGET moves it on"
    ERP_TAG="$tag"
  fi
  erp_tag_check || return 1
  _restore_egress "$(_kv machine "$origin")" || return 1
  # The public name points at the machine the snapshot came from, and the egress
  # lock keeps the proxy from asking for a certificate: a copy elsewhere would
  # have none and answer nobody. It starts on its own CA instead.
  if [ -n "$R_FOREIGN" ] && [ "$E_PUBCERT" = yes ]; then
    E_PUBCERT=no
    warn "the instance had a public certificate for $E_HOST; on this machine it starts with its own certificate instead"
    human "only if this machine takes over for good: point the name and the router's port 443 at it, then ./install.sh new again with ERP_PUBLIC_CERT=yes"
  fi

  # 3. writing starts here.
  install -d -m 750 "$E_TARGET" || return 1
  printf '%s\n' "$E_NAME" | write_file_mode 640 "$E_MARK" || return 1
  write_secret_file "$E_ENV" 600 <"$R_SHM/.env" || { fail "writing $E_ENV failed"; return 1; }
  write_file_mode 640 "$E_TARGET/backup.conf" <"$R_SHM/backup.conf" || return 1
  erp_clone || return 1
  if [ "$ERP_SOURCE" = clone ]; then
    [ "$(git -C "$E_CLONE" rev-parse HEAD)" = "$commit" ] \
      || { fail "tag $tag now points at $(git -C "$E_CLONE" rev-parse --short HEAD), the snapshot was taken at $commit"; return 1; }
  fi
  erp_prefix || return 1
  erp_secrets || return 1
  erp_render_env || return 1
  while IFS= read -r line; do
    case "$line" in ''|'#'*) continue ;; esac
    k="${line%%=*}"
    printf '%s' "$E_ENV_TEXT" | grep -q "^$k=" || extra+=" $k"
  done <"$R_SHM/.env"
  [ -z "$extra" ] || warn "the snapshot's .env held settings env.map does not write; not restored:$extra"
  erp_write_env || return 1
  erp_dirs || return 1
  erp_instance_yml || return 1
  _restore_tree "$d" || return 1
  age -d -i "$B_KEY" "$d/data.tar.gz.age" | tar -xzf - -C "$E_CLONE" \
    || { fail "restoring the data directory failed"; return 1; }
  log "data restored: $(find "$E_CLONE/$BACKUP_DATA_NAME" -type f | wc -l) files"

  # 4. database only, then unarmed.
  erp_tools ss || return 1
  erp_ports || return 1
  erp_compose up -d postgres || { fail "starting the database failed"; return 1; }
  erp_db_wait || return 1
  _restore_db "$d" || return 1
  erp_arm --disarm all >/dev/null || { fail "disarming the restored instance failed; the backend is NOT started"; return 1; }
  log "every channel disarmed before the first backend start"

  # 5. the whole stack.
  log "starting stack $E_NAME (the first build takes minutes)"
  erp_compose up -d --build || { fail "compose up failed"; return 1; }
  erp_wait_health || return 1
  erp_verify restored || return 1
  erp_arm --status | sed 's/^/[sovereign]   /'
  bot_next_steps
  log "done: instance $E_NAME restored from $id, unarmed"
  human "check the data, then arm channels one by one in the UI (Settings, Instance), each after its test"
  [ -z "$R_FOREIGN" ] || human "when you are done checking: sudo $ROOT/install.sh egress lift"
  human "the backup settings came back with it, the timer did not (a host unit is never in a snapshot):"
  human "sudo $ROOT/services/backup/timer-install.sh $E_TARGET"
  # The folders came back; on a new machine neither the storage's sign-in nor
  # the permission to file did (lib/filing.sh: filing.conf names its machine).
  [ ! -f "$E_TARGET/filing.conf" ] || human "this instance filed documents into accounting folders: ./install.sh filing init $E_TARGET connects them on this machine"
  # Same rule for the public name (lib/dyndns.sh). Said as a warning: on a
  # machine used for a rehearsal it would pull the real name to the copy.
  [ ! -f "$E_TARGET/dyndns.conf" ] || human "a public name followed this instance's line. Same machine: install its timer again (sudo $ROOT/services/dyndns/timer-install.sh $E_TARGET). Another machine: ./install.sh dyndns init $E_TARGET, and ONLY if it takes over for good"
}

# _restore_tree SNAPDIR — the instance tree (format 2) into the new instance
# directory, extracted as this user: files the container once wrote as root
# come back owned by the instance's user. The ERP clone and the instance files
# are refused on extraction too, even though the tree never holds them: a
# restore must not let an archive overwrite the .env it just wrote. Then the
# bind sources get owner and mode as `new` sets them (erp_dirs, E35).
_restore_tree() {
  local d="$1" ex n
  if [ ! -f "$d/tree.tar.gz.age" ]; then
    warn "format $(_kv format "$d/manifest") snapshot: it holds no instance tree (intake, outbox, ai-state, ...); those directories start empty"
    return 0
  fi
  mapfile -t ex < <(_tree_excludes)
  age -d -i "$B_KEY" "$d/tree.tar.gz.age" \
    | tar -xzf - -C "$E_TARGET" --anchored --no-wildcards "${ex[@]}" --no-same-owner \
    || { fail "restoring the instance tree failed"; return 1; }
  erp_dirs >/dev/null || { fail "setting owner and mode of the bind sources failed"; return 1; }
  n="$(cd "$E_TARGET" && find . -path ./erp -prune -o -type f -print | grep -cvxF -e ./.env -e ./instance.yml -e ./.sovereign-erp -e ./backup.conf)"
  log "instance tree restored: $n files (bind sources owned by $(id -un), mode 750)"
}
