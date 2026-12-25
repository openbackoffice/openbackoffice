#!/usr/bin/env bash
# services/ai/ai-proxy-install.sh — let this machine's containers reach the
# local model server (BOT-1b, E102).
#
#   sudo services/ai/ai-proxy-install.sh            install or check, enable, start
#   sudo services/ai/ai-proxy-install.sh --remove   stop, disable, remove the units
#
# Machine level, not per instance: one model server per machine, one forwarder.
# The model server (Ollama) keeps listening on loopback only; this adds a socket
# on the address of Docker's default bridge (what `host-gateway` resolves to in
# a container) that forwards to it. Nothing on the site network can reach it:
# the bridge address is not routed there.
#
# It installs no model server and pulls no model: both are the operator's
# choice (size, disk). It says what it finds. Exit code = end-state assertions
# that do not hold. Then, as the instance's user: `install.sh ai status DIR`.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_DIR="${SOVEREIGN_UNIT_DIR:-/etc/systemd/system}"
NAME=sovereign-ai-proxy
PORT=11434
REMOVE=""
case "${1:-}" in --remove) REMOVE=1 ;; "") ;; *) echo "usage: sudo $0 [--remove]" >&2; exit 64 ;; esac
[ "$(id -u)" -eq 0 ] || { echo "[sovereign] needs root: sudo $0" >&2; exit 1; }

if [ -n "$REMOVE" ]; then
  systemctl disable --now "$NAME.socket" "$NAME.service" 2>/dev/null || true
  rm -f "$UNIT_DIR/$NAME.socket" "$UNIT_DIR/$NAME.service"
  rm -rf "$UNIT_DIR/$NAME.socket.d"
  systemctl daemon-reload
  echo "[sovereign] removed $NAME (the model server itself is untouched)"
  exit 0
fi

echo "== the model server on loopback"
if curl -fsS -m 5 "http://127.0.0.1:$PORT/api/version" >/dev/null 2>&1; then
  echo "answers on 127.0.0.1:$PORT"
else
  echo "[sovereign] FAIL nothing answers on 127.0.0.1:$PORT. Install the model server first (see services/ai/README.md); nothing changed" >&2
  exit 1
fi

echo "== the address containers reach the host on"
addr="$(ip -4 -o addr show dev docker0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
[ -n "$addr" ] || { echo "[sovereign] FAIL docker0 has no IPv4 address: is Docker installed and running? Nothing changed" >&2; exit 1; }
echo "docker0 is $addr"

echo "== units"
install -m 644 "$HERE/$NAME.socket" "$UNIT_DIR/$NAME.socket"
install -m 644 "$HERE/$NAME.service" "$UNIT_DIR/$NAME.service"
install -d -m 755 "$UNIT_DIR/$NAME.socket.d"
printf '[Socket]\nListenStream=\nListenStream=%s:%s\n' "$addr" "$PORT" >"$UNIT_DIR/$NAME.socket.d/listen.conf"
systemctl daemon-reload
systemctl enable "$NAME.socket" >/dev/null
systemctl restart "$NAME.socket"

echo "== end state"
bad=0
v="$(systemctl is-enabled "$NAME.socket" 2>/dev/null || true)"
echo "$NAME.socket is-enabled: $v"; [ "$v" = enabled ] || bad=$((bad + 1))
v="$(systemctl is-active "$NAME.socket" 2>/dev/null || true)"
echo "$NAME.socket is-active:  $v"; [ "$v" = active ] || bad=$((bad + 1))
if curl -fsS -m 10 "http://$addr:$PORT/api/version" >/dev/null 2>&1; then
  echo "the model server answers on $addr:$PORT"
else
  echo "[sovereign] FAIL nothing answers on $addr:$PORT (a host firewall dropping the bridge?)"; bad=$((bad + 1))
fi
echo "[sovereign] $bad assertion(s) do not hold. Next, as the instance's user: ./install.sh ai status DIR"
exit "$bad"
