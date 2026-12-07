"""Фото: реальные JPEG, локальные файлы и имитация Storage без сети/данных пользователя."""

import copy
import hashlib
import importlib.util
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from uuid import uuid4

from cloud_api import CloudApiError
from cloud_notes import CloudNotes
from demo_workspace import create_demo_workspace
from note_images import ImageFiles, NoteImages, prepare_photo, valid_image, MAX_IMAGES
from test_cloud_notes import FakeClient, FakeServer, MemoryStore

PIL_AVAILABLE = importlib.util.find_spec("PIL") is not None


class ImageClient(FakeClient):
    def __init__(self, server):
        super().__init__(server)
        self.supported = True
        self.downloads = 0
        self.lose_storage = None
        self.corrupt_download = False
        self.bad_ack = False
        self.limit=MAX_IMAGES
        if not hasattr(server, "images"):
            server.images, server.objects = {}, {}

    def rpc(self, name, parameters=None, *, access_token=None):
        if name not in {"cloud_image_api_version", "cloud_image_limits", "cloud_begin_image", "cloud_finish_image",
                        "cloud_delete_image", "cloud_list_images"}:
            result = super().rpc(name, parameters, access_token=access_token)
            if name == "cloud_put_note" and result.get("ok") and result["note"]["deleted"]:
                for image in self.server.images.values():
                    if image["note_id"] == result["note"]["id"]:
                        image["deleted"] = True
            return result
        self.check_network()
        if not self.supported:
            raise CloudApiError("Schema not installed", status=404)
        s, p = self.server, parameters or {}
        profile = s.devices[access_token.removeprefix("token:")]
        if name == "cloud_image_api_version":
            return 1
        if name == "cloud_image_limits":
            if self.limit==3:
                raise CloudApiError("Old schema",status=404)
            return {"max_images":self.limit}
        if name == "cloud_list_images":
            result = [image for image in s.images.values() if
                      s.notes[image["note_id"]]["group_name"] == p["p_group_name"] and
                      s.notes[image["note_id"]]["lesson_date"][:7] == p["p_month"][:7] and
                      (image["ready"] or image["deleted"] or image["owner_profile_id"] == profile)]
        elif name == "cloud_begin_image":
            note = s.notes[p["p_note_id"]]
            if note["owner_profile_id"] != profile or note["deleted"]:
                raise CloudApiError("Not owned", status=403)
            if p["p_id"] not in s.images:
                if sum(i["note_id"] == note["id"] and not i["deleted"] for i in s.images.values()) >= self.limit:
                    raise CloudApiError("Image limit")
                s.images[p["p_id"]] = dict(id=p["p_id"], note_id=note["id"], owner_profile_id=profile,
                    object_name=f"{profile}/{note['id']}/{p['p_id']}.jpg", sha256=p["p_sha256"],
                    byte_size=p["p_byte_size"], width=p["p_width"], height=p["p_height"], ready=False, deleted=False)
            result = s.images[p["p_id"]]
        elif name == "cloud_delete_image" and p["p_id"] not in s.images:
            result = dict(ok=False, code="image_not_found")
        else:
            result = s.images[p["p_id"]]
            if result["owner_profile_id"] != profile:
                raise CloudApiError("Not owned", status=403)
            if name == "cloud_delete_image":
                result["deleted"] = True
            else:
                if result["object_name"] not in s.objects or result["deleted"]:
                    raise CloudApiError("Incomplete")
                result["ready"] = True
        if self.lose_reply == name:
            self.lose_reply = None
            raise CloudApiError("Lost acknowledgement")
        result = copy.deepcopy(result)
        if self.bad_ack and name == "cloud_finish_image":
            result["width"] += 1
        return result

    def image_object(self, name, access_token, *, data=None, delete=False):
        self.check_network()
        profile = self.server.devices[access_token.removeprefix("token:")]
        image = next((i for i in self.server.images.values() if i["object_name"] == name), None)
        if image is None:
            raise CloudApiError("No reservation", status=403)
        owner = image["owner_profile_id"] == profile
        if delete:
            if not owner:
                raise CloudApiError("Not owned", status=403)
            self.server.objects.pop(name, None)
            operation = "delete"
        elif data is not None:
            if not owner or image["ready"] or image["deleted"]:
                raise CloudApiError("Not writable", status=403)
            if name in self.server.objects:
                raise CloudApiError("Duplicate", status=409)
            self.server.objects[name] = data
            operation = "upload"
        else:
            if not owner and (not image["ready"] or image["deleted"]):
                raise CloudApiError("Not readable", status=403)
            if name not in self.server.objects:
                raise CloudApiError("No such object",status=404)
            self.downloads += 1
            return b"corrupt" if self.corrupt_download else self.server.objects[name]
        if self.lose_storage == operation:
            self.lose_storage = None
            raise CloudApiError("Storage committed, response lost")
        return {}


@unittest.skipUnless(PIL_AVAILABLE, "Pillow is required for photo tests")
class NoteImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="alwaysdstu-photo-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = FakeServer()
        workspace = create_demo_workspace(date(2026, 12, 7))
        workspace.initialize()
        self.entry = workspace.day_entries()[0]
        self.month = self.entry.lesson_date.replace(day=1)
        self.a = self.device()
        self.sync(self.a)

    def photo(self, size=(2400, 1200), mode="RGB"):
        from PIL import Image
        stream = io.BytesIO()
        image = Image.new(mode, size, (30, 60, 200, 80) if mode == "RGBA" else (30, 60, 200))
        exif = Image.Exif()
        exif[270] = "PRIVATE TEST METADATA"
        image.save(stream, format="PNG", exif=exif)
        return stream.getvalue()

    def device(self, store=None, secrets=None, files=None):
        images = NoteImages(ImageFiles(files or self.root / str(uuid4())))
        service = CloudNotes(ImageClient(self.server), store or MemoryStore(), secrets or MemoryStore(),
                             now=lambda: 100, images=images)
        service.initialize()
        return service

    def sync(self, service):
        return service.synchronize("Студент", "ВИС32", (month for month in [self.month]))

    def save(self, photos=1):
        prepared = prepare_photo(self.photo())
        note_id = self.a.save_note("ВИС32", self.entry, "Фото к занятию", image_additions=[prepared] * photos)
        return note_id, self.a.images.for_note(self.a, note_id)

    def linked(self):
        b = self.device()
        b.redeem_pair_code(self.a.create_pair_code("Студент")["code"], "Телефон")
        self.sync(b)
        return b

    def test_compresses_to_jpeg_removes_metadata_and_preserves_input(self):
        from PIL import Image
        original = self.photo(mode="RGBA")
        before = hashlib.sha256(original).hexdigest()
        photo = prepare_photo(original)
        self.assertEqual(hashlib.sha256(original).hexdigest(), before)
        self.assertEqual((photo["width"], photo["height"]), (1600, 800))
        self.assertLessEqual(photo["byte_size"], 1_000_000)
        with Image.open(io.BytesIO(photo["data"])) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.mode, "RGB")
            self.assertFalse(image.getexif())

    def test_bad_input_and_oversized_input_rejected(self):
        for data in (b"", b"not an image", b"x" * 25_000_001):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                prepare_photo(data)

    def test_offline_restart_and_upload_without_duplicates(self):
        self.a.client.offline = True
        note_id, images = self.save()
        reopened = self.device(self.a.store, self.a.secrets, self.a.images.files.directory)
        self.assertEqual(reopened.images.pending_count(reopened), 1)
        self.assertIsNotNone(reopened.images.files.read(images[0]))
        self.sync(reopened)
        self.sync(reopened)
        self.assertEqual(len(self.server.images), 1)
        self.assertEqual(len(self.server.objects), 1)
        self.assertEqual(reopened.images.pending_count(reopened), 0)
        self.assertTrue(reopened.images.for_note(reopened, note_id)[0]["ready"])

    def test_limit_fifteen_and_remove_before_replacement(self):
        note_id, images = self.save(15)
        self.sync(self.a)
        with self.assertRaises(ValueError):
            self.a.save_note("ВИС32", self.entry, "Шестнадцатое", note_id, image_additions=[prepare_photo(self.photo())])
        self.a.save_note("ВИС32", self.entry, "Замена", note_id,
                         image_additions=[prepare_photo(self.photo())], image_removals=[images[0]["id"]])
        self.sync(self.a)
        self.assertEqual(len(self.server.objects), 15)
        self.assertEqual(len(self.a.images.for_note(self.a, note_id)), 15)

    def test_old_schema_keeps_large_album_pending_without_partial_upload(self):
        self.a.client.limit=3
        note_id,images=self.save(15)
        message=self.sync(self.a)
        self.assertIn("202612080003",message)
        self.assertIn(note_id,self.server.notes)
        self.assertFalse(self.server.images)
        self.assertEqual(self.a.images.pending_count(self.a),15)
        self.a.client.limit=15
        self.sync(self.a)
        self.assertEqual(len(self.server.objects),15)
        self.assertEqual(self.a.images.pending_count(self.a),0)

    def test_thumbnail_is_small_and_reuses_original_offline(self):
        from PIL import Image
        _,images=self.save()
        self.sync(self.a)
        reader=self.device()
        self.sync(reader)
        preview=reader.images.thumbnail(reader,images[0]["id"])
        self.assertEqual(reader.client.downloads,1)
        with Image.open(io.BytesIO(preview)) as picture:
            self.assertLessEqual(max(picture.size),320)
        reader.client.offline=True
        self.assertEqual(reader.images.thumbnail(reader,images[0]["id"]),preview)
        self.assertEqual(reader.client.downloads,1)

    def test_lost_upload_reply_retries_same_uuid(self):
        self.save()
        self.a.client.lose_storage = "upload"
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.assertEqual(self.a.images.pending_count(self.a), 1)
        self.sync(self.a)
        self.assertEqual(len(self.server.images), 1)
        self.assertEqual(len(self.server.objects), 1)
        self.assertEqual(self.a.images.pending_count(self.a), 0)

    def test_lost_reservation_or_finish_reply_is_idempotent(self):
        for operation in ("cloud_begin_image", "cloud_finish_image"):
            with self.subTest(operation=operation):
                note_id, images = self.save()
                self.a.client.lose_reply = operation
                with self.assertRaises(CloudApiError):
                    self.sync(self.a)
                self.sync(self.a)
                self.assertTrue(self.server.images[images[0]["id"]]["ready"])
                self.assertEqual(len(self.a.images.for_note(self.a, note_id)), 1)

    def test_reader_downloads_on_demand_then_can_open_offline(self):
        note_id, images = self.save()
        self.sync(self.a)
        b = self.device()
        self.sync(b)
        self.assertEqual(b.client.downloads, 0)
        data = b.images.download(b, images[0]["id"])
        self.assertEqual(b.client.downloads, 1)
        b.client.offline = True
        self.assertEqual(b.images.download(b, images[0]["id"]), data)
        with self.assertRaises(ValueError):
            b.save_note("ВИС32", self.entry, "Чужая правка", note_id, image_removals=[images[0]["id"]])

    def test_bad_download_not_cached(self):
        _, images = self.save()
        self.sync(self.a)
        b = self.device()
        self.sync(b)
        b.client.corrupt_download = True
        with self.assertRaises(CloudApiError):
            b.images.download(b, images[0]["id"])
        self.assertFalse(b.images.files.path(images[0]["id"]).exists())

    def test_bad_acknowledgement_keeps_queue(self):
        self.save()
        self.a.client.bad_ack = True
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.assertEqual(self.a.images.pending_count(self.a), 1)
        self.a.client.bad_ack = False
        self.sync(self.a)
        self.assertEqual(self.a.images.pending_count(self.a), 0)

    def test_delete_reply_loss_cleanup_and_other_device_tombstone(self):
        note_id, images = self.save()
        self.sync(self.a)
        b = self.device()
        self.sync(b)
        b.images.download(b, images[0]["id"])
        self.a.save_note("ВИС32", self.entry, "Удалить фото", note_id, image_removals=[images[0]["id"]])
        self.a.client.lose_storage = "delete"
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.sync(self.a)
        self.sync(b)
        self.assertFalse(self.server.objects)
        self.assertFalse(b.images.files.path(images[0]["id"]).exists())
        self.assertFalse(b.images.for_note(b, note_id))

    def test_delete_note_also_cleans_images(self):
        note_id, _ = self.save()
        self.sync(self.a)
        self.a.save_note("ВИС32", self.entry, "", note_id, deleted=True)
        self.sync(self.a)
        self.assertFalse(self.server.objects)
        self.assertFalse(self.a.images.for_note(self.a, note_id))

    def test_unsupported_schema_still_syncs_text_and_keeps_photo_queue(self):
        note_id, images = self.save()
        self.a.client.supported = False
        message = self.sync(self.a)
        self.assertIn("схему", message)
        self.assertIn(note_id, self.server.notes)
        self.assertEqual(self.a.pending_count, 0)
        self.assertEqual(self.a.images.pending_count(self.a), 1)
        self.assertIsNotNone(self.a.images.files.read(images[0]))
        with self.assertRaises(ValueError):
            self.a.redeem_pair_code("a" * 32, "Другой")

    def test_conflict_copy_moves_new_photos_to_new_note(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Исходный")
        self.sync(self.a)
        self.sync(b)
        self.a.save_note("ВИС32", self.entry, "Версия ПК", note_id)
        b.save_note("ВИС32", self.entry, "Версия телефона", note_id, image_additions=[prepare_photo(self.photo())])
        old_image = b.images.for_note(b, note_id)[0]
        self.sync(self.a)
        self.sync(b)
        self.assertEqual(b.conflict_count, 1)
        b.resolve(note_id, keep_local_copy=True)
        self.sync(b)
        clone = next(n for n in self.server.notes.values() if n["id"] != note_id)
        self.assertEqual(clone["body"], "Версия телефона")
        new_image = b.images.for_note(b, clone["id"])[0]
        self.assertNotEqual(new_image["id"], old_image["id"])
        self.assertFalse(b.images.for_note(b, note_id))
        self.assertEqual(len(self.server.objects), 1)

    def test_conflict_server_choice_discards_unsent_photo(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Исходный")
        self.sync(self.a)
        self.sync(b)
        self.a.save_note("ВИС32", self.entry, "Версия ПК", note_id)
        b.save_note("ВИС32", self.entry, "Версия телефона", note_id, image_additions=[prepare_photo(self.photo())])
        self.sync(self.a)
        self.sync(b)
        b.resolve(note_id, keep_local_copy=False)
        self.sync(b)
        self.assertEqual(b.images.pending_count(b), 0)
        self.assertFalse(self.server.objects)

    def test_tampered_prepared_photo_and_traversal_rejected(self):
        photo = prepare_photo(self.photo())
        photo["data"] += b"bad"
        before = copy.deepcopy(self.a.state)
        with self.assertRaises(ValueError):
            self.a.save_note("ВИС32", self.entry, "Фото", image_additions=[photo])
        self.assertEqual(self.a.state, before)
        with self.assertRaises(ValueError):
            self.a.images.files.path("../private")
        _, images = self.save()
        images[0]["object_name"] = "../private"
        with self.assertRaises(CloudApiError):
            valid_image(images[0])


if __name__ == "__main__":
    unittest.main()
