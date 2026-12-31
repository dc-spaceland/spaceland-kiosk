# Spaceland Kiosk — hardware-test repository

Current application: v0.1.11. This is a development prototype, not a production image.

This package installs the first administration prototype onto the **already prepared** Raspberry Pi 4/5, Raspberry Pi OS Trixie 64-bit, with the existing kiosk account, labwc autostart, Chromium service and local pi administrator. It is not a fresh-image provisioning tool or a production release.

## What is included

- HTTPS dashboard served by nginx and a small Flask application. Sign in using the existing local `pi` password; verification is delegated over a Unix-domain socket to the tested PAM helper. The web application user cannot read /etc/shadow.
- Local setup screen at startup when no URL is configured, displaying hostname, live IP addresses and certificate fingerprint. It auto-refreshes every eight seconds. The launcher requires local HTTP 200 before starting setup Chromium, observes the normal reload cycle, and allows one automatic Chromium restart per boot-local runtime if that cycle never begins. Configured destination URLs are unaffected. The journal distinguishes local HTTP readiness, navigation observed, and recovery timeout; a successful reload cycle does not prove physical rendering. HTTP listens on loopback only and exposes no administrative actions.
- Save an HTTP/HTTPS URL and restart the existing display service. Clear the URL to return to setup. Independent restart and reboot controls.
- Screen rotation (0°, 90°, 180°, 270°) saved independently of the URL; the existing kiosk launcher applies it to enabled Wayland outputs via wlr-randr before Chromium starts. A lifetime, event-driven Wayland subscription checks the orientation after output configuration changes, including hotplug and monitor power cycles that cause compositor events. It debounces changes, corrects only observed mismatches, and rate-limits correction attempts. No periodic output queries or Chromium restart are needed for display events.
- Confirmed hostname change and reboot from System. Updates the OS hostname, Debian local hosts mapping, DHCPv4 hostname settings for saved Ethernet/Wi-Fi DHCP profiles, and HTTPS certificate (retains the private key).
- Status for the browser user service, CPU, RAM, temperature, uptime and free root storage.
- Manual APT OS/Chromium update, using existing package sources. This checks available space and dpkg state, simulates a regular upgrade, refuses proposed removals/downgrades, preserves existing package configuration files, and restarts the browser if its package changed. No automatic reboot. Status is recorded and shown on the dashboard. This is not yet the application-release update mechanism.
- Weekly scheduled OS and/or signed application updates, disabled initially; suggested Monday 03:00 in device local time. Optional auto-reboot only after a successful scheduled update if `/run/reboot-required` exists. Scheduled and manual updates use the same APT worker and exclusive lock.
- Manual and scheduled signed application updates from stable public GitHub releases. A separately installed root-owned bootstrap verifies the Ed25519 signature, manifest compatibility, exact archive size and SHA-256, and validates extraction before activation. It checks local web/broker/display-service readiness, observes stability for 60 seconds, and rolls back failed or interrupted activations.
- Root-owned application code and configuration, fixed privileged operation allowlist, separate unprivileged web and display users, CSRF-protected actions and time-limited sessions.

The existing LightDM, labwc, cursor hiding, DNS/DHCP, profile and graphical autostart remain untouched. Chromium's existing kiosk flags and profile are retained. The installer adds a managed Chromium policy disabling its password manager; it does not erase existing passwords or cookies. No extension, native messaging, exposed DevTools port, or browser TLS bypass.

## Git development workflow

Clone the public repository as the normal Pi administrator. Install Git and its required dependencies if it is not already installed:

```bash
sudo apt-get update
sudo apt-get install --no-install-recommends git
sudo apt-get clean
```

Clone using HTTPS (no GitHub account or deploy key is needed for a public repository):

```bash
cd ~
git clone https://github.com/dc-spaceland/spaceland-kiosk.git
```

For the **existing hardware-test Pi**, do not reinstall the service. Deploy the committed application:

```bash
cd ~/spaceland-kiosk
git pull --ff-only
# One-time dependency for v0.1.4 and later (safe if already installed):
sudo apt-get install --no-install-recommends wlr-randr
sudo apt-get clean
sudo bash update.sh
# One-time scheduler platform migration for v0.1.7 and later (if not already done):
sudo bash install-scheduler.sh
# One-time stable signed-updater platform migration for v0.1.8 and later:
sudo bash install-app-updater.sh
```

The updater exports the checked-out Git commit into a root-owned release under /opt/spaceland-kiosk/releases, switches the current symlink, restarts the web service, and checks the local setup page. It restarts the display only if the Chromium launcher, output rotation helper or shared code changed. It preserves the previous release, configuration, sessions, certificates, Chromium profile, and OS settings. If startup fails its rollback restores the previous application. This is for trusted, manually reviewed development revisions only, not a production automatic-update mechanism.

Updates currently cover **application files only**. Changes to platform units, PAM, nginx, dependencies, or persistent-state schema require a separately documented migration. Never deploy unreviewed commits using sudo. There is no automated pruning of old development releases yet.

## Installation on a prepared but not yet installed test Pi

From the Git clone:

```bash
sudo bash install.sh
```

The installer checks for the earlier hardware test, existing service conflicts and at least 2 GiB of free root space. It installs only the needed packages (no recommends), generates a unique self-signed TLS certificate, validates nginx, starts the admin web application, and confirms the local setup screen returns HTTP 200. Only then does it back up and replace the tested Chromium display service and restart it. Do not run the installer on a production kiosk or rerun a failed install without reviewing the error.

The certificate is valid for one year. It includes the current hostname, locally discovered DNS search domains and currently assigned non-link-local IPs. It is regenerated when the hostname is changed through the dashboard, retaining the device private key. Other DNS/IP changes do not automatically regenerate it in this prototype. Always independently verify the certificate fingerprint before trusting it. On the monitor and in the install output, verify the same SHA-256 fingerprint:

```bash
sudo openssl x509 -in /etc/spaceland-kiosk/tls/server.crt -noout -sha256 -fingerprint
```

On your maintenance workstation, inspect the presented certificate in the browser, compare its SHA-256 fingerprint and trust this specific certificate only if it matches. Use the hostname rather than an IP where possible. Certificate issuance/renewal for production imaging is a later step.

## Changing a hostname

Use a unique short DNS name in **System → Hostname**, confirm, and select
**Change hostname and reboot**. The request is acknowledged before the
delayed one-shot rename operation begins. Chromium is stopped before changing the OS hostname, and only its stale singleton lock entries are removed after confirming no Chromium process remains. Its profile and cookies are retained. It updates the local hostname and
hosts mapping, configures saved DHCPv4 Ethernet/Wi-Fi profiles to send the
persistent system hostname (clearing any stale explicit DHCP hostname/FQDN),
and renews the certificate with the existing private key. Static addressing
and Wi-Fi credentials are not changed. On ordinary errors the helper attempts
rollback and restores the display service instead of rebooting; an abrupt power interruption is not yet
automatically repaired. The dashboard can report an interrupted operation.

After reboot, reconnect at the new short hostname, its DNS FQDN, or the
assigned IP. Verify the certificate fingerprint independently before signing
in; the old browser trust exception may no longer apply. If the DHCP address
changed, it may not be included in the new certificate's IP SAN; prefer the
new DNS name. Verify the forward and reverse records directly against your
Windows DNS servers. DNS registration, caching and stale-record cleanup
remain the responsibility of the DHCP/DNS infrastructure. Choose a name
that is not in use; the Pi does not guarantee DNS uniqueness.

Diagnostics through SSH:
```bash
hostnamectl --static
ip -br addr
sudo openssl x509 -in /etc/spaceland-kiosk/tls/server.crt -noout -sha256 -fingerprint
sudo journalctl -u spaceland-kiosk-reboot.service -n 80 --no-pager
```

## Scheduled updates

Under **Software updates → Automatic updates**, choose a weekday and
device-local time. Scheduling is disabled initially and defaults to Monday
03:00, automatic reboot off. Select OS/Chromium packages, the kiosk application, or both. Existing schedules retain their OS-only scope unless changed explicitly. The scheduler timer is installed automatically
on new test installations; existing installations need the one-time
`install-scheduler.sh` migration after deploying the application.

The minute timer claims each weekly occurrence once, including across
reboots and repeated DST hours. A nonexistent DST time shifts to the first
valid local minute. A busy device can start within 30 minutes of the scheduled
slot; missed windows are reported rather than caught up later.
APT uses its normal bounded network retries. Failed jobs are recorded, not
automatically rerun. Manual updates never reboot. A scheduled update reboots
only if explicitly opted in, every selected scope succeeds, OS updates were selected, and the OS has
`/run/reboot-required`. Kernel-version inference remains future work.

For a hardware test, configure an unused slot a few minutes in the future,
disable automatic reboot, sign out and confirm the scheduled job runs.
Disable the temporary schedule afterward or set the intended weekly time.

```bash
systemctl list-timers spaceland-kiosk-schedule.timer --no-pager
sudo journalctl -u spaceland-kiosk-schedule.service -u spaceland-kiosk-os-update.service -n 80 --no-pager
```

## Signed application releases

The public verification key is installed by `install-app-updater.sh` into
`/opt/spaceland-kiosk/bootstrap/release-signing.pub` along with the stable
updater and boot recovery units. Verify its SHA-256 fingerprint independently
when installing this migration. Do not copy the private signing key to any Pi.
The bootstrap and public key are never included in remotely replaceable releases.
Any change to the bootstrap/platform requires explicit locally reviewed
installation; major schema changes are not supported by bootstrap API 1.

On the trusted signing workstation, clone/pull the reviewed source and run
the publisher as a regular user:

```bash
cd ~/spaceland-kiosk
git pull --ff-only
bash make-release.sh ~/kiosk-signing/release-signing.key ~/kiosk-signing/v0.1.11
```

The publisher signs the exact canonical manifest using the encrypted private
key and verifies it against the pinned public key before it returns. Choose a
new output directory outside the clone and use the actual version in app/web.py.
It exports only committed app files, not configuration, Git history, or keys.

Publish a normal (not draft or prerelease) GitHub release tagged at that same
commit with the exact version, e.g. v0.1.11, and attach **manifest.json,
manifest.sig, spaceland-kiosk.tar.gz**. Using an authenticated GitHub CLI on
the signing workstation is optional:

```bash
gh release create v0.1.11 \
  ~/kiosk-signing/v0.1.11/{manifest.json,manifest.sig,spaceland-kiosk.tar.gz} \
  --target "$(git rev-parse HEAD)" --title "v0.1.11" --notes "Reviewed kiosk release"
```

On the Pi, select **Update application**. Only a strictly newer stable signed
version can install. A same-version release verifies the manifest and reports
that the device is current. A later signed version is necessary to test actual
activation. Application updates require free space for the small archive,
extraction and 128 MiB headroom. The existing lock blocks conflicting actions
during activation. Failed activation restores the prior release; a durable
transaction triggers recovery before the web, display manager or scheduler
starts on the next boot. Previously failed versions require manual retry.
Configuration, certificates, Chromium profiles and session state stay on the
device outside the signed artifact. Only compatible state-schema-1 releases
are allowed. There is no automatic trust-key rotation in this prototype.

Diagnostics:
```bash
systemctl status spaceland-kiosk-app-recovery.service --no-pager
sudo journalctl -u spaceland-kiosk-app-update.service -u spaceland-kiosk-app-recovery.service -n 80 --no-pager
sudo cat /var/lib/spaceland-kiosk/application-update.json
```

Scheduled app updates are run by the existing update service; its journal shows
the signed updater output. Use the dashboard or SSH to check results. Actual
GitHub downloads, application activation and boot recovery must be tested on
the Pi. A failed activation recovery can be retried via the dashboard's app
update button or by rebooting; do not deploy a development revision on top of
an incomplete transaction.

## Hardware test sequence

1. Confirm install exits successfully and the monitor shows its hostname, IP and fingerprint.
2. From another machine, open `https://test-kiosk.example.test/` (or the actual hostname). Verify the certificate, then attempt a wrong password and sign in with the local pi password. Check unauthorized kiosk username is rejected. Do not share credentials in test reports.
3. Set a known working destination URL from your network. Confirm Chromium changes on the monitor and the URL remains in the dashboard.
4. Try each screen rotation and confirm the monitor orientation and URL. Restart the browser and reboot from the dashboard; verify both saved settings persist. Return rotation to 0° if desired. Rotation is applied to enabled outputs at startup and reconciled when the compositor reports output configuration events throughout uptime. Leave the Pi and browser running, turn the monitor off for at least 30 seconds after startup, and turn it back on; also disconnect/reconnect HDMI and confirm the selected transform returns after settling, without restarting Chromium. Check that a correct transform causes no reapplication and that persistent external overrides are rate-limited. A failed rotation is logged and does not prevent Chromium from starting. The existing dashboard rotation-save operation still restarts the display service.
5. Blank the URL, save, and check the local setup screen appears again. Confirm cursor hiding and display behavior remain as previously tested.
6. Rename the test kiosk using a unique unused hostname. Verify the actual hostname, new DNS A/PTR records, new HTTPS certificate fingerprint, and saved display settings after reboot. Confirm Chromium starts without displaying an old-hostname profile lock dialog.
7. After those checks pass, test manual OS update during a maintenance window. Confirm dashboard status, check the update journal, and confirm the display still works. The update intentionally does not automatically restart the whole Pi.

Complete the display and hostname checks before launching the OS update.

## Diagnostics

```bash
systemctl status nginx spaceland-kiosk-web.service spaceland-kiosk-auth.socket spaceland-kiosk-control.socket --no-pager
sudo journalctl -u spaceland-kiosk-web.service -n 50 --no-pager
sudo journalctl -u 'spaceland-kiosk-auth@*' -u 'spaceland-kiosk-control@*' -n 50 --no-pager
sudo journalctl -u spaceland-kiosk-os-update.service -n 80 --no-pager
df -h /
sudo apt-get check
```

Display service:

```bash
KIOSK_UID=$(id -u kiosk)
sudo -u kiosk -H env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$KIOSK_UID/bus" \
  systemctl --user status spaceland-kiosk-display.service --no-pager
```

For display-only recovery, run `sudo bash restore-display.sh`. This restores the backed-up known-good Chromium test display unit; it preserves installed management packages and data. Do not use the admin controls while the original display service is restored, because they can save configuration that the old service does not consume. If the installer stopped before replacing the display service, no restoration is needed. If it failed after installing backend files, retain the error output and seek guidance before attempting cleanup or reinstalling. To disable management access while troubleshooting, stop nginx and the administration service/sockets; do not interrupt a running APT update.

## Deferred scope

- Real signed-release hardware integration and interrupted activation/power recovery testing, kernel-version reboot inference, and explicit trust-key rotation.
- First-boot per-device hostname and account provisioning, mass-deployment image creation, per-device credentials/certificates and certificate rotation, full replication hygiene.
- Additional display controls (zoom/refresh, clearing/resetting browser state) and error recovery behavior beyond the proven service crash restart.
- Full feature acceptance, security review, power interruption testing, sustained idle display testing and 8 GB production-image size verification.

URL changes use ordinary service restarts rather than a browser extension. The release is for a trusted management network and test device only. Run the unit tests with `PYTHONPATH=app python3 -m unittest discover -s tests -v`. Flask/nginx/PAM and Wayland output behavior on the physical Pi must be verified. The installer performs dependency and local setup-page checks on the Pi itself.


## Design records

See [architecture](docs/architecture.md) for the current implementation and general roadmap. Historical internal planning documents are not part of this public repository.
