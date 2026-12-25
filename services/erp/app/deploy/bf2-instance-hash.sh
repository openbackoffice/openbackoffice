#!/usr/bin/env bash
#
# bf2_instance_hash [path] — this machine's bf2 instance identity (SAFE-1b, E1).
#
# Sourced, not run: `scripts/sanitize-nonprod-db.sh`, `deploy/bf2-arm.sh` and
# `deploy/bf2-host-audit.sh` all need the SAME answer the backend computes in
# `backend/app/core/instance.py`:
#
#     sha256("bf2-instance:" + machine-id with all whitespace removed)
#
# `tests/test_instance_arming.py::test_t7_the_hash_is_the_documented_formula_and_bash_agrees`
# pins the two to each other. Change one, change both.
#
# Prints nothing and returns 1 when the file is missing, unreadable, a
# directory or blank. Callers treat that as "no identity" and fail closed.
bf2_instance_hash() {
    local path="${1:-${BF2_MACHINE_ID_PATH:-/etc/machine-id}}" id
    [ -f "$path" ] && [ -r "$path" ] || return 1
    id=$(tr -d '[:space:]' < "$path") || return 1
    [ -n "$id" ] || return 1
    printf 'bf2-instance:%s' "$id" | sha256sum | cut -d' ' -f1
}
