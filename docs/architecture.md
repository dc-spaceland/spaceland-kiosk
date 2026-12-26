# Kiosk administration architecture

This project implements a small local administration interface for Raspberry Pi
OS Trixie (64-bit) running Chromium in kiosk mode on labwc. It is currently a
hardware-test prototype, not a complete image-building system.

## Implementation

- The system administrator signs into HTTPS using the local `pi` account.
  Nginx fronts an unprivileged Flask/Gunicorn web application. Separate
  socket-activated, peer-checked helpers verify PAM credentials and execute
  a fixed allowlist of privileged operations.
- A locked-password `kiosk` account runs Chromium in a dedicated user service.
  Changing the URL saves validated state and restarts the display service;
  no browser extension or remote debugging interface is required.
  The same restart applies the saved screen rotation using wlr-randr in
  the kiosk user's Wayland session. Both settings share an atomic config
  file; changes to one retain the other.
- With no configured URL the display shows a loopback-only setup page with
  the hostname, IP addresses and certificate fingerprint.
- NetworkManager/OS DHCP and DNS settings are site-managed, not hardcoded.
  Local hostname validation and new certificate SANs use the device's
  hostname and DNS search domains from /etc/resolv.conf. The confirmed
  rename request uses a delayed one-shot helper through the existing
  reboot timer. It stops Chromium before changing the hostname and removes
  only singleton entries after confirming the browser is stopped. It
  updates the persistent hostname, hosts mapping,
  saved DHCPv4 Ethernet/Wi-Fi profiles, and TLS certificate (same key),
  then reboots. The request broker remains read-only on /etc. Ordinary
  errors attempt rollback and restart the display; interrupted renames require inspection until
  boot-time transaction reconciliation is implemented. DNS registration
  must be verified against the site's authoritative DNS server.
- Runtime state, local certificates, account credentials and browser profiles
  are stored on the device outside the source repository.
- Manual package updates use existing APT sources, reject proposed package
  removals and downgrades, avoid automatic reboot on manual runs, and record status.
- A one-minute systemd timer checks the saved local weekly OS/application update schedule;
  a durable occurrence claim prevents duplicate runs and uses the same APT
  worker and lock as manual updates. App-only or combined scopes share the
  same operation lock. Missed 30-minute windows are skipped.
  Reboot after successful scheduled updates requires opt-in and the OS reboot marker.
- The stable root-owned bootstrap, pinned Ed25519 public key and boot recovery
  service are separately installed platform components. Signed GitHub release
  metadata and archive digests are verified before extraction; only same-platform,
  bootstrap-API-1, state-schema-1 releases may activate. Readiness and stability
  checks guard activation; a durable marker enables rollback at boot.
- Development application deployment uses reviewed Git commits staged in
  root-owned release directories. The previous application is retained
  for rollback. Public source download needs no GitHub credentials.

## Roadmap

- Finish display and web management hardware integration on Pi 4 and Pi 5.
- Provision unique hostname, machine identity, local account and TLS
  certificate on first boot; verify DHCP/DNS registration.
- Complete display controls, power-loss recovery, and acceptance testing.
- Validate signed releases and scheduled updates on hardware, including rollback
  and recovery after interruption. Do not deploy unreviewed commits.
- Build and verify a 64-bit Raspberry Pi image that fits an 8 GB card.

Keep production configuration, live URLs, hostnames, IP addresses, private keys,
credentials, logs, device images, and organization-specific deployment
documentation outside the public repository.
