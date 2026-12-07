"""Политики фото в одноразовой PostgreSQL; Storage HTTP/файлы здесь не эмулируются."""

import json
import re
from pathlib import Path
from uuid import uuid4

import test_cloud_schema as base


class ImageSchemaTests(base.CloudSchemaTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from psycopg import sql
        cls.connection.execute("""
            CREATE SCHEMA storage;
            CREATE TABLE storage.buckets(id text PRIMARY KEY, public boolean, file_size_limit bigint, allowed_mime_types text[]);
            CREATE TABLE storage.objects(id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
                bucket_id text, name text, metadata jsonb, UNIQUE(bucket_id,name));
            ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
            INSERT INTO storage.buckets VALUES ('alwaysdstu-note-images',false,1048576,ARRAY['image/jpeg']);
        """)
        cls.connection.execute(sql.SQL("GRANT USAGE ON SCHEMA storage TO {};").format(sql.Identifier(cls.auth_role)))
        cls.connection.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON storage.objects TO {};").format(sql.Identifier(cls.auth_role)))
        source = (Path(__file__).resolve().parents[2] / "supabase/migrations/202612070002_note_images.sql").read_text(encoding="utf-8")
        source = re.sub(r"\banon\b", cls.anon_role, source)
        cls.image_migration = re.sub(r"\bauthenticated\b", cls.auth_role, source)
        cls.connection.execute(cls.image_migration)
        source=(Path(__file__).resolve().parents[2]/"supabase/migrations/202612080003_image_limit.sql").read_text(encoding="utf-8")
        source=re.sub(r"\banon\b",cls.anon_role,source)
        cls.limit_migration=re.sub(r"\bauthenticated\b",cls.auth_role,source)
        cls.connection.execute(cls.limit_migration)

    def setUp(self):
        self.connection.execute("TRUNCATE storage.objects")
        super().setUp()

    def begin_image(self, user, note_id, image_id=None):
        with self.as_user(user) as connection:
            return connection.execute("SELECT public.cloud_begin_image(%s,%s,%s,%s,%s,%s)",
                (image_id or uuid4(), note_id, "b" * 64, 1234, 800, 600)).fetchone()[0]

    def image_rpc(self, user, name, image_id):
        from psycopg import sql
        with self.as_user(user) as connection:
            return connection.execute(sql.SQL("SELECT public.{}(%s)").format(sql.Identifier(name)), (image_id,)).fetchone()[0]

    def insert_object(self, user, image, *, size=1234, mime="image/jpeg", bucket="alwaysdstu-note-images"):
        with self.as_user(user) as connection:
            connection.execute("INSERT INTO storage.objects(bucket_id,name,metadata) VALUES (%s,%s,%s::jsonb)",
                (bucket, image["object_name"], json.dumps(dict(size=size, mimetype=mime))))

    def test_image_private_reservation_then_shared_read_only_after_finish(self):
        from psycopg.errors import InsufficientPrivilege, RaiseException
        note = self.put(self.a)["note"]
        image = self.begin_image(self.a, note["id"])
        with self.assertRaises(RaiseException):
            self.begin_image(self.b, note["id"])
        with self.assertRaises(InsufficientPrivilege):
            self.insert_object(self.b, image)
        with self.assertRaises(RaiseException):
            self.image_rpc(self.a, "cloud_finish_image", image["id"])
        self.insert_object(self.a, image)
        with self.as_user(self.b) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM storage.objects").fetchone()[0], 0)
        self.image_rpc(self.a, "cloud_finish_image", image["id"])
        with self.as_user(self.b) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM storage.objects").fetchone()[0], 1)
            self.assertEqual(connection.execute("UPDATE storage.objects SET metadata='{}' RETURNING id").fetchall(), [])
            self.assertEqual(connection.execute("DELETE FROM storage.objects RETURNING id").fetchall(), [])
        with self.assertRaises(RaiseException):
            self.image_rpc(self.b, "cloud_delete_image", image["id"])
        with self.assertRaises(InsufficientPrivilege):
            with self.as_user(self.b) as connection:
                connection.execute("UPDATE public.alwaysdstu_note_images SET ready=true")

    def test_image_limit_retries_immutable_ids_and_replacement(self):
        from psycopg.errors import RaiseException
        note = self.put(self.a)["note"]
        images = [self.begin_image(self.a, note["id"]) for _ in range(15)]
        self.assertEqual(self.begin_image(self.a, note["id"], images[0]["id"]), images[0])
        with self.assertRaises(RaiseException):
            self.begin_image(self.a, note["id"])
        other = self.put(self.a)["note"]
        with self.assertRaises(RaiseException):
            self.begin_image(self.a, other["id"], images[0]["id"])
        self.image_rpc(self.a, "cloud_delete_image", images[0]["id"])
        self.begin_image(self.a, note["id"])

    def test_image_wrong_storage_metadata_cannot_be_published(self):
        from psycopg.errors import RaiseException
        image = self.begin_image(self.a, self.put(self.a)["note"]["id"])
        self.insert_object(self.a, image, size=1, mime="text/plain")
        with self.assertRaises(RaiseException):
            self.image_rpc(self.a, "cloud_finish_image", image["id"])

    def test_image_pairing_owns_photos_and_parent_deletion_revokes_reader(self):
        note = self.put(self.a)["note"]
        image = self.begin_image(self.a, note["id"])
        self.insert_object(self.a, image)
        self.image_rpc(self.a, "cloud_finish_image", image["id"])
        self.assertTrue(self.redeem(self.c, self.pair_code(self.a))["ok"])
        self.put(self.a, note_id=note["id"], revision=1, deleted=True, body="")
        with self.as_user(self.b) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM storage.objects").fetchone()[0], 0)
            images = connection.execute("SELECT public.cloud_list_images('ВИС32','2026-12-01')").fetchone()[0]
            self.assertTrue(images[0]["deleted"])
        with self.as_user(self.c) as connection:
            self.assertEqual(connection.execute("DELETE FROM storage.objects RETURNING name").fetchall(), [(image["object_name"],)])

    def test_image_anonymous_and_unreserved_paths_denied(self):
        from psycopg.errors import InsufficientPrivilege
        with self.as_user(anon=True) as connection:
            self.assertEqual(connection.execute("SELECT public.cloud_image_api_version()").fetchone()[0], 1)
        with self.assertRaises(InsufficientPrivilege):
            with self.as_user(anon=True) as connection:
                connection.execute("SELECT public.cloud_list_images('ВИС32','2026-12-01')")
        with self.assertRaises(InsufficientPrivilege):
            self.insert_object(self.a, {"object_name": "unreserved.jpg"})
        image = self.begin_image(self.a, self.put(self.a)["note"]["id"])
        with self.assertRaises(InsufficientPrivilege):
            self.insert_object(self.a, image, bucket="unrelated-bucket")

    def test_image_migration_repeat_preserves_existing_images(self):
        image = self.begin_image(self.a, self.put(self.a)["note"]["id"])
        self.connection.execute(self.image_migration)
        self.connection.execute(self.limit_migration)
        self.connection.execute(self.limit_migration)
        self.assertEqual(self.connection.execute("SELECT id::text FROM public.alwaysdstu_note_images").fetchone()[0], image["id"])

    def test_image_limit_upgrade_keeps_old_photos_and_auth_restrictions(self):
        from psycopg.errors import InsufficientPrivilege
        self.connection.execute(self.image_migration)
        note=self.put(self.a)["note"]
        images=[self.begin_image(self.a,note["id"]) for _ in range(3)]
        self.connection.execute(self.limit_migration)
        self.assertEqual(self.begin_image(self.a,note["id"],images[0]["id"]),images[0])
        for _ in range(12):
            self.begin_image(self.a,note["id"])
        with self.as_user(self.a) as connection:
            self.assertEqual(connection.execute("SELECT public.cloud_image_limits()").fetchone()[0],{"max_images":15})
        with self.assertRaises(InsufficientPrivilege):
            with self.as_user(anon=True) as connection:
                connection.execute("SELECT public.cloud_image_limits()")

    def test_image_concurrent_linked_devices_cannot_exceed_fifteen(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from psycopg import connect,sql
        from psycopg.errors import RaiseException
        from database import connection_params
        note=self.put(self.a)["note"]
        for _ in range(14):
            self.begin_image(self.a,note["id"])
        self.assertTrue(self.redeem(self.b,self.pair_code(self.a))["ok"])
        ready=Barrier(2)

        def reserve(user):
            try:
                with connect(**connection_params(database=self.db_name)) as connection:
                    connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.auth_role)))
                    connection.execute("SELECT set_config('request.jwt.claim.sub',%s,true)",(str(user),))
                    ready.wait(timeout=10)
                    connection.execute("SELECT public.cloud_begin_image(%s,%s,%s,1234,800,600)",
                                       (uuid4(),note["id"],"b"*64)).fetchone()
                return True
            except RaiseException as exc:
                if "image_limit_reached" not in str(exc):
                    raise
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(reserve,(self.a,self.b))),1)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM public.alwaysdstu_note_images WHERE not deleted").fetchone()[0],15)

    def test_image_bucket_guard_refuses_public_storage(self):
        from psycopg.errors import RaiseException
        self.connection.execute("UPDATE storage.buckets SET public=true")
        try:
            with self.assertRaises(RaiseException):
                self.connection.execute(self.image_migration)
        finally:
            self.connection.execute("ROLLBACK")
            self.connection.execute("UPDATE storage.buckets SET public=false")
