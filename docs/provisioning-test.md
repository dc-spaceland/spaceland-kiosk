# First-boot provisioning hardware test

The `provisioning-test` branch is a candidate, not a signed release. Do not
run the first-boot action or enable systemd units until the read-only test
passes and the dependency order and image-sealing workflow are reviewed.

On an already working Trixie kiosk:

```bash
cd ~/spaceland-kiosk
git fetch origin provisioning-test
git worktree add --detach /tmp/kiosk-provisioning-test FETCH_HEAD
cd /tmp/kiosk-provisioning-test
python3 -m py_compile platform/provision.py
python3 -m unittest discover -s tests -p test_provision.py -v
sudo python3 -B platform/provision.py check
```

The preflight checks cloud-final completion, a usable local pi password,
locked/unprivileged kiosk account, valid hostname and machine identity, saved
DHCP profiles, existing application settings, and TLS key and certificate
consistency. It reports no passwords, hashes, or private keys.

The eventual platform migration will adopt the current kiosk without changing
its credentials. Boot initialization is separately gated by an explicit
offline image-sealing marker. A sealed copy must not carry a prior machine ID,
admin credentials, SSH host keys, browser profiles, session DB, TLS key or
personalized network settings. Do not seal a running or original test card.
The signed-update bootstrap and public verification key are retained.

The service definition is a candidate. Before enabling it, add explicit
startup gates for nginx, the admin web service, and update workers, and a
nonprivileged display fallback if provisioning fails. Verify the final
systemd ordering on the actual Pi, then test on a separately flashed card.

## Stage 2: existing-device adoption and reboot integration

Once the first five preflight tests pass, fetch the latest candidate branch
in the detached test worktree and run the one-time platform migration:

```bash
cd /tmp/kiosk-provisioning-test
git fetch origin provisioning-test
git checkout --detach FETCH_HEAD
sudo bash install-provisioning.sh
```

This re-runs the tests, verifies the effective LightDM auto-login account,
adopts the current kiosk, and starts the root init unit before attaching
startup dependencies. It gates nginx, web administration and update workers;
the graphical session remains able to show a local error page on provisioning
failure, but must never auto-login the administrator. No application or OS
update is performed, and the migration does not reboot. If a migration check
fails, it removes only its newly installed platform files. Review the output
and current service state before retrying.

After a successful migration, reboot during a maintenance window and check:

```bash
systemctl is-active spaceland-kiosk-init.service nginx.service spaceland-kiosk-web.service lightdm.service
sudo journalctl -b -u spaceland-kiosk-init.service -u lightdm.service --no-pager
sudo ls -l /run/spaceland-kiosk-ready
```

Confirm the browser still shows its saved destination and the admin dashboard
still works. Actual first-boot identity creation and offline image sealing
remain pending. The existing Pi is not used as an unsealed distributable image.

## Boot-ordering repair (Cloud-init 25.2)

The Pi's cloud-final stage runs explicitly after multi-user.target. The init
service cannot be enabled directly under multi-user.target, and neither can
nginx or the web service while they require init. The corrected topology is:

- cloud-final.service pulls in spaceland-kiosk-init.service.
- The init service waits for cloud-final and application recovery, then pulls
  in nginx and the kiosk web service.
- Both web services still require a successful init. LightDM waits for init
  but can show a local error page if provisioning fails.
- The scheduled update timer remains enabled normally; its worker requires
  init. Other update workers also require init.

On a Pi already migrated with the earlier unit, do not rerun the original
installer. With the three services running, fetch the latest candidate and
run the explicit repair:

```bash
cd /tmp/kiosk-provisioning-test
git fetch origin provisioning-test
git checkout --detach FETCH_HEAD
sudo bash repair-provisioning-order.sh
```

The repair intentionally disables direct enablement of nginx and the web
service without stopping them, and re-enables init under cloud-final.service.
It verifies the actual loaded dependency graph and preserves the existing
credentials and settings. If it fails, do not reboot until repaired.
The boot-order regression tests exercise an isolated systemd unit graph
with Cloud-init's After=multi-user.target dependency. Actual reboot testing
on the Pi remains required.

## Plymouth/LightDM runtime wait

On the physical Pi the initial corrected ordering exposed a second, implicit
dependency: multi-user.target waits for plymouth-quit-wait.service, whose
process waits for LightDM to release the boot splash. If LightDM waits for the
initializer, Cloud-init final can never start. This is a runtime wait, not an
explicit systemd ordering-edge cycle.

If this occurs and SSH is working, `sudo plymouth quit` releases the splash
and lets the current boot resume. Wait for the init and web services to
become active before running the updated repair script. It accepts either
previous known revision and does not stop or restart services.

The final topology allows LightDM to start after the earlier cloud-config
stage, without waiting for Cloud-init final or the kiosk initializer. The
unprivileged kiosk display launcher waits up to 180 seconds for a root-owned
readiness marker and shows the local error page on failure or timeout.
The normal signed launcher is never executed before initialization succeeds.
Plymouth's wait also has a 45-second defensive startup bound, so a separate
graphical startup failure cannot hold multi-user.target indefinitely.

The user may briefly see the desktop during first boot while the display
launcher is waiting. In a successful boot, the normal kiosk screen opens
automatically after initialization. Reboot and test on the actual hardware.
