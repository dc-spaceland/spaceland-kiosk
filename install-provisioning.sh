#!/bin/bash
# Explicit one-time platform migration of an EXISTING working kiosk.
# Do not use this to seal a card or to initialize a newly flashed image.
set -Eeuo pipefail
umask 022
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SOURCE/platform/provisioning-boot.sh"
BASE=/opt/spaceland-kiosk
BOOT="$BASE/bootstrap"
STATE=/var/lib/spaceland-kiosk
INIT=spaceland-kiosk-init.service
SYSTEM=/etc/systemd/system
USER_SYSTEM=/etc/systemd/user
NAME=60-kiosk-provisioning.conf
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail "Run sudo bash install-provisioning.sh."
[[ $(uname -m) == aarch64 ]] || fail "Expected Raspberry Pi OS arm64."
grep -qx 'VERSION_CODENAME=trixie' /etc/os-release || fail "Expected Trixie."
[[ -f "$BASE/current/app/launch.py" && -f "$BOOT/app-updater.py" ]] || fail "Install the kiosk application and signed updater first."
[[ ! -e "$STATE/image-pending" ]] || fail "This migration is for an existing kiosk, not a sealed image."
[[ ! -e "$STATE/application-update-transaction.json" ]] || fail "An application activation transaction needs recovery."
systemctl is-active --quiet spaceland-kiosk-app-recovery.service || fail "The update recovery service must be active."
for unit in spaceland-kiosk-os-update.service spaceland-kiosk-app-update.service spaceland-kiosk-reboot.timer spaceland-kiosk-reboot.service; do
    if [[ "$(systemctl show -p ActiveState --value "$unit" 2>/dev/null || true)" =~ ^(active|activating|deactivating|reloading)$ ]]; then
        fail "An update or reboot is active."
    fi
done
init_state="$(systemctl show -p ActiveState --value "$INIT" 2>/dev/null || true)"
[[ -z "$init_state" || "$init_state" == inactive ]] || fail "Initialization unit is already running; review before retrying."
for unit in nginx.service spaceland-kiosk-web.service; do
    [[ "$(systemctl is-enabled "$unit" 2>/dev/null || true)" == enabled ]] || fail "Expected the existing $unit to be enabled."
done
GATES=(nginx.service spaceland-kiosk-web.service spaceland-kiosk-os-update.service spaceland-kiosk-schedule.service spaceland-kiosk-app-update.service)
# Require fresh destination files rather than overwrite an existing platform.
declare -a created=()
declare -a targets=("$BOOT/provision.py" "$BOOT/provision-display.py" "$SYSTEM/$INIT"
                    "$SYSTEM/lightdm.service.d/$NAME" "$USER_SYSTEM/spaceland-kiosk-display.service.d/$NAME"
                    "$SYSTEM/plymouth-quit-wait.service.d/$NAME")
for service in "${GATES[@]}"; do targets+=("$SYSTEM/$service.d/$NAME"); done
for target in "${targets[@]}"; do
    [[ ! -e "$target" && ! -L "$target" ]] || fail "Existing platform file: $target"
done
KUID=$(id -u kiosk)
kctl() {
    runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KUID" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$KUID/bus" systemctl --user "$@"
}
# Prove the existing device is safe to adopt; no changes to config or keys.
python3 -B "$SOURCE/platform/provision.py" check
python3 -B "$SOURCE/platform/provision.py" display-check
python3 -m unittest discover -s "$SOURCE/tests" -p test_provision.py -q
# An independent lock prevents two copies of the installer from interleaving.
exec 8>>/run/lock/spaceland-kiosk-provision-install.lock
flock -n 8 || fail "Another provisioning migration is running."
for target in "${targets[@]}"; do
    [[ ! -e "$target" && ! -L "$target" ]] || fail "Existing platform file: $target"
done
marker_created=no
[[ -e "$STATE/provisioned.json" ]] || marker_created=yes

rollback() {
    rc=$?
    trap - EXIT
    if [[ $rc == 0 ]]; then exit 0; fi
    echo "Provisioning migration failed. Removing only files installed by this attempt." >&2
    # Remove dependency drop-ins first and reload before stopping the init
    # service; otherwise stopping it could also stop an existing web service.
    for target in "${created[@]}"; do
        if [[ "$target" == *.conf ]]; then rm -f -- "$target"; fi
    done
    systemctl daemon-reload || true
    kctl daemon-reload || true
    systemctl disable --now "$INIT" >/dev/null 2>&1 || true
    systemctl enable nginx.service spaceland-kiosk-web.service >/dev/null 2>&1 || true
    for target in "${created[@]}"; do rm -f -- "$target"; done
    if [[ "$marker_created" == yes ]]; then rm -f "$STATE/provisioned.json"; fi
    rm -f /run/spaceland-kiosk-ready
    systemctl daemon-reload || true
    echo "Existing kiosk application, certificate and settings were not replaced. Check nginx, web and display service status." >&2
    exit "$rc"
}
trap rollback EXIT

copy() {
    local source="$1" destination="$2"
    install -d -m 0755 "$(dirname -- "$destination")"
    created+=("$destination")
    install -m 0644 -o root -g root "$source" "$destination"
}
# Adopt only after preflight; the provisioner obtains the common operation lock
# itself. Do not hold the lock while starting its systemd service.
python3 -B "$SOURCE/platform/provision.py" adopt
copy "$SOURCE/platform/provision.py" "$BOOT/provision.py"
copy "$SOURCE/platform/provision-display.py" "$BOOT/provision-display.py"
copy "$SOURCE/platform/$INIT" "$SYSTEM/$INIT"
configure_startup_chain
systemd-analyze verify --man=no "$SYSTEM/$INIT"
systemctl start "$INIT"
[[ -f /run/spaceland-kiosk-ready ]] || fail "Initialization did not report readiness."
systemctl is-active --quiet "$INIT"

# Only attach dependencies once the initializer passed on the live device.
for service in "${GATES[@]}"; do
    copy "$SOURCE/platform/provisioning-gate.conf" "$SYSTEM/$service.d/$NAME"
done
copy "$SOURCE/platform/provisioning-lightdm.conf" "$SYSTEM/lightdm.service.d/$NAME"
copy "$SOURCE/platform/provisioning-plymouth.conf" "$SYSTEM/plymouth-quit-wait.service.d/$NAME"
copy "$SOURCE/platform/provisioning-display.conf" "$USER_SYSTEM/spaceland-kiosk-display.service.d/$NAME"
systemctl daemon-reload
verify_startup_chain
# Include the graphical and multi-user boot targets after enabling the unit.
# This is intended to catch ordering cycles before the next reboot.
systemd-analyze verify --man=no multi-user.target graphical.target "$INIT" lightdm.service "${GATES[@]}"
kctl daemon-reload
kctl show spaceland-kiosk-display.service -p ExecStart --value | grep -Fq "$BOOT/provision-display.py" \
    || fail "The kiosk user service did not load its provisioning display gate."
for unit in nginx.service spaceland-kiosk-web.service; do
    systemctl is-active --quiet "$unit" || fail "$unit is not active."
done
trap - EXIT
echo
echo "Provisioning platform installed and verified. No application restart or reboot performed."
echo "Reboot in a maintenance window to test the dependency ordering."
