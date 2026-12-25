# shellcheck shell=bash
# Backup of one ERP instance (roadmap 6). Engine (E61): pg_dump and tar,
# encrypted with age to a recipient, copied off-site with rclone.
#
#   backup init   DIR [--answers FILE]    local directory, off-site target, key
#   backup now    DIR [--label NAME]      one snapshot, then the off-site copy
#   backup run    DIR                     what the timer calls: now, retention, status
#   backup status DIR                     read-only check; exit code = number of findings
#   backup list   DIR                     local and off-site snapshots
#   backup verify DIR [--snapshot ID] [--remote] [--key-file FILE]
#
# DIR is an instance directory `install.sh new` set up. One snapshot is a
# directory named by its UTC time (plus `-NAME` when labelled), holding
#   db.sql.gz.age        pg_dump of the instance database
#   data.tar.gz.age      the ERP's data directory, minus the exclude list
#   instance.tar.gz.age  .env (the data key, E33), instance.yml, marker,
#                        backup.conf, and `origin` (machine, ERP tag and commit)
#   tree.tar.gz.age      the rest of the instance directory, minus the exclude
#                        list (format 2, BACKUP-2): intake, outbox, ai-state, ...
#   manifest             format, snapshot id, recipient, file list
#   SHA256SUMS           of the files above, written last
# Only manifest and SHA256SUMS are plain text; neither names the instance.
# A directory without SHA256SUMS is an interrupted run, never a snapshot.
#
# Retention (BACKUP-2) runs only after a successful run, and never deletes the
# newest snapshot a key has opened (`verify` with the key records it in
# BACKUP_DIR/.verified) or a labelled one. `run` writes the ERP's status file
# (<instance>/status/backup-status.json, schema 1) last, on every outcome.
#
# Encryption is asymmetric: this machine holds the recipient (public key) and
# writes snapshots it cannot read. Whoever takes the machine or the off-site
# account gets ciphertext. The private key exists where the operator keeps it;
# `init` shows it once and makes the operator paste it back.
#
# Sourced by install.sh after erp.sh. Needs $ROOT.

BACKUP_SVC="$ROOT/services/backup"
BACKUP_TARGETS="$ROOT/backup/targets/targets.def"
MACHINE_ID="${MACHINE_ID:-/etc/machine-id}"
# A snapshot id: UTC time, optionally `-label`. Unlabelled ones rotate,
# labelled ones (a backup before a migration) are kept until removed by hand.
SNAP_RE='^[0-9]{8}T[0-9]{6}Z(-[a-z0-9][a-z0-9-]{0,39})?$'
SNAP_PLAIN_RE='^[0-9]{8}T[0-9]{6}Z$'
UNIT_DIR="${SOVEREIGN_UNIT_DIR:-/etc/systemd/system}"

declare -gA BCONF=()
B_KEY="" B_KEY_TMP="" B_WARN=0 B_STARTED_BY=manual

# The files of a snapshot in format F, in manifest order.
backup_files() {  # backup_files FORMAT
  case "$1" in
    1) printf '%s\n' db.sql.gz.age data.tar.gz.age instance.tar.gz.age ;;
    2) printf '%s\n' db.sql.gz.age data.tar.gz.age instance.tar.gz.age tree.tar.gz.age ;;
    *) return 1 ;;
  esac
}

backup_conf() {
  # shellcheck source=services/backup/backup.conf
  . "$BACKUP_SVC/backup.conf"
}

# ── settings ─────────────────────────────────────────────────────────────────

# <instance>/backup.conf: KEY=value, parsed like an answer file, never sourced.
backup_conf_read() {
  local line n=0
  BCONF=()
  # shellcheck disable=SC2153  # E_TARGET is erp_open's, not a misspelt B_TARGET
  [ -r "$1" ] || { fail "$1 not readable"; human "./install.sh backup init $E_TARGET"; return 1; }
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1)); line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue ;; esac
    [[ "$line" =~ ^[A-Z][A-Z0-9_]*= ]] || { fail "$1 line $n: expected KEY=value"; return 1; }
    BCONF[${line%%=*}]="${line#*=}"
  done <"$1"
}

_remote_validator() { if [ "$1" = local ]; then printf abspath; else printf remote; fi; }

backup_conf_check() {
  local pair key how why
  for pair in BACKUP_RECIPIENT:agepub BACKUP_DIR:abspath BACKUP_TARGET:target; do
    key="${pair%%:*}"; how="${pair#*:}"
    why="$(answer_valid "$how" "${BCONF[$key]:-}")" || { fail "backup.conf: $key: $why"; return 1; }
  done
  if [ "${BCONF[BACKUP_TARGET]}" != none ]; then
    why="$(answer_valid "$(_remote_validator "${BCONF[BACKUP_TARGET]}")" "${BCONF[BACKUP_REMOTE]:-}")" \
      || { fail "backup.conf: BACKUP_REMOTE: $why"; return 1; }
  fi
  # Keys a BACKUP-1 file does not have: the default applies, stated by `status`.
  for pair in BACKUP_TIME:hhmm:"$BACKUP_TIME_DEFAULT" BACKUP_KEEP_LOCAL:count:"$BACKUP_KEEP_LOCAL_DEFAULT" \
              BACKUP_KEEP_OFFSITE:count:"$BACKUP_KEEP_OFFSITE_DEFAULT"; do
    IFS=: read -r key how why <<<"$pair"
    [ -n "${BCONF[$key]+set}" ] || BCONF[$key]="$why"
    why="$(answer_valid "$how" "${BCONF[$key]}")" || { fail "backup.conf: $key: $why"; return 1; }
  done
  B_RECIPIENT="${BCONF[BACKUP_RECIPIENT]}"
  B_DIR="${BCONF[BACKUP_DIR]%/}"
  B_TARGET="${BCONF[BACKUP_TARGET]}"
  B_REMOTE="${BCONF[BACKUP_REMOTE]:-}"
  B_REMOTE="${B_REMOTE%/}"
  B_TIME="${BCONF[BACKUP_TIME]}"
  B_KEEP_LOCAL="${BCONF[BACKUP_KEEP_LOCAL]}"
  B_KEEP_OFFSITE="${BCONF[BACKUP_KEEP_OFFSITE]}"
}

# backup_load DIR — instance and its backup settings, for now / list / verify.
backup_load() {
  erp_conf || return 1
  backup_conf
  erp_open "${1:-}" || return 1
  backup_conf_read "$E_TARGET/backup.conf" || return 1
  backup_conf_check
}

# ── targets ──────────────────────────────────────────────────────────────────

_target_row() {  # _target_row TYPE → "backend|tested|consent|setup"
  local t b ts c s
  while IFS='|' read -r t b ts c s; do
    t="$(_trim "$t")"
    case "$t" in ''|'#'*) continue ;; esac
    [ "$t" = "$1" ] || continue
    printf '%s|%s|%s|%s\n' "$(_trim "$b")" "$(_trim "$ts")" "$(_trim "$c")" "$(_trim "$s")"
    return 0
  done <"$BACKUP_TARGETS"
  return 1
}

_remote_backend() {  # the backend rclone has configured for remote NAME, or nothing
  rclone listremotes --long 2>/dev/null | awk -v n="$1:" '$1 == n {print $2}'
}

# rclone's browser step, led by the installer (targets.def, `consent`).
# rclone waits on 127.0.0.1:53682 of THIS machine, while the browser that gives
# the consent usually runs somewhere else and is sent back to 127.0.0.1 of ITS
# machine, where nothing listens. So the installer takes the consent link from
# rclone itself (its /auth answers with a redirect), shows it, and asks for the
# address the browser ends on; it hands that to rclone on this machine. The
# address is read hidden and handed over through stdin, never as an argument;
# rclone's own output, which ends with the token, goes to a RAM file and is
# shredded. Measured on the drill host, 2026-10-30.
OAUTH_PORT=53682

_oauth_create() {  # _oauth_create NAME ARGS
  local name="$1" args="$2" out pid state="" link url ok=""
  { [ -t 0 ] && [ -r /dev/tty ]; } || return 2
  if ss -ltnH "( sport = :$OAUTH_PORT )" 2>/dev/null | grep -q .; then
    fail "port $OAUTH_PORT is in use (another rclone waiting for a consent?)"; return 1
  fi
  out="$(with_umask 077 mktemp -p "${SOVEREIGN_SHM:-/dev/shm}" sovereign-rclone.XXXXXX)" || return 1
  # shellcheck disable=SC2086  # args is a word list from targets.def
  rclone config create "$name" $args </dev/null >"$out" 2>&1 &
  pid=$!
  # Interrupted, it would keep the port, and the next attempt would stop there.
  # shellcheck disable=SC2064  # these values, now
  trap "kill $pid 2>/dev/null; shred -u '$out' 2>/dev/null; printf '\n' >/dev/tty; exit 130" INT
  for _ in $(seq 1 40); do
    state="$(grep -oE "127\\.0\\.0\\.1:$OAUTH_PORT/auth\\?state=[A-Za-z0-9_-]+" "$out" | head -n1)"
    state="${state##*state=}"
    [ -n "$state" ] || ! kill -0 "$pid" 2>/dev/null || { sleep 0.25; continue; }
    break
  done
  [ -n "$state" ] && link="$(curl -s -o /dev/null -w '%{redirect_url}' "http://127.0.0.1:$OAUTH_PORT/auth?state=$state")"
  if [ -z "$state" ] || [[ "$link" != https://* ]]; then
    fail "rclone did not offer a browser consent for '$name' (is '${args%% *}' a backend of this rclone?)"
    kill "$pid" 2>/dev/null; trap - INT; shred -u "$out" 2>/dev/null || rm -f "$out"; return 1
  fi
  {
    printf '\n[sovereign] Open this link in a browser on any device, sign in to the account the\n'
    printf '[sovereign] files go to, and allow access:\n\n    %s\n\n' "$link"
    printf '[sovereign] The browser then shows an error such as "connection refused". That is\n'
    printf '[sovereign] expected. The code is not on that page, it is in its ADDRESS: copy the\n'
    printf '[sovereign] full address from the address bar (http://127.0.0.1:%s/?... or\n' "$OAUTH_PORT"
    printf '[sovereign] http://localhost:%s/?...) and\n' "$OAUTH_PORT"
    printf '[sovereign] paste it here. Do not send it to anyone: it is valid for a few minutes.\n'
    printf '[sovereign] Nothing appears while you paste. Press Enter once, then wait.\n'
  } >/dev/tty
  for _ in 1 2 3; do
    IFS= read -rs -p "[sovereign] address from the browser (hidden): " url </dev/tty || break
    printf '\n' >/dev/tty
    # Google sends the browser to 127.0.0.1, Microsoft and Dropbox to localhost
    # (measured with rclone 1.60.1). It is the same listener; rclone has it on
    # 127.0.0.1 only, so that is where the address is handed over.
    url="${url/#http:\/\/localhost:/http://127.0.0.1:}"
    case "$url" in
      "http://127.0.0.1:$OAUTH_PORT/?"*"state=$state"*"code="*|"http://127.0.0.1:$OAUTH_PORT/?"*"code="*"state=$state"*)
        log "address received; finishing the connection (up to two minutes)"
        printf 'url = "%s"\n' "$url" | curl -s --max-time 60 -o /dev/null -K - && ok=1
        break ;;
      '') break ;;
      *) warn "that is not the address this consent ends on (http://127.0.0.1:$OAUTH_PORT/?state=...&code=...); try again" ;;
    esac
  done
  url=""
  if [ -n "$ok" ]; then
    for _ in $(seq 1 120); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  fi
  if kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null; ok=""; fi
  wait "$pid" 2>/dev/null || ok=""
  trap - INT
  shred -u "$out" 2>/dev/null || rm -f "$out"
  { [ -n "$ok" ] && [ -n "$(_remote_backend "$name")" ]; } \
    || { fail "the consent for '$name' did not complete; no remote created"; return 1; }
  log "remote '$name' created after the browser consent (its token is in rclone's config, mode 600; it was not shown)"
}

# _onedrive_drive NAME — a OneDrive remote needs to know WHICH drive. rclone takes
# the first one Microsoft lists; for a personal account that can be an internal
# one that cannot be opened, and `config create` then asks itself the same
# question without end (instance B, 2026-12-19: six drives, the real one third).
# So the consent ends after the sign-in (targets.def), and the account's own
# default drive is asked for here. It also completes a connection whose setup
# was interrupted in between. The token goes to curl on stdin and is not shown.
_onedrive_drive() {
  local name="$1" show answer id type
  show="$(rclone config show "$name" 2>/dev/null)" || show=""
  ! grep -qE '^drive_id = .' <<<"$show" || return 0
  # shellcheck disable=SC2016  # $select is Microsoft's, not the shell's
  answer="$(sed -n 's/^token = .*"access_token":"\([^"]*\)".*/header = "Authorization: Bearer \1"/p' <<<"$show" \
    | curl -s --max-time 60 -K - 'https://graph.microsoft.com/v1.0/me/drive?$select=id,driveType')" || answer=""
  show=""
  id="$(sed -n 's/.*"id":"\([^"]*\)".*/\1/p' <<<"$answer")"
  type="$(sed -n 's/.*"driveType":"\([^"]*\)".*/\1/p' <<<"$answer")"
  if [ -z "$id" ] || [ -z "$type" ] \
     || ! rclone config update "$name" "drive_id=$id" "drive_type=$type" --non-interactive </dev/null >/dev/null 2>&1; then
    fail "the sign-in to '$name' is there, but Microsoft did not name its drive"
    human "rclone config delete $name, then this command again (it leads a new sign-in)"
    return 1
  fi
  log "'$name' uses the account's own OneDrive ($type)"
}

# _remote_ready TYPE LOCATION [CONSENT] — rclone present and knowing the
# backend, and the remote there or created through the led consent. CONSENT
# replaces the table's rclone arguments (lib/filing.sh). The installer never
# asks for a credential (E31, E74).
_remote_ready() {
  local type="$1" loc="${2%/}" row backend consent setup name have rc=0
  row="$(_target_row "$type")" || { fail "unknown target type $type"; return 1; }
  IFS='|' read -r backend _ consent setup <<<"$row"
  [ -z "${3:-}" ] || consent="$3"
  command -v rclone >/dev/null 2>&1 || { fail "rclone is not installed"; human "sudo apt-get install -y rclone"; return 1; }
  if [ "$backend" != '*' ] && [ "$backend" != - ] \
     && ! rclone help backends 2>/dev/null | awk '{print $1}' | grep -qx "$backend"; then
    fail "the installed rclone ($(rclone version 2>/dev/null | head -n1)) has no '$backend' backend"
    human "${setup//<name>/${loc%%:*}}"
    return 1
  fi
  if [ "$type" != local ]; then
    name="${loc%%:*}"
    have="$(_remote_backend "$name")"
    if [ -z "$have" ] && [ "$consent" != - ]; then
      log "remote '$name' does not exist yet: leading its browser consent"
      _oauth_create "$name" "$consent"; rc=$?
      [ "$rc" -ne 2 ] || fail "remote '$name' does not exist, and its browser consent needs a terminal"
      [ "$rc" -eq 0 ] || { human "${setup//<name>/$name}"; return 1; }
      have="$(_remote_backend "$name")"
    fi
    if [ -z "$have" ]; then
      fail "rclone has no remote '$name'"
      human "${setup//<name>/$name}"
      return 1
    fi
    if [ "$backend" != '*' ] && [ "$have" != "$backend" ]; then
      fail "remote '$name' is of type '$have'; target type '$type' needs '$backend'"; return 1
    fi
    if [ "$have" = onedrive ]; then _onedrive_drive "$name" || return 1; fi
  fi
}

# _target_probe LOCATION — a small file written, read back and deleted there.
_target_probe() {
  local loc="${1%/}" probe back rc=0
  probe=".sovereign-probe-$(_gen_hex 6)"
  # F8 (FIX-1): on a cloud drive this ran one to two minutes without a line.
  log "probing $loc: write, read back, delete (can take minutes on a cloud drive)"
  back="$(printf '%s\n' "$probe" | rclone rcat "$loc/$probe" 2>&1 && rclone cat "$loc/$probe" 2>&1)" || rc=$?
  rclone deletefile "$loc/$probe" >/dev/null 2>&1 || warn "probe file $loc/$probe could not be deleted"
  if [ "$rc" -ne 0 ] || [ "$back" != "$probe" ]; then
    fail "probe on $loc failed: $(printf '%s\n' "$back" | tail -n1)"; return 1
  fi
}

# _target_check TYPE LOCATION — the backup's off-site target, ready and proven.
_target_check() {
  local type="$1" loc="${2%/}" tested
  [ "$type" = none ] && return 0
  _remote_ready "$type" "$loc" || return 1
  IFS='|' read -r _ tested _ <<<"$(_target_row "$type")"
  [ "$tested" = yes ] || warn "target type '$type': no restore from it proven by this project yet; the probe below is the only proof"
  _target_probe "$loc" || return 1
  log "off-site target $type at $loc: probe written, read back, deleted"
}

# ── keys ─────────────────────────────────────────────────────────────────────

# Harvested from instance A's keygen (ERP recovery runbook §0): the private key
# lives in a variable and on the operator's screen, never on a disk here. The
# operator pastes it back, as the only proof that the saved copy is complete,
# and a probe is decrypted with the PASTED key, not the generated one.
_key_ceremony() {
  local material secret pub pasted probe out
  { [ -t 0 ] && [ -r /dev/tty ]; } || {
    fail "making a key needs a terminal (an existing key: BACKUP_RECIPIENT=age1... in the answer file)"; return 1
  }
  material="$(age-keygen 2>/dev/null)" || { fail "age-keygen failed"; return 1; }
  secret="$(printf '%s\n' "$material" | grep -m1 '^AGE-SECRET-KEY-1')" || secret=""
  material=""
  pub="$(printf '%s\n' "$secret" | age-keygen -y 2>/dev/null)" || pub=""
  { [ -n "$secret" ] && [ -n "$pub" ]; } || { fail "age-keygen gave no usable key pair"; return 1; }
  {
    printf '\n[sovereign] PRIVATE BACKUP KEY of instance %s. Shown once, stored nowhere on this machine:\n\n' "$E_NAME"
    printf '    %s\n\n' "$secret"
    printf '[sovereign] Put it into your password manager now. Without it, no snapshot of this instance can be opened.\n'
  } >/dev/tty
  IFS= read -rs -p "[sovereign] Paste it back from the password manager: " pasted </dev/tty
  # Screen and scrollback cleared at once, on either path: whatever an operator
  # copies out of this terminal afterwards cannot carry the key (BACKUP-1: the
  # output of a run, key included, was pasted into a chat).
  printf '\033[H\033[2J\033[3J' >/dev/tty
  log "screen and scrollback cleared, so the private key is no longer on it"
  if [ "$pasted" != "$secret" ]; then
    secret=""; pasted=""
    fail "what you pasted is not the key shown; nothing written. Run init again (the key shown is now worthless)"
    return 1
  fi
  probe="sovereign-backup-probe-$(_gen_hex 8)"
  out="$(printf '%s' "$probe" | age -r "$pub" | age -d -i <(printf '%s\n' "$pasted") 2>/dev/null)" || out=""
  secret=""; pasted=""
  [ "$out" = "$probe" ] || { fail "encrypting worked, decrypting with the pasted key did not; nothing written"; return 1; }
  B_RECIPIENT="$pub"
  log "key pair made; the pasted key opened a probe. Recipient: $pub"
  human "if this terminal keeps a history of its own (tmux, screen, a session log), the key is in it: clear that too"
}

# backup_key_load [FILE] — the private key into B_KEY: from FILE, or pasted
# into a RAM file (E35: read -rs, /dev/shm, shredded by backup_key_drop). Never
# an argument value. Returns 2 when there is no key to be had (no FILE, no
# terminal), so a caller can say what that means for it.
backup_key_load() {
  local file="${1:-}" k shm="${SOVEREIGN_SHM:-/dev/shm}"
  if [ -n "$file" ]; then
    [ -r "$file" ] || { fail "key file $file not readable"; return 1; }
    B_KEY="$file"
  elif [ -t 0 ]; then
    IFS= read -rs -p "[sovereign] Paste the private backup key (AGE-SECRET-KEY-1...): " k
    printf '\n' >&2
    B_KEY="$(with_umask 077 mktemp -p "$shm" sovereign-key.XXXXXX)" || return 1
    B_KEY_TMP="$B_KEY"
    printf '%s\n' "$k" >"$B_KEY"; k=""
  else
    return 2
  fi
  grep -qE '^AGE-SECRET-KEY-1[0-9A-Z]{58}$' "$B_KEY" \
    || { fail "that is not an age private key (one line, AGE-SECRET-KEY-1...)"; return 1; }
}

backup_key_drop() {
  [ -z "$B_KEY_TMP" ] || shred -u "$B_KEY_TMP" 2>/dev/null || rm -f "$B_KEY_TMP"
  B_KEY_TMP=""; B_KEY=""
}

# ── snapshots ────────────────────────────────────────────────────────────────

_kv() { sed -n "s/^$1=//p" "$2" 2>/dev/null | head -n1; }
_size() { du -h "$1" | cut -f1; }

backup_machine() {  # this machine, hashed (E28's input, not its hash)
  local id
  id="$(tr -d '[:space:]' <"$MACHINE_ID" 2>/dev/null)" || id=""
  if [ -n "$id" ]; then printf 'sovereign-backup:%s' "$id" | sha256sum | cut -c1-64; else printf unknown; fi
}

_snap_ids_local() {  # complete or not, oldest first (the names sort by time)
  local d
  for d in "$1"/*/; do
    d="${d%/}"; d="${d##*/}"
    [[ "$d" =~ $SNAP_RE ]] && printf '%s\n' "$d"
  done
  return 0
}

_snap_ids_remote() {
  local -x LC_ALL=C
  rclone lsf --dirs-only "$1" 2>/dev/null | sed 's:/$::' | grep -E "$SNAP_RE" | sort
}

_is_remote() { [[ "$1" != /* ]]; }

# snap_intact DIR — manifest and SHA256SUMS present, format known, every file
# covered, every checksum matching. Needs no key: it runs before one is asked
# for, so a damaged snapshot is refused before anything is decrypted.
snap_intact() {
  local d="$1" f fmt files out want
  [ -f "$d/SHA256SUMS" ] || { fail "$d: no SHA256SUMS, an interrupted run and not a snapshot"; return 1; }
  [ -f "$d/manifest" ] || { fail "$d: no manifest"; return 1; }
  fmt="$(_kv format "$d/manifest")"
  case " $BACKUP_FORMATS_READ " in
    *" $fmt "*) ;;
    *) fail "$d: format '$fmt'; this installer reads formats $BACKUP_FORMATS_READ"; return 1 ;;
  esac
  files="$(_kv files "$d/manifest")"
  want="$(backup_files "$fmt" | tr '\n' ' ')"; want="${want% }"
  [ "$files" = "$want" ] || { fail "$d: manifest lists '$files'"; return 1; }
  for f in $want manifest; do
    grep -qE "^[0-9a-f]{64}  $f\$" "$d/SHA256SUMS" || { fail "$d: SHA256SUMS does not cover $f"; return 1; }
  done
  out="$(cd "$d" && sha256sum --check --strict --quiet SHA256SUMS 2>&1)" \
    || { fail "$d: checksum mismatch, the snapshot is damaged: $(printf '%s\n' "$out" | head -n3 | tr '\n' ' ')"; return 1; }
}

# The key's public half must be the recipient the snapshot names. Says which
# key it got, so "wrong key" and "damaged" are not the same message.
snap_key_matches() {
  local want have
  want="$(_kv recipient "$1/manifest")"
  have="$(age-keygen -y "$B_KEY" 2>/dev/null)" || have=""
  { [ -n "$have" ] && [ "$have" = "$want" ]; } \
    || { fail "wrong key: it belongs to ${have:-nothing readable}, this snapshot was encrypted for $want"; return 1; }
}

# snap_open_check DIR — every file decrypts and has the shape a restore needs.
snap_open_check() {
  local d="$1" st n t
  age -d -i "$B_KEY" "$d/db.sql.gz.age" | gunzip | tail -n 5 | grep -q 'PostgreSQL database dump complete'
  st="${PIPESTATUS[*]}"
  [ "$st" = "0 0 0 0" ] || { fail "database dump: does not decrypt to a complete dump (age|gunzip|tail|grep: $st)"; return 1; }
  # PIPESTATUS does not reach out of $( ): the subshell's status is pipefail's.
  n="$(set -o pipefail; age -d -i "$B_KEY" "$d/data.tar.gz.age" | tar -tzf - | wc -l)" \
    || { fail "data archive: does not decrypt to a readable archive"; return 1; }
  [ "$(age -d -i "$B_KEY" "$d/instance.tar.gz.age" | tar -xzOf - .env | grep -cE '^(POSTGRES_PASSWORD|SECRET_KEY)=.+')" = 2 ] \
    || { fail "instance archive: .env without both generated secrets"; return 1; }
  if [ -f "$d/tree.tar.gz.age" ]; then
    t="$(set -o pipefail; age -d -i "$B_KEY" "$d/tree.tar.gz.age" | tar -tzf - | { grep -cv '/$' || true; })" \
      || { fail "tree archive: does not decrypt to a readable archive"; return 1; }
    log "contents: complete dump, data archive with $n entries, .env with both generated secrets, instance tree with $t files"
  else
    log "contents: complete dump, data archive with $n entries, .env with both generated secrets (format 1: no instance tree)"
  fi
}

_snap_write() {  # _snap_write DIR ID
  local d="$1" id="$2" st e tmp ex=()
  # The container's own POSTGRES_USER / POSTGRES_DB: no database name is spelled here.
  # shellcheck disable=SC2016  # expanded inside the container
  erp_compose exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges' \
    | gzip -9 | age -r "$B_RECIPIENT" -o "$d/db.sql.gz.age"
  st="${PIPESTATUS[*]}"
  [ "$st" = "0 0 0" ] || { fail "database dump failed (pg_dump|gzip|age exit: $st)"; return 1; }
  log "database dumped ($(_size "$d/db.sql.gz.age"))"

  for e in "${BACKUP_DATA_EXCLUDE[@]}"; do ex+=("--exclude=$BACKUP_DATA_NAME/$e"); done
  erp_compose exec -T "$BACKUP_DATA_SERVICE" tar -C "$BACKUP_DATA_PARENT" "${ex[@]}" -czf - "$BACKUP_DATA_NAME" \
    | age -r "$B_RECIPIENT" -o "$d/data.tar.gz.age"
  st="${PIPESTATUS[*]}"
  [ "$st" = "0 0" ] || { fail "data archive failed (tar|age exit: $st)"; return 1; }
  log "data archived ($(_size "$d/data.tar.gz.age"); excluded: ${BACKUP_DATA_EXCLUDE[*]})"

  tmp="$(mktemp -d)"
  {
    printf 'format=%s\n' "$BACKUP_FORMAT"
    printf 'snapshot=%s\n' "$id"
    printf 'machine=%s\n' "$(backup_machine)"
    printf 'erp_tag=%s\n' "$(erp_yml_get tag "$E_TARGET/instance.yml")"
    printf 'erp_commit=%s\n' "$(erp_yml_get commit "$E_TARGET/instance.yml")"
  } >"$tmp/origin"
  tar -czf - -C "$E_TARGET" "${BACKUP_INSTANCE_FILES[@]}" -C "$tmp" origin \
    | age -r "$B_RECIPIENT" -o "$d/instance.tar.gz.age"
  st="${PIPESTATUS[*]}"
  rm -rf "$tmp"
  [ "$st" = "0 0" ] || { fail "instance archive failed (tar|age exit: $st)"; return 1; }
  log "instance files archived (.env with the data key, instance.yml, marker, backup.conf)"

  _snap_tree "$d" || return 1

  local files
  mapfile -t files < <(backup_files "$BACKUP_FORMAT")
  {
    printf 'format=%s\n' "$BACKUP_FORMAT"
    printf 'snapshot=%s\n' "$id"
    printf 'recipient=%s\n' "$B_RECIPIENT"
    printf 'files=%s\n' "${files[*]}"
  } >"$d/manifest"
  ( cd "$d" && sha256sum "${files[@]}" manifest >SHA256SUMS.part && mv SHA256SUMS.part SHA256SUMS ) \
    || { fail "writing checksums failed"; return 1; }
}

# The tree excludes, as tar arguments: anchored at the instance directory and
# literal, so `erp` drops ./erp and never a directory named erp further down.
_tree_excludes() {
  local e
  for e in "${BACKUP_TREE_EXCLUDE[@]}" "${BACKUP_INSTANCE_FILES[@]}"; do
    printf '%s\n' "--exclude=./$e"
  done
}

# The instance tree (format 2): the instance directory as it is, minus the
# exclude list. Read on the host as the instance's user: every bind source is
# created as that user (E35), and a file the user cannot read stops the run by
# name instead of leaving it out. tar exit 1 ("file changed as we read it",
# e.g. the intake mirror writing) is a warning: the archive is complete, the
# changed file may be in it in either state.
_snap_tree() {  # _snap_tree DIR
  local d="$1" st ex
  mapfile -t ex < <(_tree_excludes)
  tar -C "$E_TARGET" --anchored --no-wildcards "${ex[@]}" -czf - . \
    | age -r "$B_RECIPIENT" -o "$d/tree.tar.gz.age"
  st="${PIPESTATUS[*]}"
  case "$st" in
    "0 0") ;;
    "1 0") warn "instance tree: a file changed while it was archived (tar exit 1); the snapshot holds it in one of its states"
           B_WARN=$((B_WARN + 1)) ;;
    *) fail "instance tree archive failed (tar|age exit: $st); a file the backup user cannot read is named above"; return 1 ;;
  esac
  log "instance tree archived ($(_size "$d/tree.tar.gz.age"); excluded: ${BACKUP_TREE_EXCLUDE[*]} and the instance files)"
}

# Off-site: everything but SHA256SUMS, then SHA256SUMS, then a check against
# the local copy. A remote snapshot without SHA256SUMS is an interrupted copy.
_offsite_put() {  # _offsite_put SNAPDIR ID
  local s="$1" dst="$B_REMOTE/$2" out
  out="$(rclone copy --exclude /SHA256SUMS "$s" "$dst" 2>&1)" \
    || { fail "rclone copy to $dst failed: $(printf '%s\n' "$out" | tail -n1)"; return 1; }
  out="$(rclone copyto "$s/SHA256SUMS" "$dst/SHA256SUMS" 2>&1)" \
    || { fail "rclone copy of SHA256SUMS to $dst failed: $(printf '%s\n' "$out" | tail -n1)"; return 1; }
  out="$(rclone check --one-way "$s" "$dst" 2>&1)" \
    || { fail "the copy at $dst differs from the snapshot: $(printf '%s\n' "$out" | tail -n1)"; return 1; }
  log "off-site copy at $dst, checked against the snapshot"
}

# ── commands ─────────────────────────────────────────────────────────────────

backup_init() {
  local dir="" answers="" conf type loc item key q how why
  while [ $# -gt 0 ]; do
    case "$1" in
      --answers) [ -n "${2:-}" ] || { fail "--answers needs a file"; return 64; }; answers="$2"; shift 2 ;;
      -*)        fail "unknown option $1"; return 64 ;;
      *)         dir="$1"; shift ;;
    esac
  done
  [ -z "$answers" ] || answers_load "$answers" || return 1
  erp_conf || return 1; backup_conf
  erp_open "$dir" || return 1
  erp_tools age age-keygen || return 1
  conf="$E_TARGET/backup.conf"

  if [ -f "$conf" ]; then
    backup_conf_read "$conf" && backup_conf_check || return 1
    log "backup.conf exists: recipient and target kept (remove the file to set up again; the old key still opens old snapshots)"
    [ -n "${BCONF[SITE_TIMEZONE]:-}" ] || {
      warn "backup.conf has no SITE_TIMEZONE: the timer install script takes the machine's zone as the site's without proof"
      human "add the line SITE_TIMEZONE=<Area/City where the machine stands> to $conf, then run the timer install script again"
    }
    _target_check "$B_TARGET" "$B_REMOTE" || return 1
    install -d -m 700 "$B_DIR" || return 1
    _backup_timer_hint
    return 0
  fi

  for item in "${BACKUP_ASK[@]}"; do
    IFS='|' read -r key q how <<<"$item"
    answer_get "$key" "$q" "$how" || return 1
  done
  B_DIR="${ANSWER[BACKUP_DIR]%/}"
  case "$B_DIR/" in "$E_TARGET"/*) fail "BACKUP_DIR must be outside the instance directory: a restore starts by removing that"; return 1 ;; esac
  _ask_site_tz || return 1
  type="${ANSWER[BACKUP_TARGET]}"; loc=""
  if [ "$type" != none ]; then
    IFS='|' read -r key q <<<"$BACKUP_ASK_REMOTE"
    answer_get "$key" "$q" "$(_remote_validator "$type")" || return 1
    loc="${ANSWER[BACKUP_REMOTE]%/}"
  fi
  _target_check "$type" "$loc" || return 1

  if [ -n "${ANSWER[BACKUP_RECIPIENT]+set}" ]; then
    why="$(answer_valid agepub "${ANSWER[BACKUP_RECIPIENT]}")" || { fail "BACKUP_RECIPIENT: $why"; return 1; }
    B_RECIPIENT="${ANSWER[BACKUP_RECIPIENT]}"
    warn "recipient from the answer file: this run cannot prove you hold its key; run 'backup verify' with it after the first snapshot"
  else
    _key_ceremony || return 1
  fi

  # Time and retention: from the answer file when it has them, else the defaults.
  for item in BACKUP_TIME:hhmm:"$BACKUP_TIME_DEFAULT" BACKUP_KEEP_LOCAL:count:"$BACKUP_KEEP_LOCAL_DEFAULT" \
              BACKUP_KEEP_OFFSITE:count:"$BACKUP_KEEP_OFFSITE_DEFAULT"; do
    IFS=: read -r key how q <<<"$item"
    [ -n "${ANSWER["$key"]+set}" ] || ANSWER["$key"]="$q"
    why="$(answer_valid "$how" "${ANSWER["$key"]}")" || { fail "$key: $why"; return 1; }
  done

  install -d -m 700 "$B_DIR" || return 1
  write_file_mode 640 "$conf" <<EOF || { fail "writing $conf failed"; return 1; }
# backup.conf, written by install.sh backup init. Parsed, never sourced.
# Not secret: the recipient is the PUBLIC half of the backup key; the private
# half is with the operator, not on this machine.
BACKUP_RECIPIENT=$B_RECIPIENT
BACKUP_DIR=$B_DIR
BACKUP_TARGET=$type
BACKUP_REMOTE=$loc
# Daily run at this local time (the timer reads it when it is installed:
# re-run services/backup/timer-install.sh after changing it), and how many
# unlabelled snapshots stay here and off-site.
BACKUP_TIME=${ANSWER[BACKUP_TIME]}
BACKUP_KEEP_LOCAL=${ANSWER[BACKUP_KEEP_LOCAL]}
BACKUP_KEEP_OFFSITE=${ANSWER[BACKUP_KEEP_OFFSITE]}
# The time zone where the machine stands; the timer install script fails while
# the machine runs another one.
SITE_TIMEZONE=${ANSWER[SITE_TIMEZONE]}
EOF
  log "backup set up for $E_NAME: local $B_DIR, off-site ${loc:-none}"
  _backup_timer_hint
  human "./install.sh backup now $E_TARGET   (a first snapshot now, then 'backup verify' with the key)"
}

# The site's time zone (F4, FIX-1). The timer runs at BACKUP_TIME in the
# machine's zone, and the rule is local time where the machine stands, so
# the two must agree. Offered default: the machine's zone, unless that is UTC,
# an install default and not a decision: then only a typed answer counts.
_ask_site_tz() {
  local mz v="" why
  mz="$(machine_timezone)"
  if [ -n "${ANSWER[SITE_TIMEZONE]+set}" ]; then
    v="${ANSWER[SITE_TIMEZONE]}"
  elif [ -n "$ANSWERS_FILE" ] || [ ! -t 0 ]; then
    if [ -n "$mz" ] && ! tz_is_utc "$mz"; then
      v="$mz"; log "SITE_TIMEZONE not given: the machine's zone $mz is taken as the site's"
    else
      fail "SITE_TIMEZONE not given, and the machine runs ${mz:-no measurable zone}: give the zone where it stands (Area/City), or UTC if UTC is meant"
      return 1
    fi
  else
    while :; do
      if [ -n "$mz" ] && ! tz_is_utc "$mz"; then
        IFS= read -r -p "[sovereign] Time zone where this machine stands, Area/City [$mz]: " v; v="${v:-$mz}"
      else
        IFS= read -r -p "[sovereign] Time zone where this machine stands, Area/City (the machine runs ${mz:-?}; type UTC only if meant): " v
      fi
      why="$(answer_valid tz "$v")" && break
      warn "$why"
    done
  fi
  why="$(answer_valid tz "$v")" || { fail "SITE_TIMEZONE: $why"; return 1; }
  ANSWER[SITE_TIMEZONE]="$v"
  if [ "$(tz_verdict "$mz" "$v")" = ok ]; then
    log "site time zone $v; the machine runs it"
  else
    warn "site time zone $v, but the machine runs ${mz:-no measurable zone}: the timer would fire at the wrong hour (its install script refuses it)"
    human "sudo timedatectl set-timezone $v"
  fi
}

# A manual run proves the function, never the operation: say what is missing.
_backup_timer_hint() {
  log "backup: nothing runs on its own until the timer is installed and enabled"
  human "sudo $ROOT/services/backup/timer-install.sh $E_TARGET"
}

# backup_now DIR [--label NAME] — one snapshot, then the off-site copy.
backup_now() {
  local dir="" label="" why rc=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --label) label="${2:-}"; shift 2 ;;
      -*)      fail "unknown option $1"; return 64 ;;
      *)       dir="$1"; shift ;;
    esac
  done
  if [ -n "$label" ]; then
    why="$(answer_valid label "$label")" || { fail "--label: $why"; return 64; }
  fi
  backup_load "$dir" || return 1
  _backup_lock || return 1
  _backup_snapshot "$label" || rc=$?
  _backup_unlock
  # F11 (FIX-1): intended, but nothing said so, and the panel read like a fault.
  [ "$rc" -ne 0 ] || log "backup now writes no status file: 'backup status' and the ERP's backup panel show the runs of 'backup run', which the timer calls; this snapshot is a copy, not a run"
  return "$rc"
}

# One run at a time per backup directory: the timer and a manual run, or a
# run that took longer than a day, must not write or rotate side by side.
_backup_lock() {
  install -d -m 700 "$B_DIR" || return 1
  exec {B_LOCK_FD}>>"$B_DIR/.lock" || { fail "cannot open the lock in $B_DIR"; return 1; }
  flock -n "$B_LOCK_FD" || { fail "another backup run of this instance is active (lock in $B_DIR)"; exec {B_LOCK_FD}>&-; return 75; }
}
_backup_unlock() { [ -z "${B_LOCK_FD:-}" ] || exec {B_LOCK_FD}>&-; B_LOCK_FD=""; }

# _backup_snapshot [LABEL] — 0 done, 1 no snapshot, 3 no off-site copy.
_backup_snapshot() {
  local label="${1:-}" id snap part svc
  erp_tools age gzip tar sha256sum docker || return 1
  [ "$B_TARGET" = none ] || erp_tools rclone || return 1
  for svc in postgres "$BACKUP_DATA_SERVICE"; do
    [ -n "$(erp_compose ps --status running -q "$svc" 2>/dev/null)" ] \
      || { fail "service $svc of $E_NAME is not running: no snapshot"; return 1; }
  done
  id="$(date -u +%Y%m%dT%H%M%SZ)${label:+-$label}"
  snap="$B_DIR/$id"; part="$snap.partial"
  { [ ! -e "$snap" ] && [ ! -e "$part" ]; } || { fail "$snap exists already"; return 1; }
  install -d -m 700 "$B_DIR" "$part" || return 1
  if ! _snap_write "$part" "$id"; then
    rm -rf "$part"
    fail "NO snapshot this run; nothing under $B_DIR comes from it"
    return 1
  fi
  mv "$part" "$snap" || return 1
  log "snapshot $id complete ($(du -sh "$snap" | cut -f1)): $snap"
  [ -z "$label" ] || log "labelled '$label': retention never removes it; delete it by hand when it is no longer needed"
  if [ "$B_TARGET" = none ]; then
    log "off-site: none configured; this machine holds the only copy"; return 0
  fi
  _offsite_put "$snap" "$id" || { fail "snapshot $id is complete HERE, but has no off-site copy"; return 3; }
}

# ── run: what the timer calls ────────────────────────────────────────────────

# backup_run DIR — snapshot, retention, status. The status file is written
# last and on every outcome, failure included: a run that dies silently is
# the case it exists for. Exit 0 complete, 3 partial (no off-site copy, or a
# warning), 1 failed. Retention runs only after a success, so a failing
# backup never rotates the good snapshots away.
backup_run() {
  local dir="${1:-}" rc=0 outcome offsite=""
  [ $# -le 1 ] || { fail "backup run takes the instance directory only"; return 64; }
  B_WARN=0
  erp_conf || return 1; backup_conf
  erp_open "$dir" || return 1   # no instance directory: nowhere to write a status
  # Who started this run (F7, FIX-1). systemd sets TRIGGER_UNIT only when a
  # timer started the service (measured on the drill host, systemd 259: a
  # transient timer's run had it, a `systemd-run` by hand had none). Only this
  # instance's own timer counts; anything else is a run by hand.
  B_STARTED_BY=manual
  [ "${TRIGGER_UNIT:-}" != "$BACKUP_UNIT@$E_NAME.timer" ] || B_STARTED_BY=timer
  log "backup run of $E_NAME, $(date -u +%Y-%m-%dT%H:%M:%SZ), started by $([ "$B_STARTED_BY" = timer ] && printf 'its timer' || printf 'hand')"
  if ! { backup_conf_read "$E_TARGET/backup.conf" && backup_conf_check; }; then
    _status_write failed "" ; return 1
  fi
  _backup_lock || { rc=$?; [ "$rc" -eq 75 ] && return 75; _status_write failed ""; return 1; }
  _backup_snapshot "" || rc=$?
  case "$rc" in
    0) _retain_local || B_WARN=$((B_WARN + 1))
       if [ "$B_TARGET" != none ]; then
         offsite=ok
         _retain_offsite || B_WARN=$((B_WARN + 1))
       fi ;;
    3) offsite=failed
       _retain_local || B_WARN=$((B_WARN + 1)) ;;
  esac
  if [ "$rc" -eq 1 ]; then outcome=failed
  elif [ "$rc" -eq 3 ] || [ "$B_WARN" -gt 0 ]; then outcome=partial
  else outcome=ok; fi
  [ "$rc" -ne 3 ] || B_WARN=$((B_WARN + 1))
  _status_write "$outcome" "$offsite"
  _backup_unlock
  case "$outcome" in
    ok)      log "backup run complete" ;;
    partial) warn "backup run PARTIAL: $B_WARN warning(s), see above"; return 3 ;;
    failed)  fail "backup run FAILED"; return 1 ;;
  esac
}

# ── retention ────────────────────────────────────────────────────────────────

_verified_last() {  # the newest snapshot id a key has opened, or nothing
  local -x LC_ALL=C
  [ -r "$B_DIR/.verified" ] || return 0
  awk '{print $1}' "$B_DIR/.verified" | grep -E "$SNAP_RE" | sort | tail -n1
}

# _retain_pick KEEP KEPT — complete snapshot ids on stdin, oldest first; prints
# the ids to delete. Never a labelled one, never KEPT (the newest verified),
# never one of the newest KEEP unlabelled ones.
_retain_pick() {
  local -x LC_ALL=C
  local keep="$1" kept="$2"
  grep -E "$SNAP_PLAIN_RE" | sort | head -n "-$keep" | { grep -vxF "${kept:-//none//}" || true; }
}

_retain_local() {
  local id kept n=0 p
  kept="$(_verified_last)"
  # A .partial is a run that died; this run holds the lock, so none is live.
  for p in "$B_DIR"/*.partial; do
    [ -e "$p" ] || continue
    rm -rf "$p" && log "retention, local: removed interrupted run ${p##*/}"
  done
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    rm -rf "${B_DIR:?}/$id" || { fail "retention, local: could not remove $id"; return 1; }
    n=$((n + 1))
  done < <(for id in $(_snap_ids_local "$B_DIR"); do [ -f "$B_DIR/$id/SHA256SUMS" ] && printf '%s\n' "$id"; done \
           | _retain_pick "$B_KEEP_LOCAL" "$kept")
  log "retention, local: kept the newest $B_KEEP_LOCAL${kept:+, the verified $kept} and every labelled one; removed $n"
}

# One listing of the remote: "id/file" lines. A snapshot is complete there
# when its SHA256SUMS arrived (it is copied last).
_remote_index() {
  rclone lsf -R --files-only "$B_REMOTE" 2>/dev/null | grep -E '^[0-9]{8}T[0-9]{6}Z[a-z0-9-]*/[^/]+$'
}

_retain_offsite() {
  local -x LC_ALL=C
  local idx id kept n=0 newest
  idx="$(_remote_index)" || { fail "retention, off-site: cannot list $B_REMOTE"; return 1; }
  kept="$(_verified_last)"
  newest="$(printf '%s\n' "$idx" | sed -n 's:^\([^/]*\)/SHA256SUMS$:\1:p' | sort | tail -n1)"
  [ -n "$newest" ] || { fail "retention, off-site: no complete snapshot at $B_REMOTE; nothing removed"; return 1; }
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    rclone purge "$B_REMOTE/$id" >/dev/null 2>&1 || { fail "retention, off-site: could not remove $id"; return 1; }
    n=$((n + 1))
  done < <(
    printf '%s\n' "$idx" | sed -n 's:^\([^/]*\)/SHA256SUMS$:\1:p' | _retain_pick "$B_KEEP_OFFSITE" "$kept"
    # interrupted copies older than the newest complete one: never completed later
    comm -23 <(printf '%s\n' "$idx" | cut -d/ -f1 | sort -u) \
             <(printf '%s\n' "$idx" | sed -n 's:^\([^/]*\)/SHA256SUMS$:\1:p' | sort -u) \
      | grep -E "$SNAP_RE" | awk -v n="$newest" '$0 < n'
  )
  log "retention, off-site: kept the newest $B_KEEP_OFFSITE${kept:+, the verified $kept} and every labelled one; removed $n"
}

# ── status: the ERP panel's file, and the check ──────────────────────────────

_newest_complete_local() {
  local id last=""
  for id in $(_snap_ids_local "$B_DIR"); do [ -f "$B_DIR/$id/SHA256SUMS" ] && last="$id"; done
  printf '%s' "$last"
}

# _status_write OUTCOME OFFSITE — <instance>/status/backup-status.json, the
# schema the ERP's panel reads (schema 1: ran_at, outcome, warnings,
# encryption, retain_days, chains database / artefacts / intake / secrets).
# A summary only: no path, no snapshot location, no key. The chains describe
# the newest COMPLETE snapshot, so after a failed run the panel shows how old
# the last good copy is. Keys after `chains` are additive (schema 1 readers
# ignore them). The ERP's `intake` chain is the instance tree here: it holds
# the intake directory together with the other bind sources.
# `started_by` (timer|manual) and `timer_ran_at` (F7, FIX-1): the time of the
# newest run THIS instance's timer started. A run by hand carries the previous
# value over, so it neither creates nor erases the proof that the timer runs.
_status_write() {
  local outcome="$1" offsite="$2" sd="$E_TARGET/status" snap="" d kv now tra
  now="$(date +%s)"
  if [ "${B_STARTED_BY:-manual}" = timer ]; then tra="$now"
  else tra="$(sed -n 's/.*"timer_ran_at":\([0-9][0-9]*\).*/\1/p' "$sd/backup-status.json" 2>/dev/null | head -n1)"; fi
  [ -n "${B_DIR:-}" ] && snap="$(_newest_complete_local)"
  d="${B_DIR:-}/$snap"
  _chain() {  # _chain KEY FILE
    if [ -n "$snap" ] && [ -f "$d/$2" ]; then
      printf '"%s":{"present":true,"at":%s,"bytes":%s,"encrypted":true}' "$1" "$(stat -c %Y "$d/$2")" "$(stat -c %s "$d/$2")"
    else
      printf '"%s":{"present":false}' "$1"
    fi
  }
  kv=""
  [ -z "${B_DIR:-}" ] || kv="$(_verified_last)"
  [ -z "$kv" ] || kv="$(awk -v i="$kv" '$1 == i {print $2}' "$B_DIR/.verified" | sort -n | tail -n1)"
  install -d -m 750 "$sd" 2>/dev/null || { fail "status directory $sd cannot be created; no status written"; return 1; }
  # Written beside it and renamed: the panel never reads half a file.
  {
    printf '{"schema":1,"ran_at":%s,"outcome":"%s","warnings":%s,"encryption":true,"retain_days":%s,' \
      "$now" "$outcome" "${B_WARN:-0}" "${B_KEEP_LOCAL:-null}"
    printf '"chains":{%s,%s,%s,%s},' "$(_chain database db.sql.gz.age)" "$(_chain artefacts data.tar.gz.age)" \
      "$(_chain intake tree.tar.gz.age)" "$(_chain secrets instance.tar.gz.age)"
    printf '"writer":"sovereign-server","snapshot_format":%s,' "$BACKUP_FORMAT"
    printf '"offsite":{"target":"%s","copy":"%s"},' "${B_TARGET:-unknown}" "${offsite:-none}"
    printf '"keep":{"local":%s,"offsite":%s},' "${B_KEEP_LOCAL:-null}" "${B_KEEP_OFFSITE:-null}"
    printf '"started_by":"%s","timer_ran_at":%s,' "${B_STARTED_BY:-manual}" "${tra:-null}"
    printf '"key_verified_at":%s}\n' "${kv:-null}"
  } | write_file_mode 640 "$sd/.backup-status.json.part"
  if ! mv -f "$sd/.backup-status.json.part" "$sd/backup-status.json" 2>/dev/null; then
    rm -f "$sd/.backup-status.json.part"; fail "writing the status file failed"; return 1
  fi
  log "status written: $outcome (status/backup-status.json)"
}

backup_list() {
  local id d n=0 state
  backup_load "${1:-}" || return 1
  log "local, $B_DIR:"
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    d="$B_DIR/$id"; n=$((n + 1))
    if snap_intact "$d" 2>/dev/null; then state=intact; else state="DAMAGED (backup verify says why)"; fi
    printf '  %s  %6s  %s\n' "$id" "$(du -sh "$d" | cut -f1)" "$state"
  done < <(_snap_ids_local "$B_DIR")
  for d in "$B_DIR"/*.partial; do
    [ -e "$d" ] && printf '  %s  interrupted run, not a snapshot\n' "${d##*/}"
  done
  [ "$n" -gt 0 ] || printf '  (none)\n'
  [ "$B_TARGET" != none ] || return 0
  command -v rclone >/dev/null 2>&1 || { fail "rclone is not installed; off-site list skipped"; return 1; }
  log "off-site, $B_REMOTE ($B_TARGET):"
  n=0
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    n=$((n + 1))
    if rclone lsf "$B_REMOTE/$id" 2>/dev/null | grep -qx SHA256SUMS; then state=complete
    else state="interrupted copy, not a snapshot"; fi
    printf '  %s  %s\n' "$id" "$state"
  done < <(_snap_ids_remote "$B_REMOTE")
  [ "$n" -gt 0 ] || printf '  (none)\n'
}

backup_verify() {
  local dir="" id="" remote="" keyfile="" d stage="" rc=0 krc=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --snapshot) id="${2:-}"; shift 2 ;;
      --key-file) keyfile="${2:-}"; shift 2 ;;
      --remote)   remote=1; shift ;;
      -*)         fail "unknown option $1"; return 64 ;;
      *)          dir="$1"; shift ;;
    esac
  done
  backup_load "$dir" || return 1
  erp_tools age age-keygen gunzip tar sha256sum || return 1
  if [ -n "$remote" ]; then
    [ "$B_TARGET" != none ] || { fail "no off-site target configured"; return 1; }
    erp_tools rclone || return 1
    [ -n "$id" ] || id="$(_snap_ids_remote "$B_REMOTE" | tail -n1)"
    [ -n "$id" ] || { fail "no snapshot at $B_REMOTE"; return 1; }
    stage="$(mktemp -d -p "$B_DIR" .verify.XXXXXX)" || return 1
    rclone copy "$B_REMOTE/$id" "$stage" >/dev/null 2>&1 || { rm -rf "$stage"; fail "download of $B_REMOTE/$id failed"; return 1; }
    d="$stage"
  else
    [ -n "$id" ] || id="$(_snap_ids_local "$B_DIR" | tail -n1)"
    [ -n "$id" ] || { fail "no snapshot in $B_DIR"; return 1; }
    d="$B_DIR/$id"
  fi
  log "verifying $id ($([ -n "$remote" ] && printf 'off-site copy' || printf local))"
  if snap_intact "$d"; then
    log "checksums match"
    backup_key_load "$keyfile" || krc=$?
    case "$krc" in
      0) { snap_key_matches "$d" && snap_open_check "$d"; } || rc=1 ;;
      2) warn "no key (no --key-file, no terminal): checksums verified, contents NOT checked" ;;
      *) rc=1 ;;
    esac
  else
    rc=1
  fi
  backup_key_drop
  [ -z "$stage" ] || rm -rf "$stage"
  if [ "$rc" -ne 0 ]; then fail "snapshot $id NOT verified"
  elif [ "$krc" -eq 2 ]; then log "snapshot $id: checksums only; whether it opens was NOT checked"
  else
    log "snapshot $id verified: checksums, key, contents"
    # The key probe, recorded: retention keeps this snapshot, and `status`
    # knows a key has opened one. Only a run WITH the key counts.
    printf '%s %s %s\n' "$id" "$(date +%s)" "$([ -n "$remote" ] && printf off-site || printf local)" \
      | with_umask 077 tee -a "$B_DIR/.verified" >/dev/null || warn "could not record the key probe in $B_DIR/.verified"
  fi
  return "$rc"
}

# ── status: is the backup in operation? ──────────────────────────────────────

# backup_status DIR — read-only. One line per check, exit code = number of
# findings. A check it cannot make is "NOT measured" and counts as a finding:
# operation is what this proves, and an unmeasured check proves nothing
# (pre-flight rule from NUC-1). Needs no root: systemctl answers is-enabled,
# is-active and show for system units to any user.
backup_status() {
  local dir="${1:-}" n=0 unit timer svc f v age ran outcome newest idx want owner by tra sysd=1
  [ $# -le 1 ] || { fail "backup status takes the instance directory only"; return 64; }
  _st_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _st_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  _st_nm()  { printf '[sovereign] NOT measured %s\n' "$*"; n=$((n + 1)); }
  backup_load "$dir" || return 1
  unit="$BACKUP_UNIT@$E_NAME"; timer="$unit.timer"; svc="$unit.service"

  # 1. the timer: installed as in this repository, enabled, waiting, pointed here
  for f in service timer; do
    if [ ! -f "$UNIT_DIR/$BACKUP_UNIT@.$f" ]; then _st_bad "unit $BACKUP_UNIT@.$f is not installed in $UNIT_DIR"
    elif ! cmp -s "$UNIT_DIR/$BACKUP_UNIT@.$f" "$BACKUP_SVC/$BACKUP_UNIT@.$f"; then
      _st_bad "unit $BACKUP_UNIT@.$f in $UNIT_DIR differs from this repository's"
    else _st_ok "unit $BACKUP_UNIT@.$f installed, same as this repository's"; fi
  done
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl show -p Version --value >/dev/null 2>&1; then
    sysd=""; _st_nm "timer: no systemd to ask (enabled, active, schedule)"
  fi
  if [ -n "$sysd" ]; then
    v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
    if [ "$v" = enabled ]; then _st_ok "timer $timer enabled (survives a restart)"
    else _st_bad "timer $timer is ${v:-not installed}, not enabled: nothing runs after the next restart"; fi
    v="$(systemctl is-active "$timer" 2>/dev/null)" || true
    if [ "$v" = active ]; then _st_ok "timer active, next run $(systemctl show -p NextElapseUSecRealtime --value "$timer" 2>/dev/null)"
    else _st_bad "timer is ${v:-unknown}, not active: nothing runs until it is started"; fi
    v="$(systemctl show -p TimersCalendar --value "$timer" 2>/dev/null)" || v=""
    want="OnCalendar=*-*-* $B_TIME:00"
    case "$v" in
      *"$want "*) _st_ok "timer fires daily at $B_TIME local time, as backup.conf says" ;;
      *) _st_bad "timer schedule is '${v:-none}', backup.conf says $B_TIME: re-run the timer install script" ;;
    esac
    v="$(systemctl show -p Persistent --value "$timer" 2>/dev/null)" || v=""
    if [ "$v" = yes ]; then _st_ok "timer catches up a missed run at the next start (Persistent)"
    else _st_bad "timer is not Persistent: a run missed while the machine was off is lost"; fi
    # Whether the timer ever started a run is NOT asked of systemd here (F7,
    # FIX-1): a Persistent timer writes its stamp file, and with it
    # LastTriggerUSec after the next restart, the moment it is first STARTED,
    # without any run; and a stamp outlives the instance it belonged to. The
    # run itself records who started it, see section 2.
    v="$(systemctl show -p Environment --value "$svc" 2>/dev/null)" || v=""
    case " $v " in
      *" SOVEREIGN_INSTANCE=$E_TARGET "*) _st_ok "the timer's service backs up this instance directory" ;;
      *) _st_bad "the timer's service does not point at $E_TARGET" ;;
    esac
    owner="$(stat -c %U "$E_TARGET")"
    v="$(systemctl show -p User --value "$svc" 2>/dev/null)" || v=""
    if [ "$v" = "$owner" ]; then _st_ok "the service runs as $owner, the instance's user"
    else _st_bad "the service runs as '${v:-root}', the instance belongs to $owner"; fi
  fi

  # 2. the last run, from the status file it wrote
  f="$E_TARGET/status/backup-status.json"
  if [ ! -r "$f" ]; then
    _st_bad "no status file: no run has finished since the status was introduced"
  else
    ran="$(sed -n 's/.*"ran_at":\([0-9][0-9]*\).*/\1/p' "$f")"
    outcome="$(sed -n 's/.*"outcome":"\([a-z]*\)".*/\1/p' "$f")"
    if [ -z "$ran" ] || ! grep -q '"schema":1,' "$f"; then
      _st_bad "status file is not schema 1 or has no run time"
    else
      age=$(( ($(date +%s) - ran) / 3600 ))
      if [ "$age" -lt "$BACKUP_STALE_HOURS" ]; then _st_ok "last run $(date -d "@$ran" '+%Y-%m-%d %H:%M %Z'), ${age} h ago"
      else _st_bad "last run $(date -d "@$ran" '+%Y-%m-%d %H:%M %Z'), ${age} h ago: older than $BACKUP_STALE_HOURS h"; fi
      case "$outcome" in
        ok) _st_ok "last run complete" ;;
        partial) _st_bad "last run partial (off-site copy or retention failed): see the journal of $svc" ;;
        *) _st_bad "last run ${outcome:-of unknown outcome}: see the journal of $svc" ;;
      esac
      # The acceptance rule: a run the TIMER started, not one by hand. A manual
      # run writes the same file; without this, the first `backup run` by hand
      # already read "in operation" (BACKUP-2), and before FIX-1 a freshly
      # installed timer's stamp passed for a run (F7).
      by="$(sed -n 's/.*"started_by":"\([a-z]*\)".*/\1/p' "$f")"
      tra="$(sed -n 's/.*"timer_ran_at":\([0-9][0-9]*\).*/\1/p' "$f")"
      if [ -z "$by" ]; then
        _st_bad "the status file does not say who started the run (written by an older version of this installer): the timer's next run says it"
      elif [ -z "$tra" ]; then
        _st_bad "the timer has never started a run: every run so far was by hand"
      else
        age=$(( ($(date +%s) - tra) / 3600 ))
        if [ "$age" -lt "$BACKUP_STALE_HOURS" ]; then
          _st_ok "the timer last started a run $(date -d "@$tra" '+%Y-%m-%d %H:%M %Z'), ${age} h ago$([ "$by" = timer ] || printf '; the latest run was by hand')"
        else
          _st_bad "the timer last started a run $(date -d "@$tra" '+%Y-%m-%d %H:%M %Z'), ${age} h ago: older than $BACKUP_STALE_HOURS h"
        fi
      fi
    fi
  fi

  # 3. the snapshots themselves
  newest="$(_newest_complete_local)"
  if [ -z "$newest" ]; then _st_bad "no complete local snapshot in $B_DIR"
  elif snap_intact "$B_DIR/$newest" 2>/dev/null; then _st_ok "newest local snapshot $newest intact (checksums)"
  else _st_bad "newest local snapshot $newest is damaged: backup verify says why"; fi
  if [ "$B_TARGET" = none ]; then
    _st_bad "no off-site target: this machine holds the only copy"
  elif ! command -v rclone >/dev/null 2>&1; then
    _st_nm "off-site copy: rclone not installed"
  elif ! idx="$(_remote_index)"; then
    _st_nm "off-site copy: $B_REMOTE could not be listed"
  # A here-string, not `printf | grep -q`: grep -q leaves at the first match,
  # the writer gets SIGPIPE, and under pipefail the match reads as a miss.
  elif [ -n "$newest" ] && grep -qx "$newest/SHA256SUMS" <<<"$idx"; then
    _st_ok "off-site copy of $newest complete ($(printf '%s\n' "$idx" | grep -c '/SHA256SUMS$') complete snapshot(s) at $B_TARGET)"
  else
    _st_bad "off-site copy of ${newest:-the newest snapshot} missing or incomplete at $B_REMOTE"
  fi

  # 4. has a key ever opened a snapshot of this instance?
  v="$(_verified_last)"
  if [ -n "$v" ]; then
    _st_ok "key probe: snapshot $v opened with the private key ($(date -d "@$(awk -v i="$v" '$1 == i {print $2}' "$B_DIR/.verified" | sort -n | tail -n1)" '+%Y-%m-%d'))"
  else
    _st_bad "key probe never ran: no snapshot was ever opened with the private key"
    human "./install.sh backup verify $E_TARGET --remote   (paste the key from the password manager)"
  fi

  if [ "$n" -eq 0 ]; then log "backup of $E_NAME in operation: 0 findings"
  else fail "backup of $E_NAME: $n finding(s)"; fi
  return "$n"
}
