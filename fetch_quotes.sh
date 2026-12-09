#!/bin/sh
# One command: fetch every supplier's price, work through the reply window with a
# mailbox sweep and a page rebuild every ten minutes, then open the page.
#
#   ./fetch_quotes.sh [minutes]      the reply window, in minutes (60)
#
# The fetch is a refresh: `quote-all --browser`, the command AGENTS.md names as
# the explicit act of refreshing. It drives real browsers, so it takes 1-3
# minutes, opens one window per supplier that needs one, and fails per supplier
# rather than as a whole.
#
# The minutes after it are for the two kinds of reply that only arrive by mail -
# the suppliers whose quote tool emails a copy of the quote it has just
# generated, and the ones with no quote page at all - and they are worked through
# in passes of ten minutes. Each pass reads the mailbox, recording those replies
# and clearing what it read, and rebuilds the page, so the copy opened at the end
# carries every reply that arrived. A window shorter than ten minutes is one pass.
#
# Ctrl-C stops it where it is. What has already been fetched and recorded is kept,
# and the replies can be read later with `oilwatch monitor-email`.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"
OILWATCH_ROOT="$here"
export OILWATCH_ROOT
# The shared env file, so the log path is written once rather than here.
. ./oilwatch_env.sh

python=./.venv/bin/python
wait_minutes="${1:-60}"
wait_seconds=$((wait_minutes * 60))
# Passes of ten minutes, and never none: a short window still sweeps once.
passes=$((wait_seconds / 600))
[ "$passes" -lt 1 ] && passes=1
pass_seconds=$((wait_seconds / passes))
pass_minutes=$((pass_seconds / 60))

echo
echo "=== OilWatch: new quotes from every supplier ==="
echo
echo "Fetching (1-3 minutes; browser windows will open)..."
"$python" -m oilwatch.cli quote-all --browser || \
  echo "WARNING: the sweep exited with an error - see the lines above."

pass=0
while [ "$pass" -lt "$passes" ]; do
  pass=$((pass + 1))
  echo
  echo "Reply window: pass $pass of $passes, waiting $pass_minutes minute(s)."
  echo "Ctrl-C to stop here; the prices already fetched are kept."
  sleep "$pass_seconds"

  echo "Reading the mailbox for the replies..."
  "$python" -m oilwatch.cli monitor-email

  echo "Rebuilding the results page..."
  "$python" tools/build_explorer.py
done

page="$here/data/oilwatch-explorer.html"
echo
echo "Opening the results page..."
# WSLg can open it in the distro's browser; a distro without one falls back to
# the Windows shell. OILWATCH_OPEN overrides both, and a box with neither just
# gets the path printed rather than a spurious failure after the work is done.
if [ -n "${OILWATCH_OPEN:-}" ]; then
  "$OILWATCH_OPEN" "$page"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$page"
elif [ -x /mnt/c/Windows/explorer.exe ]; then
  /mnt/c/Windows/explorer.exe "$(wslpath -w "$page")"
else
  echo "Open it yourself: $page"
fi

echo
echo "Done - swept the mailbox $passes time(s)."
