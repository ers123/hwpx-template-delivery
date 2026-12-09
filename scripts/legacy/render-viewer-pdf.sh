#!/bin/zsh
# Render an HWP/HWPX file to PDF with "Hancom Office HWP Viewer" on macOS, unattended.
# Usage: render-viewer-pdf.sh INPUT.hwp[x] OUTPUT.pdf
# Exit: 0 ok, 2 window did not open, 3 PDF not found, 4 safety abort (Viewer not frontmost
#       or expected dialog missing; no keys were sent), 5 another render is running.
# Needs: Accessibility permission for the calling terminal (System Events GUI scripting).
#
# SAFETY: keystrokes always go to the frontmost app. Every key press below is preceded by a
# check that the Viewer is frontmost AND the expected sheet is open; otherwise it aborts
# without typing. Never run two renders at once (a lock enforces this) and never run it from
# an environment where the user is typing in another window at the same moment.
# Flow: open file -> 파일 > 인쇄... -> PDF button (saves directly to PDF) -> type a digits-only
# name (Korean IME leaves digits alone; paste is ignored by this sheet) -> Return -> find the
# PDF -> move to OUTPUT.pdf -> close the document window via its close button (no Cmd-W).
set -euo pipefail
# Opt-in: GUI keystrokes must never run while a person is using this Mac.
[[ "${HWPX_RENDER_GUI:-}" == "1" ]] || { echo "refusing: set HWPX_RENDER_GUI=1 only when nobody is using the Mac (keys go to the frontmost app)" >&2; exit 6; }
IN="${1:?input .hwp/.hwpx}"; OUT="${2:?output .pdf}"
APP="Hancom Office HWP Viewer"
IN_ABS="$(cd "$(dirname "$IN")" && pwd)/$(basename "$IN")"
WIN="$(basename "$IN_ABS")"
TAG="$(date +%s)$$"

LOCK="${TMPDIR:-/tmp}/render-viewer-pdf.lock"
mkdir "$LOCK" 2>/dev/null || { echo "another render is running ($LOCK)" >&2; exit 5; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

open -a "$APP" "$IN_ABS"
n=0
for i in {1..30}; do
  n=$(osascript -e "tell application \"System Events\" to tell process \"$APP\" to count (windows whose name is \"$WIN\")" 2>/dev/null || echo 0)
  [[ "$n" -ge 1 ]] && break; sleep 1
done
[[ "$n" -ge 1 ]] || { echo "document window did not appear" >&2; exit 2; }
sleep 2

set +e
osascript <<EOF
on frontOK()
  tell application "System Events" to return (name of first process whose frontmost is true) is "$APP"
end frontOK

tell application "$APP" to activate
delay 0.8
tell application "System Events" to tell process "$APP"
  set frontmost to true
  delay 0.3
  set w to (first window whose name is "$WIN")
  click menu item "인쇄..." of menu 1 of menu bar item "파일" of menu bar 1
  repeat 20 times
    if (count of sheets of w) > 0 then exit repeat
    delay 0.5
  end repeat
  if (count of sheets of w) = 0 then error "print sheet did not open" number 4004
  delay 2
  -- the PDF button of the print panel: AX "click" is ignored, so click its centre.
  set b to (first button of group 2 of splitter group 1 of sheet 1 of w whose description is "PDF")
  set {px, py} to position of b
  set {pw, ph} to size of b
  if not my frontOK() then error "Viewer not frontmost before PDF click" number 4004
  click at {px + (pw div 2) - 8, py + (ph div 2)}
  set ok to false
  repeat 20 times
    try
      if (count of sheets of sheet 1 of w) > 0 then
        set ok to true
        exit repeat
      end if
    end try
    delay 0.5
  end repeat
  if not ok then error "save sheet did not open" number 4004
  delay 1
  -- save sheet: name field is focused with its text selected
  if not my frontOK() then error "Viewer not frontmost before typing" number 4004
  key code 51
  keystroke "$TAG"
  delay 0.5
  if not my frontOK() then error "Viewer not frontmost before Return" number 4004
  if (count of sheets of sheet 1 of w) = 0 then error "save sheet vanished" number 4004
  key code 36
end tell
EOF
rc=$?
set -e
if [[ $rc -ne 0 ]]; then
  echo "safety abort: GUI state not as expected; no further keys sent (osascript rc=$rc)" >&2
  exit 4
fi

F=""
for i in {1..60}; do
  F=$(mdfind -onlyin "$HOME" "kMDItemFSName == '$TAG.pdf'" 2>/dev/null | head -1)
  [[ -z "$F" ]] && F=$(find "$HOME/Documents" "$HOME/Desktop" "$HOME/Downloads" -maxdepth 3 -name "$TAG.pdf" 2>/dev/null | head -1)
  if [[ -n "$F" && -s "$F" ]]; then
    s1=$(stat -f %z "$F"); sleep 1; s2=$(stat -f %z "$F")
    [[ "$s1" == "$s2" ]] && break
  fi
  sleep 1
done
[[ -n "$F" && -s "$F" ]] || { echo "saved PDF not found (tag $TAG)" >&2; exit 3; }
mkdir -p "$(dirname "$OUT")"
mv "$F" "$OUT"
# close the document window with its close button (never Cmd-W: that goes to the frontmost app)
osascript -e "tell application \"System Events\" to tell process \"$APP\" to click (first button of (first window whose name is \"$WIN\") whose subrole is \"AXCloseButton\")" >/dev/null 2>&1 || true
echo "$OUT"
