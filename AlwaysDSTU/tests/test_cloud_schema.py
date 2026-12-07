"""Проверки настоящего PostgreSQL без доступа к Supabase.

Создаются собственная временная БД и две одноразовые роли с уникальным префиксом.
auth.uid() заменён тестовой функцией; проверка JWT шлюзом Supabase здесь не имитируется.
Нужны права CREATE DATABASE/ROLE и ALWAYS_DSTU_TEST_CLOUD_DB=1.
"""

import os
import re
import unittest
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from database import PostgresRepository, connection_params, _prepare_libpq_dll_search


@unittest.skipUnless(os.environ.get("ALWAYS_DSTU_TEST_CLOUD_DB") == "1", "Cloud PostgreSQL tests disabled")
class CloudSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _prepare_libpq_dll_search()
        from psycopg import sql, connect
        cls.admin = PostgresRepository()
        suffix = uuid4().hex
        cls.db_name = "alwaysdstu_cloud_test_" + suffix
        cls.anon_role, cls.auth_role = "dstu_anon_" + suffix, "dstu_auth_" + suffix

        def drop_role(role):
            if not re.fullmatch(r"dstu_(anon|auth)_[a-f0-9]{32}", role):
                raise AssertionError("Unexpected test role")
            with cls.admin._connect() as connection:
                connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

        for role in (cls.anon_role, cls.auth_role):
            with cls.admin._connect() as connection:
                connection.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
            cls.addClassCleanup(drop_role, role)
        with cls.admin._connect() as connection:
            connection.autocommit = True
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cls.db_name)))

        def drop_database():
            if not re.fullmatch(r"alwaysdstu_cloud_test_[a-f0-9]{32}", cls.db_name):
                raise AssertionError("Unexpected test database")
            with cls.admin._connect() as connection:
                connection.autocommit = True
                connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(cls.db_name)))
        cls.addClassCleanup(drop_database)
        cls.connection = connect(**connection_params(database=cls.db_name), autocommit=True)
        cls.addClassCleanup(cls.connection.close)
        cls.connection.execute("CREATE SCHEMA auth; CREATE TABLE auth.users(id uuid PRIMARY KEY)")
        cls.connection.execute("CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$ "
                               "SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$")
        cls.connection.execute(sql.SQL("GRANT USAGE ON SCHEMA auth TO {}").format(sql.Identifier(cls.auth_role)))
        cls.migration = (Path(__file__).resolve().parents[2] / "supabase/migrations/202612070001_cloud_notes.sql").read_text(encoding="utf-8")
        source = re.sub(r"\banon\b", cls.anon_role, cls.migration)
        source = re.sub(r"\bauthenticated\b", cls.auth_role, source)
        cls.connection.execute(source)
        cls.test_migration = source

    def setUp(self):
        self.assertEqual(self.connection.execute("SELECT current_database()").fetchone()[0], self.db_name)
        self.connection.execute("TRUNCATE public.alwaysdstu_notes, alwaysdstu_private.note_operations, "
            "alwaysdstu_private.pair_codes, alwaysdstu_private.pair_attempts, alwaysdstu_private.devices, "
            "alwaysdstu_private.profiles, auth.users CASCADE")
        self.a, self.b, self.c = uuid4(), uuid4(), uuid4()
        for user in (self.a, self.b, self.c):
            self.connection.execute("INSERT INTO auth.users(id) VALUES (%s)", (user,))
        self.profile_a = self.bootstrap(self.a, "Автор")
        self.profile_b = self.bootstrap(self.b, "Другой")
        self.bootstrap(self.c, "Третий")

    @contextmanager
    def as_user(self, user=None, *, anon=False):
        from psycopg import sql
        with self.connection.transaction():
            self.connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.anon_role if anon else self.auth_role)))
            self.connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(user) if user else "",))
            yield self.connection

    def bootstrap(self, user, nickname):
        with self.as_user(user) as connection:
            return connection.execute("SELECT public.cloud_bootstrap_profile(%s)", (nickname,)).fetchone()[0]

    def put(self, user, *, note_id=None, operation_id=None, revision=0, body="Заметка", deleted=False):
        with self.as_user(user) as connection:
            return connection.execute("SELECT public.cloud_put_note(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (operation_id or uuid4(), note_id or uuid4(), revision, "a" * 64, "ВИС32",
                 "2026-12-07", "08:30", "Тестовая пара", body, deleted)).fetchone()[0]

    def pair_code(self, user):
        with self.as_user(user) as connection:
            return connection.execute("SELECT public.cloud_create_pair_code()").fetchone()[0]["code"]

    def redeem(self, user, code):
        with self.as_user(user) as connection:
            return connection.execute("SELECT public.cloud_redeem_pair_code(%s)", (code,)).fetchone()[0]

    def test_client_outbox_restart_pairing_and_conflict_with_actual_sql(self):
        from datetime import date
        from cloud_notes import CloudNotes
        from test_cloud_notes import MemoryStore
        from demo_workspace import create_demo_workspace
        case = self

        class SqlClient:
            def __init__(self, user):
                self.user = user
                self.lose_reply = False

            def sign_in_anonymously(self):
                return dict(user={"id": str(self.user)}, access_token="test-jwt", refresh_token="test-refresh", expires_at=10000)

            def rpc(self, name, parameters=None, **_kwargs):
                from psycopg import sql
                parameters = parameters or {}
                # Сигнатуры именованы, как в реальном HTTP API; параметры не склеиваются с SQL.
                arguments = sql.SQL(", ").join(sql.SQL("{} => %s").format(sql.Identifier(key)) for key in parameters)
                with case.as_user(self.user) as connection:
                    result = connection.execute(sql.SQL("SELECT public.{}({})").format(sql.Identifier(name), arguments),
                                                tuple(parameters.values())).fetchone()[0]
                if self.lose_reply and name == "cloud_put_note":
                    from cloud_api import CloudApiError
                    self.lose_reply = False
                    raise CloudApiError("Тест: потеря подтверждения после COMMIT")
                return result

        def device(user, store=None, secrets=None):
            service = CloudNotes(SqlClient(user), store or MemoryStore(), secrets or MemoryStore(), now=lambda: 100)
            service.initialize()
            return service

        day = date(2026, 12, 7)
        workspace = create_demo_workspace(day)
        workspace.initialize()
        entry = workspace.day_entries()[0]
        sync = lambda device: device.synchronize("Тест", "ВИС32", [day.replace(day=1)])
        a = device(self.a)
        sync(a)
        b = device(self.b)
        b.redeem_pair_code(a.create_pair_code("Тест")["code"], "Тест")
        sync(b)
        note_id = a.save_note("ВИС32", entry, "Первая версия")
        a.client.lose_reply = True
        from cloud_api import CloudApiError
        with self.assertRaises(CloudApiError):
            sync(a)
        a = device(self.a, a.store, a.secrets)
        sync(a)
        sync(b)
        self.assertEqual(len(b.notes_for("ВИС32", entry)), 1)
        self.assertEqual(a.pending_count, 0)
        a.save_note("ВИС32", entry, "Версия ПК", note_id)
        b.save_note("ВИС32", entry, "Версия второго устройства", note_id)
        sync(a)
        sync(b)
        self.assertEqual(b.conflict_count, 1)
        b.resolve(note_id, keep_local_copy=True)
        sync(b)
        sync(a)
        self.assertEqual({note["body"] for note in a.notes_for("ВИС32", entry)},
                         {"Версия ПК", "Версия второго устройства"})

    def test_owner_can_edit_other_user_can_read_but_not_edit(self):
        created = self.put(self.a)
        note = created["note"]
        with self.as_user(self.b) as connection:
            rows = connection.execute("SELECT public.cloud_list_notes('ВИС32','2026-12-01')").fetchone()[0]
        self.assertEqual(rows[0]["body"], "Заметка")
        self.assertEqual(self.put(self.b, note_id=note["id"], revision=1)["code"], "forbidden")
        changed = self.put(self.a, note_id=note["id"], revision=1, body="Исправлено")
        self.assertEqual(changed["note"]["revision"], 2)

    def test_retries_are_idempotent_and_request_id_cannot_be_reused(self):
        import psycopg
        note_id, operation_id = uuid4(), uuid4()
        first = self.put(self.a, note_id=note_id, operation_id=operation_id)
        self.assertEqual(self.put(self.a, note_id=note_id, operation_id=operation_id), first)
        with self.assertRaises(psycopg.Error):
            self.put(self.a, note_id=note_id, operation_id=operation_id, body="Подмена")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM public.alwaysdstu_notes").fetchone()[0], 1)

    def test_conflict_does_not_silently_overwrite(self):
        note = self.put(self.a)["note"]
        self.put(self.a, note_id=note["id"], revision=1, body="Первое устройство")
        result = self.put(self.a, note_id=note["id"], revision=1, body="Второе устройство")
        self.assertEqual(result["code"], "conflict")
        self.assertEqual(result["note"]["body"], "Первое устройство")

    def test_delete_is_a_tombstone_and_cannot_be_resurrected(self):
        note = self.put(self.a)["note"]
        deleted = self.put(self.a, note_id=note["id"], revision=1, body="", deleted=True)["note"]
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["body"], "")
        self.assertEqual(self.put(self.a, note_id=note["id"], revision=2)["code"], "deleted")

    def test_pairing_grants_author_access_and_is_one_time(self):
        note = self.put(self.a)["note"]
        code = self.pair_code(self.a)
        result = self.redeem(self.b, code)
        self.assertTrue(result["ok"])
        self.assertEqual(result["profile_id"], self.profile_a["profile_id"])
        self.assertTrue(self.redeem(self.b, code)["ok"])
        self.assertEqual(self.redeem(self.c, code)["code"], "invalid_pair_code")
        self.assertTrue(self.put(self.b, note_id=note["id"], revision=1, body="С телефона")["ok"])
        self.assertEqual(self.bootstrap(self.b, "Старый локальный ник")["nickname"], "Автор")
        stored = self.connection.execute("SELECT token_hash FROM alwaysdstu_private.pair_codes").fetchone()[0]
        self.assertNotEqual(stored, code)

    def test_expired_code_and_pairing_existing_notes_are_rejected(self):
        code = self.pair_code(self.a)
        self.put(self.b)
        self.assertEqual(self.redeem(self.b, code)["code"], "device_profile_not_empty")
        self.connection.execute("UPDATE alwaysdstu_private.pair_codes SET expires_at = now() - interval '1 second'")
        self.assertEqual(self.redeem(self.c, code)["code"], "invalid_pair_code")

    def test_invalid_pair_attempt_limit_is_not_rolled_back(self):
        for _ in range(10):
            self.assertEqual(self.redeem(self.b, "bad-code")["code"], "invalid_pair_code")
        self.assertEqual(self.redeem(self.b, "bad-code")["code"], "pair_rate_limit")

    def test_direct_writes_private_tables_and_anonymous_access_denied(self):
        import psycopg
        self.put(self.a)
        for query in ("DELETE FROM public.alwaysdstu_notes", "UPDATE public.alwaysdstu_notes SET body='Подмена'",
                      "SELECT * FROM alwaysdstu_private.profiles", "SELECT alwaysdstu_private.profile_for(null)"):
            with self.subTest(query=query), self.assertRaises(psycopg.Error), self.as_user(self.a) as connection:
                connection.execute(query)
        with self.assertRaises(psycopg.Error), self.as_user(anon=True) as connection:
            connection.execute("SELECT * FROM public.alwaysdstu_notes")
        with self.assertRaises(psycopg.Error), self.as_user(anon=True) as connection:
            connection.execute("SELECT public.cloud_bootstrap_profile('Подмена')")
        with self.as_user(anon=True) as connection:
            self.assertEqual(connection.execute("SELECT public.cloud_api_version()").fetchone()[0], 1)
        with self.assertRaises(psycopg.Error), self.as_user() as connection:
            connection.execute("SELECT public.cloud_list_notes('ВИС32','2026-12-01')")

    def test_repeat_migration_preserves_notes(self):
        note = self.put(self.a)["note"]
        self.connection.execute(self.test_migration)
        row = self.connection.execute("SELECT id FROM public.alwaysdstu_notes").fetchone()[0]
        self.assertEqual(str(row), note["id"])

    def test_same_nickname_never_gives_author_permissions(self):
        note = self.put(self.a)["note"]
        with self.as_user(self.b) as connection:
            connection.execute("SELECT public.cloud_set_nickname('Автор')")
        self.assertEqual(self.put(self.b, note_id=note["id"], revision=1)["code"], "forbidden")

    def test_concurrent_devices_cannot_silently_overwrite_each_other(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from psycopg import connect, sql
        note = self.put(self.a)["note"]
        self.assertTrue(self.redeem(self.b, self.pair_code(self.a))["ok"])
        barrier = Barrier(2)

        def edit(user):
            with connect(**connection_params(database=self.db_name), autocommit=True) as connection:
                with connection.transaction():
                    connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.auth_role)))
                    connection.execute("SELECT set_config('request.jwt.claim.sub',%s,true)", (str(user),))
                    barrier.wait(timeout=5)
                    return connection.execute("SELECT public.cloud_put_note(%s,%s,1,%s,'ВИС32','2026-12-07','08:30',%s,%s,false)",
                        (uuid4(), note["id"], "a" * 64, "Тестовая пара", "Правка " + str(user))).fetchone()[0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(edit, (self.a, self.b)))
        self.assertEqual(sum(bool(result.get("ok")) for result in results), 1)
        self.assertEqual(sum(result.get("code") == "conflict" for result in results), 1)
        self.assertEqual(self.connection.execute("SELECT revision FROM public.alwaysdstu_notes").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
