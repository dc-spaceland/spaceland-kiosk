"""Regression for Cloud-init's After=multi-user.target ordering on Trixie."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "platform"
INIT = "spaceland-kiosk-init.service"
WEB = "spaceland-kiosk-web.service"
FIXED = (SOURCE / INIT).read_text()
SYSTEMD = shutil.which("systemd-analyze")


@unittest.skipUnless(SYSTEMD, "systemd-analyze required")
class ProvisionBootOrderTests(unittest.TestCase):
    def analyze_boot(self, mode):
        # Build an isolated unit graph; never operate the host systemd daemon.
        # cloud-final and cloud-init.target deliberately match the Pi's
        # After=multi-user.target dependency, which caused the actual cycle.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            units = root / "etc/systemd/system"
            units.mkdir(parents=True)
            bins = root / "usr/bin"
            bins.mkdir(parents=True)
            for name in ("python3", "true"):
                path = bins / name
                path.touch(mode=0o755)
            def write(name, text):
                (units / name).write_text(text)
            for name in ("basic", "sysinit", "shutdown", "network-online",
                         "time-sync", "sockets", "timers", "local-fs"):
                write(name + ".target", "[Unit]\nDefaultDependencies=no\n")
            write("multi-user.target", "[Unit]\nDescription=Mock multi-user target\nWants=plymouth-quit-wait.service\n")
            write("graphical.target", "[Unit]\nWants=multi-user.target lightdm.service cloud-init.target\nAfter=multi-user.target\n")
            write("cloud-init.target", "[Unit]\nWants=cloud-final.service\nAfter=cloud-final.service multi-user.target\n")
            service = "[Service]\nType=oneshot\nExecStart=/usr/bin/true\nRemainAfterExit=yes\n"
            write("cloud-config.service", "[Unit]\n" + service)
            write("cloud-final.service", "[Unit]\nAfter=multi-user.target cloud-config.service\n" + service)
            # Plymouth actually waits for the process-level quit signal from
            # LightDM. Model that wait as an ordering edge so systemd-analyze
            # can detect the runtime boot deadlock found on the physical Pi.
            write("plymouth-quit-wait.service", "[Unit]\nAfter=lightdm.service\n" + service)
            for unit in ("NetworkManager.service", "spaceland-kiosk-app-recovery.service"):
                write(unit, "[Unit]\n" + service)
            for unit in ("nginx.service", WEB):
                write(unit, (SOURCE / "provisioning-gate.conf").read_text() + service)
            if mode == "fixed":
                lightdm = (SOURCE / "provisioning-lightdm.conf").read_text().split("[Service]")[0]
            else:
                lightdm = "[Unit]\nWants=" + INIT + "\nAfter=" + INIT + "\n"
            write("lightdm.service", lightdm + service)
            multi = units / "multi-user.target.wants"
            multi.mkdir()
            cloud = units / "cloud-final.service.wants"
            cloud.mkdir()
            if mode == "fixed":
                write(INIT, FIXED)
                (cloud / INIT).symlink_to("../" + INIT)
            else:
                previous = FIXED.replace("spaceland-kiosk-web.service spaceland-kiosk-schedule.service",
                                         "spaceland-kiosk-web.service lightdm.service spaceland-kiosk-schedule.service")
                if mode == "legacy":
                    previous = previous.replace(" NetworkManager.service nginx.service " + WEB,
                                                " NetworkManager.service").replace(
                                                    "WantedBy=cloud-final.service", "WantedBy=multi-user.target")
                    for name in ("nginx.service", WEB, INIT):
                        (multi / name).symlink_to("../" + name)
                else:
                    (cloud / INIT).symlink_to("../" + INIT)
                write(INIT, previous)
            result = subprocess.run([SYSTEMD, "verify", "--root=" + str(root),
                                     "--man=no", "graphical.target"], capture_output=True, text=True,
                                    env={**os.environ, "SYSTEMD_LOG_LEVEL": "info"}, timeout=30)
            return result.returncode, result.stdout + result.stderr

    def test_previous_boot_graph_detects_cycle(self):
        _, output = self.analyze_boot("legacy")
        self.assertIn("ordering cycle", output.lower())

    def test_plymouth_wait_exposes_intermediate_deadlock(self):
        _, output = self.analyze_boot("intermediate")
        self.assertIn("ordering cycle", output.lower())

    def test_cloud_final_startup_chain_has_no_cycle(self):
        code, output = self.analyze_boot("fixed")
        self.assertEqual(code, 0, output)
        self.assertNotIn("ordering cycle", output.lower())


if __name__ == "__main__":
    unittest.main()
