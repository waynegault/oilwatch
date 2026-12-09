#!/bin/sh
# OilWatch email monitor under WSL - records supplier quote replies and discount
# codes, then clears the mail it has processed.
#
# Run it by hand when you want to see the output, or let the systemd timer that
# install-wsl-helpers.sh writes run it hourly. It keeps its own log, and that path
# is set in the shared env file rather than here.
#
# This deletes what it processes, so it is not a command to try out idly: run it
# when you mean to sweep the mailbox. `oilwatch monitor-email --help` lists the
# options; the launcher passes any through.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"
OILWATCH_ROOT="$here"
export OILWATCH_ROOT
# The log path and the Graph client id live in the shared file, not here.
. ./oilwatch_env.sh

exec ./.venv/bin/python -m oilwatch.cli monitor-email "$@"
