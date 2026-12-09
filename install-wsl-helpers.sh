#!/bin/sh
# Install OilWatch's WSL launchers from this checkout into ~/.local/bin, and write
# the systemd user units that run the unattended parts.
#
#   (from WSL, anywhere)  /home/wayne/github-wsl/oilwatch/install-wsl-helpers.sh
#
# Run it from *inside WSL*, not from Windows: it installs WSL-side files, and its own
# resolved path is how it finds the checkout.
#
# The installed names are SYMLINKS back into the checkout, not copies. The old copy
# route existed because the scripts lived on Windows and had to be stripped of CRs on
# the way across; now the checkout is inside WSL and a symlink cannot become a stale
# second copy. What still matters is pinned where it always was: the committed files
# are LF-only (.gitattributes), carry a /bin/sh shebang, and tests/test_wsl_helpers.py
# refuses to let those bytes rot.
#
# The units are generated here rather than committed, because ExecStart must name this
# checkout and a repo path baked into a tracked file follows it to every other box. The
# installer knows the path; the tracked file does not.
#
# Nothing is enabled. A scheduler that hits supplier sites and a sweep that empties the
# mailbox are the owner's decisions, so this installs and says how to start them.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
dest="${HOME}/.local/bin"
units="${HOME}/.config/systemd/user"
written=0

mkdir -p "$dest" "$units"

install_link() {
  src="$here/$1"
  target="$dest/$2"

  if [ ! -f "$src" ]; then
    echo "install-wsl-helpers: no $src" >&2
    exit 1
  fi
  sh -n "$src"

  if [ -L "$target" ] && [ "$(readlink "$target")" = "$src" ]; then
    echo "install-wsl-helpers: $2 is up to date"
    return 0
  fi
  ln -sfn "$src" "$target"
  echo "install-wsl-helpers: installed $2 -> $src"
  written=$((written + 1))
}

install_unit() {
  name="$1"
  body="$2"
  target="$units/$name"

  if [ -f "$target" ] && printf '%s\n' "$body" | cmp -s - "$target"; then
    echo "install-wsl-helpers: $name is up to date"
    return 0
  fi
  printf '%s\n' "$body" > "$target"
  echo "install-wsl-helpers: wrote $name"
  written=$((written + 1))
}

install_link oil-mcp-up.sh oil-mcp-up
install_link oil-mcp-down.sh oil-mcp-down

# The launchers have no extension because the names are meant to be typed. Their
# .sh names in the checkout mirror the .bat names each one replaces.
install_link start_scheduler.sh oilwatch-start-scheduler
install_link monitor_email.sh oilwatch-monitor-email
install_link fetch_quotes.sh oilwatch-fetch-quotes

# The long-lived scheduler: quotes on their interval, discovery weekly, and the
# mailbox sweep on the business-hours cron in config/settings.json. Restarting on
# failure is what the Startup-folder .bat never did, and a crash there left nothing
# running with no window to say so.
install_unit oilwatch-scheduler.service "[Unit]
Description=OilWatch scheduler (quote refresh, discovery, mailbox sweep)
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$here
ExecStart=$here/start_scheduler.sh
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target"

# The hourly sweep on its own, for a box that does not run the long-lived scheduler.
# Do not enable both: the scheduler already includes this sweep, and two of them work
# the same mailbox twice.
install_unit oilwatch-email.service "[Unit]
Description=OilWatch mailbox sweep

[Service]
Type=oneshot
WorkingDirectory=$here
ExecStart=$here/monitor_email.sh"

install_unit oilwatch-email.timer "[Unit]
Description=Hourly OilWatch mailbox sweep

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target"

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  # A failure here means the units just written will not be seen, which is worth
  # reporting rather than swallowing: the next command in the summary would then
  # answer "Unit not found" with no clue why.
  systemctl --user daemon-reload
fi

echo "install-wsl-helpers: $written file(s)/link(s) written"
echo

if command -v oil-mcp-up >/dev/null 2>&1; then
  echo "Before the first oilwatch tool call of a session:  oil-mcp-up [minutes]"
else
  echo "$dest is not always on the PATH, so start it by full path:"
  echo "  $dest/oil-mcp-up [minutes]      # and $dest/oil-mcp-down when done"
fi
echo
echo "Unattended runs (both install here, neither is enabled):"
echo "  systemctl --user enable --now oilwatch-scheduler.service   # scheduler, incl. the sweep"
echo "  systemctl --user enable --now oilwatch-email.timer         # sweep only - not with the scheduler"
echo "  loginctl enable-linger $USER                               # keep them up without a login"
echo
echo "One-off runs:  oilwatch-fetch-quotes [minutes]   oilwatch-monitor-email"
