#!/usr/bin/env python3
"""Package a sealed kiosk image and run Imager from any Linux download path.

The portable archive includes only approved sealed-image artifacts and this
launcher. It never copies the private reference image, credentials, or keys.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

IMAGE = "spaceland-kiosk.img.xz"
ICON = "kiosk-icon.webp"
SUMS = "SHA256SUMS"
MANIFEST = "spaceland-kiosk.rpi-imager-manifest"
TEMPLATE = "manifest-template.json"
PREFIX = "spaceland-kiosk"
SCRIPT = "portable-image.py"
META_KEYS = {
    "name", "description", "extract_size", "extract_sha256",
    "image_download_size", "image_download_sha256", "release_date",
    "devices", "init_format",
}

GUIDE = """# Spaceland Kiosk: Linux deployment

1. Install Raspberry Pi Imager 2.x (the `rpi-imager` command must be available)
   and Python 3, if needed.
2. Extract the portable .tar archive to a directory of your choice.
3. Open a terminal, enter the extracted spaceland-kiosk directory, and run:

       python3 portable-image.py launch

   The launcher verifies the compressed image SHA-256 and regenerates the
   Imager manifest with local absolute file URLs. It can be run again after
   moving the directory. No internet download of the image is required.
4. In Imager, select the actual Raspberry Pi 4 or Pi 5 model, then
   Spaceland Kiosk (64-bit), and the intended SD card (8 GB or larger).
   Verify the card carefully: the write erases the selected storage device.
5. Customize the OS with a unique lowercase hostname, username `pi`, and
   a nonempty administrator password. Set the appropriate regional settings,
   configure Wi-Fi only if needed, and enable SSH if desired.
6. Write and verify the card, insert it into the Pi, and power on. Allow
   several minutes for first-boot provisioning. On the r3 image, if the initial
   setup screen stays white, try pressing F5 on a connected keyboard.
   Contact Don if the setup screen does not appear.
7. The setup screen displays the local hostname/IP and HTTPS certificate
   fingerprint. From another computer on the same management network, open
   the displayed HTTPS address. Independently compare the presented
   certificate fingerprint with the setup screen before trusting it. Sign
   in using the `pi` credentials chosen in Imager.
8. Enter the intended website URL and monitor orientation. To install the
   current signed application release, tick the application-update
   confirmation and click Update application. Wait for successful activation,
   then reboot and verify the display and orientation.

This sealed image contains no preconfigured administrator password or
destination URL. The installed kiosk is a web-based display, not an RDP
client. Keep individual device credentials private.
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(directory, name):
    path = directory / name
    require(path.is_file() and not path.is_symlink(), f"Missing or unsafe file: {name}")
    return path


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def checksum(directory):
    raw = regular(directory, SUMS).read_text()
    match = re.fullmatch(r"([0-9a-f]{64}) [ *]spaceland-kiosk\.img\.xz\n?", raw)
    require(match is not None, "Unexpected SHA256SUMS format.")
    return match.group(1)


def metadata(directory, name, sealed):
    data = json.loads(regular(directory, name).read_text())
    require(type(data) is dict and set(data) == {"os_list"}
            and type(data["os_list"]) is list and len(data["os_list"]) == 1,
            "Unexpected Imager manifest format.")
    entry = data["os_list"][0]
    keys = META_KEYS | ({"url", "icon"} if sealed else set())
    require(type(entry) is dict and set(entry) == keys,
            "Unexpected Imager manifest fields.")
    require(entry["init_format"] == "cloudinit-rpi"
            and entry["devices"] == ["pi4-64bit", "pi5-64bit"],
            "Expected the reviewed Pi 4/5 cloud-init manifest.")
    require(all(type(entry[k]) is int and entry[k] > 0
                for k in ("extract_size", "image_download_size")),
            "Invalid image size metadata.")
    require(all(isinstance(entry[k], str) and re.fullmatch(r"[0-9a-f]{64}", entry[k])
                for k in ("extract_sha256", "image_download_sha256")),
            "Invalid image digest metadata.")
    # The source's file URLs are never included in the portable template.
    return {k: entry[k] for k in sorted(META_KEYS)}


def verify(directory, entry):
    image = regular(directory, IMAGE)
    regular(directory, ICON)
    expected = checksum(directory)
    require(entry["image_download_sha256"] == expected,
            "Manifest and SHA256SUMS disagree.")
    require(image.stat().st_size == entry["image_download_size"],
            "Compressed image size does not match the manifest.")
    print("Verifying compressed image SHA-256 (this may take a moment).", flush=True)
    require(sha256(image) == expected, "Compressed image checksum mismatch.")
    print(f"{IMAGE}: OK", flush=True)


def add_bytes(archive, name, raw):
    item = tarfile.TarInfo(f"{PREFIX}/{name}")
    item.size = len(raw)
    item.mode = 0o644
    archive.addfile(item, io.BytesIO(raw))


def add_file(archive, path, name):
    item = tarfile.TarInfo(f"{PREFIX}/{name}")
    with path.open("rb") as stream:
        item.size = os.fstat(stream.fileno()).st_size
        item.mode = 0o644
        archive.addfile(item, stream)


def package(source, output):
    source, output = Path(source).resolve(), Path(output).absolute()
    require(source.is_dir(), "Expected the sealed image output directory.")
    require(output.name.endswith(".tar"), "Choose a .tar output filename.")
    require(not output.exists() and not output.is_symlink(),
            "Choose a new output archive; existing files are not overwritten.")
    entry = metadata(source, MANIFEST, sealed=True)
    verify(source, entry)
    template = json.dumps({"os_list": [entry]}, indent=2).encode() + b"\n"
    created = False
    try:
        # The image is already compressed. A plain tar avoids recompressing
        # it and streams directly from the sealed source.
        with output.open("xb") as stream:
            created = True
            with tarfile.open(fileobj=stream, mode="w") as archive:
                add_file(archive, regular(source, IMAGE), IMAGE)
                add_file(archive, regular(source, ICON), ICON)
                add_bytes(archive, SUMS,
                          f'{entry["image_download_sha256"]}  {IMAGE}\n'.encode())
                add_bytes(archive, TEMPLATE, template)
                add_bytes(archive, SCRIPT, Path(__file__).resolve().read_bytes())
                add_bytes(archive, "README.md", GUIDE.encode())
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if created:
            output.unlink(missing_ok=True)
        raise
    print(f"Created portable deployment archive: {output}", flush=True)
    return output


def prepare(directory):
    directory = Path(directory).resolve()
    entry = metadata(directory, TEMPLATE, sealed=False)
    verify(directory, entry)
    entry["url"] = regular(directory, IMAGE).resolve().as_uri()
    entry["icon"] = regular(directory, ICON).resolve().as_uri()
    target = directory / MANIFEST
    fd, tempname = tempfile.mkstemp(prefix=".imager-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump({"os_list": [entry]}, stream, indent=2)
            stream.write("\n")
        # Replace the generated manifest rather than following a symlink.
        os.replace(tempname, target)
    finally:
        Path(tempname).unlink(missing_ok=True)
    print(f"Created local Imager manifest: {target}", flush=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("package", help="create a portable archive")
    pack.add_argument("sealed_directory", type=Path)
    pack.add_argument("output_tar", type=Path)
    launch = commands.add_parser("launch", help="verify and launch Raspberry Pi Imager")
    launch.add_argument("--prepare-only", action="store_true",
                        help="generate the local manifest without opening Imager")
    args = parser.parse_args()
    try:
        if args.command == "package":
            package(args.sealed_directory, args.output_tar)
        else:
            target = prepare(Path(__file__).resolve().parent)
            if not args.prepare_only:
                imager = shutil.which("rpi-imager")
                require(imager is not None,
                        "Install Raspberry Pi Imager 2.x, then rerun this command.")
                subprocess.run([imager, "--repo", str(target)], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
