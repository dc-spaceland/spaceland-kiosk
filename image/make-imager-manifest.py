"""Generate an Imager 2.x local manifest for a compressed image."""
import argparse
import datetime
import hashlib
import json
import lzma
from pathlib import Path


def digest(stream):
    hasher = hashlib.sha256()
    total = 0
    while chunk := stream.read(4 * 1024 * 1024):
        hasher.update(chunk)
        total += len(chunk)
    return total, hasher.hexdigest()


def manifest(image, icon):
    if not image.is_file() or not image.name.endswith(".img.xz"):
        raise ValueError("Expected a compressed .img.xz image.")
    if not icon.is_file():
        raise ValueError("Missing local image icon.")
    with image.open("rb") as stream:
        compressed_size, compressed_hash = digest(stream)
    with lzma.open(image, "rb") as stream:
        size, sha = digest(stream)
    return {"os_list": [{
        "name": "Spaceland Kiosk (64-bit)",
        "description": "Raspberry Pi OS Trixie with Chromium kiosk and local administration.",
        "icon": icon.resolve().as_uri(),
        "url": image.resolve().as_uri(),
        "extract_size": size,
        "extract_sha256": sha,
        "image_download_size": compressed_size,
        "image_download_sha256": compressed_hash,
        "release_date": datetime.date.today().isoformat(),
        "devices": ["pi4-64bit", "pi5-64bit"],
        "init_format": "cloudinit-rpi"
    }]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("icon", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.suffix != ".rpi-imager-manifest":
        parser.error("Output must end in .rpi-imager-manifest.")
    data = manifest(args.image, args.icon)
    with args.output.open("x") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")
    print(f"Created {args.output}")


if __name__ == "__main__":
    main()
