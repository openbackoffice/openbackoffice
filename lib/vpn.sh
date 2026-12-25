# shellcheck shell=bash
# `install.sh vpn status [DIR]` — the account-free mesh VPN (E59, services/vpn/)
# in operation. Read-only, no root; exit code = number of findings, and a check
# it cannot make counts as one ("NOT measured"), like `backup status`.
#
# Without DIR it checks the machine: binary at the pinned version, both units
# enabled and active (is-active alone is the state a reboot loses), a mesh
# address on the interface, no exit in use, the host's DNS not taken over,
# Tailscale still up as the way back. With an instance DIR also: the instance
# names that mesh address (instance.yml mesh_host) and its proxy answers on it
# with a body. An EMPTY 200 is the proxy saying "no site for this name"
# (measured on the drill host, see lib/erp.sh _erp_get), so the body decides.
#
# Sourced by install.sh after common.sh and erp.sh. Needs $ROOT.

VPN_SVC="$ROOT/services/vpn"

vpn_status() {
  local dir="${1:-}" n=0 u v addr conf unit_dir peers line bad53=""
  [ $# -le 1 ] || { fail "vpn status takes an instance directory or nothing"; return 64; }
  _vs_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _vs_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  _vs_nm()  { printf '[sovereign] NOT measured %s\n' "$*"; n=$((n + 1)); }
  # shellcheck source=services/vpn/nvpn.conf
  . "$VPN_SVC/nvpn.conf"
  NVPN_BIN="${SOVEREIGN_NVPN_BIN:-$NVPN_BIN}"
  unit_dir="${SOVEREIGN_UNIT_DIR:-/etc/systemd/system}"
  local resolv="${SOVEREIGN_RESOLV_CONF:-/etc/resolv.conf}"
  if [ -n "$dir" ]; then erp_conf || return 1; erp_open "$dir" || return 1; fi

  # 1. the binary and the units
  v="$("$NVPN_BIN" --version 2>/dev/null)" || v=""
  if [ "$v" = "nvpn $NVPN_VERSION" ]; then _vs_ok "$NVPN_BIN is $NVPN_VERSION, the pinned version"
  elif [ -z "$v" ]; then _vs_bad "$NVPN_BIN missing: sudo services/vpn/nvpn-install.sh"
  else _vs_bad "$NVPN_BIN says '$v', nvpn.conf pins $NVPN_VERSION (every device of a mesh on one version)"; fi
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl show -p Version --value >/dev/null 2>&1; then
    _vs_nm "units: no systemd to ask (enabled, active)"
  else
    for u in $NVPN_UNITS; do
      v="$(systemctl is-enabled "$u" 2>/dev/null)" || true
      if [ "$v" = enabled ]; then _vs_ok "$u enabled (survives a restart)"
      else _vs_bad "$u is ${v:-not installed}, not enabled: the mesh is gone after the next restart"; fi
      v="$(systemctl is-active "$u" 2>/dev/null)" || true
      if [ "$v" = active ]; then _vs_ok "$u active"
      else _vs_bad "$u is ${v:-unknown}, not active"; fi
    done
  fi
  conf="$(sed -n 's/.* --config "\{0,1\}\([^" ]*\)"\{0,1\} .*/\1/p' "$unit_dir/nvpn.service" 2>/dev/null | head -n1)"
  if [ -n "$conf" ]; then _vs_ok "the daemon runs with config $conf (its identity)"
  else _vs_bad "cannot read the daemon's config from $unit_dir/nvpn.service"; fi

  # 2. the mesh address, and no exit
  addr="$(ip -4 -o addr show dev "$NVPN_IFACE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
  if [ -n "$addr" ]; then _vs_ok "mesh address $addr on $NVPN_IFACE"
  else _vs_bad "no address on $NVPN_IFACE: the daemon is down or not approved yet"; fi
  peers="$(ip -4 route show dev "$NVPN_IFACE" 2>/dev/null | grep -c 'scope link')" || peers=0
  _vs_ok "$peers peer route(s) over the mesh right now (information: a peer that is off has none)"
  if ip route show default 2>/dev/null | grep -q "dev $NVPN_IFACE"; then
    _vs_bad "the default route goes over $NVPN_IFACE: an exit is in use, and this setup builds none"
  else _vs_ok "no default route over $NVPN_IFACE (no exit)"; fi

  # 3. the host's DNS: not taken over. nvpn can manage resolv.conf and port 53
  # (its own documentation; issue #79 upstream: a :53 listener colliding with a
  # local resolver). A loopback listener (systemd-resolved's stub) serves this
  # host only; one on a wildcard or the mesh address is the takeover.
  if [ ! -r "$resolv" ]; then _vs_nm "$resolv not readable"
  elif [ -n "$addr" ] && grep -qE "^nameserver[[:space:]]+$addr\$" "$resolv"; then
    _vs_bad "$resolv points at the mesh address $addr: the mesh took over the host's DNS"
  else _vs_ok "$resolv does not point at the mesh"; fi
  if v="$(ss -lnuH 2>/dev/null)"; then
    while IFS= read -r line; do
      line="${line%%%*}"
      case "$line" in 127.*|'[::1]'|'') ;; *) bad53+=" $line" ;; esac
    done < <(printf '%s\n' "$v" | awk '$4 ~ /:53$/ {sub(/:53$/, "", $4); print $4}')
    if [ -z "$bad53" ]; then _vs_ok "no DNS listener on :53 beyond loopback (systemd-resolved's stub)"
    else _vs_bad "DNS listener on :53 at$bad53: beyond loopback (upstream issue #79)"; fi
  else _vs_nm "listeners on :53 (ss not available)"; fi

  # 4. the way back (E59: Tailscale is the base, the mesh runs next to it)
  if ! command -v tailscale >/dev/null 2>&1; then
    _vs_bad "tailscale not installed: the mesh would be the only way in, and Tailscale stays the way back"
  elif tailscale status --self --peers=false >/dev/null 2>&1; then _vs_ok "tailscale up (the way back)"
  else _vs_bad "tailscale not up: the mesh is the only way in right now"; fi

  # 5. the instance answers on the mesh address
  if [ -n "$dir" ]; then
    if [ -z "${E_MESH:-}" ]; then
      _vs_bad "instance $E_NAME names no mesh address: its proxy does not answer on the mesh (answer ERP_MESH_HOST, then new again)"
    elif [ -n "$addr" ] && [ "$E_MESH" != "$addr" ]; then
      _vs_bad "instance $E_NAME names $E_MESH, the mesh address is $addr: answer ERP_MESH_HOST=$addr, then new again"
    else
      _vs_ok "instance $E_NAME names the mesh address $E_MESH"
      v="$(curl -ks --fail --max-time 5 --resolve "$E_MESH:$ERP_WEB_PORT:${addr:-$E_MESH}" \
            "https://$E_MESH:$ERP_WEB_PORT/api/v1/setup" 2>/dev/null)" || v=""
      case "$v" in
        *'"needed":'*) _vs_ok "its proxy answers on https://$E_MESH:$ERP_WEB_PORT with a body" ;;
        '') _vs_bad "no body from https://$E_MESH:$ERP_WEB_PORT (an empty 200 means no site for that name)" ;;
        *) _vs_bad "unexpected answer from https://$E_MESH:$ERP_WEB_PORT/api/v1/setup" ;;
      esac
    fi
  fi

  if [ "$n" -eq 0 ]; then log "mesh VPN in operation: 0 findings"
  else log "mesh VPN: $n finding(s)"; fi
  return "$n"
}
