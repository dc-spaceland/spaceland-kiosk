#!/bin/bash
# Development deployment: use the reviewed, locally checked-out Git commit.
# Fetch/pull as pi, then explicitly deploy as root. Never run git pull as root.
set -Eeuo pipefail
umask 022
BASE=/opt/spaceland-kiosk
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail "Run sudo bash update.sh after git pull."
[[ -L "$BASE/current" && -f "$BASE/current/app/web.py" ]] || fail "Kiosk admin is not installed."
[[ ! -e /var/lib/spaceland-kiosk/application-update-transaction.json ]] || fail "Incomplete application activation. Recover before deploying."
[[ -x /usr/bin/wlr-randr ]] || fail "Install wlr-randr first: sudo apt-get install --no-install-recommends wlr-randr"
[[ -d "$SOURCE/.git" ]] || fail "Run from the Git clone."
[[ -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]] || fail "Run via sudo from your regular administrator account."
# Read the clone as the invoking user, not root. No network access by the updater.
git_as_user() { runuser -u "$SUDO_USER" -- git -C "$SOURCE" "$@"; }
[[ -z "$(git_as_user status --porcelain --untracked-files=no)" ]] || fail "Tracked files have local changes; commit or restore them first."
COMMIT="$(git_as_user rev-parse --verify HEAD)"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || fail "Invalid Git commit ID."
OLD="$(readlink "$BASE/current")"
OLD_PATH="$(realpath "$BASE/current")"
[[ "$OLD_PATH" == "$BASE/releases/"* && -d "$OLD_PATH/app" ]] || fail "Unexpected installed release path."
RELEASE="git-$COMMIT"
DEST="$BASE/releases/$RELEASE"
if [[ "$OLD_PATH" == "$DEST" ]]; then
    echo "Already running Git revision $COMMIT."
    exit 0
fi
# Prevent deployment during the existing privileged update/reboot workflow.
exec 9>>/run/lock/spaceland-kiosk.lock
flock -n 9 || fail "Another kiosk operation is running."
[[ ! -e /var/lib/spaceland-kiosk/application-update-transaction.json ]] || fail "Incomplete application activation. Recover before deploying."
if [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-os-update.service)" =~ ^(activating|active|deactivating|reloading)$ ]] || \
   [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-app-update.service 2>/dev/null || true)" =~ ^(activating|active|deactivating|reloading)$ ]] || \
   [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-reboot.timer 2>/dev/null || true)" =~ ^(activating|active)$ ]] || \
   [[ "$(systemctl show -p ActiveState --value spaceland-kiosk-reboot.service 2>/dev/null || true)" =~ ^(activating|active|deactivating|reloading)$ ]]; then
    fail "An update or reboot is active."
fi

STAGE="$(mktemp -d "$BASE/releases/.stage-XXXXXXXX")"
SWITCHED=0
LINKTMP=""
DISPLAY_CHANGED=0
DISPLAY_RESTART_ATTEMPTED=0
kctl() {
    local uid
    uid=$(id -u kiosk)
    runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$uid" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" systemctl --user "$@"
}
switch_to() {
    # Atomic symlink replacement; never point the services into a writable clone.
    LINKTMP="$(mktemp -d "$BASE/.switch-XXXXXXXX")"
    ln -s "$1" "$LINKTMP/current"
    mv -Tf "$LINKTMP/current" "$BASE/current"
    rmdir "$LINKTMP"
    LINKTMP=""
}
check_web() {
    /usr/bin/python3 - <<'PY'
import time, urllib.request
for _ in range(15):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/setup", timeout=2) as response:
            if response.status == 200 and b"Spaceland Kiosk Setup" in response.read():
                raise SystemExit(0)
    except OSError:
        pass
    time.sleep(1)
raise SystemExit("Local web health check failed.")
PY
}
cleanup() {
    rc=$?
    trap - EXIT
    set +e
    if [[ $rc -ne 0 && $SWITCHED -eq 1 ]]; then
        echo "Deployment failed; restoring previous application release." >&2
        if switch_to "$OLD"; then
            systemctl restart spaceland-kiosk-web.service
            if [[ $DISPLAY_RESTART_ATTEMPTED -eq 1 ]]; then kctl restart spaceland-kiosk-display.service; fi
            echo "Previous release restored. Check service status and journal." >&2
        else
            echo "Automatic rollback failed. Previous link target: $OLD" >&2
        fi
    fi
    [[ -n "$LINKTMP" ]] && rm -rf -- "$LINKTMP"
    [[ -n "$STAGE" ]] && rm -rf -- "$STAGE"
    exit "$rc"
}
trap cleanup EXIT

# Export only the tracked application files. Avoid copying .git, device state,
# credentials or a locally modified/dirty tree into the root-owned app.
git_as_user archive --format=tar "$COMMIT" app | tar -xf - -C "$STAGE" --no-same-owner --no-same-permissions
[[ -z "$(find "$STAGE" -type l -print -quit)" ]] || fail "Unexpected application symlink."
for rel in web.py common.py auth.py control.py update.py launch.py display.py hostname_change.py schedule.py templates/login.html templates/dashboard.html templates/setup.html templates/_brand.html static/style.css static/starman.webp; do
    [[ -f "$STAGE/app/$rel" ]] || fail "Missing app file: $rel"
done
chown -R root:root "$STAGE"
chmod -R go-w "$STAGE"
chmod 0755 "$STAGE"
/usr/bin/python3 -c 'import PAM, flask, psutil, gunicorn'
/usr/bin/python3 -m compileall -q "$STAGE/app"
printf '%s\n' "$COMMIT" > "$STAGE/GIT_COMMIT"

# If platform files changed since the installer, an explicit migration is
# required; this updater intentionally never rewrites systemd/nginx/PAM files.
if ! cmp -s "$STAGE/app/launch.py" "$OLD_PATH/app/launch.py" || \
   ! cmp -s "$STAGE/app/common.py" "$OLD_PATH/app/common.py" || \
   ! cmp -s "$STAGE/app/display.py" "$OLD_PATH/app/display.py"; then
    DISPLAY_CHANGED=1
fi

# An earlier failed attempt might already contain an identical commit. Reuse
# only if the application files match the freshly exported revision.
if [[ -e "$DEST" ]]; then
    [[ -d "$DEST" && ! -L "$DEST" && -f "$DEST/GIT_COMMIT" ]] || fail "Unexpected existing release."
    [[ "$(cat "$DEST/GIT_COMMIT")" == "$COMMIT" ]] || fail "Existing release has wrong commit."
    diff -qr --exclude=__pycache__ "$STAGE/app" "$DEST/app" >/dev/null || fail "Existing release has modified files."
else
    mv -- "$STAGE" "$DEST"
    STAGE=""
fi

switch_to "releases/$RELEASE"
SWITCHED=1
systemctl restart spaceland-kiosk-web.service
check_web
if [[ $DISPLAY_CHANGED -eq 1 ]]; then
    DISPLAY_RESTART_ATTEMPTED=1
    kctl restart spaceland-kiosk-display.service
    kctl is-active --quiet spaceland-kiosk-display.service
fi
SWITCHED=0
echo "Deployed revision: $COMMIT"
echo "Previous release: $OLD"
echo "Application status:"
systemctl is-active spaceland-kiosk-web.service
