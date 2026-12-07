"""Сам сквозной диагностический сценарий проверяется fake-сервером до запуска в Supabase."""

import copy
import importlib.util
import unittest
from datetime import date
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock,patch
from contextlib import redirect_stdout,redirect_stderr
import io

from cloud_api import CloudApiError
from check_cloud_images import photo_roundtrip,cleanup_test_data
from test_cloud_notes import FakeServer
from test_note_images import ImageClient
import check_cloud


class CloudCheckCliTests(unittest.TestCase):
    def client(self):
        client=Mock()
        client.auth_settings.return_value={"external":{"anonymous_users":True}}
        client.rpc.return_value=1
        return client

    def test_default_command_does_not_create_users_or_write_data(self):
        client=self.client()
        with patch("sys.argv",["check_cloud.py"]),patch("check_cloud.CloudConfig.load"), \
             patch("check_cloud.CloudClient",return_value=client),patch("check_cloud.roundtrip") as text_check, \
             patch("check_cloud_images.photo_roundtrip") as image_check,redirect_stdout(io.StringIO()):
            check_cloud.main()
        text_check.assert_not_called()
        image_check.assert_not_called()
        client.sign_in_anonymously.assert_not_called()
        client.rpc.assert_called_once_with("cloud_api_version")

    def test_photo_write_scenario_requires_explicit_flag(self):
        client=self.client()
        with patch("sys.argv",["check_cloud.py","--photos-roundtrip"]),patch("check_cloud.CloudConfig.load"), \
             patch("check_cloud.CloudClient",return_value=client),patch("check_cloud_images.photo_roundtrip") as image_check, \
             redirect_stdout(io.StringIO()):
            check_cloud.main()
        image_check.assert_called_once()
        self.assertIs(image_check.call_args.args[0],client.config)

    def test_two_write_modes_cannot_be_requested_together(self):
        with patch("sys.argv",["check_cloud.py","--roundtrip","--photos-roundtrip"]), \
             patch("check_cloud.CloudClient") as client,redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as caught:
            check_cloud.main()
        self.assertEqual(caught.exception.code,2)
        client.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec("PIL"),"Pillow is required")
class CloudImageCheckTests(unittest.TestCase):
    def setUp(self):
        self.server=FakeServer()
        self.clients=[]
        self.messages=[]
        marker=dict(id=str(uuid4()),owner_profile_id=str(uuid4()),lesson_key="a"*64,group_name="KEEP_UNRELATED",
            lesson_date="2026-12-08",lesson_start="08:30:00",subject="Не трогать",author_name="Другой пользователь",
            body="Чужие данные",revision=1,deleted=False)
        self.marker=copy.deepcopy(marker)
        self.server.notes[marker["id"]]=marker

    def factory(self,_config):
        client=ImageClient(self.server)
        self.clients.append(client)
        return client

    def run_check(self,factory=None):
        return photo_roundtrip(None,client_factory=factory or self.factory,output=self.messages.append,
                               now=lambda:100,day=date(2026,12,8))

    def assert_clean(self):
        self.assertFalse(self.server.objects)
        self.assertEqual(self.server.notes[self.marker["id"]],self.marker)
        for note_id,note in self.server.notes.items():
            if note_id!=self.marker["id"]:
                self.assertTrue(note["deleted"])
                self.assertEqual(note["body"],"")
        self.assertTrue(all(image["deleted"] for image in self.server.images.values()))

    def test_full_check_uses_two_profiles_and_cleans_only_own_test_data(self):
        result=self.run_check()
        self.assertTrue(result["ok"])
        self.assertEqual(result["images"],15)
        self.assertEqual(sum(client.signups for client in self.clients),2)
        self.assertEqual(sum(client.downloads for client in self.clients),15)
        self.assertEqual(len(self.server.images),15)
        self.assert_clean()
        self.assertTrue(any("остаются" in message and "2" in message for message in self.messages))

    def test_old_schema_fails_before_creating_note_or_second_account(self):
        def old(config):
            client=self.factory(config)
            client.limit=3
            return client
        with self.assertRaisesRegex(ValueError,"202612080003"):
            self.run_check(old)
        self.assertEqual(sum(client.signups for client in self.clients),1)
        self.assertEqual(len(self.server.notes),1)
        self.assert_clean()

    def test_lost_upload_reply_still_cleans_reserved_object_and_note(self):
        def lost(config):
            client=self.factory(config)
            if len(self.clients)==1:
                client.lose_storage="upload"
            return client
        with self.assertRaises(CloudApiError):
            self.run_check(lost)
        self.assert_clean()

    def test_corrupt_download_still_cleans_all_uploaded_objects(self):
        def corrupt(config):
            client=self.factory(config)
            if len(self.clients)==2:
                client.corrupt_download=True
            return client
        with self.assertRaises(CloudApiError):
            self.run_check(corrupt)
        self.assert_clean()

    def test_cleanup_refuses_unrelated_group_before_network(self):
        author=SimpleNamespace(profile_id=str(uuid4()))
        with self.assertRaises(ValueError):
            cleanup_test_data(author,None,"ВИС32",None,str(uuid4()),[{}])
