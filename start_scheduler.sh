#!/bin/sh
# Run OilWatch's in-process scheduler under WSL: quotes on their interval,
# discovery weekly, and the supplier-email sweep on its business-hours cron - all
# from the intervals in config/settings.json. Long-running by design, so it is a
# systemd user service rather than something run by hand: install it with
# install-wsl-helpers.sh, or run this file directly and Ctrl-C to stop.
#
# The schedule survives a WSL restart because the distro starts systemd
# ([boot] systemd=true in /etc/wsl.conf); a distro that is shut down runs
# nothing, which is what "the machine is off" means for a scheduler either way.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"
OILWATCH_ROOT="$here"
export OILWATCH_ROOT
# The log path and mailbox id live in the shared file, not here.
. ./oilwatch_env.sh

exec ./.venv/bin/python -m oilwatch.cli schedule "$@"
