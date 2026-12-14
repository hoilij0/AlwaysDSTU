"""В APK не должны попасть desktop-кэш, сессии, отчёты или SQL-пароль."""

import json
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from build_android import ANDROID_SOURCES,stage_android
from cloud_api import CloudConfig
from prepare_release import ARCHITECTURES, verify_universal_apk


class AndroidBuildTests(unittest.TestCase):
    def test_only_allowlisted_sources_and_public_config_staged(self):
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            stage=Path(temporary)/"stage"
            stage_android(root,stage,CloudConfig("https://test.supabase.co","sb_publishable_test"))
            files={path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file()}
            self.assertEqual(files,{*ANDROID_SOURCES,"pyproject.toml","assets/icon.ico","assets/icon.png","assets/cloud_public.json",
                                    "wheels/alwaysdstu_widget-0.1.0-py3-none-any.whl"})
            config=tomllib.loads((stage/"pyproject.toml").read_text())
            self.assertEqual(config["tool"]["flet"]["app"]["module"],"mobile_main")
            self.assertFalse(config["tool"]["flet"]["android"]["split_per_abi"])
            self.assertTrue(config["tool"]["flet"]["android"]["legacy_packaging"])
            self.assertEqual(config["tool"]["flet"]["android"]["min_sdk_version"],24)
            deps=config["project"]["dependencies"]
            self.assertFalse(any("psycopg" in dep or "truststore" in dep for dep in deps))
            public=json.loads((stage/"assets/cloud_public.json").read_text())
            self.assertEqual(set(public),{"SUPABASE_URL","SUPABASE_PUBLISHABLE_KEY"})
            app=config["tool"]["flet"]["android"]["manifest_application"]
            self.assertEqual(app["allowBackup"],"false")
            self.assertEqual(app["usesCleartextTraffic"],"false")

    def test_actual_payload_must_be_universal_and_compressed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"test.apk"
            for abis,method in [({"arm64-v8a"},8),(ARCHITECTURES,0),(ARCHITECTURES,8)]:
                with zipfile.ZipFile(path,"w",compression=method) as z:
                    for name in ("AndroidManifest.xml","classes.dex","resources.arsc"):
                        z.writestr(name,b"test")
                    for abi in abis:
                        for lib in ("libapp.so","libflutter.so","libpython3.12.so"):
                            z.writestr(f"lib/{abi}/{lib}",b"\x7fELFtest")
                if abis==ARCHITECTURES and method==8:
                    verify_universal_apk(path)
                else:
                    with self.assertRaises(ValueError):
                        verify_universal_apk(path)

    def test_android_tls_uses_certificate_bundle_without_disabling_verification(self):
        from schedule_api import _tls_context
        with patch("schedule_api.sys.platform","android"),patch("ssl.create_default_context") as create, \
             patch("certifi.where",return_value="trusted-test-bundle.pem"):
            _tls_context()
        create.assert_called_once_with(cafile="trusted-test-bundle.pem")
