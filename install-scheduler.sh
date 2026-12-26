#!/bin/bash
# One-time platform migration for existing hardware-test devices running v0.1.7+.
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run sudo bash install-scheduler.sh"; exit 1; }
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ -f /opt/spaceland-kiosk/current/app/schedule.py ]] || { echo "Deploy v0.1.7 or newer first."; exit 1; }
exec 9>>/run/lock/spaceland-kiosk.lock
flock -n 9 || { echo "Another kiosk operation is running."; exit 1; }
for unit in spaceland-kiosk-schedule.service spaceland-kiosk-schedule.timer; do
    target="/etc/systemd/system/$unit"
    if [[ -e "$target" || -L "$target" ]]; then
        cmp -s "$SOURCE/platform/$unit" "$target" || { echo "Existing unit differs: $target"; exit 1; }
    fi
done
for unit in spaceland-kiosk-schedule.service spaceland-kiosk-schedule.timer; do
    install -m 0644 -o root -g root "$SOURCE/platform/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now spaceland-kiosk-schedule.timer
echo "Schedule timer installed. Automatic updates remain disabled until enabled in the dashboard."
systemctl list-timers spaceland-kiosk-schedule.timer --no-pager
