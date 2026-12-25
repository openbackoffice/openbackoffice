# shellcheck shell=bash
# A public name that follows a line whose address changes (services/dyndns/).
# `install.sh dyndns init|run|status DIR`.
#
# A home line usually has a public address of its own that the provider may
# change at any time. A DNS record typed once by hand then points at somebody
# else's line, and nothing on this machine notices. So the machine tells the
# DNS host its address every 5 minutes: it calls a secret update address, and
# the DNS host enters the address the call CAME FROM. This machine never needs
# to know its own public address, and no third party is asked for it.
#
# THE PROTOCOL, measured on 2026-12-23 against cPanel's "Dynamic DNS", because
# its documentation names neither the status nor the body: a call returns 200
# and the plain text `ipv4: <address>`, also when nothing changed; a wrong or
# renewed address returns 404 and a web page. So a run counts as done only
# with 200 AND that line. A 200 alone would also be any web page.
#
# IPv4 ONLY (curl -4). With an IPv6 call the name would get this machine's own
# IPv6 address, which the router's port forward does not cover: visitors with
# IPv6 would try that first and reach nothing.
#
# THE SECRET. Whoever has the update address can point the name anywhere. It is
# in <instance>/dyndns.url (mode 600), goes to curl on stdin (a command line is
# readable by every user of the machine), and is in no message here.
#
# THE MACHINE. dyndns.conf names the machine it was written on, and a run on
# another one reports nothing: a copy of an instance, restored elsewhere for a
# rehearsal, must not pull the real name to itself.
#
# Sourced by install.sh after erp.sh and backup.sh. Needs $ROOT.

DYNDNS_SVC="$ROOT/services/dyndns"
D_HOST=""
D_MACHINE=""
D_IP=""

dyndns_conf() {
  # shellcheck source=services/dyndns/dyndns.conf
  . "$DYNDNS_SVC/dyndns.conf"
}

dyndns_conf_read() {  # dyndns_conf_read FILE — parsed, never sourced
  local line
  D_HOST=""; D_MACHINE=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      DYNDNS_MACHINE=*) D_MACHINE="${line#*=}" ;;
      DYNDNS_HOST=*)    D_HOST="${line#*=}" ;;
    esac
  done <"$1"
  { [ -n "$D_HOST" ] && [ -n "$D_MACHINE" ]; } || { fail "$1 is incomplete: run dyndns init again"; return 1; }
}

_dyndns_here() {
  local m
  m="$(backup_machine)"
  { [ "$m" != unknown ] && [ "$m" = "$D_MACHINE" ]; } || {
    fail "dyndns.conf was written on another machine: the name stays where it is (if this machine takes over, run ./install.sh dyndns init $E_TARGET)"
    return 1; }
}

_dyndns_url_ok() { [[ "$1" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~/?=\&%-]+$ ]]; }
_dyndns_ipv4()   { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

# _dyndns_call FILE — one call; the address the DNS host entered into D_IP.
_dyndns_call() {
  local url out code
  D_IP=""
  IFS= read -r url <"$1" || true
  _dyndns_url_ok "$url" || { fail "$1 holds no https address: run dyndns init again with --replace"; return 1; }
  # no -L: a redirect would hand the secret to another host. curl's own error
  # text is dropped, only its number is said: the text may repeat the address.
  out="$(printf 'url = "%s"\n' "$url" | curl -4 -s -K - --max-time 30 --max-filesize 100000 -w '\n%{http_code}' 2>/dev/null)" || {
    fail "the DNS host was not reached (curl exit $?): the next run tries again"; return 1; }
  code="${out##*$'\n'}"
  case "$code" in
    200) ;;
    404) fail "the DNS host does not know this update address (404): make a new one there, then ./install.sh dyndns init $E_TARGET --replace"; return 1 ;;
    *)   fail "the DNS host answered $code, not 200"; return 1 ;;
  esac
  D_IP="$(printf '%s\n' "$out" | tr -d '\r' | sed -n 's/^ipv4:[[:space:]]*//p' | head -n1)"
  _dyndns_ipv4 "$D_IP" || { D_IP=""; fail "the DNS host answered 200 but named no IPv4 address: the update is not confirmed"; return 1; }
}

# _dyndns_note — the last confirmed update: "<time> <address> <time of its last change>"
_dyndns_note() {
  local f="$E_TARGET/dyndns.last" now ip="" changed
  now="$(date +%s)"; changed="$now"
  if [ -f "$f" ]; then
    read -r _ ip changed <"$f" || true
    if [ "$ip" != "$D_IP" ]; then log "$D_HOST: the line's address changed, the DNS host has the new one"; changed="$now"; fi
  else
    log "$D_HOST: first update confirmed by the DNS host"
  fi
  printf '%s %s %s\n' "$now" "$D_IP" "${changed:-$now}" | write_file_mode 644 "$f"
}

# ── dyndns init ──────────────────────────────────────────────────────────────

dyndns_init() {
  local dir="" answers="" replace="" url="" file conf
  while [ $# -gt 0 ]; do
    case "$1" in
      --answers) [ -n "${2:-}" ] || { fail "--answers needs a file"; return 64; }; answers="$2"; shift 2 ;;
      --replace) replace=1; shift ;;
      -*)        fail "unknown option $1"; return 64 ;;
      *)         [ -z "$dir" ] || { fail "one instance directory only"; return 64; }; dir="$1"; shift ;;
    esac
  done
  erp_conf || return 1; backup_conf; dyndns_conf
  erp_open "$dir" || return 1
  [ "$(id -u)" -ne 0 ] || { fail "dyndns init runs as the instance's user, never as root"; return 1; }
  [ "$(backup_machine)" != unknown ] || { fail "this machine has no id ($MACHINE_ID)"; return 1; }
  [ -z "$answers" ] || answers_load "$answers" || return 1
  conf="$E_TARGET/dyndns.conf"; file="$E_TARGET/dyndns.url"

  answer_get DYNDNS_HOST "The public name that should follow this line, for example erp.your-domain" host || return 1
  case "${ANSWER[DYNDNS_HOST]}" in
    *[!0-9.]*.*|*.*[!0-9.]*) ;;
    *) fail "'${ANSWER[DYNDNS_HOST]}' is no public name (a name with a dot, not an address)"; return 1 ;;
  esac
  D_HOST="${ANSWER[DYNDNS_HOST]}"

  if [ -s "$file" ] && [ -z "$replace" ]; then
    log "update address already stored, kept (--replace asks for a new one)"
    chmod 600 "$file" || return 1
  else
    if [ -t 0 ]; then read_secret url "[sovereign] The secret update address from the DNS host (paste it, nothing is shown): "
    else IFS= read -r url || true; fi
    url="${url//[[:space:]]/}"
    _dyndns_url_ok "$url" || { fail "that is no https address; nothing stored"; return 1; }
    # Proven first: a mistyped address must not replace one that works.
    printf '%s\n' "$url" | write_secret_file "$file.new" || { fail "writing $file failed"; return 1; }
    url=""
    _dyndns_call "$file.new" || { rm -f "$file.new"; fail "nothing stored"; return 1; }
    mv -f "$file.new" "$file" || return 1
  fi
  _dyndns_call "$file" || return 1
  {
    printf '# dyndns.conf, written by install.sh dyndns init. Parsed, never sourced. Not secret.\n'
    printf 'DYNDNS_MACHINE=%s\n' "$(backup_machine)"
    printf 'DYNDNS_HOST=%s\n' "$D_HOST"
  } | write_file_mode 640 "$conf" || { fail "writing $conf failed"; return 1; }
  _dyndns_note || return 1
  log "$D_HOST: the DNS host confirmed this line's address"
  if [ -d "$UNIT_DIR/$DYNDNS_UNIT@$E_NAME.service.d" ]; then
    log "its timer is installed already"
  else
    log "the name does not follow a change of address until the timer is installed"
    human "sudo $ROOT/services/dyndns/timer-install.sh $E_TARGET"
  fi
}

# ── dyndns run ───────────────────────────────────────────────────────────────

dyndns_run() {
  [ $# -eq 1 ] || { fail "dyndns run DIR"; return 64; }
  erp_conf || return 1; backup_conf; dyndns_conf
  erp_open "$1" || return 1
  [ -f "$E_TARGET/dyndns.conf" ] || { fail "not set up: ./install.sh dyndns init $E_TARGET"; return 1; }
  dyndns_conf_read "$E_TARGET/dyndns.conf" || return 1
  _dyndns_here || return 1
  _dyndns_call "$E_TARGET/dyndns.url" || return 1
  _dyndns_note
}

# ── dyndns status ────────────────────────────────────────────────────────────

# Read-only, no root, and no call to the update address; exit code = findings.
dyndns_status() {
  local n=0 f v timer svc owner t="" ip="" changed="" now age
  [ $# -eq 1 ] || { fail "dyndns status DIR"; return 64; }
  _ds_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _ds_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  _ds_nm()  { printf '[sovereign] NOT measured %s\n' "$*"; n=$((n + 1)); }
  erp_conf || return 1; backup_conf; dyndns_conf
  erp_open "$1" || return 1
  timer="$DYNDNS_UNIT@$E_NAME.timer"; svc="$DYNDNS_UNIT@$E_NAME.service"

  if [ ! -f "$E_TARGET/dyndns.conf" ] && [ ! -d "$UNIT_DIR/$svc.d" ]; then
    log "dyndns is not in use: no public name follows this line"
    return 0
  fi

  # 1. set up, here, and the secret kept
  if [ ! -f "$E_TARGET/dyndns.conf" ] || ! dyndns_conf_read "$E_TARGET/dyndns.conf" 2>/dev/null; then
    _ds_bad "not set up: ./install.sh dyndns init $E_TARGET"
  elif v="$(_dyndns_here 2>&1)"; then _ds_ok "set up on this machine for $D_HOST"
  else _ds_bad "${v#*FAIL  }"; fi
  owner="$(stat -c %U "$E_TARGET")"
  v="$(stat -c '%a %U' "$E_TARGET/dyndns.url" 2>/dev/null)" || v=""
  if [ "$v" = "600 $owner" ]; then _ds_ok "the update address is readable by $owner only"
  else _ds_bad "dyndns.url is '${v:-missing}', expected mode 600 of $owner"; fi

  # 2. the last update the DNS host confirmed, and where the name points
  now="$(date +%s)"
  read -r t ip changed 2>/dev/null <"$E_TARGET/dyndns.last" || true
  if ! [[ "$t" =~ ^[0-9]+$ && "$changed" =~ ^[0-9]+$ ]] || ! _dyndns_ipv4 "$ip"; then
    _ds_bad "no update was ever confirmed by the DNS host"
  else
    age=$(( (now - t) / 60 ))
    if [ "$age" -gt "$DYNDNS_STALE_MIN" ]; then _ds_bad "the last confirmed update is $age minutes old (a run is due every 5): in the admin terminal: journalctl -u $svc -n 30"
    else _ds_ok "the DNS host confirmed this line's address $age minute(s) ago"; fi
    if [ -n "$D_HOST" ]; then
      v="$(getent ahostsv4 "$D_HOST" 2>/dev/null | cut -d' ' -f1 | sort -u | paste -sd' ' -)" || v=""
      if [ "$v" = "$ip" ]; then _ds_ok "$D_HOST points at this line"
      elif [ $(( (now - changed) / 60 )) -lt "$DYNDNS_SETTLE_MIN" ]; then
        _ds_ok "$D_HOST does not show the new address yet; it changed less than $DYNDNS_SETTLE_MIN minutes ago"
      elif [ -z "$v" ]; then _ds_bad "$D_HOST has no address: the record is gone, or this machine cannot resolve names"
      else _ds_bad "$D_HOST points somewhere else than this line, although the DNS host confirmed the update: another record or another DNS host answers for it"; fi
    fi
  fi

  # 3. the timer
  for f in service timer; do
    if [ ! -f "$UNIT_DIR/$DYNDNS_UNIT@.$f" ]; then _ds_bad "unit $DYNDNS_UNIT@.$f is not installed in $UNIT_DIR"
    elif ! cmp -s "$UNIT_DIR/$DYNDNS_UNIT@.$f" "$DYNDNS_SVC/$DYNDNS_UNIT@.$f"; then
      _ds_bad "unit $DYNDNS_UNIT@.$f differs from this repository's: run the timer install script again"
    else _ds_ok "unit $DYNDNS_UNIT@.$f installed, same as this repository's"; fi
  done
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl show -p Version --value >/dev/null 2>&1; then
    _ds_nm "timer: no systemd to ask"
  else
    v="$(systemctl is-enabled "$timer" 2>/dev/null)" || true
    if [ "$v" = enabled ]; then _ds_ok "timer $timer enabled (survives a restart)"
    else _ds_bad "timer $timer is ${v:-not installed}, not enabled: the name stops following after the next restart"; fi
    v="$(systemctl is-active "$timer" 2>/dev/null)" || true
    if [ "$v" = active ]; then _ds_ok "timer active"; else _ds_bad "timer is ${v:-unknown}, not active"; fi
    v="$(systemctl show -p User --value "$svc" 2>/dev/null)" || v=""
    if [ "$v" = "$owner" ]; then _ds_ok "the service runs as $owner, the instance's user"
    else _ds_bad "the service runs as '${v:-root}', the instance belongs to $owner"; fi
    v="$(systemctl show -p Environment --value "$svc" 2>/dev/null)" || v=""
    case " $v " in
      *" SOVEREIGN_INSTANCE=$E_TARGET "*) _ds_ok "the service reports for this instance directory" ;;
      *) _ds_bad "the service does not point at $E_TARGET" ;;
    esac
    # A run the TIMER started; init leaves a confirmed update behind as well.
    v="$(systemctl show -p LastTriggerUSec --value "$timer" 2>/dev/null)" || v=""
    case "$v" in
      ''|n/a|0) _ds_bad "the timer has not started a run since the machine started" ;;
      *)        _ds_ok "the timer last started a run $v" ;;
    esac
  fi

  if [ "$n" -eq 0 ]; then log "the public name of $E_NAME follows this line: 0 findings"
  else fail "the public name of $E_NAME: $n finding(s)"; fi
  return "$n"
}
