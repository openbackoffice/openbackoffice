# shellcheck shell=bash
# lib/ai.sh — `install.sh ai status [DIR]`: can this instance's ERP reach the
# local model server, and does it hold the models the assistant's local stages
# ask for (BOT-1b, E102)? Read-only, no root. Exit code = number of findings;
# "NOT measured" counts as one.

AI_UNITS="sovereign-ai-proxy.socket"

# One Python run inside the instance's backend: the URL it would call, whether
# it answers, the models it lists, and the model each local lane resolves to on
# this machine (the ERP's own catalog reader, so the names are the ERP's).
_ai_probe_py='
import json, os, urllib.request
from app.services import model_catalog as m
url = os.environ.get("AI_LOCAL_BASE_URL", "")
print("URL", url or "-")
try:
    with urllib.request.urlopen(url.rstrip("/") + "/models", timeout=10) as r:
        ids = [x.get("id", "") for x in json.load(r).get("data", [])]
    print("REACH ok")
    print("MODELS", " ".join(ids) or "-")
except Exception as exc:
    print("REACH", type(exc).__name__)
for lane in ("plan.local", "distill.local", "chat.local"):
    print("LANE", lane, m.local_lane_model(lane) or "-")
# BOT-1c (E104): the speech model for voice messages, as the ERP itself picks it.
try:
    from app.core.config import settings
    from app.services.bot_assistant.voice import voice_model
    from app.services.meeting_transcribe import resolve_model
    name = voice_model()
    try:
        resolve_model(name, settings.meeting_hf_cache_path)
        print("VOICE", name, "ok")
    except SystemExit:
        print("VOICE", name, "missing")
except ImportError:
    print("VOICE - n/a")
'

ai_status() {
  local dir="${1:-}" n=0 u v out url models lane mid
  [ $# -le 1 ] || { fail "ai status takes an instance directory or nothing"; return 64; }
  _as_ok()  { printf '[sovereign] ok           %s\n' "$*"; }
  _as_bad() { printf '[sovereign] FINDING      %s\n' "$*"; n=$((n + 1)); }
  _as_nm()  { printf '[sovereign] NOT measured %s\n' "$*"; n=$((n + 1)); }

  # 1. the forwarder, which survives a restart only when enabled
  if ! command -v systemctl >/dev/null 2>&1 || ! systemctl show -p Version --value >/dev/null 2>&1; then
    _as_nm "units: no systemd to ask (enabled, active)"
  else
    for u in $AI_UNITS; do
      v="$(systemctl is-enabled "$u" 2>/dev/null)" || true
      if [ "$v" = enabled ]; then _as_ok "$u enabled (survives a restart)"
      else _as_bad "$u is ${v:-not installed}, not enabled: sudo services/ai/ai-proxy-install.sh"; fi
      v="$(systemctl is-active "$u" 2>/dev/null)" || true
      if [ "$v" = active ]; then _as_ok "$u active"; else _as_bad "$u is ${v:-unknown}, not active"; fi
    done
  fi

  # 2. from the instance's own backend: the path the assistant takes
  if [ -z "$dir" ]; then
    printf '[sovereign] %d finding(s). Name an instance directory to check what its ERP reaches.\n' "$n"
    return "$n"
  fi
  erp_conf || return 1
  erp_open "$dir" || return 1
  if ! out="$(erp_compose exec -T backend python -c "$_ai_probe_py" 2>/dev/null)"; then
    _as_nm "the ERP's backend did not run the probe (stack $E_NAME not running, or an ERP from before BOT-1b)"
    printf '[sovereign] %d finding(s).\n' "$n"
    return "$n"
  fi
  url="$(printf '%s\n' "$out" | sed -n 's/^URL //p')"
  v="$(printf '%s\n' "$out" | sed -n 's/^REACH //p')"
  if [ "$v" = ok ]; then _as_ok "the ERP reaches the local model server at $url"
  else _as_bad "the ERP does not reach $url (${v:-no answer}): is the forwarder installed, and the model server running?"; fi
  models=" $(printf '%s\n' "$out" | sed -n 's/^MODELS //p') "
  while read -r lane mid; do
    [ -n "$lane" ] || continue
    if [ "$mid" = - ]; then _as_bad "lane $lane resolves to no model (is the model catalog mounted?)"
    elif [ "$v" != ok ]; then _as_nm "lane $lane -> $mid: installed or not (server not reachable)"
    elif [[ "$models" == *" $mid "* || "$models" == *" $mid:latest "* ]]; then _as_ok "lane $lane -> $mid installed"
    else _as_bad "lane $lane -> $mid is NOT installed on the model server (ollama pull $mid, as its operator)"; fi
  done < <(printf '%s\n' "$out" | sed -n 's/^LANE //p')
  # 3. the speech model for voice messages (BOT-1c, E104): a file on this
  # machine, so a check here and not only a sentence in the guide
  read -r v mid <<<"$(printf '%s\n' "$out" | sed -n 's/^VOICE //p')"
  case "$mid" in
    ok)      _as_ok "voice messages: speech model $v is in the cache" ;;
    n/a)     _as_ok "voice messages: this ERP version makes no voice drafts" ;;
    missing) _as_bad "voice messages: no speech model in the instance's hf-cache (small, medium or base): operator guide, section 14" ;;
    *)       _as_nm "voice messages: the ERP named no speech model" ;;
  esac
  printf '[sovereign] %d finding(s). Whether local AI is armed is shown in the ERP: Settings, Instance.\n' "$n"
  return "$n"
}
