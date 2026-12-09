#!/bin/zsh
# Render / round-trip an HWP(X) in real Windows Hangul running in a VM (no GUI on this Mac).
# Usage: render-windows.sh INPUT.hwpx OUTPUT.pdf [--roundtrip]
# Needs: ssh host alias in ~/.ssh/config (default "winvm", override with HWPX_WIN_HOST) pointing at the
#        Windows VM set up with scripts/win/setup-windows.ps1 (worker running in the logged-in session).
# Writes OUTPUT.pdf, OUTPUT.result.json (Hangul version, page count, round-trip result) and, with
# --roundtrip, OUTPUT.resaved.hwpx (the file as Hangul saved it; compare with compare-hwpx.py).
# Exit: 0 ok, 2 worker reported an error, 3 timeout, 4 ssh/scp failure.
set -euo pipefail
IN="${1:?input .hwp/.hwpx}"; OUT="${2:?output .pdf}"; OPS='["pdf"]'
[[ "${3:-}" == "--roundtrip" ]] && OPS='["pdf", "roundtrip"]'
H="${HWPX_WIN_HOST:-winvm}"
EXT="${IN##*.}"; ID="job$(date +%s)$$"
BASE="${OUT%.pdf}"
JOB="$(mktemp)"; trap 'rm -f "$JOB"' EXIT
print -r -- "{\"ops\": $OPS}" > "$JOB"

scp -q "$IN" "$H:C:/hwpx/inbox/$ID.$EXT" || exit 4
scp -q "$JOB" "$H:C:/hwpx/inbox/$ID.job.json" || exit 4          # job file last: the worker starts on it

for i in {1..180}; do
  if ssh -o BatchMode=yes "$H" "if exist C:\\hwpx\\outbox\\$ID.result.json (echo yes)" 2>/dev/null | grep -q yes; then
    break
  fi
  sleep 1
done
scp -q "$H:C:/hwpx/outbox/$ID.result.json" "$BASE.result.json" 2>/dev/null || { echo "timeout waiting for Hangul ($ID)" >&2; exit 3; }
ok=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['ok'])" "$BASE.result.json")
if [[ "$ok" != "True" ]]; then cat "$BASE.result.json" >&2; exit 2; fi
mkdir -p "$(dirname "$OUT")"
scp -q "$H:C:/hwpx/outbox/$ID.pdf" "$OUT" || exit 4
[[ "$OPS" == *roundtrip* ]] && scp -q "$H:C:/hwpx/outbox/$ID.resaved.hwpx" "$BASE.resaved.hwpx"
ssh -o BatchMode=yes "$H" "del /q C:\\hwpx\\outbox\\$ID.*" >/dev/null 2>&1 || true
cat "$BASE.result.json"
