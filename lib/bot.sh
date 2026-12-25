# shellcheck shell=bash
# The messenger bot (services/bot/): its lines of the .env, its files under the
# instance directory, `install.sh bot token DIR` and `install.sh bot status DIR`.
#
# The bot is a container of the instance's stack (services/bot/compose.yml,
# a third `-f` in erp_compose), so it starts, stops, restarts and is removed
# with the stack. It starts SILENT: it opens no connection to the messenger
# until the ERP says its channel is armed, and every channel of a new or
# restored instance starts unarmed. Nothing here arms it.
#
# Sourced by install.sh after lib/erp.sh. Needs $ROOT.

BOT_SVC="$ROOT/services/bot"

bot_conf() {
  # shellcheck source=services/bot/service.conf
  . "$BOT_SVC/service.conf"
}

# sha256 over the bot's code as it is copied: names and contents, sorted.
bot_code_hash() {
  (cd "$BOT_SVC" && find bot -type f -name '*.py' | LC_ALL=C sort | while IFS= read -r f; do
     printf '%s\n' "$f"; cat "$f"; done) | sha256sum | cut -c1-64
}

# bot_render_env — appends the bot's rows to E_ENV_TEXT (after erp_render_env
# filled it), plus the messenger token when the existing .env holds one.
bot_render_env() {
  local line neutral up val compose hash name tok=""
  bot_conf
  compose="$BOT_SVC/$BOT_COMPOSE_FILE"
  hash="$(bot_code_hash)"
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    IFS='|' read -r neutral up val _ <<<"$line"
    neutral="$(_trim "$neutral")"; up="$(_trim "$up")"; val="$(_trim "$val")"
    grep -qE -- "\\\$\\{$up(:|\\})" "$compose" \
      || { fail "bot env.map: $neutral -> $up is not read by services/bot/$BOT_COMPOSE_FILE"; return 1; }
    val="${val//<TARGET_DIR>/$E_TARGET}"
    val="${val//<UID>/$(id -u)}"
    val="${val//<GID>/$(id -g)}"
    val="${val//<BOT_IMAGE>/$BOT_IMAGE}"
    val="${val//<BOT_CODE_HASH>/$hash}"
    [[ "$val" != *'<'* ]] || { fail "bot env.map: unknown token in the value of $up"; return 1; }
    [ -n "$val" ] || { fail "bot env.map: $up would be empty"; return 1; }
    E_ENV_TEXT+="$up=$val"$'\n'
  done <"$BOT_SVC/$BOT_ENV_MAP"
  case "$BOT_IMAGE" in *@sha256:*) ;; *) fail "BOT_IMAGE in services/bot/service.conf is not pinned by digest"; return 1 ;; esac
  # Every variable the bot's compose file requires must be set by now (from
  # either map), or `up` would stop after the .env and the bind sources exist.
  while IFS= read -r name; do
    grep -q "^$name=" <<<"$E_ENV_TEXT" || {
      fail "services/bot/$BOT_COMPOSE_FILE requires $name, and neither env.map sets it"; return 1; }
  done < <(grep -oE '\$\{[A-Z0-9_]+:\?' "$compose" | sed -E 's/^\$\{([A-Z0-9_]+):\?$/\1/' | sort -u)
  # The operator's messenger token: kept as it is, never generated, never asked here.
  [ ! -f "$E_ENV" ] || tok="$(grep -m1 '^BOT_TELEGRAM_TOKEN=' "$E_ENV" | cut -d= -f2-)" || tok=""
  if [ -n "$tok" ]; then
    E_ENV_TEXT+="BOT_TELEGRAM_TOKEN=$tok"$'\n'
    log "messenger token kept"
  fi
}

# bot_files — the bot's directories and a fresh copy of its code. Called from
# erp_dirs, so new, upgrade and restore all bring the checkout's code along.
bot_files() {
  local app="$E_TARGET/bot/app" state="$E_TARGET/bot/state"
  ensure_dirs_as "$(id -un)" 750 "$E_TARGET/bot" "$app" || return 1
  ensure_dirs_as "$(id -un)" 700 "$state" || return 1
  rm -rf "$app/bot"
  cp -R "$BOT_SVC/bot" "$app/bot" || { fail "copying the bot's code failed"; return 1; }
  find "$app/bot" -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
  find "$app/bot" -type d -exec chmod 750 {} +
  find "$app/bot" -type f -exec chmod 640 {} +
  log "bot code copied to $app (state $state, 700)"
}

# What new/upgrade/restore print about the bot, after the stack is up.
bot_next_steps() {
  if [ -f "$E_ENV" ] && grep -q '^BOT_TELEGRAM_TOKEN=.' "$E_ENV"; then
    log "messenger bot: token set; silent until an admin arms 'Messenger bot' in Settings, Instance"
  else
    log "messenger bot: runs silent, no token yet (./install.sh bot token $E_TARGET; docs/operator-guide.md, 'The messenger bot')"
  fi
}

# install.sh bot token DIR [--clear] — the messenger token into the .env, from
# the terminal without echo (or from stdin), never as an argument: an argument
# lands in the shell history and in the process list.
bot_token() {
  local dir="${1:-}" clear="${2:-}" tok="" rest
  [ -n "$dir" ] || { fail "bot token DIR [--clear]"; return 64; }
  erp_conf || return 1
  erp_open "$dir" || return 1
  if [ "$clear" = --clear ]; then
    tok=""
  elif [ -n "$clear" ]; then
    fail "bot token DIR [--clear]"; return 64
  else
    if [ -t 0 ]; then
      printf '[sovereign] paste the bot token from BotFather (input stays hidden), then Enter: ' >&2
      IFS= read -rs tok || true; printf '\n' >&2
    else
      IFS= read -r tok || true
    fi
    tok="$(printf '%s' "$tok" | tr -d '\r\n[:space:]')"
    [[ "$tok" =~ ^[0-9]{5,}:[A-Za-z0-9_-]{30,}$ ]] || {
      fail "that is not a bot token (digits, a colon, then at least 30 letters, digits, - or _); nothing changed"
      return 1; }
  fi
  rest="$(grep -v '^BOT_TELEGRAM_TOKEN=' "$E_ENV")" || rest=""
  { printf '%s\n' "$rest"; [ -z "$tok" ] || printf 'BOT_TELEGRAM_TOKEN=%s\n' "$tok"; } | sed '/^$/d' \
    | write_secret_file "$E_ENV" 600 || { fail "writing $E_ENV failed"; return 1; }
  if [ -z "$tok" ]; then log "messenger token removed from $E_ENV"; else log "messenger token stored in $E_ENV (600)"; fi
  if [ "${SOVEREIGN_SKIP_COMPOSE:-}" = 1 ]; then log "compose skipped (SOVEREIGN_SKIP_COMPOSE=1)"; return 0; fi
  erp_compose up -d bot || { fail "recreating the bot container failed"; return 1; }
  log "bot container recreated; it stays silent until 'Messenger bot' is armed in Settings, Instance"
}

# install.sh bot status DIR — read-only, no root; exit code = number of findings.
bot_status() {
  local dir="${1:-}" n=0 cid pol run hash mode
  _bs_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _bs_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  [ $# -eq 1 ] || { fail "bot status DIR"; return 64; }
  erp_conf || return 1
  erp_open "$dir" || return 1
  bot_conf
  if grep -q '^BOT_TELEGRAM_TOKEN=.' "$E_ENV"; then _bs_ok "messenger token set in $E_ENV"
  else _bs_bad "no messenger token: ./install.sh bot token $E_TARGET"; fi
  mode="$(stat -c %a "$E_TARGET/bot/state" 2>/dev/null)" || mode=""
  if [ "$mode" = 700 ]; then _bs_ok "state directory 700"
  else _bs_bad "state directory $E_TARGET/bot/state is ${mode:-missing}, expected 700"; fi
  cid="$(erp_compose ps -q bot 2>/dev/null)" || cid=""
  if [ -z "$cid" ]; then
    _bs_bad "no bot container in stack $E_NAME (./install.sh upgrade, or new again)"
  else
    run="$(docker inspect -f '{{.State.Status}}' "$cid" 2>/dev/null)" || run=""
    if [ "$run" = running ]; then _bs_ok "bot container running"; else _bs_bad "bot container is ${run:-unknown}, not running"; fi
    pol="$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$cid" 2>/dev/null)" || pol=""
    if [ "$pol" = unless-stopped ]; then _bs_ok "restart policy unless-stopped (comes back after a reboot with docker)"
    else _bs_bad "restart policy '${pol:-none}': the bot would not come back after a reboot"; fi
    hash="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$cid" 2>/dev/null | sed -n 's/^BOT_CODE_HASH=//p')" || hash=""
    if [ "$hash" = "$(bot_code_hash)" ]; then _bs_ok "running the code of this checkout"
    else _bs_bad "the container runs other code than this checkout (./install.sh upgrade $E_TARGET)"; fi
  fi
  printf '[sovereign] %d finding(s). Whether the channel is armed is shown in the ERP: Settings, Instance.\n' "$n"
  return "$n"
}
