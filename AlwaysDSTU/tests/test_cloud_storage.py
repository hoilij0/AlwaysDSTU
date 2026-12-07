"""Изолированное локальное хранилище PostgreSQL, не пользовательский профиль."""

import os
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from cloud_storage import PostgresCloudStore
from database import PostgresRepository


@unittest.skipUnless(os.environ.get("ALWAYS_DSTU_TEST_DB") == "1", "PostgreSQL test disabled")
class CloudStorageTests(unittest.TestCase):
    def test_queue_restart_and_two_instances_cannot_overwrite_each_other(self):
        repo = PostgresRepository()
        schema = "dstu_cloud_cache_test_" + uuid4().hex
        with repo._connect() as connection:
            from psycopg import sql
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def cleanup():
            if not re.fullmatch("dstu_cloud_cache_test_[0-9a-f]{32}", schema):
                raise AssertionError("Unexpected test schema")
            with repo._connect() as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.addCleanup(cleanup)
        options = os.environ.get("PGOPTIONS", "") + f" -c search_path={schema}"
        with patch.dict(os.environ, {"PGOPTIONS": options.strip()}):
            first = PostgresCloudStore("https://test.supabase.co")
            second = PostgresCloudStore("https://test.supabase.co")
            self.assertIsNone(first.load())
            self.assertIsNone(second.load())
            payload = {"notes": {"example": "Заметка"}, "outbox": [{"operation_id": str(uuid4())}]}
            first.save(payload)
            with self.assertRaises(ValueError):
                second.save({"notes": {}, "outbox": []})
            self.assertEqual(second.load(), payload)
            second.save(dict(payload, nickname="Обновлено"))
            with self.assertRaises(ValueError):
                first.save(payload)
            reopened = PostgresCloudStore("https://test.supabase.co")
            self.assertEqual(reopened.load()["outbox"], payload["outbox"])
