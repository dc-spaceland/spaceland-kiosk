import hashlib
import importlib.util
import json
import lzma
import tarfile
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "portable_image", Path(__file__).resolve().parents[1] / "image/portable-image.py")
portable = importlib.util.module_from_spec(spec)
spec.loader.exec_module(portable)


class PortableImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "Houston private builder"
        self.source.mkdir()
        raw = b"example disk image"
        compressed = lzma.compress(raw)
        (self.source / portable.IMAGE).write_bytes(compressed)
        (self.source / portable.ICON).write_bytes(b"example icon")
        digest = hashlib.sha256(compressed).hexdigest()
        (self.source / portable.SUMS).write_text(f"{digest}  {portable.IMAGE}\n")
        self.entry = {
            "name": "Spaceland Kiosk (64-bit)",
            "description": "Test image",
            "icon": "file:///home/donc/local/icon.webp",
            "url": "file:///home/donc/local/image.img.xz",
            "extract_size": len(raw),
            "extract_sha256": hashlib.sha256(raw).hexdigest(),
            "image_download_size": len(compressed),
            "image_download_sha256": digest,
            "release_date": "2026-12-27",
            "devices": ["pi4-64bit", "pi5-64bit"],
            "init_format": "cloudinit-rpi",
        }
        (self.source / portable.MANIFEST).write_text(
            json.dumps({"os_list": [self.entry]}))
        # Confidential reference material is not part of the output allowlist.
        (self.source / "reference.img").write_bytes(b"private")
        (self.source / "release-signing.key").write_bytes(b"private")

    def unpack(self):
        archive_path = self.root / "portable.tar"
        portable.package(self.source, archive_path)
        target = self.root / "James downloads"
        target.mkdir()
        with tarfile.open(archive_path) as archive:
            expected = {
                f"{portable.PREFIX}/{name}" for name in
                (portable.IMAGE, portable.ICON, portable.SUMS, portable.TEMPLATE,
                 portable.SCRIPT, "README.md")
            }
            self.assertEqual(set(archive.getnames()), expected)
            archive.extractall(target, filter="data")
        return target / portable.PREFIX

    def test_relocatable_manifest_preserves_verified_metadata(self):
        folder = self.unpack()
        template = (folder / portable.TEMPLATE).read_text()
        self.assertNotIn("/home/donc", template)
        self.assertNotIn('"url"', template)
        manifest = portable.prepare(folder)
        data = json.loads(manifest.read_text())["os_list"][0]
        self.assertEqual(data["url"], (folder / portable.IMAGE).as_uri())
        self.assertEqual(data["icon"], (folder / portable.ICON).as_uri())
        self.assertIn("%20", data["url"])
        self.assertEqual(data["extract_sha256"], self.entry["extract_sha256"])
        self.assertEqual(data["init_format"], "cloudinit-rpi")
        moved = folder.rename(self.root / "Another location")
        self.assertEqual(json.loads(portable.prepare(moved).read_text())["os_list"][0]["url"],
                         (moved / portable.IMAGE).as_uri())

    def test_corrupt_image_refused_before_packaging(self):
        (self.source / portable.IMAGE).write_bytes(b"bad")
        out = self.root / "bad.tar"
        with self.assertRaises(ValueError):
            portable.package(self.source, out)
        self.assertFalse(out.exists())

    def test_corrupt_image_refused_on_destination(self):
        folder = self.unpack()
        (folder / portable.IMAGE).write_bytes(b"bad")
        with self.assertRaises(ValueError):
            portable.prepare(folder)
        self.assertFalse((folder / portable.MANIFEST).exists())

    def test_existing_output_not_overwritten(self):
        out = self.root / "existing.tar"
        out.write_bytes(b"keep me")
        with self.assertRaises(ValueError):
            portable.package(self.source, out)
        self.assertEqual(out.read_bytes(), b"keep me")

    def test_incompatible_manifest_refused(self):
        self.entry["init_format"] = "unknown"
        (self.source / portable.MANIFEST).write_text(json.dumps({"os_list": [self.entry]}))
        with self.assertRaises(ValueError):
            portable.package(self.source, self.root / "bad.tar")


if __name__ == "__main__":
    unittest.main()
