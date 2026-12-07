"""Публикация тестируется без реальных credentials, сети, git-записей или релизов."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock,patch

from github_release import GitHub,NoRedirect,VERSION,publish
from prepare_release import sha256


class GitHubReleaseTests(unittest.TestCase):
    def test_credentials_cannot_be_sent_to_other_hosts_repositories_or_ports(self):
        api=GitHub.__new__(GitHub)
        api.token="SYNTHETIC_TOKEN"
        api.opener=Mock()
        for url in ("http://api.github.com/repos/hoilij0/AlwaysDSTU/releases",
                    "https://evil.example/repos/hoilij0/AlwaysDSTU/releases",
                    "https://api.github.com/repos/other/repo/releases",
                    "https://api.github.com:444/repos/hoilij0/AlwaysDSTU/releases",
                    "https://user@api.github.com/repos/hoilij0/AlwaysDSTU/releases"):
            with self.assertRaises(ValueError):
                api.call(url)
        api.opener.open.assert_not_called()
        self.assertIsNone(NoRedirect().redirect_request(None,None,None,None,None,None))

    def fixture(self,root):
        directory=root/"release"
        directory.mkdir()
        apk=f"AlwaysDSTU-{VERSION}-android-universal.apk"
        exe=f"AlwaysDSTU-{VERSION}-windows-x64.exe"
        (directory/apk).write_bytes(b"synthetic-apk")
        (directory/exe).write_bytes(b"synthetic-exe")
        (directory/"release-manifest.json").write_text(json.dumps({"version":VERSION,"prerelease":True}))
        (directory/"START-HERE.txt").write_text("test")
        (directory/"SHA256SUMS.txt").write_text("".join(sha256(directory/n)+"  "+n+"\n" for n in (apk,exe)))
        notes=root/"notes.md"
        notes.write_text("test beta")
        return directory,notes

    def test_draft_is_published_only_after_all_five_uploads_are_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory,notes=self.fixture(Path(temporary))
            api=Mock()
            def call(path,**kwargs):
                if path.startswith("/releases?"): return []
                if kwargs.get("file"):
                    file=kwargs["file"]
                    return {"size":file.stat().st_size,"digest":"sha256:"+sha256(file)}
                if kwargs.get("method")=="POST":
                    return {"id":99,"upload_url":"https://uploads.github.com/repos/hoilij0/AlwaysDSTU/releases/99/assets{?name}"}
                return {"html_url":"https://github.com/hoilij0/AlwaysDSTU/releases/tag/v"+VERSION}
            api.call.side_effect=call
            with patch("github_release.subprocess.check_output",side_effect=["","a"*40]),redirect_stdout(io.StringIO()):
                publish(api,directory,notes)
            self.assertEqual(len([c for c in api.call.call_args_list if c.kwargs.get("file")]),5)
            self.assertTrue(api.call.call_args.kwargs["payload"]["prerelease"])
            self.assertFalse(api.call.call_args.kwargs["payload"]["draft"])

    def test_corrupt_upload_leaves_draft_unpublished(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory,notes=self.fixture(Path(temporary))
            api=Mock()
            api.call.side_effect=[[],{"id":99,"upload_url":"https://uploads.github.com/repos/hoilij0/AlwaysDSTU/releases/99/assets{?name}"},
                                  {"size":0,"digest":"bad"}]
            with patch("github_release.subprocess.check_output",side_effect=["","a"*40]),redirect_stdout(io.StringIO()):
                with self.assertRaises(ValueError):
                    publish(api,directory,notes)
            self.assertFalse(any(c.kwargs.get("method")=="PATCH" for c in api.call.call_args_list))

    def test_dirty_worktree_or_extra_file_cannot_be_published(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory,notes=self.fixture(Path(temporary))
            api=Mock()
            with patch("github_release.subprocess.check_output",return_value=" M source.py"):
                with self.assertRaises(ValueError): publish(api,directory,notes)
            (directory/"private.session").touch()
            with patch("github_release.subprocess.check_output",side_effect=["","a"*40]):
                with self.assertRaises(ValueError): publish(api,directory,notes)
            api.call.assert_not_called()
