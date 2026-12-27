import hashlib
import importlib.util
import lzma
from pathlib import Path
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, BASE / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seal = load("image/seal-root.py", "seal")
imager = load("image/make-imager-manifest.py", "manifest")


class ImageSealTests(unittest.TestCase):
    def test_stock_administrator_retained_without_original_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\npi:x:1000:1000::/home/pi:/bin/bash\nkiosk:x:1001:1001::/home/kiosk:/bin/bash\nsk-web:x:105:105::/nonexistent:/usr/sbin/nologin\n")
            (p / "shadow").write_text("root:!:20000:0:99999:7:::\npi:$6$fakehash:20000:0:99999:7:::\nkiosk:!:20000:0:99999:7:::\nsk-web:*:20000:0:99999:7:::\n")
            (p / "group").write_text("root:x:0:\npi:x:1000:\nkiosk:x:1001:\nsk-web:x:105:\nsudo:x:27:pi\nvideo:x:44:pi,kiosk\n")
            (p / "gshadow").write_text("root:!::\npi:!::\nkiosk:!::\nsk-web:!::\nsudo:!::pi\nvideo:!::pi,kiosk\n")
            data, users = seal.account_files(p)
            self.assertIn("pi", users)
            for contents in data.values():
                self.assertNotIn("fakehash", contents)
            self.assertIn("pi:x:1000:1000::/home/pi:/bin/bash\n", data["passwd"])
            self.assertIn("pi:x:1000:\n", data["group"])
            self.assertIn("sudo:x:27:pi\n", data["group"])
            self.assertIn("video:x:44:pi,kiosk\n", data["group"])
            self.assertIn("pi:!::0:99999:7:::\n", data["shadow"])
            self.assertTrue(all(line.split(":")[1] == "!" for line in data["shadow"].splitlines()))
            self.assertIn("kiosk:x:1001:1001", data["passwd"])

    def test_first_boot_package_install_removed_only(self):
        text = ("cloud_init_modules:\n  - users_groups\ncloud_final_modules:\n"
                "  - package_update_upgrade_install\n  - scripts_user\n")
        updated = seal.disable_cloud_package_install(text)
        self.assertNotIn("package_update_upgrade_install", updated)
        self.assertIn("  - users_groups\n", updated)
        self.assertIn("  - scripts_user\n", updated)
        self.assertIn("cloud_final_modules:\n", updated)
        with self.assertRaises(ValueError):
            seal.disable_cloud_package_install(text.replace("cloud_final_modules:", "cloud_config_modules:"))
        with self.assertRaises(ValueError):
            seal.disable_cloud_package_install(text.replace("  - package_update_upgrade_install\n", ""))
        with self.assertRaises(ValueError):
            seal.disable_cloud_package_install(text + "  - package_update_upgrade_install\n")

    def test_preinstalled_package_required(self):
        text = "Package: avahi-daemon\nStatus: install ok installed\nVersion: 0.8-16\n"
        seal.require_installed_package(text, "avahi-daemon")
        with self.assertRaises(ValueError):
            seal.require_installed_package(text.replace("ok installed", "ok not-installed"), "avahi-daemon")
        with self.assertRaises(ValueError):
            seal.require_installed_package(text, "unknown-package")

    def test_partition_mapping(self):
        fstab = "proc /proc proc defaults 0 0\nPARTUUID=981d6302-01 /boot/firmware vfat defaults 0 2\nPARTUUID=981d6302-02 / ext4 defaults,noatime 0 1\n"
        rewritten = seal.rewrite_fstab(fstab, "aabbccdd-01", "aabbccdd-02")
        self.assertNotIn("981d6302", rewritten)
        self.assertIn("PARTUUID=aabbccdd-01\t/boot/firmware", rewritten)
        self.assertIn("PARTUUID=aabbccdd-02\t/\t", rewritten)
        with self.assertRaises(ValueError):
            seal.rewrite_fstab(fstab+"server:/abc /mnt/nfs nfs defaults 0 0\n", "a", "b")
        self.assertEqual(seal.rewrite_cmdline("console=tty1 root=PARTUUID=old rootwait init=/custom\n", "aabbccdd-02"),
                         "console=tty1 root=PARTUUID=aabbccdd-02 rootwait\n")

    def test_manifest_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            raw = b"image test bytes" * 100
            compressed = lzma.compress(raw)
            image = p / "test.img.xz"
            image.write_bytes(compressed)
            icon = p / "icon.webp"
            icon.write_bytes(b"test")
            data = imager.manifest(image, icon)["os_list"][0]
            self.assertEqual(data["url"], image.as_uri())
            self.assertEqual(data["init_format"], "cloudinit-rpi")
            self.assertEqual(data["extract_size"], len(raw))
            self.assertEqual(data["extract_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(data["image_download_sha256"], hashlib.sha256(compressed).hexdigest())

    def test_audit_detects_old_name_hash_and_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage, boot = root / "root", root / "boot"
            for path in (stage / "etc/ssh", stage / "etc/spaceland-kiosk/tls", stage / "var/lib/cloud", stage / "home/pi", boot):
                path.mkdir(parents=True)
            (stage / "etc/passwd").write_text("pi:x:1000:1000::/home/pi:/bin/bash\n")
            (stage / "etc/shadow").write_text("pi:!::0:99999:7:::\n")
            seal.audit(stage, "old-kiosk", boot, b"$6$oldhash")
            (stage / "home/pi/.ssh").mkdir()
            with self.assertRaises(ValueError):
                seal.audit(stage, "old-kiosk", boot, b"$6$oldhash")
            (stage / "home/pi/.ssh").rmdir()
            (stage / "etc/shadow").write_text("pi:$6$anything:20000:0:99999:7:::\n")
            with self.assertRaises(ValueError):
                seal.audit(stage, "old-kiosk", boot, b"$6$oldhash")
            (stage / "etc/shadow").write_text("pi:!::0:99999:7:::\n")
            for secret in (b"OLD-KIOSK", b"$6$oldhash", b"-----BEGIN PRIVATE KEY-----"):
                (stage / "etc/test").write_bytes(secret)
                with self.assertRaises(ValueError):
                    seal.audit(stage, "old-kiosk", boot, b"$6$oldhash")


if __name__ == "__main__":
    unittest.main()
