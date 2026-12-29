# Sealed image candidate (Raspberry Pi OS Trixie arm64)

This builds a **new 6 GiB disk image**, not a compressed copy of a deployed
card. It is designed around the tested v0.1.9 Pi 4 reference and the corrected
provisioning-test boot topology. It retains installed packages and the active
application, but discards the source device's administrator credentials, homes,
browser profile, hostname, network leases/profiles, cloud-init instance state,
SSH and TLS keys, kiosk settings, update state, and old releases. The signing
public key is retained; no signing private key is needed. The stock UID-1000
`pi` account and group membership remain so Raspberry Pi OS userconf can set a
new password from Imager. Its password field is replaced with a lock marker
(not a retained hash), its home is empty, and console autologin is disabled.
The saved reference LightDM configuration is restored before graphical login
on a sealed first boot, because userconf can reset the autologin configuration.
Cloud-init's package update/install module is removed from the sealed image:
Imager may request avahi-daemon, which the builder requires to be preinstalled.
This avoids early APT failures when the network or system clock is not ready.
All other Cloud-init modules and strict completion checks remain in place;
normal package management uses the kiosk's signed-repository OS updater.

## Capture and build on a Linux workstation

1. Shut down the reference Pi; remove its original SD card. Insert only that
   card into the workstation and identify its **whole disk** using
   `lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS,MODEL`. Unmount both card
   partitions before reading it. Verify the disk identity carefully.
2. Read the offline card into a private raw `reference.img` (e.g. using
   `sudo dd if=/dev/CONFIRMED_CARD of=/absolute/private/path/reference.img bs=4M status=progress conv=fsync`).
   The reference image includes confidential device state; store with mode 0600,
   never commit, upload, distribute, or use it directly for deployments. Keep
   the original SD card unchanged as a recovery copy.
3. Check out this reviewed branch on the workstation. With rsync, sfdisk,
   losetup, mkfs.vfat, mkfs.ext4, e2fsck, Python 3 and xz installed, run:

   ```bash
   sudo bash image/build-image.sh ~/kiosk-image-work/reference.img ~/kiosk-image-work/sealed-v0.1.9
   ```

   Choose a new output directory. The script accepts only a regular raw image,
   never a block device. It mounts the reference read-only and does not execute
   target executables. Its private staging is deleted after unmounting. It
   fails if unexpected identity/configuration material or prerequisites are
   found. The check is targeted at known deployment state, not a forensic scan
   for arbitrary manually installed secrets.

The output includes `spaceland-kiosk.img.xz`, `SHA256SUMS`, a local icon and
`spaceland-kiosk.rpi-imager-manifest`. The latter advertises cloud-init
customization explicitly and uses absolute local file URIs. If you move the
image and icon, generate a fresh manifest using `image/make-imager-manifest.py`.

## Flash and test

In Raspberry Pi Imager 2.x, select the local content repository manifest (or
launch Imager with `--repo /absolute/path/spaceland-kiosk.rpi-imager-manifest`).
Choose the kiosk OS, the correct Pi model, and the **new** SD card. Configure a
unique lowercase hostname and the username **pi**, with a nonempty password.
Enable SSH if remote administration is needed; set Wi-Fi only if needed. The
image deliberately has **no baked administrator password**. Do not flash
without customization. Imager integration must be confirmed on real hardware.

On first boot, cloud-init establishes identity and accounts. The kiosk init
service expands the root partition/filesystem, creates local state and a fresh
TLS keypair, refreshes DHCP registration, and allows the display and web app
to start. Observe the IP setup screen. Check the new hostname and DNS A/PTR,
pi login, locked kiosk account, TLS fingerprint, SSH host key if enabled,
network, root filesystem capacity, and active v0.1.9. Verify no prior URL,
rotation, session, or update history remains. Check reboot persistence,
display behavior, admin access, and console login. Compare device identities
with the reference without sharing private material. The new card is a test
candidate and must pass these checks before fleet deployment.


## Share a portable deployment archive

After building and verifying a sealed image, create a plain tar archive for
another Linux workstation (the image inside is already compressed):

```bash
python3 image/portable-image.py package /path/to/sealed-output /path/to/spaceland-kiosk-portable.tar
```

The archive contains only the sealed image, icon, checksum, manifest metadata,
launcher, and Linux instructions. It deliberately omits the builder's absolute
file URLs and private reference material. After extraction, the recipient runs
`python3 portable-image.py launch` from the extracted `spaceland-kiosk` directory.
The launcher verifies the compressed image hash, writes a fresh local manifest,
and opens Raspberry Pi Imager 2.x. The image's original extracted hash, size,
and cloud-init customization format remain unchanged.
