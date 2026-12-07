"""Публичный ключ не заменяет JWT пользователя и не попадает в сообщения."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from uuid import uuid4

from cloud_api import CloudApiError, CloudClient, CloudConfig, _NoRedirect


class CloudApiTests(unittest.TestCase):
    def setUp(self):
        self.config = CloudConfig("https://exampleproject.supabase.co", "sb_publishable_test_value")
        self.opener = MagicMock()
        self.client = CloudClient(self.config, opener=self.opener)
        self.opener.open.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'

    def test_public_key_is_not_sent_as_bearer_token(self):
        self.client.rpc("cloud_api_version")
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Apikey"), self.config.publishable_key)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertNotIn(self.config.publishable_key, repr(self.config))

    def test_user_session_is_required_for_profile_or_notes(self):
        with self.assertRaises(CloudApiError):
            self.client.rpc("cloud_bootstrap_profile", {"p_nickname": "Student"})
        self.opener.open.assert_not_called()
        self.client.rpc("cloud_bootstrap_profile", {"p_nickname": "Student"}, access_token="user-session")
        self.assertEqual(self.opener.open.call_args.args[0].get_header("Authorization"), "Bearer user-session")

    def test_secret_keys_and_insecure_urls_are_rejected(self):
        for url, key in [("http://exampleproject.supabase.co", "sb_publishable_test"),
                         (self.config.url, "sb_secret_test"),
                         ("https://exampleproject.supabase.co@evil.test", "sb_publishable_test"),
                         ("https://exampleproject.supabase.co/path", "sb_publishable_test")]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                CloudConfig(url, key)

    def test_cannot_redirect_credentials_to_another_host(self):
        with self.assertRaises(CloudApiError):
            _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.test")

    def test_raw_http_error_does_not_expose_keys_or_note_text(self):
        raw = json.dumps({"code": "P0001", "message": "private note text", "details": self.config.publishable_key}).encode()
        self.opener.open.side_effect = HTTPError(self.config.url, 403, "Forbidden", {}, io.BytesIO(raw))
        with self.assertRaises(CloudApiError) as caught:
            self.client.rpc("cloud_api_version")
        self.assertNotIn("private note text", str(caught.exception))
        self.assertNotIn(self.config.publishable_key, str(caught.exception))
        self.assertEqual(caught.exception.status, 403)

    def test_bad_json_and_large_responses_are_rejected(self):
        for raw in (b"not json", b"x" * 2_000_001):
            self.opener.open.return_value.__enter__.return_value.read.return_value = raw
            with self.assertRaises(CloudApiError):
                self.client.health()

    def test_environment_overrides_file_without_executing_file_contents(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            # Временный тестовый конфиг, не файл пользователя.
            path.touch()
            with patch.object(Path, "read_text", return_value="SUPABASE_URL=https://fileproject.supabase.co\nSUPABASE_PUBLISHABLE_KEY=sb_publishable_file"), \
                 patch.dict(os.environ, {"SUPABASE_URL": self.config.url, "SUPABASE_PUBLISHABLE_KEY": self.config.publishable_key}):
                self.assertEqual(CloudConfig.load(path), self.config)

    def test_paths_and_rpc_names_are_restricted(self):
        with self.assertRaises(ValueError):
            self.client.rpc("../auth/v1/admin")
        with self.assertRaises(ValueError):
            self.client._request("//evil.test/path")
        self.opener.open.assert_not_called()

    def test_anonymous_signup_and_refresh_use_public_key_not_bearer(self):
        self.client.sign_in_anonymously()
        signup = self.opener.open.call_args.args[0]
        self.assertTrue(signup.full_url.endswith("/auth/v1/signup"))
        self.assertEqual(json.loads(signup.data), {})
        self.assertIsNone(signup.get_header("Authorization"))
        self.client.refresh_session("test-private-refresh")
        refresh = self.opener.open.call_args.args[0]
        self.assertTrue(refresh.full_url.endswith("/auth/v1/token?grant_type=refresh_token"))
        self.assertEqual(json.loads(refresh.data), {"refresh_token": "test-private-refresh"})
        self.assertIsNone(refresh.get_header("Authorization"))

    def test_private_image_requests_use_jwt_jpeg_no_upsert_and_delete_body(self):
        name = "/".join(str(uuid4()) for _ in range(3)) + ".jpg"
        self.client.image_object(name, "private-session", data=b"jpeg-bytes")
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer private-session")
        self.assertEqual(request.get_header("Content-type"), "image/jpeg")
        self.assertEqual(request.get_header("X-upsert"), "false")
        self.assertEqual(request.data, b"jpeg-bytes")
        self.opener.open.return_value.__enter__.return_value.read.return_value = b"jpeg-bytes"
        self.assertEqual(self.client.image_object(name, "private-session"), b"jpeg-bytes")
        self.assertIn("/object/authenticated/alwaysdstu-note-images/", self.opener.open.call_args.args[0].full_url)
        self.opener.open.return_value.__enter__.return_value.read.return_value = b"[]"
        self.client.image_object(name, "private-session", delete=True)
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "DELETE")
        self.assertEqual(json.loads(request.data), {"prefixes": [name]})

    def test_image_bounds_path_and_storage_duplicate_status(self):
        name = "/".join(str(uuid4()) for _ in range(3)) + ".jpg"
        for path, token, data in [("../private.jpg", "session", b"x"), (name, "", b"x"),
                                  (name, "session", b"x" * 1_048_577)]:
            with self.assertRaises(ValueError):
                self.client.image_object(path, token, data=data)
        self.opener.open.assert_not_called()
        self.opener.open.return_value.__enter__.return_value.read.return_value = b"x" * 1_048_577
        with self.assertRaises(CloudApiError):
            self.client.image_object(name, "session")
        self.opener.open.side_effect = HTTPError(self.config.url, 400, "Duplicate", {},
                                                io.BytesIO(b'{"statusCode":"409","error":"Duplicate"}'))
        with self.assertRaises(CloudApiError) as caught:
            self.client.image_object(name, "session", data=b"jpeg")
        self.assertEqual(caught.exception.status, 409)


if __name__ == "__main__":
    unittest.main()
