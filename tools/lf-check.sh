#!/usr/bin/env bash
# Red if any tracked text file contains a carriage return.
set -euo pipefail
cd "$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
bad=0
while IFS= read -r f; do
  [ -f "$f" ] || continue
  if grep -Iq $'\r' "$f"; then printf '[lf] CRLF in %s\n' "$f"; bad=1; fi
done < <(git ls-files -co --exclude-standard)
[ "$bad" -eq 0 ] && printf '[lf] ok\n'
exit "$bad"
