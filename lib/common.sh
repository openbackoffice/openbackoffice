# shellcheck shell=bash
# Common helpers: logging, version compare, umask discipline, secret handling.
# Sourced by install.sh. Every function here is safe to call without root.

# ── Logging ──────────────────────────────────────────────────────────────────
log()  { printf '[sovereign] %s\n' "$*"; }
warn() { printf '[sovereign] WARN  %s\n' "$*" >&2; }
fail() { printf '[sovereign] FAIL  %s\n' "$*" >&2; }
die()  { fail "$*"; exit 1; }

# Marks a step a human has to do. The installer never pretends it did it.
human() { printf '[sovereign] HUMAN %s\n' "$*"; }

# ── Versions ─────────────────────────────────────────────────────────────────
# version_ge 29.8.0 29.6  → true. Strips a leading "v" and any suffix after "-"/"+".
version_ge() {
  local have="${1#v}" want="${2#v}"
  have="${have%%[-+]*}"; want="${want%%[-+]*}"
  [ "$(printf '%s\n%s\n' "$want" "$have" | sort -V | head -n1)" = "$want" ]
}

# ── umask discipline ─────────────────────────────────────────────────────────
# Drill finding: a `umask 077` set for a secret step leaked into every later
# step, and service users could not read their own config. Secret steps run in a
# subshell through this wrapper, so the caller's umask cannot change.
with_umask() {  # with_umask 077 cmd args...
  local mask="$1"; shift
  ( umask "$mask" && "$@" )
}

# Fails loudly if a step left the umask stricter or looser than expected.
assert_umask() {  # assert_umask 022
  local want="$1" have
  have="$(umask)"
  [ "$((8#$have))" -eq "$((8#$want))" ] || { fail "umask is $have, expected $want"; return 1; }
}

# ── Files with explicit mode ─────────────────────────────────────────────────
# `cp` inherits whatever the umask says; `install -m` states the mode. Use these,
# never cp, for anything the installer places.

# write_file_mode MODE DEST  — content from stdin, mode set atomically.
write_file_mode() {
  local mode="$1" dest="$2" tmp
  tmp="$(mktemp "${dest}.XXXXXX")" || return 1
  if ! cat >"$tmp"; then rm -f "$tmp"; return 1; fi
  install -m "$mode" "$tmp" "$dest" && rm -f "$tmp"
}

# Secret variant: plaintext only ever touches /dev/shm (RAM) and is shredded.
# write_secret_file DEST [MODE]  — content from stdin.
write_secret_file() {
  local dest="$1" mode="${2:-600}" shm="${SOVEREIGN_SHM:-/dev/shm}"
  with_umask 077 _write_secret_file "$dest" "$mode" "$shm"
}
_write_secret_file() {
  local dest="$1" mode="$2" shm="$3" tmp rc=0
  tmp="$(mktemp -p "$shm" sovereign.XXXXXX)" || return 1
  cat >"$tmp" && install -m "$mode" "$tmp" "$dest" || rc=$?
  shred -u "$tmp" 2>/dev/null || rm -f "$tmp"
  return "$rc"
}

# read_secret VAR "Prompt: "  — no echo, never on the command line, never in history.
read_secret() {
  local __var="$1" __prompt="$2" __val
  IFS= read -rs -p "$__prompt" __val; printf '\n' >&2
  printf -v "$__var" '%s' "$__val"
}

# ── Directories as the service user ──────────────────────────────────────────
# Drill finding: Docker creates missing bind-mount sources as root, and the
# container then cannot write to them. Create every source before first start.
ensure_dirs_as() {  # ensure_dirs_as USER MODE dir...
  local user="$1" mode="$2"; shift 2
  local d
  for d in "$@"; do
    install -d -m "$mode" -o "$user" -g "$user" "$d" || return 1
  done
}
