# shellcheck shell=bash
# Network checks and VPN helpers. Read-only.

SYS_NET="${SYS_NET:-/sys/class/net}"
NETPLAN_GET="${NETPLAN_GET:-netplan get}"
NETWORKD_RUN="${NETWORKD_RUN:-/run/systemd/network}"
NETWORKCTL="${NETWORKCTL:-networkctl}"

# Without root, netplan cannot be read: its files are 0600 since Ubuntu 22.04,
# and so is what it renders for networkd. Measured on the drill host
# (2026-10-30): `netplan get` fails with "Permission denied", which this check
# used to read as "not configured" — red on a box that had its DHCP lease.
# What stays readable: the NAME of the rendered file (netplan writes
# 10-netplan-<if>.network only for an interface it configures) and networkd's
# runtime status, which names that file and the lease it produced.
# _net_runtime IFC → prints dhcp4 | static | nothing (unmeasured)
_net_runtime() {
  local ifc="$1" st
  [ -e "$NETWORKD_RUN/10-netplan-$ifc.network" ] || return 0
  st="$($NETWORKCTL status --no-pager "$ifc" 2>/dev/null)" || return 0
  grep -qE "Network File: .*/10-netplan-$ifc\\.network\$" <<<"$st" || return 0
  if grep -q '(DHCPv4' <<<"$st"; then printf dhcp4
  elif grep -qE '^[[:space:]]*Address: [0-9]' <<<"$st"; then printf static
  fi
}

# Drill finding: after an offline install, the NIC had no dhcp4 in netplan. The
# box came up without an address as soon as it was moved to its real network.
# Every physical interface with a carrier must be configured: dhcp4 or addresses.
check_net_dhcp() {
  command -v "${NETPLAN_GET%% *}" >/dev/null 2>&1 || { warn "netplan not found — skipped"; return 0; }
  local ifdir ifc carrier dhcp addr rt bad=0 seen=0
  for ifdir in "$SYS_NET"/*; do
    ifc="${ifdir##*/}"
    [ -e "$ifdir/device" ] || continue          # skip lo, bridges, veth, VPN
    case "$ifc" in wl*) continue ;; esac        # Wi-Fi is configured elsewhere
    carrier="$(cat "$ifdir/carrier" 2>/dev/null || echo 0)"
    [ "$carrier" = 1 ] || continue
    seen=1
    if ! dhcp="$($NETPLAN_GET "ethernets.$ifc.dhcp4" 2>/dev/null)"; then
      rt="$(_net_runtime "$ifc")"
      if [ -n "$rt" ]; then
        log "net $ifc configured by netplan ($rt, read from networkd; netplan itself needs root)"
      else
        warn "net $ifc: netplan unreadable without root and no netplan-rendered state found; NOT measured"
        human "sudo netplan get ethernets.$ifc   (must show dhcp4: true or addresses)"
      fi
      continue
    fi
    addr="$($NETPLAN_GET "ethernets.$ifc.addresses" 2>/dev/null)"
    if [ "$dhcp" = true ] || { [ -n "$addr" ] && [ "$addr" != null ]; }; then
      log "net $ifc configured (dhcp4=${dhcp:-null})"
    else
      fail "net $ifc has a carrier but neither dhcp4 nor addresses in netplan"
      human "add 'ethernets: {$ifc: {dhcp4: true}}' under /etc/netplan/, then: sudo netplan apply"
      bad=1
    fi
  done
  [ "$seen" = 1 ] || warn "no wired interface with carrier found"
  return "$bad"
}

# E37: only the primary instance advertises subnet routes. Every other instance
# joins as a plain node — two nodes advertising the same routes split traffic.
vpn_up_command() {  # vpn_up_command primary|secondary HOSTNAME [ROUTES]
  local role="$1" host="$2" routes="${3:-}"
  case "$role" in
    primary)
      [ -n "$routes" ] || { fail "primary needs routes"; return 1; }
      printf 'sudo tailscale up --hostname=%s --ssh --accept-dns=false --advertise-routes=%s\n' "$host" "$routes" ;;
    secondary)
      printf 'sudo tailscale up --hostname=%s --ssh --accept-dns=false\n' "$host" ;;
    *) fail "role must be primary or secondary"; return 1 ;;
  esac
}
