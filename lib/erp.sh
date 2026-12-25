# shellcheck shell=bash
# ERP service, `install.sh new`: answers -> tag check -> target -> clone at the
# tag -> secrets -> .env -> bind sources -> instance.yml -> stack -> health ->
# first-run address. What to ask, write and override lives in services/erp/;
# this file only follows it. Nothing here arms a channel (E32).
#
# Sourced by install.sh after common.sh and answers.sh. Needs $ROOT.

ERP_SVC="$ROOT/services/erp"

_trim() { local s="$1"; s="${s#"${s%%[![:space:]]*}"}"; printf '%s' "${s%"${s##*[![:space:]]}"}"; }

# Hex only: POSTGRES_PASSWORD sits inside a database URL, where '/', '+' or '@'
# from base64 would break the connection string without a clear error.
_gen_hex() { od -An -N"$1" -tx1 /dev/urandom | tr -d ' \n'; }

erp_conf() {
  # shellcheck source=services/erp/service.conf
  . "$ERP_SVC/service.conf"
  # Tests switch the source per case; exact values only, anything else stops.
  ERP_SOURCE="${SOVEREIGN_ERP_SOURCE:-$ERP_SOURCE}"
  case "$ERP_SOURCE" in
    clone|tree) ;;
    *) fail "ERP_SOURCE '$ERP_SOURCE' is neither clone nor tree"; return 1 ;;
  esac
  ERP_TREE_DIR="${SOVEREIGN_ERP_TREE:-$ROOT/$ERP_TREE}"
}

# The file in a tree-mode copy that says which version it is. A clone answers
# that from git; a copy has nothing else.
ERP_TREE_MARK=".sovereign-erp-version"

erp_ask() {
  local item key q how
  for item in "${ERP_ASK[@]}"; do
    IFS='|' read -r key q how <<<"$item"
    # The extract carries the ERP itself: there is no repository to name.
    [ "$key" = ERP_REPO_URL ] && [ "$ERP_SOURCE" = tree ] && continue
    answer_get "$key" "$q" "$how" || return 1
  done
  for item in "${ERP_ASK_OPTIONAL[@]}"; do
    IFS='|' read -r key q how <<<"$item"
    answer_get_optional "$key" "$q" "$how" || return 1
  done
  E_NAME="${ANSWER[INSTANCE_NAME]}"
  E_HOST="${ANSWER[ERP_SITE_HOST]}"
  E_TARGET="${ANSWER[TARGET_DIR]%/}"
  E_URL="${ANSWER[ERP_REPO_URL]:-}"
  E_MESH="${ANSWER[ERP_MESH_HOST]:-}"
  # Two site addresses with the same host are an ambiguous site: the proxy
  # would not start (the same reason the site host may not be localhost).
  [ "$E_MESH" != "$E_HOST" ] || { fail "ERP_MESH_HOST: same as ERP_SITE_HOST; give the mesh address, or none"; return 1; }
  # PUB-1: is the site host a PUBLIC name, with the router forwarding 443 here?
  # Then the proxy fetches a publicly trusted certificate for it instead of
  # serving its own CA, and the sign-in page is on the internet (E80 (b)). The
  # answer is optional and absent means no, so no installation becomes public
  # by inheriting a default.
  E_PUBCERT=no
  case "${ANSWER[ERP_PUBLIC_CERT]:-}" in
    yes) E_PUBCERT=yes ;;
    ''|no) ;;
    *) fail "ERP_PUBLIC_CERT: yes or no"; return 1 ;;
  esac
  if [ "$E_PUBCERT" = yes ]; then
    # A name, not an address: a public certificate is issued for names. And not
    # a Tailscale name, which the proxy hands to a local Tailscale daemon it
    # cannot reach from inside a container — a handshake with no certificate at
    # all, which looks like an outage rather than a wrong answer here.
    case "$E_HOST" in
      *.ts.net) fail "ERP_PUBLIC_CERT=yes with a Tailscale site host ($E_HOST): the proxy cannot get a certificate for a .ts.net name from inside a container"; return 1 ;;
      *[!0-9.]*) ;;
      *) fail "ERP_PUBLIC_CERT=yes needs a NAME as ERP_SITE_HOST, not the address $E_HOST: a public certificate authority issues for names"; return 1 ;;
    esac
    case "$E_HOST" in
      *.*) ;;
      *) fail "ERP_PUBLIC_CERT=yes: $E_HOST is not a domain name (no dot); give the name a DNS record points at"; return 1 ;;
    esac
  fi
  _erp_paths
}

_erp_paths() {
  E_CLONE="$E_TARGET/erp"
  E_ENV="$E_TARGET/.env"
  E_MARK="$E_TARGET/.sovereign-erp"
}

# erp_open DIR — an instance `new` set up earlier: E_* from its directory, its
# marker and its instance.yml. Asks nothing.
erp_open() {
  E_TARGET="${1%/}"
  { [ -n "$E_TARGET" ] && [ -d "$E_TARGET" ]; } || { fail "instance directory ${1:-(none)} not found"; return 1; }
  E_TARGET="$(cd "$E_TARGET" && pwd)"
  _erp_paths
  [ -f "$E_MARK" ] || { fail "$E_TARGET was not set up by this installer (no marker)"; return 1; }
  [ -f "$E_ENV" ] || { fail "$E_ENV missing"; return 1; }
  E_NAME="$(cat "$E_MARK")"
  _erp_yml_network "$E_TARGET/instance.yml"
  { [ -n "$E_NAME" ] && [ -n "$E_HOST" ]; } || { fail "$E_TARGET: marker or instance.yml incomplete"; return 1; }
}

# _erp_yml_network FILE — the answers of `new` that shape the .env, read back
# from an instance.yml. EVERY path that renders the .env without asking (upgrade,
# restore) goes through here: an answer read in one place and forgotten in the
# other is lost silently on the next run. Found by the restore drill of instance
# B (2026-12-23): restore dropped the mesh address, and both dropped the public
# certificate, which would have taken a public instance back to its own CA. An
# instance.yml from before that line says nothing, and nothing means no.
_erp_yml_network() {
  E_HOST="$(erp_yml_get site_host "$1")"
  E_MESH="$(erp_yml_get mesh_host "$1")"
  E_PUBCERT="$(erp_yml_get public_cert "$1")"
  [ "$E_PUBCERT" = yes ] || E_PUBCERT=no
}

# The address a person opens. With a public certificate the router forwards 443
# to the proxy's port, so nobody types one.
erp_site_url() {
  if [ "${E_PUBCERT:-no}" = yes ]; then printf 'https://%s' "$E_HOST"
  else printf 'https://%s:%s' "$E_HOST" "$ERP_WEB_PORT"; fi
}

# erp_yml_get KEY FILE — one scalar of instance.yml (the file erp_instance_yml
# writes: unique keys, one level of nesting, comments after two spaces).
erp_yml_get() {
  sed -n "s/^[[:space:]]*$1:[[:space:]]*//p" "$2" 2>/dev/null | head -n1 | sed 's/[[:space:]]\{2,\}#.*$//; s/[[:space:]]*$//'
}

# What `new` does not do, and what is there already from the steps that do it
# (F10, F22, FIX-1): a second `new` on an instance with a backup or a mesh
# address used to say "not yet" about both.
erp_not_yet() {
  local item what why t
  for item in "${ERP_NOT_YET[@]}"; do
    IFS='|' read -r what why <<<"$item"
    if [ "$what" = vpn ] && [ -n "${E_MESH:-}" ]; then
      log "vpn: mesh address $E_MESH, a second way in (check: ./install.sh vpn status $E_TARGET)"; continue
    fi
    log "$what: not yet ($why)"
  done
  if [ -f "$E_TARGET/backup.conf" ]; then
    t="$(systemctl is-enabled "sovereign-backup@$E_NAME.timer" 2>/dev/null)" || true
    log "backup: set up (backup.conf), its timer ${t:-is not installed}; new leaves both alone (check: ./install.sh backup status $E_TARGET)"
  else
    log "backup: not set up by new: ./install.sh backup init <dir>, then the timer (sudo services/backup/timer-install.sh <dir>)"
  fi
  if [ -f "$E_TARGET/filing.conf" ]; then
    log "filing: set up (filing.conf); check: ./install.sh filing status $E_TARGET"
  else
    log "filing: not set up by new: name each company's accounting folder in the ERP, then ./install.sh filing init <dir>"
  fi
}

# E14: a tag, never a branch. `clone --branch` would take a branch of the same
# name without a word, so the tag is checked on its own first. Runs before
# anything is written, so a wrong tag leaves nothing behind.
erp_tag_check() {
  local out rc=0
  if [ "$ERP_SOURCE" = tree ]; then
    [ -f "$ERP_TREE_DIR/$ERP_COMPOSE_FILE" ] \
      || { fail "this checkout carries no ERP at $ERP_TREE ($ERP_COMPOSE_FILE missing)"; return 1; }
    log "erp $ERP_TAG in this checkout ($ERP_TREE)"
    return 0
  fi
  out="$(git ls-remote --tags --exit-code "$E_URL" "refs/tags/$ERP_TAG" 2>&1)" || rc=$?
  case "$rc" in
    0) log "erp tag $ERP_TAG found" ;;
    2) fail "tag $ERP_TAG not found in the ERP repository (a branch of that name does not count)"; return 1 ;;
    *) fail "cannot read the ERP repository (git exit $rc): $(printf '%s\n' "$out" | tail -n1)"; return 1 ;;
  esac
}

# The target is ours (marker with this instance's name), empty, or absent.
# Anything else is refused: that is what keeps a run away from a directory
# another stack lives in.
erp_target() {
  local owner
  if [ -e "$E_TARGET" ] && [ ! -d "$E_TARGET" ]; then
    fail "$E_TARGET exists and is not a directory"; return 1
  fi
  if [ -f "$E_MARK" ]; then
    owner="$(cat "$E_MARK")"
    [ "$owner" = "$E_NAME" ] || { fail "$E_TARGET belongs to instance '$owner', not '$E_NAME'"; return 1; }
    log "target $E_TARGET: instance $E_NAME exists, second run"
  elif [ -d "$E_TARGET" ] && [ -n "$(ls -A "$E_TARGET")" ]; then
    fail "$E_TARGET is not empty and was not set up by this installer; refusing to write into it"; return 1
  else
    install -d -m 750 "$E_TARGET" || return 1
    printf '%s\n' "$E_NAME" | write_file_mode 640 "$E_MARK" || return 1
    log "target $E_TARGET created"
  fi
}

# erp_copy_tree DEST — tree mode: the ERP of this checkout into DEST, with the
# version it is at. DEST must not exist.
erp_copy_tree() {
  local dest="$1"
  [ ! -e "$dest" ] || { fail "$dest exists already"; return 1; }
  install -d -m 750 "$dest" || return 1
  cp -a "$ERP_TREE_DIR/." "$dest/" || { fail "copying the ERP from $ERP_TREE failed"; return 1; }
  printf '%s\n' "$ERP_TAG" | write_file_mode 640 "$dest/$ERP_TREE_MARK" || return 1
  [ -f "$dest/$ERP_COMPOSE_FILE" ] || { fail "$ERP_COMPOSE_FILE missing in the copy"; return 1; }
}

# erp_tree_version DIR — the version a tree-mode copy says it is ("" if none).
erp_tree_version() { cat "$1/$ERP_TREE_MARK" 2>/dev/null || true; }

erp_clone() {
  if [ "$ERP_SOURCE" = tree ]; then
    if [ -e "$E_CLONE" ]; then
      local v; v="$(erp_tree_version "$E_CLONE")"
      [ -n "$v" ] || { fail "$E_CLONE exists but was not copied from this kind of checkout (no $ERP_TREE_MARK)"; return 1; }
      [ "$v" = "$ERP_TAG" ] \
        || { fail "$E_CLONE is at $v, this checkout at $ERP_TAG; changing the ERP version is: ./install.sh upgrade $E_TARGET"; return 1; }
      log "erp copy at $ERP_TAG present"
    else
      erp_copy_tree "$E_CLONE" || return 1
      log "erp copied at $ERP_TAG from $ERP_TREE"
    fi
    return 0
  fi
  if [ -d "$E_CLONE/.git" ]; then
    git -C "$E_CLONE" tag --points-at HEAD | grep -qxF "$ERP_TAG" \
      || { fail "$E_CLONE is not at $ERP_TAG; changing the ERP version is: ./install.sh upgrade $E_TARGET"; return 1; }
    [ -z "$(git -C "$E_CLONE" status --porcelain --untracked-files=no)" ] \
      || { fail "$E_CLONE has local changes to tracked files"; return 1; }
    log "erp clone at $ERP_TAG present"
  elif [ -e "$E_CLONE" ]; then
    fail "$E_CLONE exists but is not a git clone"; return 1
  else
    git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$ERP_TAG" "$E_URL" "$E_CLONE" \
      || { fail "git clone at $ERP_TAG failed"; return 1; }
    git -C "$E_CLONE" tag --points-at HEAD | grep -qxF "$ERP_TAG" \
      || { fail "clone is not at tag $ERP_TAG"; return 1; }
    log "erp cloned at $ERP_TAG ($(git -C "$E_CLONE" rev-parse --short HEAD))"
  fi
  [ -f "$E_CLONE/$ERP_COMPOSE_FILE" ] || { fail "$ERP_COMPOSE_FILE missing in the ERP at $ERP_TAG"; return 1; }
}

# The ERP's environment prefix, read from the pinned compose file (env.map, <P>).
erp_prefix() {
  local found
  found="$(grep -oE '\$\{[A-Z0-9]+_SITE_ADDRESS[:}]' "$E_CLONE/$ERP_COMPOSE_FILE" \
    | sed -E 's/^\$\{([A-Z0-9]+)_SITE_ADDRESS.$/\1/' | sort -u)"
  if [ -z "$found" ] || [ "$(printf '%s\n' "$found" | wc -l)" -ne 1 ]; then
    fail "cannot read the ERP's environment prefix from $ERP_COMPOSE_FILE at $ERP_TAG"; return 1
  fi
  E_PREFIX="$found"
}

# A database volume without its .env: a new password would not open it, and a
# new SECRET_KEY would make every stored credential unreadable (E33).
erp_volume_guard() {
  [ -f "$E_ENV" ] && return 0
  command -v docker >/dev/null 2>&1 || return 0
  if docker volume inspect "${E_NAME}_postgres_data" >/dev/null 2>&1; then
    fail "database volume ${E_NAME}_postgres_data exists, but $E_ENV does not"
    human "put the instance's .env back (it holds the data key), or remove the volume on purpose"
    return 1
  fi
}

# `generated` secrets from secrets.def: created once, then read back from the
# .env on every later run and never created again. SECRET_KEY is the data key
# (E33): a new one makes every credential stored in the database unreadable.
erp_secrets() {
  local line name cls v
  declare -gA E_GEN=()
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*|[[:space:]]*) continue ;; esac
    read -r name cls _ <<<"$line"
    case "$cls" in generated|generated-late) ;; *) continue ;; esac
    if [ -f "$E_ENV" ]; then
      v="$(grep -m1 "^$name=" "$E_ENV" | cut -d= -f2-)" || v=""
      # generated-late: a secret a later version added. An instance from before
      # it gets one now; it guards nothing stored yet, unlike the data key.
      if [ -z "$v" ] && [ "$cls" = generated-late ]; then
        v="$(_gen_hex 32)"; log "$name generated (new in this version)"; E_GEN[$name]="$v"; continue
      fi
      [ -n "$v" ] || {
        fail "$E_ENV exists but holds no $name; refusing to generate a new one for an existing instance"
        human "put the value back from the backup, or remove $E_ENV AND the database volume to start over"
        return 1
      }
      log "$name kept"
    else
      v="$(_gen_hex 32)"
      log "$name generated"
    fi
    E_GEN[$name]="$v"
  done <"$ERP_SVC/secrets.def"
}

# The .env text from env.map (see its header), into E_ENV_TEXT.
erp_render_env() {
  local line neutral up val compose="$E_CLONE/$ERP_COMPOSE_FILE" mesh_site=""
  [ -z "${E_MESH:-}" ] || mesh_site=", https://$E_MESH:$ERP_WEB_PORT"
  # PUB-1. Three values follow from one answer, and they have to move together:
  # with a public certificate the address drops the port (the router forwards
  # 443 to the proxy's own HTTPS port, so nobody types one), and the "external
  # hostname" — the bare name on which the proxy refuses the unauthenticated
  # kiosk API — has to BE that public name. Leaving it at localhost would answer
  # the kiosk's write for the whole internet, which is the single most expensive
  # way to get this wrong.
  local site_address ext_hostname="localhost" tls_directive="tls internal"
  site_address="$(erp_site_url)"
  if [ "${E_PUBCERT:-no}" = yes ]; then
    ext_hostname="$E_HOST"
    tls_directive=""
  fi
  E_ENV_TEXT=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    IFS='|' read -r neutral up val _ <<<"$line"
    neutral="$(_trim "$neutral")"; up="$(_trim "$up")"; val="$(_trim "$val")"
    up="${up//<P>/$E_PREFIX}"
    # PUB-1: a capability the pinned tag may not have yet. The row stays in the
    # table (otherwise the capability would not exist for the tags that DO read
    # it), and leaves itself out here — unless the answer asked for it, in which
    # case the tag is the thing that is wrong and the installer says so.
    case "$neutral" in
      ERP_TLS_DIRECTIVE|ERP_HTTPS_PORT)
        if ! grep -qE -- "\\\$\\{$up(:|-|\\})" "$compose"; then
          if [ "${E_PUBCERT:-no}" = yes ]; then
            fail "ERP_PUBLIC_CERT=yes needs an ERP tag that reads $up; $ERP_TAG does not"
            human "pin a newer ERP tag in services/erp/service.conf (the capability landed with PUB-1), or answer no and keep the own-CA certificate"
            return 1
          fi
          continue
        fi ;;
    esac
    grep -qE -- "\\\$\\{$up(:|-|\\})" "$compose" \
      || { fail "env.map: $neutral -> $up is not read by $ERP_COMPOSE_FILE at $ERP_TAG"; return 1; }
    if [ "$val" = @generated ]; then
      [ -n "${E_GEN[$up]+set}" ] || { fail "env.map: $up is @generated but not 'generated' in secrets.def"; return 1; }
      val="${E_GEN[$up]}"
    else
      val="${val//<SITE_HOST>/$E_HOST}"
      val="${val//<WEB_PORT>/$ERP_WEB_PORT}"
      val="${val//<TARGET_DIR>/$E_TARGET}"
      val="${val//<UID>/$(id -u)}"
      val="${val//<GID>/$(id -g)}"
      val="${val//<MESH_SITE>/$mesh_site}"
      val="${val//<SITE_ADDRESS>/$site_address}"
      val="${val//<EXTERNAL_HOSTNAME>/$ext_hostname}"
      val="${val//<TLS_DIRECTIVE>/$tls_directive}"
    fi
    [[ "$val" != *'<'* ]] || { fail "env.map: unknown token in the value of $up"; return 1; }
    # An empty value normally means upstream's own default takes over, and that
    # default is some other installation's address — hence the rule. PUB-1 has
    # the one row where emptiness is the POINT and upstream's default is the
    # safe case rather than a foreign one: an empty tls directive is what makes
    # the proxy fetch a public certificate. It is allowed here and nowhere else,
    # and only when the answer asked for it, so a row that empties itself by
    # accident still stops the installer.
    if [ -z "$val" ]; then
      if [ "$neutral" = ERP_TLS_DIRECTIVE ] && [ "${E_PUBCERT:-no}" = yes ]; then
        :
      else
        fail "env.map: $up would be empty, and upstream fills in its own default"; return 1
      fi
    fi
    E_ENV_TEXT+="$up=$val"$'\n'
  done <"$ERP_SVC/$ERP_ENV_MAP"
  # The other direction (INST-B-1): every variable the pinned compose file reads
  # with an absolute host path as its default must be set by env.map. That
  # default is instance A's home, and Docker creates a missing bind source as
  # root: ERP v1.2.0 added UPDATES_HOST_PATH, and instance B's backend mounted
  # a directory inside instance A's tree, with nothing in the log.
  local name
  while IFS= read -r name; do
    grep -q "^$name=" <<<"$E_ENV_TEXT" || {
      fail "$ERP_COMPOSE_FILE at $ERP_TAG reads $name with a default host path, and env.map does not set it"
      human "add a row for $name to services/erp/env.map (a path under <TARGET_DIR>), and the directory to ERP_DIRS"
      return 1
    }
  done < <(grep -oE '\$\{[A-Z0-9_]+:-/[^}]*\}' "$compose" | sed -E 's/^\$\{([A-Z0-9_]+):-.*$/\1/' | sort -u)
  # And every variable it REQUIRES (`${NAME:?…}`): since ERP v1.3.0 (ID-1) the
  # host paths and site addresses have no default upstream. A missing row would
  # only fail at `up`, after the .env and the bind sources are written; here it
  # stops before anything is.
  while IFS= read -r name; do
    grep -q "^$name=" <<<"$E_ENV_TEXT" || {
      fail "$ERP_COMPOSE_FILE at $ERP_TAG requires $name, and env.map does not set it"
      human "add a row for $name to services/erp/env.map"
      return 1
    }
  done < <(grep -oE '\$\{[A-Z0-9_]+:\?' "$compose" | sed -E 's/^\$\{([A-Z0-9_]+):\?$/\1/' | sort -u)
  # The messenger bot's rows (services/bot/env.map, lib/bot.sh), into the same .env.
  bot_render_env
}

erp_write_env() {
  printf '%s' "$E_ENV_TEXT" | write_secret_file "$E_ENV" 600 || { fail "writing $E_ENV failed"; return 1; }
  assert_umask 022 || return 1
  log "$E_ENV written (600, infrastructure only)"
}

erp_dirs() {
  local d list=("$E_CLONE/data")
  for d in "${ERP_DIRS[@]}"; do list+=("$E_TARGET/$d"); done
  ensure_dirs_as "$(id -un)" 750 "${list[@]}" || { fail "creating bind-mount sources failed"; return 1; }
  log "bind-mount sources created as $(id -un)"
  bot_files
}

# The commit the ERP code came from: the clone's, or in tree mode this
# checkout's (the extract's commit carries both sources, tools/extract/).
erp_commit() {
  if [ "$ERP_SOURCE" = tree ]; then git -C "$ROOT" rev-parse HEAD 2>/dev/null || printf 'unknown\n'
  else git -C "$E_CLONE" rev-parse HEAD; fi
}

erp_instance_yml() {
  write_file_mode 640 "$E_TARGET/instance.yml" <<EOF
# instance.yml, written by install.sh new. Never commit it (E10, E60).
# What this machine was set up with. Tenants are entered in the ERP's first run
# (/setup); where their identity fields live is open (E69).
instance:
  name: $E_NAME
  role: secondary            # advertises no VPN routes; only a primary does (E37)
network:
  site_host: $E_HOST
  # mesh VPN address, a second way in (services/vpn/); empty: none
  mesh_host: ${E_MESH:-}
  # yes: site_host is a public name, the proxy fetches a public certificate
  public_cert: ${E_PUBCERT:-no}
erp:
  tag: $ERP_TAG
  source: $ERP_SOURCE
  commit: $(erp_commit)
  dir: $E_CLONE
  site_address: $(erp_site_url)
  channels_armed: []         # arming happens in the UI only (E30, E32)
# backup: install.sh backup init, then the daily timer (services/backup/timer-install.sh)
# vpn:    machine level, services/vpn/ (root); check with ./install.sh vpn status <dir>
# tunnel: not yet (roadmap 7)
EOF
}

# -f AND -p, always: without -f compose takes the ERP's development file, and
# without its own project name a second stack shares names with the first.
#
# The bot's compose file joins only once the .env carries the bot's rows. An
# instance set up before the bot has none until its next `new` or `upgrade`
# writes them, and the bot file REQUIRES them: with it, every compose call on
# such an instance failed at interpolation, so the backup before an upgrade,
# and the nightly timer after a `git pull`, read the running database as "not
# running" and stopped (found upgrading instance B to the first version with
# the bot).
erp_compose() {
  local bot=()
  grep -q '^BOT_IMAGE=' "$E_ENV" 2>/dev/null && bot=(-f "$ROOT/services/bot/compose.yml")
  docker compose --project-directory "$E_CLONE" \
    -f "$E_CLONE/$ERP_COMPOSE_FILE" -f "$ERP_SVC/$ERP_OVERRIDE_FILE" "${bot[@]}" \
    --env-file "$E_ENV" -p "$E_NAME" "$@"
}

erp_ports() {
  if [ -n "$(erp_compose ps -aq 2>/dev/null)" ]; then
    log "stack $E_NAME already has containers; port check skipped"; return 0
  fi
  local p bad=0
  for p in "$ERP_WEB_PORT" "$ERP_DB_PORT_LOOPBACK"; do
    if ss -ltnH "( sport = :$p )" 2>/dev/null | grep -q . \
       || docker ps --format '{{.Ports}}' | grep -q ":$p->"; then
      fail "port $p is in use; the ERP's compose file publishes it fixed"
      bad=1
    fi
  done
  return "$bad"
}

# Checks from the host ask for the SITE ADDRESS, pinned to loopback with
# --resolve, so this machine's proxy answers and not another one that carries
# the same name (E38). Not the bare address: measured on the drill host
# (2026-10-30), a request whose Host is the loopback address matches no site,
# and the proxy then answers an EMPTY 200 — `curl --fail` called that healthy
# while the backend was still migrating. Success is therefore the body, never
# the status code alone.
_erp_get() {  # _erp_get PATH → body on stdout
  curl -ks --fail --max-time 5 \
    --resolve "$E_HOST:$ERP_WEB_PORT:127.0.0.1" \
    "https://$E_HOST:$ERP_WEB_PORT$1"
}

erp_wait_health() {
  local i body
  for i in $(seq 1 60); do
    body="$(_erp_get /health 2>/dev/null)" || body=""
    case "$body" in *'"status":"ok"'*) log "health ok after ${i} check(s): $body"; return 0 ;; esac
    sleep 5
  done
  fail "no healthy answer from https://$E_HOST:$ERP_WEB_PORT/health after 5 minutes (last: '${body}')"
  # PUB-1: with a public certificate there is a second way to get here that has
  # nothing to do with the application. Until the proxy HAS a certificate for
  # the site host it can offer none, and the handshake fails before any request
  # is made — `curl -k` does not help, because there is nothing to distrust.
  # An empty body therefore reads the same as a dead backend, and the logs
  # below are the ones that say which it was.
  if [ "${E_PUBCERT:-no}" = yes ] && [ -z "${body:-}" ]; then
    human "ERP_PUBLIC_CERT=yes: check the ACME lines first — docker logs ${E_NAME}_web 2>&1 | grep -i acme"
    human "the challenge has to arrive on port 443 from outside: the router must forward WAN 443 to $ERP_WEB_PORT on this machine, and a DNS record for $E_HOST must point at this line's public address"
  fi
  erp_compose ps
  erp_compose logs --tail=40 backend web
  return 1
}

# Effect, not configuration: what the running containers report.
# erp_verify new|restored|upgraded — after a restore or an upgrade the first run
# must be done already:
# an open /setup there means the database came back empty.
erp_verify() {
  local restored="${1:-}" cur enforce setup i err
  err="$(mktemp)"
  for i in $(seq 1 10); do
    cur="$(erp_compose exec -T backend alembic current 2>"$err")" || cur=""
    printf '%s\n' "$cur" | grep -q '(head)' && break
    sleep 3
  done
  if ! printf '%s\n' "$cur" | grep -q '(head)'; then
    fail "database is not at the migration head after $i tries: ${cur:-no answer} / $(tail -n1 "$err")"
    rm -f "$err"; return 1
  fi
  rm -f "$err"
  log "migrations at head: $(printf '%s' "$cur" | tail -n1), try $i (run by the backend's start command)"
  enforce="$(erp_compose exec -T backend printenv ARMING_ENFORCE 2>/dev/null)" || enforce=""
  [ "$enforce" = true ] || { fail "backend runs with ARMING_ENFORCE='$enforce', expected true"; return 1; }
  log "arming enforced in the backend; every channel starts unarmed"
  setup="$(_erp_get /api/v1/setup)" || setup=""
  case "$setup" in
    *'"needed":true'*)
      [ "$restored" = new ] || { fail "GET /api/v1/setup says needed:true on an instance that was $restored: the database is empty"; return 1; }
      log "first run open"
      human "open $(erp_site_url)/setup and create the first admin$([ "${E_PUBCERT:-no}" = yes ] || printf ' (self-signed certificate)')" ;;
    *'"needed":false'*)
      log "first run already done; sign in at $(erp_site_url)" ;;
    *) fail "GET /api/v1/setup gave no usable answer"; return 1 ;;
  esac
}

erp_db_wait() {
  local i
  for i in $(seq 1 30); do
    # shellcheck disable=SC2016  # expanded inside the container
    erp_compose exec -T postgres sh -c 'pg_isready -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' 2>/dev/null \
      && { log "database ready after ${i} check(s)"; return 0; }
    sleep 2
  done
  fail "database of $E_NAME not ready after 60 s"; return 1
}

# erp_arm --status | --disarm all — the ERP's own arming script, pointed at this
# project's database. It talks to postgres only, so it works before the backend
# has ever started; there is no --arm, by design (E30). Its file and variable
# names carry the ERP's prefix (erp_prefix), like env.map's <P>.
erp_arm() {
  local lp="${E_PREFIX,,}" script cid
  script="$E_CLONE/deploy/${lp}-arm.sh"
  [ -f "$script" ] || { fail "the ERP at $ERP_TAG has no ${lp}-arm.sh in deploy/"; return 1; }
  cid="$(erp_compose ps -q postgres)" || cid=""
  [ -n "$cid" ] || { fail "database container of $E_NAME not running"; return 1; }
  env "${E_PREFIX}_DB_CONTAINER=$cid" bash "$script" "$@"
}

erp_tools() {
  local c bad=0
  for c in "$@"; do command -v "$c" >/dev/null 2>&1 || { fail "$c not installed"; bad=1; }; done
  return "$bad"
}

# erp_new [prepare-only]
erp_new() {
  local prepare_only="${1:-}"
  erp_conf || return 1
  erp_tools git od || return 1
  erp_ask || return 1
  # E8 (F1): before anything is written. Tests and probes run under a user
  # with sudo, so the pre-flight switch covers this too.
  if [ "${SOVEREIGN_SKIP_PREFLIGHT:-}" = 1 ]; then warn "instance user check SKIPPED (SOVEREIGN_SKIP_PREFLIGHT=1)"
  else check_instance_user "$E_TARGET" || return 1; fi
  erp_not_yet
  erp_tag_check || return 1
  erp_target || return 1
  erp_clone || return 1
  erp_prefix || return 1
  erp_volume_guard || return 1
  erp_secrets || return 1
  erp_render_env || return 1
  erp_write_env || return 1
  erp_dirs || return 1
  erp_instance_yml || return 1
  if [ "$prepare_only" = prepare-only ]; then
    log "prepared, not started (--prepare-only)"; return 0
  fi
  erp_tools docker curl ss || return 1
  erp_ports || return 1
  log "starting stack $E_NAME (build on first run takes minutes)"
  erp_compose up -d --build || { fail "compose up failed"; return 1; }
  erp_wait_health || return 1
  erp_verify new || return 1
  bot_next_steps
  log "done: instance $E_NAME is up and unarmed"
}
