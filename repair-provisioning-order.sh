#!/bin/bash
# Repair only the already-installed, pre-fix first-boot platform.
# No application update, restarts, credential changes, or reboot.
set -Eeuo pipefail
umask 022
[[ $EUID == 0 ]] || { echo "Run sudo bash repair-provisioning-order.sh."; exit 1; }
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SOURCE/platform/provisioning-boot.sh"
TARGET=/etc/systemd/system/spaceland-kiosk-init.service
OLD_HASH=488683f32555cd5344ec681d169ff442e3a8db35f1b469eacf8002b8426ef6fe
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ -f "$TARGET" && ! -L "$TARGET" ]] || fail "Expected existing provisioning unit."
[[ -f /var/lib/spaceland-kiosk/provisioned.json && -f /run/spaceland-kiosk-ready ]] || fail "Existing kiosk provisioning is not ready."
for unit in "$KIOSK_INIT" nginx.service "$KIOSK_WEB"; do
    systemctl is-active --quiet "$unit" || fail "Start $unit first."
done
for service in nginx.service "$KIOSK_WEB"; do
    cmp -s "$SOURCE/platform/provisioning-gate.conf" "/etc/systemd/system/$service.d/60-kiosk-provisioning.conf" \
        || fail "Unexpected existing $service provisioning gate."
done
exec 8>>/run/lock/spaceland-kiosk-provision-install.lock
flock -n 8 || fail "Another provisioning migration is running."
# Avoid changing platform startup links during a concurrent update or reboot.
exec 9>>/run/lock/spaceland-kiosk.lock
flock -n 9 || fail "Another kiosk operation is running."
for unit in spaceland-kiosk-os-update.service spaceland-kiosk-app-update.service spaceland-kiosk-reboot.timer spaceland-kiosk-reboot.service; do
    if [[ "$(systemctl show -p ActiveState --value "$unit" 2>/dev/null || true)" =~ ^(active|activating|deactivating|reloading)$ ]]; then
        fail "An update or reboot is active."
    fi
done
old="$(sha256sum "$TARGET" | cut -d' ' -f1)"
if cmp -s "$SOURCE/platform/$KIOSK_INIT" "$TARGET"; then
    verify_startup_chain
    echo "Boot ordering already repaired."
    exit 0
fi
[[ "$old" == "$OLD_HASH" ]] || fail "Existing init unit is not the expected revision."
backup="$(mktemp -d /run/kiosk-provision-order.XXXXXX)"
cp -a "$TARGET" "$backup/init.service"
rollback() {
    local rc=$?
    trap - EXIT
    if [[ $rc != 0 ]]; then
        echo "Repair failed; restoring the previous platform and startup links. Do not reboot until repaired." >&2
        systemctl disable "$KIOSK_INIT" || true
        install -m 0644 "$backup/init.service" "$TARGET" || true
        systemctl enable "$KIOSK_INIT" nginx.service "$KIOSK_WEB" || true
        systemctl daemon-reload || true
    fi
    rm -rf -- "$backup"
    exit "$rc"
}
trap rollback EXIT
install -m 0644 -o root -g root "$SOURCE/platform/$KIOSK_INIT" "$TARGET"
configure_startup_chain
verify_startup_chain
systemd-analyze verify --man=no multi-user.target graphical.target "$KIOSK_INIT" nginx.service "$KIOSK_WEB" lightdm.service
for unit in "$KIOSK_INIT" nginx.service "$KIOSK_WEB"; do
    systemctl is-active --quiet "$unit" || fail "$unit is not active."
done
echo "Boot ordering repaired. Running services were not restarted. Reboot to test."
