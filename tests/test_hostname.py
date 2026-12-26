import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import common
import control
import hostname_change as rename

class HostnameTest(unittest.TestCase):
    def test_valid_hostname(self):
        self.assertEqual(common.validate_hostname("  TEST-KIOSK-01 "), "test-kiosk-01")
        self.assertEqual(common.validate_hostname("a"*63), "a"*63)
        for value in ("", "localhost", "123", "-test", "test-", "a.b", "a b",
                      "a_b", "kiosk;reboot", "a"*64, "é", None, ["name"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                common.validate_hostname(value)

    def test_hosts_mapping(self):
        initial = "127.0.0.1 localhost\n127.0.1.1 old.example.test old other # comment\n10.1.1.1 nas\n::1 localhost ip6-localhost\n"
        result = rename.update_hosts(initial, "old", "new")
        self.assertIn("127.0.1.1\tnew new.example.test other  # comment\n", result)
        self.assertIn("127.0.0.1 localhost\n", result)
        self.assertIn("10.1.1.1 nas\n", result)
        self.assertIn("::1 localhost ip6-localhost\n", result)
        self.assertNotIn("old", result)
        self.assertEqual(rename.update_hosts("127.0.0.1 localhost\n", "old", "new"), "127.0.0.1 localhost\n127.0.1.1\tnew\n")

    def test_queue_uses_fixed_helper_and_validated_hostname(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(control, "LOCK", Path(directory)/"lock"), \
                patch.object(control, "unit_state", return_value="inactive"), \
                patch.object(control.socket, "gethostname", return_value="old"), \
                patch.object(control, "atomic_json") as save, \
                patch.object(control, "run") as run:
            result=control.dispatch({"action":"set_hostname","hostname":"New-Kiosk"})
            self.assertTrue(result["ok"])
            self.assertEqual(save.call_args.args[1]["hostname"],"new-kiosk")
            self.assertEqual(save.call_args.args[1]["state"],"queued")
            self.assertEqual(run.call_args.args[0][-3:],["/usr/bin/python3",control.RENAME_SCRIPT,"new-kiosk"])
            with self.assertRaises(ValueError):
                control.dispatch({"action":"set_hostname","hostname":"bad;command"})
            with self.assertRaises(ValueError):
                control.dispatch({"action":"set_hostname","hostname":"new","extra":1})
            result=control.dispatch({"action":"set_hostname","hostname":"old"})
            self.assertIn("unchanged", result["message"])
            self.assertEqual(run.call_count,1)

    def test_dhcp_profiles_skip_static_and_nonphysical(self):
        dhcp="11111111-1111-1111-1111-111111111111"
        static="22222222-2222-2222-2222-222222222222"
        vpn="33333333-3333-3333-3333-333333333333"
        def runner(*args):
            if "UUID,TYPE" in args:
                return f"{dhcp}:ethernet\n{static}:wifi\n{vpn}:vpn\n"
            if "ipv4.method" in args:
                return "auto\n" if args[-1] == dhcp else "manual\n"
            if "ipv4.dhcp-send-hostname" in args:
                return "-1 (default)\n"
            if "ipv4.dhcp-hostname" in args:
                return "old\n"
            if "ipv4.dhcp-fqdn" in args:
                return "\n"
            raise AssertionError(args)
        with patch.object(rename, "run", side_effect=runner):
            self.assertEqual(list(rename.dhcp_profiles()), [(dhcp, ("default", "old", ""))])

    def test_interrupted_state(self):
        with patch.object(control,"read_json",return_value={"state":"running","hostname":"new"}):
            self.assertEqual(control.rename_state(False)["state"],"interrupted")
            self.assertEqual(control.rename_state(True)["state"],"running")

    def test_stop_display_clears_only_singletons(self):
        with patch.object(rename, "kioskctl") as kctl, \
                patch.object(rename.pwd, "getpwnam", return_value=Mock(pw_uid=1001,pw_dir="/home/kiosk")), \
                patch.object(rename.subprocess, "run", return_value=Mock(returncode=1)) as proc, \
                patch.object(rename, "run") as run:
            rename.stop_display_for_rename()
            kctl.assert_called_once_with("stop",rename.SERVICE,timeout=105)
            self.assertEqual(proc.call_args.args[0],["/usr/bin/pgrep","-u","1001","-x","chromium"])
            self.assertEqual(run.call_args.args[:7],("/usr/sbin/runuser","-u","kiosk","--","/usr/bin/rm","-f","--"))
            self.assertEqual(run.call_args.args[7:],tuple("/home/kiosk/.local/share/spaceland-kiosk/chromium/"+name
                for name in ("SingletonLock","SingletonSocket","SingletonCookie")))

    def test_stop_display_refuses_live_or_unknown_chromium(self):
        for code in (0,2):
            with self.subTest(code=code), patch.object(rename, "kioskctl"), \
                    patch.object(rename.pwd, "getpwnam", return_value=Mock(pw_uid=1001)), \
                    patch.object(rename.subprocess, "run", return_value=Mock(returncode=code)), \
                    patch.object(rename, "run") as run:
                with self.assertRaises(RuntimeError):
                    rename.stop_display_for_rename()
                run.assert_not_called()

    def exercise_change(self, fail=False, stop_fail=False):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            hosts=base/"hosts"; hosts.write_text("127.0.0.1 localhost\n127.0.1.1 old\n")
            cert=base/"server.crt"; cert.write_bytes(b"old certificate")
            fingerprint=base/"fingerprint"; fingerprint.write_bytes(b"old fingerprint")
            key=base/"server.key"; key.write_bytes(b"unchanged key")
            state=base/"rename.json"
            original_host="old"
            host=original_host
            stopped=False
            profile=("yes","old","")
            original_profile=profile
            def runner(*args):
                nonlocal host
                if args== (rename.HOSTNAMECTL, "--static"):
                    return host+"\n"
                if args[0]==rename.HOSTNAMECTL and "hostname" in args:
                    self.assertTrue(stopped, "Chromium must stop before hostname changes")
                    host=args[-1]
                    return ""
                if args[0]==rename.OPENSSL and args[1]=="req":
                    self.assertIn(str(key), args)
                    Path(args[-1]).write_bytes(b"new certificate")
                    return ""
                if args[0]==rename.OPENSSL and args[1]=="x509":
                    return "new fingerprint\n"
                if args==("/usr/sbin/nginx","-t"):
                    return ""
                raise AssertionError(args)
            def stop():
                nonlocal stopped
                self.assertEqual(host,original_host)
                if stop_fail:
                    raise RuntimeError("Chromium still running")
                stopped=True
            def modify(ident, values):
                nonlocal profile
                self.assertEqual(ident,"profile")
                profile=values
            def reboot():
                if fail:
                    raise subprocess.CalledProcessError(1,["systemctl","reboot"])
            with patch.multiple(rename, HOSTS=hosts, CERT=cert, KEY=key, FINGERPRINT=fingerprint, RENAME=state), \
                    patch.object(rename,"run",side_effect=runner), \
                    patch.object(rename,"dhcp_profiles",return_value=[("profile",profile)]), \
                    patch.object(rename,"modify_profile",side_effect=modify), \
                    patch.object(rename,"certificate_san",return_value="DNS:new"), \
                    patch.object(rename,"request_reboot",side_effect=reboot) as restart, \
                    patch.object(rename,"stop_display_for_rename",side_effect=stop) as stop_call, \
                    patch.object(rename,"kioskctl") as displayctl:
                self.assertEqual(rename.change("new"), 1 if fail or stop_fail else 0)
                stop_call.assert_called_once()
                if stop_fail:
                    restart.assert_not_called()
                else:
                    restart.assert_called_once()
                self.assertEqual(key.read_bytes(), b"unchanged key")
                if fail or stop_fail:
                    displayctl.assert_called_once_with("--no-block","start",rename.SERVICE)
                    self.assertEqual(host,original_host)
                    self.assertEqual(profile,original_profile)
                    self.assertIn("127.0.1.1 old",hosts.read_text())
                    self.assertEqual(cert.read_bytes(),b"old certificate")
                    self.assertEqual(fingerprint.read_bytes(),b"old fingerprint")
                    self.assertEqual(common.read_json(state)["state"],"failed")
                else:
                    displayctl.assert_not_called()
                    self.assertEqual(host,"new")
                    self.assertEqual(profile,("yes","",""))
                    self.assertIn("127.0.1.1\tnew",hosts.read_text())
                    self.assertEqual(cert.read_bytes(),b"new certificate")
                    self.assertEqual(fingerprint.read_bytes(),b"new fingerprint\n")
                    self.assertEqual(common.read_json(state)["state"],"succeeded")

    def test_rename_success(self):
        self.exercise_change()

    def test_rename_rollback(self):
        self.exercise_change(fail=True)

    def test_rename_aborts_if_chromium_cannot_stop(self):
        self.exercise_change(stop_fail=True)

if __name__ == "__main__":
    unittest.main()
