"""Релиз собирается из allowlist: без debug APK, секретов и несовпадающих версий."""

import json
import tempfile
import unittest
from pathlib import Path

from prepare_release import VERSION,prepare,sha256,validate_builds


class PrepareReleaseTests(unittest.TestCase):
    def fixture(self,root):
        android,windows=root/"android",root/"windows"
        android.mkdir()
        windows.mkdir()
        (android/"app.apk").write_bytes(b"synthetic-apk")
        (android/"debug.apk").write_bytes(b"must-not-copy")
        (windows/"app.exe").write_bytes(b"synthetic-exe")
        (windows/"private.session").write_bytes(b"must-not-copy")
        apk={"version":VERSION,"universal":True,"architectures":["armeabi-v7a","arm64-v8a","x86_64"],
             "signing":"release","certificate_sha256":"a"*64,"artifacts":{"app.apk":sha256(android/"app.apk")},
             "source_sha256":{"shared.py":"same","mobile_main.py":"android"}}
        exe={"version":VERSION,"artifact":"app.exe","sha256":sha256(windows/"app.exe"),
             "source_sha256":{"shared.py":"same","portable_main.py":"windows"}}
        self.save(android,apk)
        self.save(windows,exe)
        return android,windows,apk,exe

    def save(self,directory,manifest):
        (directory/"build-manifest.json").write_text(json.dumps(manifest),encoding="utf-8")

    def test_only_two_verified_binaries_and_public_reports_are_copied(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            android,windows,_,_=self.fixture(root)
            output=root/"release"
            prepare(android,windows,output)
            self.assertEqual({p.name for p in output.iterdir()},
                {"app.apk",f"AlwaysDSTU-{VERSION}-windows-x64.exe","SHA256SUMS.txt","release-manifest.json","START-HERE.txt"})
            self.assertFalse(json.loads((output/"release-manifest.json").read_text())["published"])
            with self.assertRaises(ValueError):
                prepare(android,windows,output)

    def test_rejects_debug_signature_or_missing_architecture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            android,windows,apk,_=self.fixture(root)
            apk["signing"]="debug"
            self.save(android,apk)
            with self.assertRaises(ValueError):
                validate_builds(android,windows)
            apk["signing"]="release"
            apk["architectures"]=["arm64-v8a"]
            self.save(android,apk)
            with self.assertRaises(ValueError):
                validate_builds(android,windows)

    def test_rejects_tampered_binary(self):
        with tempfile.TemporaryDirectory() as temporary:
            android,windows,_,_=self.fixture(Path(temporary))
            (android/"app.apk").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                validate_builds(android,windows)

    def test_rejects_different_common_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            android,windows,apk,_=self.fixture(Path(temporary))
            apk["source_sha256"]["shared.py"]="different"
            self.save(android,apk)
            with self.assertRaises(ValueError):
                validate_builds(android,windows)
