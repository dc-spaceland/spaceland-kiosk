"""Provisioning preflight logic and first-boot guards; no live credentials."""
import importlib.util
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "provision", Path(__file__).resolve().parents[1] / "platform" / "provision.py")
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


class ProvisionTests(unittest.TestCase):
    def test_hostname(self):
        for name in ("test-kiosk-1", "a", "pi-123", "a" * 63):
            self.assertTrue(provision.valid_hostname(name))
        for name in ("", "raspberrypi", "kiosk-unconfigured", "localhost", "spaceland-kiosk",
                     "1", "A", "-bad", "bad-", "bad.name", "bad name", "a" * 64):
            self.assertFalse(provision.valid_hostname(name))

    def test_cloud_init_completion(self):
        self.assertTrue(provision.status_ok(0, {"status": "done", "errors": []}))
        self.assertTrue(provision.status_ok(2, {"status": "done", "errors": [],
                                                 "extended_status": "degraded done"}))
        self.assertFalse(provision.status_ok(1, {"status": "done", "errors": []}))
        self.assertFalse(provision.status_ok(0, {"status": "running", "errors": []}))
        self.assertFalse(provision.status_ok(2, {"status": "done", "errors": ["failure"]}))

    def test_tls_san_filters_unusable_addresses(self):
        addrs = {"eth0": [SimpleNamespace(family=socket.AF_INET, address="192.0.2.100"),
                          SimpleNamespace(family=socket.AF_INET6, address="fe80::1%eth0"),
                          SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")]}
        result = provision.certificate_san(
            "test-kiosk", "search example.test bad@domain\n", addrs)
        self.assertEqual(result, "DNS:test-kiosk,DNS:test-kiosk.example.test,DNS:test-kiosk.local,IP:192.0.2.100")

    def test_existing_device_retains_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "provisioned.json"
            marker.touch()
            with patch.multiple(provision, MARKER=marker, PENDING=root / "image-pending",
                                READY=root / "ready"), \
                 patch.object(provision, "identity", return_value=("id", "test-kiosk")), \
                 patch.object(provision, "verify_accounts", return_value=(None, None)), \
                 patch.object(provision, "verify_marker") as check, \
                 patch.object(provision, "verify_existing"), \
                 patch.object(provision, "make_tls") as tls, \
                 patch.object(provision, "configure_dhcp") as dhcp, \
                 patch.object(provision, "atomic_write") as write:
                provision.boot()
                check.assert_called_once_with("id")
                tls.assert_not_called()
                dhcp.assert_not_called()
                write.assert_called_once_with(root / "ready", b"ready\n")

    def test_missing_seal_never_initializes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.multiple(provision, MARKER=root / "provisioned.json",
                                PENDING=root / "image-pending", READY=root / "ready"), \
                 patch.object(provision, "identity", return_value=("id", "test-kiosk")), \
                 patch.object(provision, "verify_accounts", return_value=(None, None)), \
                 patch.object(provision, "make_tls") as tls:
                with self.assertRaises(FileNotFoundError):
                    provision.boot()
                tls.assert_not_called()

    def test_display_login_guard(self):
        good = "   [Seat:*]\nB  user-session=rpd-labwc\nB  autologin-user=kiosk\nB  autologin-session=rpd-labwc\n"
        self.assertTrue(provision.safe_display_config(good))
        self.assertFalse(provision.safe_display_config(good.replace("autologin-user=kiosk", "autologin-user=pi")))
        self.assertFalse(provision.safe_display_config(good + "C  autologin-user=pi\n"))
        self.assertFalse(provision.safe_display_config(good.replace("autologin-session=rpd-labwc", "")))

    def test_sealed_display_repair_after_userconf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pending, main, saved = (root / name for name in ("pending", "main.conf", "sealed.conf"))
            good = b"[Seat:*]\nuser-session=rpd-labwc\nautologin-user=kiosk\nautologin-session=rpd-labwc\n"
            saved.write_bytes(good)
            main.write_bytes(good.replace(b"autologin-user=kiosk", b"#autologin-user="))
            with patch.multiple(provision, PENDING=pending, LIGHTDM_CONFIG=main, LIGHTDM_SEALED=saved), \
                 patch.object(provision, "safe_path"), \
                 patch.object(provision, "atomic_write") as write:
                provision.restore_sealed_display_config()
                write.assert_not_called()  # Existing kiosks are not altered.
                pending.write_bytes(provision.SEAL)
                provision.restore_sealed_display_config()
                write.assert_called_once_with(main, good)
                write.reset_mock()
                main.write_bytes(good)
                provision.restore_sealed_display_config()
                write.assert_not_called()
                saved.write_bytes(good.replace(b"autologin-user=kiosk", b"autologin-user=pi"))
                with self.assertRaises(provision.ProvisionError):
                    provision.restore_sealed_display_config()
                write.assert_not_called()
                pending.write_bytes(b"invalid")
                with self.assertRaises(provision.ProvisionError):
                    provision.restore_sealed_display_config()

    @staticmethod
    def display_module():
        path = Path(__file__).resolve().parents[1] / "platform" / "provision-display.py"
        spec = importlib.util.spec_from_file_location("provision_display", path)
        display = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(display)
        return display

    def test_display_waits_for_readiness(self):
        display = self.display_module()
        with patch.object(display, "provisioned", side_effect=[False, False, True]), \
             patch.object(display, "init_failed", return_value=False), \
             patch.object(display.time, "sleep"):
            self.assertTrue(display.wait_for_provisioning())
        with patch.object(display, "provisioned", return_value=False), \
             patch.object(display, "init_failed", return_value=True):
            self.assertFalse(display.wait_for_provisioning())
        with patch.object(display, "provisioned", return_value=False):
            self.assertFalse(display.wait_for_provisioning(timeout=0))

    def test_error_page_escapes_hostname_and_address(self):
        display = self.display_module()
        self.assertIn("&lt;bad&gt;", display.error_page("<bad>", "192.0.2.1"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(display.provisioned(root / "ready"))
            (root / "other").touch()
            (root / "ready").symlink_to(root / "other")
            self.assertFalse(display.provisioned(root / "ready"))

if __name__ == "__main__":
    unittest.main()
