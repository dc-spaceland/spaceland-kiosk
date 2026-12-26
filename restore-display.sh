#!/bin/bash
# Restore the known-good test display without uninstalling packages.
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root."; exit 1; }
display=/home/kiosk/.config/systemd/user/spaceland-kiosk-display.service
shopt -s nullglob
backups=("${display}".pre-admin-*)
[[ ${#backups[@]} -eq 1 && -f "${backups[0]}" ]] || { echo "Expected exactly one original display backup. Review backups manually."; exit 1; }
backup="${backups[0]}"
cp -a "$backup" "$display"
uid=$(id -u kiosk)
runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" systemctl --user daemon-reload
runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" systemctl --user restart spaceland-kiosk-display.service
echo "Original display service restored. Management data is retained."
