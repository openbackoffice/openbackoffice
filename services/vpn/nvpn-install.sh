#!/usr/bin/env bash
# services/vpn/nvpn-install.sh — the account-free mesh VPN on this machine (E59).
#
#   sudo services/vpn/nvpn-install.sh            install or check, enable, start
#   sudo services/vpn/nvpn-install.sh --join     ... then show this machine's join
#                                                request and wait for approval
#
# Machine level, not per instance: one mesh node per machine. Run as root,
# idempotent: a second run downloads nothing, writes no new identity and says
# what it found. It runs NEXT TO Tailscale, never instead of it (E59): it does
# not touch Tailscale, sets no exit node, no paid exit, no WireGuard exit, and
# leaves the host's DNS alone. It records the network and DNS state before and
# after and prints the difference, so "DNS unchanged" is measured, not assumed.
#
# Steps: archive by sha256 (nvpn.conf) -> binary -> config with a new identity
# (only if none exists) -> node name and inbound ports -> `nvpn service install`
# (two system units) -> end state. Exit code = end-state assertions that do not
# hold. The join request link holds a request SECRET: it goes into the admin
# device's app only, never into a chat, a ticket or this repository.
#
# Then, as the instance's user: add ERP_MESH_HOST=<the mesh address printed
# below> to the instance's answer file and run `install.sh new --answers FILE`
# again (second name in the proxy's second site slot), and check with
# `install.sh vpn status <instance dir>`.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=services/vpn/nvpn.conf
. "$HERE/nvpn.conf"
JOIN=""
case "${1:-}" in --join) JOIN=1 ;; "") ;; *) echo "usage: sudo $0 [--join]" >&2; exit 64 ;; esac
[ "$(id -u)" -eq 0 ] || { echo "[sovereign] needs root: sudo $0" >&2; exit 1; }
STATE_DIR=/var/lib/sovereign-vpn   # before/after records; no secrets in them

netstate() {
  echo "-- resolv.conf -> $(readlink -f /etc/resolv.conf)"; grep -v '^#' /etc/resolv.conf
  echo "-- resolvectl global"; resolvectl status --no-pager 2>/dev/null | awk '/^Global/,/^$/'
  echo "-- resolvectl dns";    resolvectl dns --no-pager 2>/dev/null | grep -v "$NVPN_IFACE"
  echo "-- listening :53";     ss -lnuH 2>/dev/null | awk '$4 ~ /:53$/ {print $4}' | sort
  echo "-- default routes";    ip route show default | sed -E 's/ expires [0-9]+sec//'
  ip -6 route show default | sed -E 's/ expires [0-9]+sec//; s/ nhid [0-9]+//'
  echo "-- tailscale";         { tailscale status --self --peers=false 2>&1 || true; } | head -n1
}

echo "== state before"
install -d -m 755 "$STATE_DIR"
[ -f "$STATE_DIR/net-before.txt" ] || netstate >"$STATE_DIR/net-before.txt"
echo "kept in $STATE_DIR/net-before.txt (first run's state; later runs compare against it)"

echo "== nvpn $NVPN_VERSION"
if [ "$("$NVPN_BIN" --version 2>/dev/null || true)" != "nvpn $NVPN_VERSION" ]; then
  t="$(mktemp -d)"; trap 'rm -rf "$t"' EXIT
  curl -fsSL -o "$t/nvpn.tgz" "$NVPN_URL"
  echo "$NVPN_SHA256  $t/nvpn.tgz" | sha256sum -c - >/dev/null \
    || { echo "[sovereign] FAIL archive does not match NVPN_SHA256; nothing installed" >&2; exit 1; }
  tar -xzf "$t/nvpn.tgz" -C "$t"
  install -m 755 "$t/nvpn/nvpn" "$NVPN_BIN"
  echo "installed $NVPN_BIN (sha256 of the archive checked)"
else
  echo "present: $("$NVPN_BIN" --version)"
fi

# An installed unit names its config; that one is used, never a second identity.
CONF="$(sed -n 's/.* --config "\{0,1\}\([^" ]*\)"\{0,1\} .*/\1/p' /etc/systemd/system/nvpn.service 2>/dev/null | head -n1)"
CONF="${CONF:-$NVPN_CONFIG}"
echo "== config $CONF"
install -d -m 700 "$(dirname "$CONF")"
if [ ! -f "$CONF" ]; then
  "$NVPN_BIN" init --config "$CONF" | grep -vi secret
else
  echo "present (identity kept)"
fi
"$NVPN_BIN" set --config "$CONF" --node-name "${NVPN_NODE_NAME:-$(hostname)}" \
  --fips-host-inbound-tcp-ports "$NVPN_INBOUND_TCP" >/dev/null
chmod 600 "$CONF"

echo "== service"
if [ -f /etc/systemd/system/nvpn.service ]; then
  echo "present: nvpn.service (not reinstalled)"
else
  "$NVPN_BIN" service install --config "$CONF"
  sleep 10
fi

echo "== state after (difference to before; expected: none)"
netstate >"$STATE_DIR/net-after.txt"
if diff "$STATE_DIR/net-before.txt" "$STATE_DIR/net-after.txt"; then echo "no difference"; fi

echo; echo "== end state"
n=0
for u in $NVPN_UNITS; do
  e="$(systemctl is-enabled "$u" 2>/dev/null || true)"; a="$(systemctl is-active "$u" 2>/dev/null || true)"
  if [ "$e" = enabled ] && [ "$a" = active ]; then echo "ok    $u enabled, active"
  else echo "FAIL  $u is-enabled=$e is-active=$a"; n=$((n + 1)); fi
done
if [ "$("$NVPN_BIN" --version)" = "nvpn $NVPN_VERSION" ]; then echo "ok    $NVPN_BIN is $NVPN_VERSION"
else echo "FAIL  $NVPN_BIN is not $NVPN_VERSION"; n=$((n + 1)); fi
if [ "$(stat -c '%a %U' "$CONF")" = "600 root" ]; then echo "ok    $CONF 600 root"
else echo "FAIL  $CONF is $(stat -c '%a %U' "$CONF"), expected 600 root"; n=$((n + 1)); fi
if ip route show default | grep -q "$NVPN_IFACE"; then echo "FAIL  default route over $NVPN_IFACE: an exit is in use"; n=$((n + 1))
else echo "ok    no default route over $NVPN_IFACE (no exit)"; fi
addr="$(ip -4 -o addr show dev "$NVPN_IFACE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
echo "mesh address: ${addr:-none yet} (before approval this is a placeholder; it changes when the roster arrives)"
echo "device id (public): $("$NVPN_BIN" status --config "$CONF" --json 2>/dev/null | grep -o 'npub1[a-z0-9]*' | head -n1)"

if [ -n "$JOIN" ]; then
  echo; echo "== join request: put the nvpn://join-request/... link into the admin device's app,"
  echo "   check that it shows the device id above, approve. The link holds a SECRET."
  "$NVPN_BIN" join-request --config "$CONF" --no-qr
fi
exit "$n"
