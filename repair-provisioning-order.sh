#!/bin/bash
# Repair the known first-boot ordering revisions on an already working kiosk.
# No application update, restarts, credential changes, or reboot.
set -Eeuo pipefail
umask 022
[[ $EUID == 0 ]] || { echo "Run sudo bash repair-provisioning-order.sh."; exit 1; }
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SOURCE/platform/provisioning-boot.sh"
SYSTEM=/etc/systemd/system
BOOT=/opt/spaceland-kiosk/bootstrap
NAME=60-kiosk-provisioning.conf
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ -f /var/lib/spaceland-kiosk/provisioned.json && -f /run/spaceland-kiosk-ready ]] || fail "Existing kiosk provisioning is not ready."
for unit in "$KIOSK_INIT" nginx.service "$KIOSK_WEB"; do
    systemctl is-active --quiet "$unit" || fail "Start $unit first."
done
for service in nginx.service "$KIOSK_WEB"; do
    cmp -s "$SOURCE/platform/provisioning-gate.conf" "$SYSTEM/$service.d/$NAME" \
        || fail "Unexpected existing $service provisioning gate."
done
exec 8>>/run/lock/spaceland-kiosk-provision-install.lock
flock -n 8 || fail "Another provisioning migration is running."
exec 9>>/run/lock/spaceland-kiosk.lock
flock -n 9 || fail "Another kiosk operation is running."
for unit in spaceland-kiosk-os-update.service spaceland-kiosk-app-update.service spaceland-kiosk-reboot.timer spaceland-kiosk-reboot.service; do
    if [[ "$(systemctl show -p ActiveState --value "$unit" 2>/dev/null || true)" =~ ^(active|activating|deactivating|reloading)$ ]]; then
        fail "An update or reboot is active."
    fi
done

sources=("$SOURCE/platform/$KIOSK_INIT"
         "$SOURCE/platform/provisioning-lightdm.conf"
         "$SOURCE/platform/provision-display.py"
         "$SOURCE/platform/provisioning-plymouth.conf")
targets=("$SYSTEM/$KIOSK_INIT"
         "$SYSTEM/lightdm.service.d/$NAME"
         "$BOOT/provision-display.py"
         "$SYSTEM/plymouth-quit-wait.service.d/$NAME")
# Known hashes of the original and intermediate provisioning revisions.
known=("488683f32555cd5344ec681d169ff442e3a8db35f1b469eacf8002b8426ef6fe 63b74f42cf6ded7b060616035233f837bd2f7a0d9c6132169cf39e4f12202c43"
       "8c7dbc30989e51406631ade52aef86bab8da7c6b95da1b37ff80039997ce6267"
       "06fc7ffa23196e177e3f10479c0cddc2fe237ab1d84de9752a42df4fac8443b0"
       "")
for i in "${!targets[@]}"; do
    target="${targets[i]}"
    [[ ! -L "$target" ]] || fail "Unexpected symlink: $target"
    if [[ ! -e "$target" && "$i" == 3 ]]; then continue; fi
    [[ -f "$target" ]] || fail "Missing platform file: $target"
    if cmp -s "${sources[i]}" "$target"; then continue; fi
    old="$(sha256sum "$target" | cut -d' ' -f1)"
    [[ " ${known[i]} " == *" $old "* ]] || fail "Unrecognized platform revision: $target"
done

# Verify only the intended existing active display account. No local login
# configuration or administrator credentials will be modified.
python3 -B "$BOOT/provision.py" display-check
backup="$(mktemp -d /run/kiosk-provision-order.XXXXXX)"
declare -a was_enabled=()
units=("$KIOSK_INIT" nginx.service "$KIOSK_WEB")
for i in "${!units[@]}"; do
    was_enabled[i]="$(systemctl is-enabled "${units[i]}" 2>/dev/null || true)"
done
for i in "${!targets[@]}"; do
    if [[ -f "${targets[i]}" ]]; then cp -a "${targets[i]}" "$backup/$i"; fi
done
rollback() {
    local rc=$?
    trap - EXIT
    if [[ $rc != 0 ]]; then
        echo "Repair failed; restoring previous platform and startup links. Do not reboot until repaired." >&2
        systemctl disable "$KIOSK_INIT" nginx.service "$KIOSK_WEB" || true
        for i in "${!targets[@]}"; do
            if [[ -e "$backup/$i" ]]; then
                install -m 0644 "$backup/$i" "${targets[i]}" || true
            else
                rm -f -- "${targets[i]}" || true
            fi
        done
        for i in "${!units[@]}"; do
            if [[ "${was_enabled[i]}" == enabled ]]; then
                systemctl enable "${units[i]}" || true
            fi
        done
        systemctl daemon-reload || true
    fi
    rm -rf -- "$backup"
    exit "$rc"
}
trap rollback EXIT
for i in "${!targets[@]}"; do
    install -d -m 0755 "$(dirname -- "${targets[i]}")"
    install -m 0644 -o root -g root "${sources[i]}" "${targets[i]}"
done
configure_startup_chain
verify_startup_chain
systemd-analyze verify --man=no multi-user.target graphical.target "$KIOSK_INIT" nginx.service "$KIOSK_WEB" lightdm.service plymouth-quit-wait.service
for unit in "$KIOSK_INIT" nginx.service "$KIOSK_WEB"; do
    systemctl is-active --quiet "$unit" || fail "$unit is not active."
done
echo "PASS: Plymouth quit-wait startup limit: $(systemctl show plymouth-quit-wait.service -p TimeoutStartUSec --value)"
echo "Boot ordering repaired. Running services were not restarted. Reboot to test."
