#!/usr/bin/env bash
# Identity and secret gate (E17, E18). Red means: do not merge.
#
# Three rules:
#   1. Every identity-shaped match (email, IPv4, domain, home path, IBAN-shaped)
#      must be listed in tools/identity-allowlist.txt, and every allowlist entry
#      must still match something:  matches == allowlist.
#   2. Secret-shaped matches are never allowed. There is no allowlist for them;
#      a hit means rotate the secret, then remove it (E18).
#   3. Denylist terms (real names, companies, hosts) are never allowed. They are
#      NOT in this repository — that would publish them. They come from
#        $IDENTITY_DENYLIST_FILE  (one term per line, local operator file), or
#        $IDENTITY_DENYLIST       (newline-separated, e.g. a CI secret).
#      Hits are reported by file:line and term number, never by the term.
#      Blank lines and lines whose first non-blank character is '#' are not
#      terms; surrounding whitespace is trimmed.
#
# Usage: tools/identity-gate.sh [--require-denylist]
#   --require-denylist  no denylist, an unreadable $IDENTITY_DENYLIST_FILE, or a
#                       denylist without terms is RED. CI sets it. Without it the
#                       gate only warns, so a contributor without the secret can
#                       still run rules 1 and 2 locally. A flag, not a variable:
#                       a misspelled flag stops the gate, a misspelled variable
#                       would switch the requirement off without a word.
#
# Scans tracked and untracked-but-not-ignored files, so a mutation is caught
# before it is committed.
set -euo pipefail
# Byte order for sort and comm. Under a language locale (en_US.UTF-8 on the
# drill host) `sort -u` ignores punctuation and merged "/127.0.0.1" with the
# allowed "127.0.0.1": a new value one punctuation mark away from an allowed
# one was hidden, and the gate was green there and red elsewhere (BACKUP-1).
export LC_ALL=C

require_denylist=0
for arg in "$@"; do
  case "$arg" in
    --require-denylist) require_denylist=1 ;;
    *) printf '[gate] unknown argument: %s\n' "$arg" >&2; exit 2 ;;
  esac
done

ROOT="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
ALLOW="$ROOT/tools/identity-allowlist.txt"
cd "$ROOT"

mapfile -t FILES < <(git ls-files -co --exclude-standard | grep -v '^tools/identity-allowlist\.txt$' | while IFS= read -r f; do [ -f "$f" ] && printf '%s\n' "$f"; done)

red=0
say() { printf '[gate] %s\n' "$*"; }

# ── 1. identity: collect distinct matches as "type<TAB>value" ────────────────
declare -A IDENT=(
  [email]='[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
  [ipv4]='(^|[^0-9.])([0-9]{1,3}\.){3}[0-9]{1,3}($|[^0-9.])'
  [domain]='([a-z0-9-]+\.)+(ch|za|de|at|li|uk|eu|com|net|org|io|ai|app|dev|me|info|biz)($|[^a-z0-9.-])'
  [homepath]='(/home/[a-z_][a-z0-9_-]*|[A-Za-z]:\\\\Users\\\\[A-Za-z0-9._-]+)'
  [iban]='(^|[^A-Za-z0-9])[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}($|[^A-Za-z0-9])'
)

found="$(mktemp)"; trap 'rm -f "$found" "$found.allow"' EXIT
for type in "${!IDENT[@]}"; do
  [ "${#FILES[@]}" -gt 0 ] || break
  # The leading '/' is kept for home paths only. An address inside a URL
  # (http://127.0.0.1:...) used to come out as "/127.0.0.1" and miss its
  # allowlist entry (BACKUP-1).
  lead='^[^A-Za-z0-9]+'; [ "$type" = homepath ] && lead='^[^A-Za-z0-9\/]+'
  grep -IhoE -- "${IDENT[$type]}" "${FILES[@]}" 2>/dev/null \
    | sed -E "s/$lead//; s/[^A-Za-z0-9]+\$//" \
    | awk -v t="$type" 'NF {print t "\t" $0}' >>"$found" || true
done
sort -u -o "$found" "$found"
{ grep -vE '^[[:space:]]*(#|$)' "$ALLOW" || true; } | sort -u >"$found.allow"

while IFS=$'\t' read -r type value; do
  red=1
  say "NEW $type: $value"
  grep -InF -- "$value" "${FILES[@]}" 2>/dev/null | cut -d: -f1,2 | sed 's/^/[gate]     at /' || true
done < <(comm -23 "$found" "$found.allow")

while IFS=$'\t' read -r type value; do
  red=1
  say "STALE allowlist entry (matches nothing, remove it): $type $value"
done < <(comm -13 "$found" "$found.allow")

# ── 2. secrets: never allowed ────────────────────────────────────────────────
SECRETS=(
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'
  'AGE-SECRET-KEY-1[0-9A-Z]{20,}'
  'gh[pousr]_[A-Za-z0-9]{30,}'
  'github_pat_[A-Za-z0-9_]{30,}'
  'sk-[A-Za-z0-9_-]{20,}'
  'AKIA[0-9A-Z]{16}'
  'xox[abprs]-[A-Za-z0-9-]{10,}'
  'tskey-[A-Za-z0-9-]{10,}'
  '(PASSWORD|PASSWD|SECRET|TOKEN|API_KEY)[A-Z_]*[[:space:]]*[:=][[:space:]]*["'"'"']?[A-Za-z0-9+/_.-]{12,}'
)
for re in "${SECRETS[@]}"; do
  [ "${#FILES[@]}" -gt 0 ] || break
  while IFS= read -r hit; do
    red=1
    say "SECRET-shaped at ${hit%%:*}:$(cut -d: -f2 <<<"$hit") — rotate, then remove (E18)"
  done < <(grep -InE -- "$re" "${FILES[@]}" 2>/dev/null | cut -d: -f1,2 || true)
done

# ── 3. denylist: never allowed, never printed ────────────────────────────────
# Messages name what is missing, never a term and never the file's path.
deny=""; configured=0; unreadable=0
if [ -n "${IDENTITY_DENYLIST_FILE:-}" ]; then
  if [ -r "$IDENTITY_DENYLIST_FILE" ]; then
    deny="$(cat "$IDENTITY_DENYLIST_FILE")"; configured=1
  else
    unreadable=1
  fi
fi
[ -n "${IDENTITY_DENYLIST:-}" ] && { deny="$deny"$'\n'"$IDENTITY_DENYLIST"; configured=1; }
n=0; terms=0
while IFS= read -r term; do
  # trim surrounding whitespace (CR included): "  # x" is a comment, "   " is
  # nothing, and "Name " from a pasted secret must not miss "Name,"
  term="${term#"${term%%[![:space:]]*}"}"
  term="${term%"${term##*[![:space:]]}"}"
  if [ -z "$term" ] || [ "${term:0:1}" = "#" ]; then continue; fi
  n=$((n + 1)); terms=$((terms + 1))
  while IFS= read -r hit; do
    red=1
    say "DENYLIST term #$n at $hit"
  done < <(grep -IinF -- "$term" "${FILES[@]}" 2>/dev/null | cut -d: -f1,2 || true)
done <<<"$deny"
missing=""
if [ "$unreadable" -eq 1 ]; then
  missing="IDENTITY_DENYLIST_FILE is set but not readable"
elif [ "$terms" -eq 0 ] && [ "$configured" -eq 1 ]; then
  missing="denylist has no terms (only comments or blank lines)"
elif [ "$terms" -eq 0 ]; then
  missing="no denylist configured (IDENTITY_DENYLIST_FILE or IDENTITY_DENYLIST)"
fi
if [ -n "$missing" ]; then
  if [ "$require_denylist" -eq 1 ]; then
    red=1
    say "DENYLIST REQUIRED: $missing"
  elif [ "$terms" -eq 0 ]; then
    say "$missing — only rules 1 and 2 ran"
  else
    say "$missing — only the $terms terms from IDENTITY_DENYLIST ran"
  fi
fi

if [ "$red" -eq 0 ]; then
  say "GREEN — ${#FILES[@]} files, $(wc -l <"$found" | tr -d ' ') allowlisted matches, $terms denylist terms"
else
  say "RED"
fi
exit "$red"
