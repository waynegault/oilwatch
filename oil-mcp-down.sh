#!/bin/sh
# Stop the OilWatch MCP server that oil-mcp-up started. Harmless when nothing is up.
#
# Install it with install-wsl-helpers.sh from this checkout, never by hand: the
# installed name is a symlink back to this file, so there is no second copy to drift.
#
# This is the WSL side of the old Windows bridge. It asks the kernel who is listening
# on the port (`ss`) rather than netstat.exe, and stops the pid with a plain signal
# rather than taskkill.exe, because the server is now a process in this distro.
# appendWindowsPath is false in /etc/wsl.conf, so no Windows tool would be on the
# PATH anyway.
set -eu

PORT="${MCP_PORT:-8000}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
PIDFILE="$XDG_RUNTIME_DIR/oilwatch-mcp-$PORT.pid"

# The port's listening pids, so the same question can be asked before and after.
# -H drops the header row; the pid is the only field taken from users:(("python",pid=...)).
listening_pids() {
  ss -ltnpH "sport = :$PORT" 2>/dev/null \
    | grep -o 'pid=[0-9][0-9]*' \
    | cut -d= -f2 \
    | sort -u
}

pids=$(listening_pids)

if [ -z "$pids" ]; then
  rm -f "$PIDFILE"
  echo "oil-mcp-down: nothing listening on port $PORT"
  exit 0
fi

# SIGTERM first: the server holds SQLite handles and an MCP session, and killing it
# outright is the fallback rather than the opening move.
for pid in $pids; do
  kill -TERM "$pid" 2>/dev/null || true
done

# Bounded wait for the port to clear. A server that is mid-response can take a moment;
# this bounds the wait without treating "slower than expected" as a failure.
i=0
while [ "$i" -lt 20 ] && [ -n "$(listening_pids)" ]; do
  i=$((i + 1))
  sleep 0.25
done

# Whatever ignored SIGTERM is stopped outright: the caller asked for it gone.
for pid in $(listening_pids); do
  kill -KILL "$pid" 2>/dev/null || true
done

# The exit status is the *condition*, never this invocation's kill count. Two runs
# overlap routinely — the TTL timer fires while a hand-run is in flight, or two
# timers fire together — and then they both see the listening pid, the first one
# removes it, and the second's kill fails because there is nothing left to kill.
# Counting wins made that second run exit 1, and systemd recorded it as a failed
# transient unit: two of them on 2026-09-24 at 17:14, both oil-mcp-down, both having
# done their job. "The listener I wanted gone is gone" is success.
remaining=$(listening_pids)
if [ -z "$remaining" ]; then
  rm -f "$PIDFILE"
  echo "oil-mcp-down: port $PORT is clear"
  exit 0
fi

echo "oil-mcp-down: port $PORT still has a listener (pids: $remaining)" >&2
exit 1
