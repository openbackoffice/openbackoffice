# shellcheck shell=bash
# Setup answers: asked in the terminal, or read from an answer file so a run can
# go without a terminal (tests, a second machine, a scripted rebuild).
#
# Answer file: one KEY=value per line; blank lines and lines starting with '#'
# are skipped; everything after the first '=' is the value, verbatim (no quote
# removal, no expansion). The file is PARSED, never sourced: a value such as
# $(command) stays text and runs nothing.
#
# With an answer file nothing is asked. A missing answer stops the run and names
# the key and its question, instead of falling back to a default nobody chose.

declare -gA ANSWER=()
ANSWERS_FILE=""

answers_load() {  # answers_load FILE
  local file="$1" line key n=0
  if [ ! -f "$file" ] || [ ! -r "$file" ]; then fail "answer file not readable: $file"; return 1; fi
  ANSWERS_FILE="$file"
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue ;; esac
    [[ "$line" == *=* ]] || { fail "answer file line $n: expected KEY=value"; return 1; }
    key="${line%%=*}"
    [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || { fail "answer file line $n: key must be UPPER_CASE"; return 1; }
    ANSWER[$key]="${line#*=}"
  done <"$file"
}

# answer_valid VALIDATOR VALUE — prints the reason and returns 1 when invalid.
answer_valid() {
  local how="$1" v="$2"
  [ -n "$v" ] || { printf 'empty'; return 1; }
  [[ "$v" != *[[:space:]]* ]] || { printf 'contains whitespace'; return 1; }
  case "$how" in
    slug)
      [[ "$v" =~ ^[a-z][a-z0-9-]{1,30}$ ]] || { printf 'lowercase letters, digits, dashes; 2-31 characters; starts with a letter'; return 1; } ;;
    host)
      [[ "$v" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$ ]] || { printf 'host name or address only: no scheme, no port, no path'; return 1; }
      # The second site slot is localhost (env.map). The same address twice is
      # an ambiguous site for the proxy, and it would not start.
      [ "$v" != localhost ] || { printf 'localhost is taken by the second site slot; use the LAN name or address'; return 1; } ;;
    abspath)
      [[ "$v" == /* ]] || { printf 'must be an absolute path'; return 1; }
      [[ "/$v/" != */../* ]] || { printf 'must not contain ..'; return 1; }
      [ "$v" != / ] || { printf 'must not be /'; return 1; } ;;
    url)
      [[ "$v" != *'<'* && "$v" != *'>'* ]] || { printf 'still the placeholder'; return 1; } ;;
    target)
      { [[ "$v" =~ ^[a-z0-9]+$ ]] && grep -qE "^${v}[[:space:]]*\|" "$ROOT/backup/targets/targets.def" 2>/dev/null; } \
        || { printf 'one of: %s' "$(grep -vE '^[[:space:]]*(#|$)' "$ROOT/backup/targets/targets.def" | cut -d'|' -f1 | tr -d ' ' | tr '\n' ' ')"; return 1; } ;;
    remote)
      [[ "$v" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*:[^[:space:]]*$ ]] || { printf 'remote:path, with the remote named as rclone lists it'; return 1; } ;;
    agepub)
      [[ "$v" =~ ^age1[0-9a-z]{58}$ ]] || { printf 'an age public key (age1..., 62 characters)'; return 1; } ;;
    yesno)  # PUB-1. Spelled out, so "y", "true" and "1" are refused rather than
            # guessed at: the one answer using this switches on public reach.
      [[ "$v" =~ ^(yes|no)$ ]] || { printf 'yes or no'; return 1; } ;;
    count)
      [[ "$v" =~ ^[1-9][0-9]{0,2}$ ]] || { printf 'a whole number from 1 to 999'; return 1; } ;;
    hhmm)
      [[ "$v" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || { printf 'a time of day as HH:MM (00:00 to 23:59)'; return 1; } ;;
    label)
      [[ "$v" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || { printf 'lowercase letters, digits, dashes; up to 40 characters'; return 1; } ;;
    tz)  # a zone tzdata knows (Area/City), or a name of UTC (lib/tz.sh)
      { tz_is_utc "$v" || { [[ "$v" =~ ^[A-Z][A-Za-z_]+(/[A-Za-z0-9_+-]+){1,2}$ ]] && [ -f "${ZONEINFO_DIR:-/usr/share/zoneinfo}/$v" ]; }; } \
        || { printf 'a time zone as Area/City, as timedatectl list-timezones shows it, or UTC'; return 1; } ;;
    *) printf 'unknown validator %s' "$how"; return 1 ;;
  esac
}

# answer_get KEY QUESTION VALIDATOR — fills ANSWER[KEY] or fails. In the
# terminal an invalid answer is asked again; from a file it stops the run.
answer_get() {
  local key="$1" q="$2" how="$3" v why
  if [ -n "${ANSWER[$key]+set}" ]; then
    v="${ANSWER[$key]}"
    why="$(answer_valid "$how" "$v")" || { fail "$key: $why"; return 1; }
  elif [ -n "$ANSWERS_FILE" ]; then
    fail "answer file has no $key ($q)"; return 1
  elif [ -t 0 ]; then
    while :; do
      IFS= read -r -p "[sovereign] $q: " v
      why="$(answer_valid "$how" "$v")" && break
      warn "$why"
    done
  else
    fail "no terminal and no answer file: cannot ask for $key ($q). Use --answers FILE"; return 1
  fi
  ANSWER[$key]="$v"
}

# answer_get_optional KEY QUESTION VALIDATOR — like answer_get, but "no answer"
# is a valid answer: absent from the answer file, or Enter in the terminal,
# leaves ANSWER[KEY] empty. A value that IS given is validated like any other.
answer_get_optional() {
  local key="$1" q="$2" how="$3" v why
  if [ -n "${ANSWER[$key]:-}" ]; then
    v="${ANSWER[$key]}"
    why="$(answer_valid "$how" "$v")" || { fail "$key: $why"; return 1; }
  elif [ -n "$ANSWERS_FILE" ] || [ ! -t 0 ]; then
    v=""
  else
    while :; do
      IFS= read -r -p "[sovereign] $q (Enter: none): " v
      [ -z "$v" ] && break
      why="$(answer_valid "$how" "$v")" && break
      warn "$why"
    done
  fi
  ANSWER[$key]="$v"
}
