#!/bin/sh
# Shared environment for OilWatch's unattended runs under WSL. Every launcher
# sources this, so the log path and the mailbox app id are written once here
# rather than copied into each - two copies of one value drift apart. The
# Windows launchers keep their own oilwatch_env.bat, because cmd.exe cannot
# source a shell script; these two files are the same decision on each side.
#
# Sourced, never executed, and sourced by a launcher that has already exported
# OILWATCH_ROOT as the checkout. That is deliberate: a sourced file cannot see
# its own path portably in POSIX sh, so the caller says where the checkout is and
# the paths below are derived from it. The :? forms refuse an empty root rather
# than logging to "/data/oilwatch.log".
OILWATCH_LOG_FILE="${OILWATCH_ROOT:?OILWATCH_ROOT must name the checkout}/data/oilwatch.log"
export OILWATCH_LOG_FILE

# The public client id of the Graph application the mailbox login uses. Not a
# secret - MSAL needs it client-side, and it is the same id the Windows launcher
# passes - but it belongs here rather than in a launcher, so one value is defined
# in one place.
MICROSOFT_CLIENT_ID="${MICROSOFT_CLIENT_ID:-7767e037-c75b-489a-a4fc-7177d0067013}"
export MICROSOFT_CLIENT_ID
