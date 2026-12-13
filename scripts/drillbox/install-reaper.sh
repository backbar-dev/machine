#!/usr/bin/env bash
# install-reaper.sh: run `drillbox reap` every hour on this computer as well.
# The reaper's main home is the fleet's self-hosted runner (fleet-reap.yml),
# which does not sleep; this laptop timer is a second line, which runs only
# while the computer is awake (docs/maintainers/drill-boxes.md, "The reaper").
#
#   scripts/drillbox/install-reaper.sh             install, or update, the reaper
#   scripts/drillbox/install-reaper.sh --uninstall remove it
#
# It builds drillbox to ~/.local/libexec/backbar/drillbox and installs a
# launchd agent on macOS (~/Library/LaunchAgents/org.backbar.drillbox-reap.plist)
# or a systemd user timer on Linux (backbar-drillbox-reap.timer). The reaper
# reads the token from ~/.config/backbar/hcloud-token (drillbox store-token),
# since neither launchd nor systemd passes this shell's environment. Its
# output goes to ~/Library/Logs/backbar-drillbox-reap.log on macOS and to the
# user journal on Linux.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BIN=$HOME/.local/libexec/backbar/drillbox
LABEL=org.backbar.drillbox-reap
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
UNINSTALL=0
case ${1:-} in
  --uninstall) UNINSTALL=1 ;;
  "") ;;
  *) echo "usage: install-reaper.sh [--uninstall]" >&2; exit 2 ;;
esac

case $(uname -s) in
  Darwin)
    launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
    if [[ $UNINSTALL == 1 ]]; then
      rm -f "$PLIST" "$BIN"
      echo "removed the drill box reaper"
      exit 0
    fi
    ;;
  Linux)
    if [[ $UNINSTALL == 1 ]]; then
      systemctl --user disable --now backbar-drillbox-reap.timer >/dev/null 2>&1 || true
      rm -f "$UNIT_DIR/backbar-drillbox-reap.service" "$UNIT_DIR/backbar-drillbox-reap.timer" "$BIN"
      systemctl --user daemon-reload
      echo "removed the drill box reaper"
      exit 0
    fi
    ;;
  *) echo "install-reaper.sh: macOS (launchd) or Linux (systemd) only" >&2; exit 2 ;;
esac

command -v go >/dev/null || { echo "install-reaper.sh: needs Go to build drillbox" >&2; exit 2; }
mkdir -p "$(dirname "$BIN")"
(cd "$HERE/tool" && CGO_ENABLED=0 go build -trimpath -o "$BIN" .)
# One check now, so that a missing token shows here rather than in a log.
"$BIN" reap --dry-run >/dev/null || {
  echo "install-reaper.sh: drillbox reap --dry-run failed; save the token first with: scripts/drillbox/drillbox store-token" >&2
  exit 1
}

if [[ $(uname -s) == Darwin ]]; then
  mkdir -p "$(dirname "$PLIST")" "$HOME/Library/Logs"
  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$BIN</string><string>reap</string></array>
  <key>StartInterval</key><integer>3600</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/backbar-drillbox-reap.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/backbar-drillbox-reap.log</string>
</dict>
</plist>
EOF
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "installed the drill box reaper: launchd runs drillbox reap every hour (log: ~/Library/Logs/backbar-drillbox-reap.log)"
else
  mkdir -p "$UNIT_DIR"
  cat >"$UNIT_DIR/backbar-drillbox-reap.service" <<EOF
[Unit]
Description=Delete expired Backbar drill servers on Hetzner Cloud (drillbox reap)

[Service]
Type=oneshot
ExecStart=$BIN reap
EOF
  cat >"$UNIT_DIR/backbar-drillbox-reap.timer" <<'EOF'
[Unit]
Description=Run drillbox reap every hour

[Timer]
OnCalendar=hourly
RandomizedDelaySec=5m
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now backbar-drillbox-reap.timer
  echo "installed the drill box reaper: backbar-drillbox-reap.timer runs drillbox reap every hour (journalctl --user -u backbar-drillbox-reap)"
fi
