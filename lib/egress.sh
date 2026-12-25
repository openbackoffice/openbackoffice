# shellcheck shell=bash
# Egress lock (E36): while a stack starts for the first time on foreign data
# (restore, drill), containers must not open NEW connections to the outside.
# Replies to inbound traffic (ESTABLISHED) and container-to-container traffic on
# the same bridge stay allowed; the host itself is not affected.
#
# Rules live in Docker's DOCKER-USER chain, IPv4 and IPv6, tagged with a comment.
# They are NOT persistent: a reboot lifts the lock. That is deliberate — the
# installer calls egress_check before every first start instead of trusting it.
#
# Needs root. Nothing in this repository runs it on a real host by itself.

EGRESS_TAG="sovereign-egress-lock"
EGRESS_IPT="${EGRESS_IPT:-iptables -w}"
EGRESS_IPT6="${EGRESS_IPT6:-ip6tables -w}"

# One rule per bridge family: docker0 (default bridge) and br-* (compose networks).
_egress_specs() {
  printf '%s\n' \
    "-i docker0 ! -o docker0 -m conntrack --ctstate NEW -m comment --comment $EGRESS_TAG -j REJECT" \
    "-i br-+ ! -o br-+ -m conntrack --ctstate NEW -m comment --comment $EGRESS_TAG -j REJECT"
}

_egress_each_ipt() {  # runs "$@" with IPT set to each family
  local IPT
  for IPT in "$EGRESS_IPT" "$EGRESS_IPT6"; do "$@" || return 1; done
}

_egress_chain_exists() { $IPT -S DOCKER-USER >/dev/null 2>&1; }

_egress_set_one() {
  _egress_chain_exists || { fail "DOCKER-USER chain missing (${IPT%% *}) — is docker running with the iptables backend?"; return 1; }
  local spec
  while IFS= read -r spec; do
    # shellcheck disable=SC2086  # spec is a word list by design
    $IPT -C DOCKER-USER $spec 2>/dev/null || $IPT -I DOCKER-USER 1 $spec || return 1
  done < <(_egress_specs)
}

_egress_lift_one() {
  _egress_chain_exists || return 0
  local spec
  while IFS= read -r spec; do
    # shellcheck disable=SC2086
    while $IPT -C DOCKER-USER $spec 2>/dev/null; do $IPT -D DOCKER-USER $spec || return 1; done
  done < <(_egress_specs)
}

# Counts present rules across both families into _EGRESS_PRESENT.
_egress_count_one() {
  local spec
  _egress_chain_exists || return 0
  while IFS= read -r spec; do
    # shellcheck disable=SC2086
    $IPT -C DOCKER-USER $spec 2>/dev/null && _EGRESS_PRESENT=$((_EGRESS_PRESENT + 1))
  done < <(_egress_specs)
  return 0
}

egress_set() {
  _egress_each_ipt _egress_set_one || { fail "egress lock NOT set"; return 1; }
  egress_check >/dev/null || { fail "egress lock set but check fails"; return 1; }
  log "egress lock set"
}

egress_lift() {
  _egress_each_ipt _egress_lift_one || { fail "egress lock lift failed"; return 1; }
  local rc=0
  egress_check >/dev/null || rc=$?
  if [ "$rc" -eq 1 ]; then log "egress lock lifted"
  else fail "egress lock still (partly) present"; return 1; fi
}

# 0 = fully set · 1 = absent · 2 = partial (treat as broken)
egress_check() {
  local want
  _EGRESS_PRESENT=0
  want=$(( $(_egress_specs | wc -l) * 2 ))
  _egress_each_ipt _egress_count_one
  if [ "$_EGRESS_PRESENT" -eq "$want" ]; then log "egress lock: set ($want/$want)"; return 0
  elif [ "$_EGRESS_PRESENT" -eq 0 ]; then log "egress lock: absent"; return 1
  else fail "egress lock: partial ($_EGRESS_PRESENT/$want)"; return 2; fi
}

# egress_probe — the lock as an EFFECT, measured without root: a throwaway
# container (default bridge, which the lock covers) opens one new connection
# to the outside. Prints locked | open | unmeasured. The attempt goes to the
# placeholder domain, never to anything of an instance, and uses psql from the
# database image every ERP stack pulls anyway. Its error text tells the cases
# apart (measured on the drill host, 2026-10-30): REJECT gives "Connection
# refused"; a reached server gives a protocol error after "port 443 failed:";
# a timeout or a failed name lookup proves nothing either way.
EGRESS_PROBE_IMAGE="${EGRESS_PROBE_IMAGE:-postgres:16-alpine}"
EGRESS_PROBE_HOST="${EGRESS_PROBE_HOST:-example.com}"

egress_probe() {
  local out
  out="$(docker run --rm --entrypoint psql "$EGRESS_PROBE_IMAGE" \
    "host=$EGRESS_PROBE_HOST port=443 connect_timeout=5 sslmode=disable user=probe dbname=probe" 2>&1)" || true
  case "$out" in
    *'Connection refused'*) printf locked ;;
    *'timeout expired'*|*'could not translate host name'*|*'unreachable'*|*'No route to host'*) printf unmeasured ;;
    *'port 443 failed:'*) printf open ;;
    *) printf unmeasured ;;
  esac
}
