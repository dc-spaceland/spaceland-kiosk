#!/bin/bash
# Restore the known-good test display without uninstalling packages.
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root."; exit 1; }
display=/home/kiosk/.config/systemd/user/spaceland-kiosk-display.service
backup="${display}.pre-admin-0.1.3"
[[ -f "$backup" ]] || { echo "No original display backup. The installer may not have reached that step."; exit 1; }
cp -a "$backup" "$display"
uid=$(id -u kiosk)
runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" systemctl --user daemon-reload
runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" systemctl --user restart spaceland-kiosk-display.service
echo "Original display service restored. Management data is retained."
