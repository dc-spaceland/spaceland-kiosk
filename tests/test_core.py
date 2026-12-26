import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import common
import control
import display

class CoreTest(unittest.TestCase):
    def test_urls(self):
        for url in ("https://example.org/", "http://192.0.2.1:8080/path?q=a", "http://[::1]/"):
            self.assertEqual(common.validate_url(url), url)
        self.assertIsNone(common.validate_url(" "))
        for url in ("file:///etc/shadow", "javascript:alert(1)", "https://", "https://user:pass@host", "http://host:99999", "http://host\nfoo", "https://a b", "http://host\\bad", "http://a/"+("a"*4096)):
            with self.subTest(url=url):
                with self.assertRaises(ValueError): common.validate_url(url)

    def test_hostname_aliases(self):
        self.assertEqual(common.hostname_aliases("test-kiosk", "search example.test other.test\n"), {
            "test-kiosk", "test-kiosk.local", "test-kiosk.example.test", "test-kiosk.other.test"
        })
        self.assertEqual(common.hostname_aliases("Test-Kiosk.example.test", "domain EXAMPLE.TEST. # comment\n"), {
            "test-kiosk", "test-kiosk.local", "test-kiosk.example.test"
        })
        self.assertEqual(common.hostname_aliases("test-kiosk", "search invalid,domain .\n"), {
            "test-kiosk", "test-kiosk.local"
        })

    def test_atomic_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"config.json"
            common.atomic_json(path,{"url":"https://example.org/"},0o640)
            self.assertEqual(common.read_json(path),{"url":"https://example.org/"})
            self.assertEqual(path.stat().st_mode & 0o777,0o640)

    def test_socket_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path=directory+"/socket"
            try: server=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            except PermissionError: self.skipTest("Execution environment prohibits Unix sockets")
            with server:
                server.bind(path); server.listen()
                def receive():
                    conn,_=server.accept()
                    with conn:
                        self.assertEqual(common.peer_uid(conn),os.getuid())
                        self.assertEqual(common.request(conn),{"action":"status"})
                        conn.sendall(b'{"ok":true}\n')
                worker=threading.Thread(target=receive)
                worker.start()
                self.assertEqual(common.rpc(path,{"action":"status"}),{"ok":True})
                worker.join()

    def test_invalid_actions(self):
        for req in ({"action":"run","command":"id"},{"action":"reboot","extra":True},{"action":"set_url","url":"file:///tmp/a"},{"action":"set_rotation","rotation":"--off"},{"action":"set_rotation","rotation":90},{"action":"set_rotation","rotation":"90","extra":True}):
            with self.assertRaises(ValueError): control.dispatch(req)

    def test_save_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(control,"LOCK",Path(directory)/"lock"), patch.object(control,"unit_state",return_value="inactive"), patch.object(control,"read_json",return_value={"url":None,"rotation":"270"}) as read, patch.object(control,"atomic_json") as save, patch.object(control,"kioskctl") as restart, patch.object(control.grp,"getgrnam",return_value=Mock(gr_gid=1001)):
                self.assertTrue(control.dispatch({"action":"set_url","url":"https://example.org/"})["ok"])
                save.assert_called_once_with(control.CONFIG,{"url":"https://example.org/","rotation":"270"},0o640,1001)
                restart.assert_called_once_with("--no-block","restart",control.SERVICE)

    def test_rotation_preserves_url(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(control,"LOCK",Path(directory)/"lock"), patch.object(control,"unit_state",return_value="inactive"), patch.object(control,"read_json",return_value={"url":"https://example.org/"}), patch.object(control,"atomic_json") as save, patch.object(control,"kioskctl") as restart, patch.object(control.grp,"getgrnam",return_value=Mock(gr_gid=1001)):
                self.assertTrue(control.dispatch({"action":"set_rotation","rotation":"90"})["ok"])
                save.assert_called_once_with(control.CONFIG,{"url":"https://example.org/","rotation":"90"},0o640,1001)
                restart.assert_called_once_with("--no-block","restart",control.SERVICE)

    def test_rotation_values(self):
        for value in ("normal","90","180","270"):
            self.assertEqual(common.validate_rotation(value),value)
        for value in ("0","360","flipped","--off",90,None,["90"]):
            with self.assertRaises(ValueError): common.validate_rotation(value)

    def test_enabled_outputs(self):
        raw='HDMI-A-1 "Monitor"\n  Enabled: yes\n  Transform: normal\nHDMI-A-2 "Other"\n  Enabled: no\nDP-1 "Third"\n  Enabled: yes\n'
        self.assertEqual(display.enabled_outputs(raw),["HDMI-A-1","DP-1"])
        self.assertEqual(display.enabled_outputs('--off "Bad"\n  Enabled: yes\n'),[])

    def test_rotation_command(self):
        with patch.object(display.os.path,"isfile",return_value=True), patch.object(display.subprocess,"run",side_effect=[Mock(stdout="HDMI-A-1 Monitor\n  Enabled: yes\nHDMI-A-2 Monitor\n  Enabled: no\nDP-1 Other\n  Enabled: yes\n"),Mock()]) as run:
            self.assertTrue(display.apply_rotation("270"))
            self.assertEqual(run.call_args_list[0].args[0],[display.WLR_RANDR])
            self.assertEqual(run.call_args_list[1].args[0],[display.WLR_RANDR,"--output","HDMI-A-1","--transform","270","--output","DP-1","--transform","270"])

    def test_no_output_does_not_prevent_launch(self):
        with patch.object(display.os.path,"isfile",return_value=True), patch.object(display.subprocess,"run",return_value=Mock(stdout="HDMI-A-1 Monitor\n  Enabled: no\n")) as run, patch.object(display.time,"sleep"):
            self.assertFalse(display.apply_rotation("90"))
            self.assertEqual(run.call_count,3)
            for call in run.call_args_list:
                self.assertEqual(call.args[0],[display.WLR_RANDR])

    def test_action_blocked_during_update(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(control,"LOCK",Path(directory)/"lock"), patch.object(control,"unit_state",return_value="activating"), patch.object(control,"kioskctl") as restart:
                self.assertFalse(control.dispatch({"action":"restart"})["ok"])
                restart.assert_not_called()

if __name__=="__main__": unittest.main()
