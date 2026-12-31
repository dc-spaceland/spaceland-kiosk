import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import common
import control

spec=importlib.util.spec_from_file_location("app_updater",Path(__file__).resolve().parents[1]/"platform/app-updater.py")
updater=importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

class AppUpdaterTest(unittest.TestCase):
    def test_version(self):
        self.assertGreater(updater.version_tuple("0.1.10"),updater.version_tuple("0.1.9"))
        for invalid in ("../bad","0.1.8-beta","01.1.8","v0.1.8","0.1.8/../","1.2",None):
            with self.assertRaises(ValueError):
                updater.version_tuple(invalid)

    def test_redirect_hosts(self):
        updater.valid_url("https://release-assets.githubusercontent.com/asset")
        updater.valid_url("https://github.com/dc-spaceland/spaceland-kiosk/releases/latest")
        for url in ("http://github.com","https://github.com.evil.example/","https://github.com@evil.example/",
                    "https://user@github.com/","https://github.com:8443/"):
            with self.assertRaises(ValueError):
                updater.valid_url(url)

    def test_real_ed25519_manifest_verification(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d); key=path/"test.key"; pub=path/"test.pub"
            subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(key)],check=True,capture_output=True)
            subprocess.run(["openssl","pkey","-in",str(key),"-pubout","-out",str(pub)],check=True,capture_output=True)
            manifest={"format":1,"version":"0.1.9","platform":updater.PLATFORM,"bootstrap_api":1,
                      "state_schema":1,"artifact":updater.ARTIFACT,"size":123,"sha256":"0"*64,"commit":"1"*40}
            raw=json.dumps(manifest,sort_keys=True,separators=(",",":")).encode()
            (path/"original").write_bytes(raw)
            subprocess.run(["openssl","pkeyutl","-sign","-rawin","-inkey",str(key),"-in",str(path/"original"),
                            "-out",str(path/"sig")],check=True,capture_output=True)
            signature=(path/"sig").read_bytes()
            with patch.object(updater,"KEY",pub):
                self.assertEqual(updater.verify_manifest(raw,signature,"v0.1.9",path),manifest)
                for modified,tag,sig in ((raw+b" ","v0.1.9",signature),(raw,"v0.1.8",signature),
                                          (raw,"v0.1.9",b"X"*64)):
                    with self.assertRaises(ValueError):
                        updater.verify_manifest(modified,sig,tag,path)
            # A different trusted key must reject the otherwise valid signature.
            other=path/"other.key"; otherpub=path/"other.pub"
            subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",str(other)],check=True,capture_output=True)
            subprocess.run(["openssl","pkey","-in",str(other),"-pubout","-out",str(otherpub)],check=True,capture_output=True)
            with patch.object(updater,"KEY",otherpub), self.assertRaises(ValueError):
                updater.verify_manifest(raw,signature,"v0.1.9",path)

    def test_extract_real_application(self):
        repo=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d); archive=path/"app.tar.gz"; stage=path/"stage"; stage.mkdir()
            with tarfile.open(archive,"w:gz") as tar:
                for name in sorted(set(updater.REQUIRED) | {"app/output_events.py", "app/setup_navigation.py"}):
                    tar.add(repo/name,arcname=name,recursive=False)
            updater.extract(archive,stage)
            self.assertEqual(updater.version_at(stage),updater.version_at(repo))
            for name in set(updater.REQUIRED) | {"app/output_events.py", "app/setup_navigation.py"}:
                self.assertTrue((stage/name).is_file())

    def test_extract_rejects_unsafe_members(self):
        for name,kind in (("app/../../secret.py",tarfile.REGTYPE),("/etc/shadow",tarfile.REGTYPE),
                          ("app/link.py",tarfile.SYMTYPE),("app/hard.py",tarfile.LNKTYPE),
                          ("app/payload.sh",tarfile.REGTYPE),("app/.hidden.py",tarfile.REGTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                path=Path(d); stage=path/"stage"; stage.mkdir(); archive=path/"bad.tar.gz"
                with tarfile.open(archive,"w:gz") as tar:
                    info=tarfile.TarInfo(name); info.type=kind
                    if kind!=tarfile.REGTYPE:
                        info.linkname="/etc/shadow"
                    tar.addfile(info,io.BytesIO(b""))
                with self.assertRaises(ValueError):
                    updater.extract(archive,stage)

    def test_newer_version_digest_mismatch_never_activates(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); bundle=b"tampered"
            manifest={"version":"0.1.9","size":len(bundle),"sha256":"0"*64}
            with patch.multiple(updater,RELEASES=root,TRANSACTION=root/"transaction",FAILED=root/"failed"), \
                patch.object(updater.platform,"machine",return_value="aarch64"), \
                patch.object(updater.Path,"read_text",return_value="VERSION_CODENAME=trixie"), \
                patch.object(updater,"current_target",return_value="releases/0.1.8"), \
                patch.object(updater,"release_path",return_value=root), \
                patch.object(updater,"version_at",return_value="0.1.8"), \
                patch.object(updater,"status"), patch.object(updater,"read_json",return_value={}), patch.object(updater,"latest_tag",return_value="v0.1.9"), \
                patch.object(updater,"fetch",return_value=bundle), \
                patch.object(updater,"verify_manifest",return_value=manifest), \
                patch.object(updater,"activate") as activate:
                self.assertEqual(updater.apply("manual"),1)
                activate.assert_not_called()

    def test_recovery_restores_previous(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            info={"previous":"releases/0.1.8","candidate":"releases/signed-0.1.9-000000000000",
                  "source":"scheduled","version":"0.1.9","sha256":"0"*64}
            with patch.multiple(updater,TRANSACTION=root/"transaction",FAILED=root/"failed",RESULT=root/"result"), \
                 patch.object(updater,"release_path",return_value=root), \
                 patch.object(updater,"version_at",return_value="0.1.8"), \
                 patch.object(updater,"switch_to") as switch, patch.object(updater,"run") as run:
                updater.write_json(updater.TRANSACTION,info)
                updater.recover()
                switch.assert_called_once_with(info["previous"])
                run.assert_not_called()
                self.assertFalse(updater.TRANSACTION.exists())
                self.assertEqual(updater.read_json(updater.RESULT)["state"],"rolled_back")
                self.assertEqual(updater.read_json(updater.FAILED)["version"],"0.1.9")

    def test_failed_activation_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); releases=root/"releases"; releases.mkdir()
            stage=releases/".stage"; stage.mkdir(); prior=releases/"0.1.8"; prior.mkdir()
            manifest={"version":"0.1.9","sha256":"0"*64}
            with patch.multiple(updater,BASE=root,RELEASES=releases,TRANSACTION=root/"transaction",FAILED=root/"failed",RESULT=root/"status"), \
                patch.object(updater,"current_target",return_value="releases/0.1.8"), \
                patch.object(updater,"release_path",return_value=prior), \
                patch.object(updater,"changed_display",return_value=True), \
                patch.object(updater,"displayctl",return_value=Mock(returncode=0)), \
                patch.object(updater,"switch_to") as switch, patch.object(updater,"run"), \
                patch.object(updater,"wait_ready",side_effect=RuntimeError("test health failure")), \
                patch.object(updater,"rollback") as rollback:
                self.assertEqual(updater.activate(stage,manifest,"manual"),1)
                switch.assert_called_once()
                rollback.assert_called_once()
                self.assertTrue(updater.TRANSACTION.exists())

if __name__=="__main__":
    unittest.main()
