#!/bin/bash
# Initial field-test installer for an already prepared Raspberry Pi kiosk.
set -Eeuo pipefail
umask 022
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VERSION=0.1.8
BASE=/opt/spaceland-kiosk
STATE=/var/lib/spaceland-kiosk
DISPLAY=/home/kiosk/.config/systemd/user/spaceland-kiosk-display.service
BACKUP="${DISPLAY}.pre-admin-${VERSION}"
fail() { echo "ERROR: $*" >&2; exit 1; }
trap 'echo "Installation stopped at line $LINENO. Inspect the error before retrying; see README.md for recovery." >&2' ERR
[[ $EUID == 0 ]] || fail "Run this installer with sudo."
[[ $(uname -m) == aarch64 ]] || fail "This prototype targets Raspberry Pi OS arm64."
grep -q '^VERSION_CODENAME=trixie$' /etc/os-release || fail "Expected Trixie."
[[ -x /usr/bin/chromium && -x /usr/bin/labwc ]] || fail "Chromium and labwc must already be installed."
id pi >/dev/null 2>&1 || fail "The local pi administrator account is missing."
id kiosk >/dev/null 2>&1 || fail "The graphical kiosk account is missing."
[[ -f "$DISPLAY" ]] || fail "The tested kiosk display user service is missing."
grep -q 'ExecStart=.*chromium' "$DISPLAY" || fail "The existing display unit does not match the integration test."
! grep -q -- '--load-extension' "$DISPLAY" || fail "Remove the browser extension test first."
[[ ! -e "$BACKUP" && ! -e "$BASE" && ! -e "$STATE" && ! -e /etc/spaceland-kiosk/tls ]] || fail "Existing or partial installation detected. Review README.md before retrying."
for name in auth.socket 'auth@.service' control.socket 'control@.service' web.service os-update.service schedule.service schedule.timer; do
  [[ ! -e "/etc/systemd/system/spaceland-kiosk-$name" ]] || fail "An app unit already exists: $name"
done
[[ ! -e /etc/nginx/sites-enabled/spaceland-kiosk && ! -e /etc/nginx/sites-available/spaceland-kiosk ]] || fail "Existing nginx kiosk site."
[[ ! -e /etc/chromium/policies/managed/spaceland-kiosk.json ]] || fail "Existing kiosk policy."
if [[ -d /etc/nginx/sites-enabled ]]; then
  [[ -z $(find /etc/nginx/sites-enabled -mindepth 1 -maxdepth 1 ! -name default -print -quit) ]] || fail "Existing custom nginx site; review manually."
fi
if [[ -d /etc/nginx/conf.d ]]; then
  [[ -z $(find /etc/nginx/conf.d -mindepth 1 -maxdepth 1 -name '*.conf' -print -quit) ]] || fail "Existing nginx config; review manually."
fi
[[ -z $(ss -H -ltn 'sport = :443 or sport = :8765') ]] || fail "Port 443 or 8765 is already occupied."
[[ $(df -B1 --output=avail / | tail -1) -ge 2147483648 ]] || fail "Need at least 2 GiB available for installation and future updates."
echo "Installing first administration prototype; retaining the existing network, autostart, user accounts, and Chromium profile."
apt-get update
apt-get install -y --no-install-recommends nginx gunicorn python3-flask python3-pam python3-psutil openssl wlr-randr
apt-get clean
if ! getent passwd sk-web >/dev/null; then
  adduser --system --group --no-create-home --shell /usr/sbin/nologin sk-web
fi
getent group sk-web >/dev/null || fail "Expected sk-web primary group."
[[ $(id -gn sk-web) == sk-web ]] || fail "Unexpected sk-web primary group."
[[ $(id -u sk-web) -ne 0 ]] || fail "Invalid web account."
if id -nG sk-web | tr ' ' '\n' | grep -qxE 'sudo|root|shadow|adm'; then
    fail "Web account unexpectedly belongs to a privileged group."
fi
if runuser -u sk-web -- test -r /etc/shadow; then
    fail "Web account can read the password database."
fi
[[ $(id -u kiosk) -ne 0 ]] || fail "Invalid kiosk account."
[[ $(id -u pi) -ne 0 ]] || fail "Invalid pi account."
# Don't overwrite the PAM policy used in the successful hardware test.
if [[ -f /etc/pam.d/spaceland-kiosk ]]; then
  diff -q <(sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//; /^($|#)/d' "$SOURCE/platform/pam.conf") <(sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//; /^($|#)/d' /etc/pam.d/spaceland-kiosk) >/dev/null || fail "Existing PAM policy differs. Review before proceeding."
else
  install -m 0644 "$SOURCE/platform/pam.conf" /etc/pam.d/spaceland-kiosk
fi
install -d -m 0755 "$BASE/releases/$VERSION/app" "$STATE"
cp -a "$SOURCE/app/." "$BASE/releases/$VERSION/app/"
chown -R root:root "$BASE"
chmod -R go-w "$BASE"
ln -s "releases/$VERSION" "$BASE/current"
# Test actual target dependencies and compile sources before starting.
 /usr/bin/python3 -c 'import PAM, flask, psutil, gunicorn'
 /usr/bin/python3 -m compileall -q "$BASE/current/app"
install -d -m 0700 -o sk-web -g sk-web "$STATE/web"
printf '{"url":null,"rotation":"normal"}\n' | install -m 0640 -o root -g kiosk /dev/stdin "$STATE/config.json"
install -d -m 0755 /etc/spaceland-kiosk
install -d -m 0700 /etc/spaceland-kiosk/tls
HN=$(hostnamectl --static)
[[ "$HN" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] || fail "Unsupported static hostname."
SAN=$(PYTHONPATH="$BASE/current/app" /usr/bin/python3 - <<'PY'
import ipaddress, psutil
from common import hostname_aliases
names=hostname_aliases()
if not names:
    raise SystemExit("Invalid local hostname for TLS certificate.")
ips=set()
for iface,addrs in psutil.net_if_addrs().items():
    if iface=="lo": continue
    for addr in addrs:
        try:
            ip=ipaddress.ip_address(addr.address.split("%")[0])
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified): ips.add(str(ip))
        except ValueError: pass
print(",".join(["DNS:"+n for n in sorted(names)]+["IP:"+i for i in sorted(ips)]))
PY
)
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -sha256 \
    -subj "/CN=$HN" -addext "subjectAltName=$SAN" \
    -keyout /etc/spaceland-kiosk/tls/server.key \
    -out /etc/spaceland-kiosk/tls/server.crt
chmod 0600 /etc/spaceland-kiosk/tls/server.key
chmod 0644 /etc/spaceland-kiosk/tls/server.crt
openssl x509 -in /etc/spaceland-kiosk/tls/server.crt -noout -fingerprint -sha256 > "$STATE/certificate-fingerprint"
chmod 0644 "$STATE/certificate-fingerprint"

# Install only the tested display service and narrowly scoped backend units.
for name in auth.socket 'auth@.service' control.socket 'control@.service' web.service os-update.service schedule.service schedule.timer; do
  install -m 0644 "$SOURCE/platform/spaceland-kiosk-$name" "/etc/systemd/system/spaceland-kiosk-$name"
done
install -d -m 0755 /etc/chromium/policies/managed
install -m 0644 "$SOURCE/platform/chromium-policy.json" /etc/chromium/policies/managed/spaceland-kiosk.json
install -m 0644 "$SOURCE/platform/nginx.conf" /etc/nginx/sites-available/spaceland-kiosk
if [[ -e /etc/nginx/sites-enabled/default || -L /etc/nginx/sites-enabled/default ]]; then
  mv /etc/nginx/sites-enabled/default "$STATE/nginx-default-site"
fi
ln -s /etc/nginx/sites-available/spaceland-kiosk /etc/nginx/sites-enabled/spaceland-kiosk
nginx -t
bash "$SOURCE/install-app-updater.sh"
systemctl daemon-reload
systemctl enable --now spaceland-kiosk-auth.socket spaceland-kiosk-control.socket spaceland-kiosk-web.service spaceland-kiosk-schedule.timer
systemctl enable nginx
systemctl restart nginx
# Require a successful setup page before touching the existing browser.
 /usr/bin/python3 - <<'PY'
import time, urllib.request
for _ in range(20):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/setup", timeout=2) as response:
            if response.status==200 and b"Spaceland Kiosk Setup" in response.read(): break
    except OSError: pass
    time.sleep(1)
else:
    raise SystemExit("Setup page health check failed.")
PY
cp -a "$DISPLAY" "$BACKUP"
install -m 0644 -o kiosk -g kiosk "$SOURCE/platform/spaceland-kiosk-display.service" "$DISPLAY"
KUID=$(id -u kiosk)
kctl() {
    runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KUID" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$KUID/bus" systemctl --user "$@"
}
kctl daemon-reload
kctl restart spaceland-kiosk-display.service
systemctl is-active nginx spaceland-kiosk-web.service spaceland-kiosk-auth.socket spaceland-kiosk-control.socket
kctl status spaceland-kiosk-display.service --no-pager
echo
echo "Administration: https://$HN/ (or the DNS name/IP on the setup screen)"
cat "$STATE/certificate-fingerprint"
echo "The monitor should show the setup and IP address screen."
df -h /
