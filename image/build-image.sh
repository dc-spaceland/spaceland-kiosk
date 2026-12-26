#!/bin/bash
# Build a clean 6 GiB image from a PRIVATE, shutdown reference image.
# All disk formatting is performed on a new regular file and its loop devices.
# The input is attached read-only, never edited or booted by this script.
set -Eeuo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID == 0 && $# == 2 ]] || fail "Usage: sudo bash image/build-image.sh /path/reference.img /path/new-output-directory"
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
REF="$(realpath -- "$1")"
OUT="$(realpath -m -- "$2")"
[[ -f "$REF" && ! -b "$REF" && "$REF" == *.img ]] || fail "Expected an offline raw reference .img file, NOT a physical device."
[[ ! -e "$OUT" && ! -L "$OUT" ]] || fail "Choose a new output directory."
[[ "$OUT" != "$SOURCE" && "$OUT" != "$SOURCE/"* ]] || fail "Keep images outside the repository."
[[ $(stat -c %s "$REF") -ge 6442450944 ]] || fail "Reference image is unexpectedly small."
for cmd in rsync sfdisk losetup mkfs.vfat mkfs.ext4 xz python3 mount umount blkid e2fsck; do
    command -v "$cmd" >/dev/null || fail "Missing command: $cmd"
done
mkdir -m 0700 -- "$OUT"
WORK="$(mktemp -d "$OUT/.build.XXXXXX")"
RROOT="$WORK/reference-root"
RBOOT="$WORK/reference-boot"
ROOT="$WORK/staged-root"
BOOT="$WORK/staged-boot"
DROOT="$WORK/destination-root"
DBOOT="$WORK/destination-boot"
mkdir -- "$RROOT" "$RBOOT" "$ROOT" "$BOOT" "$DROOT" "$DBOOT"
RLOOP=""
DLOOP=""
IMAGE="$WORK/spaceland-kiosk.img"
mounted_cleanup() {
    local failed=0
    for path in "$DBOOT" "$DROOT" "$RBOOT" "$RROOT"; do
        if mountpoint -q "$path"; then umount "$path" || failed=1; fi
    done
    for loop in "$DLOOP" "$RLOOP"; do
        if [[ -n "$loop" ]]; then losetup -d "$loop" || failed=1; fi
    done
    return "$failed"
}
cleanup() {
    local rc=$?
    trap - EXIT
    if mounted_cleanup; then
        # The staging directory may contain reference configuration; it is
        # never an output artifact. Never rm recursively with mounts present.
        rm -rf -- "$WORK"
    else
        echo "Cleanup could not unmount all temporary filesystems. Inspect $WORK; do not remove it manually while mounted." >&2
        rc=1
    fi
    if [[ "$rc" != 0 ]]; then
        echo "Image not approved for use: build did not complete. Keep the output directory private." >&2
    fi
    exit "$rc"
}
trap cleanup EXIT
wait_partitions() {
    local dev="$1" i
    for i in {1..30}; do
        if [[ -b "${dev}p1" && -b "${dev}p2" ]]; then return; fi
        sleep 1
    done
    fail "Partition devices did not appear for $dev."
}
RLOOP="$(losetup --find --show --read-only --partscan "$REF")"
wait_partitions "$RLOOP"
[[ "$(blkid -p -s TYPE -o value "${RLOOP}p1")" == vfat &&
   "$(blkid -p -s TYPE -o value "${RLOOP}p2")" == ext4 ]] || fail "Expected FAT boot and ext4 root partitions."
mount -o ro,noload "${RLOOP}p2" "$RROOT"
mount -o ro "${RLOOP}p1" "$RBOOT"
grep -qx 'VERSION_CODENAME=trixie' "$RROOT/usr/lib/os-release" || fail "Expected Trixie reference OS."
[[ -f "$RROOT/var/lib/spaceland-kiosk/provisioned.json" &&
   -f "$RROOT/opt/spaceland-kiosk/current/app/web.py" &&
   -f "$RBOOT/cmdline.txt" ]] || fail "Reference is not the working kiosk."
[[ -x "$RROOT/usr/bin/growpart" && -x "$RROOT/usr/sbin/resize2fs" ]] || fail "Missing reference filesystem expansion utilities."
echo "Copying files from read-only reference partitions into private staging."
RSYNC=(rsync -aHAX --numeric-ids --one-file-system --sparse)
"${RSYNC[@]}" --exclude-from="$SOURCE/image/root-excludes.txt" "$RROOT/" "$ROOT/"
# Recreate necessary cache and log directories without their contents.
for dir in var/log var/cache; do
    "${RSYNC[@]}" --exclude='/journal/***' --include='*/' --exclude='*' "$RROOT/$dir/" "$ROOT/$dir/"
done
# FAT does not support Linux ownership, xattrs, permissions or symlinks.
rsync -rt --exclude-from="$SOURCE/image/boot-excludes.txt" "$RBOOT/" "$BOOT/"
echo "Creating new 6 GiB image, not a raw clone."
truncate -s 6G "$IMAGE"
sfdisk --wipe always "$IMAGE" <<'EOF'
label: dos
unit: sectors
start=8192, size=1048576, type=c, bootable
start=1056768, type=83
EOF
DLOOP="$(losetup --find --show --partscan "$IMAGE")"
[[ "$DLOOP" != "$RLOOP" ]] || fail "Unexpected loop device collision."
wait_partitions "$DLOOP"
mkfs.vfat -F 32 -n bootfs "${DLOOP}p1"
mkfs.ext4 -F -L rootfs -m 1 "${DLOOP}p2"
BOOT_UUID="$(blkid -s PARTUUID -o value "${DLOOP}p1")"
ROOT_UUID="$(blkid -s PARTUUID -o value "${DLOOP}p2")"
[[ "$BOOT_UUID" =~ ^[0-9a-fA-F]{8}-01$ && "$ROOT_UUID" =~ ^[0-9a-fA-F]{8}-02$ ]] || fail "Unexpected new partition identifiers."
python3 "$SOURCE/image/seal-root.py" "$RROOT" "$ROOT" "$BOOT" "$SOURCE" "$BOOT_UUID" "$ROOT_UUID"
echo "Writing only sanitized staged files to the newly formatted partitions."
mount "${DLOOP}p2" "$DROOT"
mount "${DLOOP}p1" "$DBOOT"
"${RSYNC[@]}" "$ROOT/" "$DROOT/"
rsync -rt --modify-window=2 "$BOOT/" "$DBOOT/"
df -h "$DROOT"
[[ $(df -B1 --output=avail "$DROOT" | tail -1) -ge 1073741824 ]] || fail "Less than 1 GiB free before filesystem expansion."
sync
umount "$DBOOT"
umount "$DROOT"
echo "Checking filesystem integrity."
e2fsck -fn "${DLOOP}p2"
losetup -d "$DLOOP"
DLOOP=""
umount "$RBOOT"
umount "$RROOT"
losetup -d "$RLOOP"
RLOOP=""
echo "Compressing the sealed image. This may take several minutes."
xz -T2 -6 --keep "$IMAGE"
xz -t "$IMAGE.xz"
mv -- "$IMAGE.xz" "$OUT/spaceland-kiosk.img.xz"
install -m 0644 "$SOURCE/app/static/starman.webp" "$OUT/kiosk-icon.webp"
python3 "$SOURCE/image/make-imager-manifest.py" "$OUT/spaceland-kiosk.img.xz" "$OUT/kiosk-icon.webp" \
    "$OUT/spaceland-kiosk.rpi-imager-manifest"
(cd "$OUT" && sha256sum spaceland-kiosk.img.xz > SHA256SUMS)
if [[ -n "${SUDO_UID:-}" && -n "${SUDO_GID:-}" ]]; then
    chown "$SUDO_UID:$SUDO_GID" "$OUT" "$OUT/spaceland-kiosk.img.xz" "$OUT/kiosk-icon.webp" \
        "$OUT/spaceland-kiosk.rpi-imager-manifest" "$OUT/SHA256SUMS"
fi
echo "Sealed image candidate saved in $OUT. Flash a separate card using the manifest and test first boot."
