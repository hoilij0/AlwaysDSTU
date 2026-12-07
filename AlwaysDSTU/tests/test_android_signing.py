"""Проверки подписи без реальных секретов, Java, SDK, сети или аккаунтов."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from android_signing import create_key,locations,sign_apk


class AndroidSigningTests(unittest.TestCase):
    def test_create_refuses_existing_key_or_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            _,backup=locations(root)
            backup.mkdir(parents=True)
            with patch("android_signing.subprocess.run") as run:
                with self.assertRaises(ValueError):
                    create_key(root)
                run.assert_not_called()

    def test_create_preserves_portable_backup_and_never_puts_password_in_arguments(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            def keytool(command,**kwargs):
                self.assertNotIn("TEST_PRIVATE_PASSWORD",command)
                self.assertEqual(kwargs["env"]["ALWAYS_DSTU_SIGNING_PASSWORD"],"TEST_PRIVATE_PASSWORD")
                Path(command[command.index("-keystore")+1]).write_bytes(b"synthetic-private-key")
            with patch("android_signing.close_directory"),patch("android_signing.java_home",return_value=root), \
                 patch("android_signing.secrets.token_urlsafe",return_value="TEST_PRIVATE_PASSWORD"), \
                 patch("android_signing.subprocess.run",side_effect=keytool):
                create_key(root)
            primary,backup=locations(root)
            self.assertEqual((primary/"alwaysdstu-release.jks").read_bytes(),(backup/"alwaysdstu-release.jks").read_bytes())
            self.assertEqual((primary/"signing.json").read_bytes(),(backup/"signing.json").read_bytes())

    def test_signing_password_only_in_child_environment_and_returns_public_fingerprint(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            primary,_=locations(root)
            primary.mkdir(parents=True)
            (primary/"signing.json").write_text(json.dumps({"alias":"alwaysdstu","password":"PRIVATE_TEST", "keystore":"alwaysdstu-release.jks"}))
            target=root/"signed.apk"
            with patch("android_signing.java_home",return_value=root), \
                 patch("android_signing.subprocess.run",side_effect=[subprocess.CompletedProcess([],0),
                     subprocess.CompletedProcess([],0,"Signer #1 certificate SHA-256 digest: "+"a"*64)]) as run:
                digest=sign_apk(root/"source.apk",target,root)
            self.assertEqual(digest,"a"*64)
            self.assertNotIn("PRIVATE_TEST",run.call_args_list[0].args[0])
            self.assertEqual(run.call_args_list[0].kwargs["env"]["ALWAYS_DSTU_SIGNING_PASSWORD"],"PRIVATE_TEST")
            target.touch()
            with self.assertRaises(ValueError):
                sign_apk(root/"source.apk",target,root)

    def test_debug_certificate_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with patch("android_signing.signing_environment",return_value=(root/"key.jks","alias",{})), \
                 patch("android_signing.java_home",return_value=root), \
                 patch("android_signing.subprocess.run",side_effect=[subprocess.CompletedProcess([],0),
                     subprocess.CompletedProcess([],0,"Signer #1 certificate DN: CN=Android Debug\nSigner #1 certificate SHA-256 digest: "+"a"*64)]):
                with self.assertRaises(ValueError):
                    sign_apk(root/"source.apk",root/"signed.apk",root)
