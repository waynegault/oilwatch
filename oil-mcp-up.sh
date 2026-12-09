#!/bin/sh
# Start the OilWatch MCP server in this WSL checkout, on demand, and let it die.
#
#   oil-mcp-up [ttl_minutes]        # default 240; oil-mcp-down stops it sooner
#
# The gateway cannot start an HTTP MCP server, so a transport that is not a spawned
# stdio child needs something to start it: this is that something. Run it before the
# first oilwatch tool call of a session. It is idempotent (a server already listening
# is left alone) and it schedules its own stop, so nothing is left running.
#
# Why HTTP at all: a spawned stdio child that misses its init budget can take the whole
# gateway down with a child-cleanup rejection (an OpenClaw defect, not OilWatch's); a
# server reached over a URL cannot — only a spawned child has an authority to lose.
#
# The server is a *WSL* process, running this checkout's own .venv, because the repo
# lives in WSL. It binds loopback by default, which is what a client on this box
# needs; set MCP_HOST=0.0.0.0 when the client is across the VM boundary, where WSL2
# forwards a Windows-side localhost to a listener that is not loopback-only.
#
# Install it with install-wsl-helpers.sh from this checkout, never by hand: the
# installed name is a symlink back to this file, so the checkout it serves is found
# from the script's own resolved path and cannot drift from the copy.
set -eu

OILWATCH_REPO="${OILWATCH_REPO:-$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd)}"
PYTHON="$OILWATCH_REPO/.venv/bin/python"
PORT="${MCP_PORT:-8000}"
TTL_MINUTES="${1:-240}"

if [ ! -x "$PYTHON" ]; then
  echo "oil-mcp-up: no interpreter at $PYTHON" >&2
  echo "oil-mcp-up: create the venv first (README, Installation), or set OILWATCH_REPO" >&2
  exit 1
fi

# Probe the address a local client dials. A server bound to 0.0.0.0 is reached on
# loopback from here, so the wildcard is translated rather than probed literally.
probe_host="${MCP_HOST:-127.0.0.1}"
if [ "$probe_host" = "0.0.0.0" ] || [ "$probe_host" = "::" ]; then
  probe_host=127.0.0.1
fi

# A listening server answers 400 to a bare POST (no MCP content-type); curl reports
# that as success, which is exactly the question being asked here: is anything there?
probe() { curl -s -m 2 -o /dev/null "http://$probe_host:$PORT/mcp"; }

if probe; then
  echo "oil-mcp-up: already listening on $probe_host:$PORT"
  exit 0
fi

# Its own session, so the client going away cannot take the server with it, and no
# console noise: the server's own log is the journal if it is ever needed.
MCP_HOST="${MCP_HOST:-127.0.0.1}" nohup "$PYTHON" -m oilwatch.mcp_server >/dev/null 2>&1 &
server_pid=$!

# The pid is recorded for oil-mcp-down, which otherwise has to parse the port's
# listener out of `ss`. A runtime dir is used rather than /tmp so the file does not
# outlive the login session it describes.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
printf '%s\n' "$server_pid" > "$XDG_RUNTIME_DIR/oilwatch-mcp-$PORT.pid"

i=0
while [ "$i" -lt 40 ]; do
  if probe; then
    # A bounded life, so a forgotten server cannot become the resident one this whole
    # arrangement exists to avoid. The stop script is named by its *repo* path, not by
    # this script's neighbour: the installed name is a symlink, so a unit handed
    # "$(dirname $0)/oil-mcp-down" would work only when the caller happened to be the
    # installed copy, and the first version of that line was handed the repo's
    # ".sh" name instead and failed with "Failed to find executable". The unit is
    # named so a new start replaces the previous stop — two pending timers could kill
    # a server a later call is using.
    DOWN="$OILWATCH_REPO/oil-mcp-down.sh"
    systemctl --user stop oil-mcp-ttl.timer >/dev/null 2>&1 || true
    systemctl --user reset-failed oil-mcp-ttl.service >/dev/null 2>&1 || true
    # The unit's working directory is the checkout, so the stop sibling is reached by
    # a path the unit can run and the server it stops is the one in this tree.
    if run_error=$(systemd-run --user --unit=oil-mcp-ttl --on-active="${TTL_MINUTES}min" \
      --working-directory="$OILWATCH_REPO" "$DOWN" 2>&1); then
      echo "oil-mcp-up: listening on $probe_host:$PORT (stops itself in ${TTL_MINUTES} min; 'oil-mcp-down' stops it now)"
    elif systemctl --user is-active --quiet oil-mcp-ttl.timer; then
      # A second invocation can lose the race for the unit name — systemd answers
      # "Unit oil-mcp-ttl.timer was already loaded or has a fragment file" — and that
      # is not a failure of the arrangement: a stop is scheduled, by the other one.
      # Ask the condition instead of reporting this invocation's luck. One timer is
      # enough, and the old wording told the caller to go and stop it by hand.
      echo "oil-mcp-up: listening on $probe_host:$PORT (a stop was already scheduled by another invocation)"
    else
      echo "oil-mcp-up: listening on $probe_host:$PORT (could NOT schedule the stop: $run_error - run oil-mcp-down when done)" >&2
    fi
    exit 0
  fi
  i=$((i + 1))
  sleep 1
done

echo "oil-mcp-up: nothing answered on $probe_host:$PORT after 40s" >&2
echo "oil-mcp-up: start it by hand and read the error:" >&2
echo "  cd \"$OILWATCH_REPO\" && MCP_HOST=${MCP_HOST:-127.0.0.1} ./.venv/bin/python -m oilwatch.mcp_server" >&2
exit 1
