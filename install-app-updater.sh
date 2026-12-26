#!/bin/bash
# Explicit one-time, locally reviewed migration of the stable update bootstrap.
set -euo pipefail
umask 022
[[ $EUID == 0 ]] || { echo "Run sudo bash install-app-updater.sh."; exit 1; }
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BASE=/opt/spaceland-kiosk
BOOTSTRAP="$BASE/bootstrap"
[[ -L "$BASE/current" && -f "$BASE/current/app/web.py" ]] || { echo "Install the kiosk app first."; exit 1; }
exec 9>>/run/lock/spaceland-kiosk.lock
flock -n 9 || { echo "Another kiosk operation is running."; exit 1; }
[[ ! -e /var/lib/spaceland-kiosk/application-update-transaction.json ]] || { echo "An incomplete application transaction needs recovery."; exit 1; }
if [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-os-update.service)" =~ ^(active|activating|deactivating|reloading)$ ]] || \
   [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-app-update.service 2>/dev/null || true)" =~ ^(active|activating|deactivating|reloading)$ ]] || \
   [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-reboot.timer 2>/dev/null || true)" =~ ^(active|activating)$ ]]; then echo "An update or reboot is active."; exit 1; fi
verify_same() {
    if [[ -e "$2" || -L "$2" ]]; then
        [[ ! -L "$2" ]] && cmp -s "$1" "$2" || { echo "Existing platform file differs: $2. Review migration manually."; exit 1; }
    fi
}
for name in app-updater.py release-signing.pub; do
    verify_same "$SOURCE/platform/$name" "$BOOTSTRAP/$name"
done
for name in spaceland-kiosk-app-update.service spaceland-kiosk-app-recovery.service; do
    verify_same "$SOURCE/platform/$name" "/etc/systemd/system/$name"
done
for unit in spaceland-kiosk-web.service lightdm.service spaceland-kiosk-schedule.timer; do
    verify_same "$SOURCE/platform/app-recovery.conf" "/etc/systemd/system/$unit.d/50-app-recovery.conf"
done
openssl pkey -pubin -in "$SOURCE/platform/release-signing.pub" -noout
install -d -m 0755 -o root -g root "$BOOTSTRAP"
install -m 0644 -o root -g root "$SOURCE/platform/app-updater.py" "$SOURCE/platform/release-signing.pub" "$BOOTSTRAP/"
for name in spaceland-kiosk-app-update.service spaceland-kiosk-app-recovery.service; do
    install -m 0644 -o root -g root "$SOURCE/platform/$name" "/etc/systemd/system/$name"
done
for unit in spaceland-kiosk-web.service lightdm.service spaceland-kiosk-schedule.timer; do
    install -d -m 0755 -o root -g root "/etc/systemd/system/$unit.d"
    install -m 0644 -o root -g root "$SOURCE/platform/app-recovery.conf" "/etc/systemd/system/$unit.d/50-app-recovery.conf"
done
systemctl daemon-reload
# Release the shared lock before starting boot recovery, which acquires it.
flock -u 9
systemctl enable --now spaceland-kiosk-app-recovery.service
echo "Signed application updater installed. Public key SHA-256:"
sha256sum "$BOOTSTRAP/release-signing.pub"
