# shellcheck shell=bash
# The site's certificate: where it comes from, and how long it lasts (PUB-1).
#
# WHY THIS FILE EXISTS. Every other host mechanism in this repository is a
# systemd unit, and the abnahme rule measures those with `systemctl is-enabled`:
# a unit started by hand is active and disabled, which is exactly the state that
# disappears at the next reboot. A public certificate has no unit. The proxy
# renews it itself, when a third of the lifetime is left, and keeps the account
# and the certificate in its own volume — so there is nothing to enable and
# nothing to forget.
#
# That sounds like an improvement and is also the danger: a renewal that stops
# working leaves no trace on the host at all. The proxy keeps serving the
# certificate it already has, for up to 90 days, and then every browser refuses
# it on the same morning. `is-enabled` cannot see that; only the days remaining
# can, which is what this check reads.
#
# It is read-only and needs no root.

_st_ok()  { printf '[sovereign] ok           %s\n' "$1"; }
_st_bad() { n=$((n + 1)); printf '[sovereign] FINDING      %s\n' "$1"; }
_st_nm()  { n=$((n + 1)); printf '[sovereign] NOT MEASURED %s\n' "$1"; }

#: The proxy renews at a third of the lifetime left, which for the 90-day
#: certificates public authorities issue IS 30 days. A threshold at 30 would
#: therefore go red in the normal course of things, every cycle, until the
#: proxy's next renewal check runs — and a finding that appears on a healthy
#: machine teaches people to ignore findings. At 21 days the proxy has had nine
#: days and hundreds of attempts, so still being there is a real fault.
SITE_CERT_MIN_DAYS="${SITE_CERT_MIN_DAYS:-21}"

site_status() {  # site_status DIR → findings on stderr/stdout, exit = findings
  local dir="${1:-}" n=0 env_file tls host port pem issuer enddate left end_s
  [ -n "$dir" ] || { fail "site status needs the instance directory"; return 1; }
  env_file="${dir%/}/.env"
  [ -r "$env_file" ] || { fail "cannot read $env_file"; return 1; }

  #: The upstream names carry the ERP's prefix, so match on the suffix rather
  #: than on a prefix this repository is not allowed to know (K2, E44).
  tls="$(grep -m1 -E '^[A-Z0-9_]*TLS_DIRECTIVE=' "$env_file" | cut -d= -f2- || true)"
  host="$(grep -m1 -E '^[A-Z0-9_]*SITE_HOST=' "$env_file" | cut -d= -f2- || true)"
  port="$(grep -m1 -E '^[A-Z0-9_]*HTTPS_PORT=' "$env_file" | cut -d= -f2- || true)"
  port="${port:-${ERP_WEB_PORT:-9443}}"

  if ! grep -qE '^[A-Z0-9_]*TLS_DIRECTIVE=' "$env_file"; then
    _st_ok "this instance predates PUB-1 (no TLS_DIRECTIVE line): its proxy serves its own CA, and there is no expiry to watch"
  elif [ -n "$tls" ]; then
    case "$tls" in
      *internal*) _st_ok "certificate from the proxy's own CA ($tls): nothing expires that anyone must renew" ;;
      *) _st_bad "TLS_DIRECTIVE is '$tls', which this check does not know: expected 'tls internal' or an empty value" ;;
    esac
  elif [ -z "$host" ]; then
    _st_bad "a public certificate is expected (TLS_DIRECTIVE is empty) but no SITE_HOST is set: the proxy has no name to get one for"
  elif ! command -v openssl >/dev/null 2>&1; then
    _st_nm "the certificate for $host (openssl not installed)"
  else
    #: Asked of the proxy on loopback, with the site host as the server name, so
    #: this reads the certificate it actually holds for that name. Going out
    #: over the public name would also need DNS and the router looping a public
    #: name back into the LAN, and a failure there would be reported as a
    #: certificate problem when it was neither.
    pem="$(echo | openssl s_client -connect "127.0.0.1:$port" -servername "$host" 2>/dev/null \
            | sed -n '/BEGIN CERTIFICATE/,/END CERTIFICATE/p')"
    if [ -z "$pem" ]; then
      _st_bad "the proxy serves NO certificate for $host on 127.0.0.1:$port: it has none for that name, so every handshake fails before a request is made"
      printf '[sovereign]              the challenge must arrive on port 443 from outside: router forwards WAN 443 to %s here, and a DNS record for %s points at this line. Then: docker logs %s_web 2>&1 | grep -i acme\n' \
        "$port" "$host" "${E_NAME:-<instance>}"
    else
      issuer="$(printf '%s\n' "$pem" | openssl x509 -noout -issuer 2>/dev/null)"
      enddate="$(printf '%s\n' "$pem" | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2-)"
      case "$issuer" in
        *"Local Authority"*|*"local authority"*)
          _st_bad "$host is served a certificate from the proxy's OWN CA although a public one is expected: every browser still warns, and the automated issuance has not succeeded once" ;;
        *)
          end_s="$(date -d "$enddate" +%s 2>/dev/null || echo 0)"
          left=$(( (end_s - $(date +%s)) / 86400 ))
          if [ "$end_s" -eq 0 ]; then
            _st_nm "how long the certificate for $host lasts (could not read '$enddate')"
          elif [ "$left" -le 0 ]; then
            _st_bad "the certificate for $host EXPIRED on $enddate: nobody reaches this instance without clicking through a warning"
          elif [ "$left" -lt "$SITE_CERT_MIN_DAYS" ]; then
            _st_bad "the certificate for $host expires in $left day(s), on $enddate: renewal starts at 30 days left, so it has been failing for days"
          else
            _st_ok "public certificate for $host valid for $left more day(s), until $enddate"
          fi ;;
      esac
    fi
  fi

  #: The one wiring mistake that costs the most, and it cannot be seen from
  #: outside: the bare name on which the proxy refuses the unauthenticated
  #: kiosk API. With a public name as the instance's address it must BE that
  #: name; left at localhost, the kiosk's write is answered for the internet.
  if [ -z "$tls" ] && grep -qE '^[A-Z0-9_]*TLS_DIRECTIVE=' "$env_file"; then
    local ext
    ext="$(grep -m1 -E '^[A-Z0-9_]*EXTERNAL_HOSTNAME=' "$env_file" | cut -d= -f2- || true)"
    if [ "$ext" = "$host" ] && [ -n "$host" ]; then
      _st_ok "the unauthenticated kiosk API is refused on $ext, the name the internet uses"
    else
      _st_bad "EXTERNAL_HOSTNAME is '$ext' while the public name is '$host': the kiosk's unauthenticated write is answered for everyone outside"
    fi
  fi

  if [ "$n" -eq 0 ]; then log "the site's certificate: 0 findings"
  else log "the site's certificate: $n finding(s)"; fi
  return "$n"
}
