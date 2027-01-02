#!/usr/bin/env bash
# bf2-accounting-filing.sh — carry the ERP's filing jobs into the accounting folder
# (FIN-FILE-1). The folder is whatever rclone can write to: a cloud drive, a server,
# a disk of this machine. The examples below say OneDrive because that is where it
# was first measured; nothing in the script depends on it.
#
# The ERP files a sent invoice into `Accounting/<yyyy>/<mm_Month>/
# 01_Sales_Invoices_Debtors` and a paid supplier invoice into
# `…/02_Purchase_Invoices_Expenses_Creditors` (the operator, 2026-10-23). It cannot
# do that itself: there is no Microsoft credential in the container, for the
# reasons bf2-onedrive-intake.sh spells out. This script is the other half.
#
# THE EXCHANGE (~/bf2/outbox, mounted as /outbox in bf2_backend)
# --------------------------------------------------------------
#   jobs/<id>.json      {"id", "revision", "action": "copy"|"move"|"replace", "source", "target"}
#   files/<id>/<name>   the bytes for a copy
#   results/<id>.json   written HERE: {"id", "revision", "status": "filed"|"failed", "error"}
#
# The result is written BEFORE the job is removed. The backend re-publishes a
# queued job whose file is missing; in the other order there would be a moment
# with neither, and the job would run twice. Running twice is harmless anyway
# (below), but that is the second line of defence, not the first.
#
# A JOB CAN BE REPLACED WHILE IT RUNS (2027-01-01). A year's sheet keeps its id,
# so an expense recorded during the upload writes a newer job under the same
# name. It is removed only if it still is the revision that was carried out, and
# the result names that revision. Before that, the newer job went with the older
# one and the sheet stayed one expense behind while the ERP said "filed".
#
# WHAT IT REFUSES
# ---------------
# * Anything outside the allowed folders: BF2_FILING_ALLOWED_FOLDERS, one per line
#   (each is a whole folder, so `…/Acme` never lets `…/Acme Two` through), or, when
#   that is not set, the one prefix BF2_FILING_ALLOWED_PREFIX. Set but empty allows
#   nothing: a list that came out empty must not fall back to somebody's default.
#   The backend writes the jobs, so this is the line a broken or compromised
#   backend cannot cross: it cannot move a file out of Staff/ or SARS/.
# * Overwriting. A target that already holds a file of the SAME size counts as
#   done (a retry after a crash between upload and result); a different file
#   under that name is a failed job the ERP shows, never a replacement.
#   EXCEPTION (EXP-1): action "replace" does overwrite, and ONLY for a file
#   name matching BF2_FILING_REPLACEABLE — the expense sheet the ERP builds
#   from its own rows. A document somebody handed us can never be replaced,
#   whatever the job says, because the name is checked here and not there.
# * Deleting. There is no `rclone delete` and no `sync` in this script.
#
# TRANSIENT vs FINAL
# ------------------
# A name collision or a vanished source is final: the result says so and a
# person decides. An rclone error (network, OneDrive 5xx, token refresh) is
# transient: the job stays, a later run tries again, and after
# MAX_ATTEMPTS it is reported failed rather than retried forever.
#
# THE WAIT GROWS (EXP-1c, 2026-12-13). It used to be five tries at one a
# minute, so the whole budget was five minutes. Measured against reality that
# is not a budget: on 2026-12-11 OneDrive held a lock on Expenses_2026.xlsx
# for NINETY minutes because the file was open in Excel, and the job gave up
# after a eighteenth of the wait. So the gap doubles, 1, 2, 4, 8, 16, 32, 60,
# capped at an hour, which spends about two hours over eight tries instead of
# five minutes over five.
#
# Growing rather than simply more tries at one a minute: a lock is cleared by
# a person closing a file, and asking OneDrive ninety more times does not make
# that happen sooner. It only fills the journal and the API quota.
#
# A LOCK IS NAMED AS A LOCK in the final message. There is no technical way
# round it: 423 refuses a rename exactly as it refuses a write, so uploading
# under a helper name and renaming it into place (the first plan for this)
# would fail at the second step. The way out is closing the file, so the
# message says that instead of describing the error.
#
# Runs from bf2-accounting-filing.timer every minute; exits in milliseconds
# when jobs/ is empty, which is nearly always.

set -eo pipefail

OUTBOX="${BF2_OUTBOX_DIR:-${HOME}/bf2/outbox}"
JOBS="${OUTBOX}/jobs"
FILES="${OUTBOX}/files"
RESULTS="${OUTBOX}/results"
ATTEMPTS="${OUTBOX}/attempts"
LOCK_FILE="${OUTBOX}/.filing.lock"
RCLONE_BIN="${RCLONE_BIN:-rclone}"
ALLOWED_PREFIX="${BF2_FILING_ALLOWED_PREFIX:-onedrive:Project OpenBackoffice/}"
# `-`, not `:-`: set but empty is an answer ("nothing"), unset is not.
ALLOWED_FOLDERS="${BF2_FILING_ALLOWED_FOLDERS-unset}"
MAX_ATTEMPTS="${BF2_FILING_MAX_ATTEMPTS:-8}"
# The gap doubles after every failed try, in minutes, and stops growing here.
# Eight tries on this ladder span 1+2+4+8+16+32+60 = 123 minutes.
BACKOFF_CAP_MINUTES="${BF2_FILING_BACKOFF_CAP_MINUTES:-60}"
# The only file names an overwrite is allowed to land on (EXP-1). A python
# regular expression, matched against the target's BASE NAME; keep it in step
# with services/accounting_filing.expense_sheet_name() and
# profit_loss_sheet_name() (FIN-PL-1) and rental_sheet_name() (RENT-FIN-5b).
#
# ⚠️ The default is NOT written as `${BF2_FILING_REPLACEABLE:-^Expenses_…$}`.
# The `}` of `{4}` closes the parameter expansion, so the pattern arrives as
# `^Expenses_[0-9]{4\.xlsx$}` — still a valid regular expression, matching
# nothing, so every sheet fails with "this file may not be replaced" and the
# cause is nowhere near the message. Measured, not feared: that is exactly what
# the first run of this script did.
REPLACEABLE="${BF2_FILING_REPLACEABLE:-}"
[ -n "$REPLACEABLE" ] || REPLACEABLE='^(Expenses|Profit_and_Loss|Rental_Payments)_[0-9]{4}\.xlsx$'

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] bf2-filing: $*"; }

# The common case first, before any lock or binary check: nothing to do.
shopt -s nullglob
pending=("${JOBS}"/*.json)
[ "${#pending[@]}" -eq 0 ] && exit 0

# One run at a time. Non-blocking: if the previous minute's run is still
# uploading, this one has nothing to add and the next minute will look again.
# Through bash, never "$0" alone (bf2-onedrive-intake.sh, 2026-08-04: flock
# exec()s its argument, and a script without the x bit died there).
if command -v flock >/dev/null 2>&1 && [ -z "${BF2_FILING_LOCK_HELD:-}" ]; then
  export BF2_FILING_LOCK_HELD=1
  # -E 0: "another run holds the lock" is not a failure for systemd to record.
  exec flock -n -E 0 "$LOCK_FILE" /usr/bin/bash "$0" "$@"
fi

# 69 = EX_UNAVAILABLE, so systemd records a failure and the host audit sees it
# (the DRILL-1 lesson: "rclone not found" with exit 0 was a false green).
if ! command -v "$RCLONE_BIN" >/dev/null 2>&1; then
  log "rclone not found — ${#pending[@]} job(s) waiting"
  exit 69
fi

mkdir -p "$RESULTS" "$ATTEMPTS"

# Take a finished job off jobs/, unless a newer one has been written under its
# name meanwhile. Renamed first and looked at second: between "is it still mine?"
# and "delete it" the ERP could write the next one. What turns out to be newer
# goes back, except where an even newer one is already there. Exit 1 when the
# directory does not let us.
remove_job() {  # id revision
  python3 - "$JOBS" "$1" "$2" <<'PY'
import json, os, sys
jobs, job_id, revision = sys.argv[1:4]
path, aside = os.path.join(jobs, f"{job_id}.json"), os.path.join(jobs, f".{job_id}.json.done")
try:
    os.rename(path, aside)
except FileNotFoundError:
    sys.exit(0)
except OSError:
    sys.exit(1)
try:
    with open(aside, encoding="utf-8") as fh:
        text = fh.read()
    newer = int(json.loads(text).get("revision") or 0) != int(revision)
except (OSError, ValueError, TypeError, AttributeError):
    newer = False
if newer:
    try:
        # "x" refuses a name that is taken. Written, not linked: the job belongs
        # to the container's root, and Linux lets nobody else hard-link it.
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(text)
    except FileExistsError:
        pass
    print(f"[bf2-filing] job {job_id}: a newer version is waiting, next run")
os.unlink(aside)
PY
}

# Set when a finished job cannot be taken off jobs/. The job then runs again
# next minute (harmless: the target already holds the file, so it reports
# "filed" again), but it never ends — so the run exits non-zero and the host
# audit's Result check shows it. Not `set -e` doing it implicitly: that used to
# abort the whole loop at the first job and leave every later one waiting
# (first real filing, 2026-10-23: jobs/ was root-owned, see
# services/accounting_filing.shared_dir).
REMOVE_FAILED=0

# Uses $revision, the one the current job was read with (set by the main loop).
write_result() {  # id status error
  local id="$1" status="$2" error="${3:-}"
  python3 - "$RESULTS" "$id" "$status" "$error" "$revision" <<'PY'
import json, os, sys
results, job_id, status, error, revision = sys.argv[1:6]
tmp = os.path.join(results, f".{job_id}.json.tmp")
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump({"id": int(job_id), "revision": int(revision), "status": status, "error": error or None}, fh)
os.replace(tmp, os.path.join(results, f"{job_id}.json"))
PY
  log "job ${id}: ${status}${error:+ — ${error}}"
  rm -f "${ATTEMPTS}/${id}"
  if ! remove_job "$id" "$revision"; then
    log "job ${id}: cannot remove ${JOBS}/${id}.json ($(stat -c '%U %a' "$JOBS" 2>/dev/null)) — it will run again"
    REMOVE_FAILED=1
  fi
}

# Prints the size of a remote file, nothing if it does not exist. Exit 1 on an
# rclone error that is not "the folder is not there" (rclone exit 3).
remote_size() {
  local path="$1" parent name out rc=0
  parent="${path%/*}"; name="${path##*/}"
  out=$("$RCLONE_BIN" lsf --files-only --format "ps" --separator $'\t' "${parent}/" 2>/dev/null) || rc=$?
  if [ "$rc" -eq 3 ]; then return 0; fi
  if [ "$rc" -ne 0 ]; then return 1; fi
  printf '%s\n' "$out" | awk -F'\t' -v n="$name" '$1 == n { print $2; exit }'
}

# Minutes to wait after `n` failed tries: 1, 2, 4, 8, 16, 32, then the cap.
# Doubling in a loop rather than with an exponent, because bash has no `**`
# for this and `$((2 ** n))` with a large n is an overflow waiting to be
# written by the next person to touch it.
backoff_minutes() {  # n
  local n="$1" m=1
  while [ "$n" -gt 1 ] && [ "$m" -lt "$BACKOFF_CAP_MINUTES" ]; do
    m=$((m * 2)); n=$((n - 1))
  done
  [ "$m" -gt "$BACKOFF_CAP_MINUTES" ] && m="$BACKOFF_CAP_MINUTES"
  printf '%s\n' "$m"
}

# The attempts file carries three numbers: how many tries have failed, when
# the first one was, and when the last one was. One number was enough while
# every retry was the next minute; with a growing gap the run has to know
# whether this job is due at all.
#
# A file holding only the old single number is treated as due now, with no
# first-seen time. That is the state the box is in at the moment this version
# is deployed, and a job stuck mid-ladder must not be frozen by the upgrade.
read_attempts() {  # id — sets ATT_N, ATT_FIRST, ATT_LAST
  ATT_N=0; ATT_FIRST=0; ATT_LAST=0
  [ -f "${ATTEMPTS}/${1}" ] || return 0
  read -r ATT_N ATT_FIRST ATT_LAST _ < "${ATTEMPTS}/${1}" 2>/dev/null || true
  case "$ATT_N" in ''|*[!0-9]*) ATT_N=0 ;; esac
  case "$ATT_FIRST" in ''|*[!0-9]*) ATT_FIRST=0 ;; esac
  case "$ATT_LAST" in ''|*[!0-9]*) ATT_LAST=0 ;; esac
}

# 0 when this job may be tried in this run. A job whose gap has not elapsed is
# left exactly as it is: still in jobs/, no result, nothing logged. The run
# exits 0 and the next minute asks again.
#
# Written with plain `if` blocks and no `&&  return` chains: a failing `[ ]`
# as a non-final command is exactly what `set -e` aborts on, and the only
# reason it would not here is that the caller happens to use it in an `if`
# condition, where errexit is suspended. A function that is correct because of
# how it is called is a trap for whoever calls it differently.
due_now() {  # id
  local waited
  read_attempts "$1"
  if [ "$ATT_N" -eq 0 ] || [ "$ATT_LAST" -eq 0 ]; then
    return 0
  fi
  waited=$(( $(date +%s) - ATT_LAST ))
  [ "$waited" -ge $(( $(backoff_minutes "$ATT_N") * 60 )) ]
}

# What OneDrive (or any drive with checked-out files) says when a file is open in Excel or checked out: the Graph
# code `resourceLocked`, or the HTTP status 423 Locked, whichever rclone
# passes through.
#
# Deliberately NOT a bare `423`: this is matched against the last line of
# rclone's stderr, where a three-digit number is as likely to be a byte count
# or an item id, and a network timeout wrongly told to close a file in Excel
# sends somebody looking for a window that is not open. `lock` is bounded on
# both sides for the same reason, so that "blocked" is not a lock.
LOCK_PATTERN='resourcelocked|(^|[^a-z])lock(ed)?([^a-z]|$)|423 locked'

transient() {  # id message — count the attempt, give up after MAX_ATTEMPTS
  local id="$1" message="$2" now minutes
  now=$(date +%s)
  read_attempts "$id"
  [ "$ATT_FIRST" -eq 0 ] && ATT_FIRST="$now"
  ATT_N=$((ATT_N + 1))
  minutes=$(( (now - ATT_FIRST) / 60 ))
  if [ "$ATT_N" -ge "$MAX_ATTEMPTS" ]; then
    if printf '%s' "$message" | grep -qiE "$LOCK_PATTERN"; then
      # The one failure in this list a person can actually clear, and the step
      # that clears it is nowhere near the error text. Said instead of the
      # error, not after it: a sentence that begins with an API code is a
      # sentence people stop reading before the instruction.
      write_result "$id" failed \
        "The accounting folder kept this file locked for ${minutes} minutes, which means it is open in Excel somewhere. Close it, then use Try again."
    else
      write_result "$id" failed \
        "The accounting folder did not accept it after ${ATT_N} tries over ${minutes} minutes: ${message}"
    fi
  else
    printf '%s %s %s\n' "$ATT_N" "$ATT_FIRST" "$now" > "${ATTEMPTS}/${id}"
    log "job ${id}: attempt ${ATT_N} failed, next try in $(backoff_minutes "$ATT_N") min — ${message}"
  fi
}

# Parse and validate every job in one python3 call (no jq on this box, the
# same choice as the intake script). Output:
# id<TAB>revision<TAB>action<TAB>source<TAB>target, or id<TAB>revision<TAB>invalid<TAB>reason.
# A job without a revision counts as 0, like the row it was written from.
mapfile -t LINES < <(python3 - "$JOBS" "$FILES" "$ALLOWED_PREFIX" "$REPLACEABLE" "$ALLOWED_FOLDERS" <<'PY'
import json, os, re, sys
jobs_dir, files_dir, prefix, replaceable, folders = sys.argv[1:6]
if folders == "unset":
    prefixes = (prefix,)
else:
    # Whole folders only. A bare remote ("drive:") or "/" is not a folder, and
    # allowing one would be the same as no limit at all.
    prefixes = tuple(
        f + "/" for f in (line.strip().rstrip("/") for line in folders.splitlines())
        if f and not f.endswith(":")
    )
# Read by a person on the invoice's page, and it is the one refusal they can do
# something about: the folder was changed in Settings after it was connected.
NOT_ALLOWED = (
    "This company's accounting folder is not one the server may file into. "
    "Connect the folder on the server, then use Try again."
)
bad_chars = re.compile(r"[\x00-\x1f]")
try:
    replaceable_re = re.compile(replaceable)
except re.error:
    replaceable_re = None  # a broken pattern allows nothing, never everything

def safe_remote(p):
    return (isinstance(p, str) and p.startswith(prefixes) and not bad_chars.search(p)
            and ".." not in p.split("/") and not p.endswith("/"))

for name in sorted(os.listdir(jobs_dir)):
    if not name.endswith(".json") or name.startswith("."):
        continue
    stem = name[:-5]
    try:
        job = json.load(open(os.path.join(jobs_dir, name), encoding="utf-8"))
        job_id = int(job["id"])
        assert str(job_id) == stem
        head = f"{job_id}\t{int(job.get('revision') or 0)}"
    except Exception:
        continue  # half-written or foreign; never act on it
    action, source, target = job.get("action"), job.get("source"), job.get("target")
    if not safe_remote(target):
        print(f"{head}\tinvalid\t{NOT_ALLOWED}")
    elif action == "move" and not safe_remote(source):
        print(f"{head}\tinvalid\tThe document is in a folder the server may not move files out of.")
    elif action in ("copy", "replace") and (
        not isinstance(source, str) or "/" in source or bad_chars.search(source)
        or not os.path.isfile(os.path.join(files_dir, str(job_id), source))
    ):
        print(f"{head}\tinvalid\tthe file for this job is missing on the box")
    elif action == "replace" and not (
        replaceable_re and replaceable_re.match(target.rsplit("/", 1)[-1])
    ):
        # The narrow hole, checked HERE: a job asking to replace anything but
        # the ERP's own generated sheet is refused by the box, not trusted.
        print(f"{head}\tinvalid\tthis file may not be replaced")
    elif action not in ("copy", "move", "replace"):
        print(f"{head}\tinvalid\tunknown action")
    else:
        print(f"{head}\t{action}\t{source}\t{target}")
PY
)

for line in "${LINES[@]}"; do
  IFS=$'\t' read -r id revision action source target <<< "$line"
  if [ "$action" = "invalid" ]; then
    write_result "$id" failed "$source"
    continue
  fi

  # The gap after a failed try has not elapsed. Left exactly as it is: still
  # in jobs/, no result, nothing logged. Checked AFTER the invalid branch, so
  # a job that is refused outright is still refused at once rather than
  # waiting out a ladder it can never climb.
  if ! due_now "$id"; then
    continue
  fi

  if [ "$action" = "replace" ]; then
    # The name was checked against REPLACEABLE above, so this is our own
    # generated sheet: copyto overwrites. No listing first, and a same-size
    # file is NOT treated as done — a month's numbers can change without the
    # byte count moving, and there is nothing here to protect.
    local_file="${FILES}/${id}/${source}"
    if err=$("$RCLONE_BIN" copyto "$local_file" "$target" 2>&1); then
      write_result "$id" filed ""
    else
      transient "$id" "$(printf '%s' "$err" | tail -n 1 | cut -c1-300)"
    fi
    continue
  fi

  existing=""
  if ! existing=$(remote_size "$target"); then
    transient "$id" "could not list the target folder"
    continue
  fi

  if [ "$action" = "copy" ]; then
    local_file="${FILES}/${id}/${source}"
    local_size=$(stat -c %s "$local_file")
    if [ -n "$existing" ]; then
      if [ "$existing" = "$local_size" ]; then
        write_result "$id" filed ""
      else
        write_result "$id" failed "A different file named '${target##*/}' is already in that folder."
      fi
      continue
    fi
    if err=$("$RCLONE_BIN" copyto "$local_file" "$target" 2>&1); then
      write_result "$id" filed ""
    else
      transient "$id" "$(printf '%s' "$err" | tail -n 1 | cut -c1-300)"
    fi
    continue
  fi

  # move
  if ! source_size=$(remote_size "$source"); then
    transient "$id" "could not list the source folder"
    continue
  fi
  if [ -z "$source_size" ]; then
    # Gone from the to-pay folder. Somebody moved it by hand — to exactly
    # here (done), or elsewhere (a person has to look).
    if [ -n "$existing" ]; then
      write_result "$id" filed ""
    else
      write_result "$id" failed "The document is no longer in '${source%/*}'. It may have been moved by hand."
    fi
    continue
  fi
  if [ -n "$existing" ]; then
    write_result "$id" failed "A file named '${target##*/}' is already in that folder."
    continue
  fi
  if err=$("$RCLONE_BIN" moveto "$source" "$target" 2>&1); then
    write_result "$id" filed ""
  else
    transient "$id" "$(printf '%s' "$err" | tail -n 1 | cut -c1-300)"
  fi
done

# A job that could not be removed keeps coming back; say so to systemd.
exit "$REMOVE_FAILED"
