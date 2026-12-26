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
