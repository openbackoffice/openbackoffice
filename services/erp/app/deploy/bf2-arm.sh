#!/usr/bin/env bash
#
# bf2-arm.sh — read or REDUCE this instance's arming (SAFE-1b, E3).
#
#   bash ~/bf2/deploy/bf2-arm.sh --status              read-only, per channel
#   bash ~/bf2/deploy/bf2-arm.sh --disarm <channel>    one channel
#   bash ~/bf2/deploy/bf2-arm.sh --disarm all          every channel
#
# ⛔ There is deliberately NO --arm. Arming is "Test & arm" in Settings →
# Instance, after one successful connection test and with the first 8
# characters of this machine's hash typed in. A script that arms ends up in a
# how-to, and the how-to gets followed on the drill box.
#
# Talks to bf2_postgres only, never to the backend: it has to work while the
# backend is stopped (emergency switch) and before it is started (restore).
# The backend picks a disarm up within 30 s (instance_arming.REFRESH_SECONDS).
#
# Exit codes: 0 ok · 1 usage/refused · 2 database unreachable.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/bf2-instance-hash.sh
. "$HERE/bf2-instance-hash.sh"

CONTAINER_DB="${BF2_DB_CONTAINER:-bf2_postgres}"
DB_NAME="${BF2_DB_NAME:-brightfuture}"
DB_USER="${BF2_DB_USER:-bf2}"
# Must equal instance_arming.CHANNEL_KEYS; tests/test_messenger.py holds it (BOT-1a:
# boltcard had been missing here since POS-BTC-2, seen in three blueprint runs).
CHANNELS="mail ai_cloud ai_local social website feeds btcpay boltcard messenger"

psql_q() { docker exec -i "$CONTAINER_DB" psql -qtAX -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$DB_NAME" "$@"; }

usage() { sed -n '3,9p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

psql_q -c 'SELECT 1' >/dev/null 2>&1 || { echo "bf2-arm: cannot reach database '$DB_NAME' in '$CONTAINER_DB'" >&2; exit 2; }

case "${1:-}" in
    --status)
        here=$(bf2_instance_hash) || here=""
        echo "this machine: ${here:-UNKNOWN (${BF2_MACHINE_ID_PATH:-/etc/machine-id} unreadable) — every channel is unarmed}"
        for ch in $CHANNELS; do
            h=$(psql_q -v ch="$ch" <<'SQL' 2>/dev/null
SELECT COALESCE(value::jsonb #>> ARRAY['channels', :'ch', 'instance_hash'], '')
  FROM app_settings WHERE key = 'instance_arming';
SQL
)
            if [ -z "$h" ]; then state="unarmed"
            elif [ -n "$here" ] && [ "$h" = "$here" ]; then state="armed"
            else state="armed elsewhere (${h:0:8}…)"; fi
            printf '  %-10s %s\n' "$ch" "$state"
        done
        ;;
    --disarm)
        target="${2:-}"
        [ -n "$target" ] || usage
        if [ "$target" = all ]; then
            psql_q <<'SQL' >/dev/null || exit 2
UPDATE app_settings
   SET value = jsonb_set(value::jsonb, '{channels}', '{}'::jsonb)::text, updated_at = now()
 WHERE key = 'instance_arming';
SQL
        else
            case " $CHANNELS " in *" $target "*) ;; *) echo "bf2-arm: unknown channel '$target' (one of: $CHANNELS, all)" >&2; exit 1 ;; esac
            psql_q -v ch="$target" <<'SQL' >/dev/null || exit 2
UPDATE app_settings
   SET value = (value::jsonb #- ARRAY['channels', :'ch'])::text, updated_at = now()
 WHERE key = 'instance_arming';
SQL
        fi
        echo "bf2-arm: disarmed ${target}. The backend follows within 30 s."
        ;;
    *) usage ;;
esac
