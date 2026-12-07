"""Перенос проверяется только на собственной временной схеме PostgreSQL."""

import copy
import os
import re
import tempfile
import unittest
from datetime import date, time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from database import PostgresRepository
from cloud_notes import CloudNotes
from cloud_storage import PostgresCloudStore
from file_repository import AtomicDocument, FileRepository, FileCloudStore, FileTeacherRepository
from migrate_cache import migrate
from schedule_api import Lesson, Teacher, TeacherLesson
from teacher_repository import TeacherRepository
from test_cloud_notes import FakeClient, FakeServer, MemoryStore


@unittest.skipUnless(os.environ.get("ALWAYS_DSTU_TEST_DB") == "1", "PostgreSQL test disabled")
class CacheMigrationTests(unittest.TestCase):
    def test_readonly_export_preserves_notes_settings_teachers_and_exact_outbox(self):
        repo = PostgresRepository()
        schema = "dstu_file_export_test_" + uuid4().hex
        with repo._connect() as connection:
            from psycopg import sql
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        def cleanup():
            if not re.fullmatch("dstu_file_export_test_[0-9a-f]{32}", schema):
                raise AssertionError("Unexpected test schema")
            with repo._connect() as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.addCleanup(cleanup)
        options = os.environ.get("PGOPTIONS", "") + f" -c search_path={schema}"
        with patch.dict(os.environ, {"PGOPTIONS": options.strip()}), tempfile.TemporaryDirectory() as temporary:
            repo.initialize_schema()
            repo.save_profile_settings("Тестовый ник", "ВИС32", "dark")
            repo.save_mobile_preview(True)
            old = Lesson(date(2026, 11, 30), time(8, 30), time(10, 5), "Старый месяц")
            repo.save_schedule("ВИС32", [old])
            repo.save_note(repo.current_schedule("ВИС32")[0].lesson_id, "Старая локальная заметка", "Автор")
            lesson = Lesson(date(2026, 12, 7), time(8, 30), time(10, 5), "Текущий месяц")
            repo.save_schedule("ВИС32", [lesson], full_response=[old, lesson])
            repo.save_note(repo.current_schedule("ВИС32")[0].lesson_id, "Текущая локальная заметка", "Автор")
            teachers = TeacherRepository()
            teacher = Teacher(1, "Преподаватель")
            teachers.save_teachers([teacher])
            teachers.save_month(teacher, "2026-12", [TeacherLesson(lesson.lesson_date, lesson.start_time, lesson.end_time,
                lesson.subject, group_name="ВИС32")])
            url, secrets, server = "https://test.supabase.co", MemoryStore(), FakeServer()
            cloud = CloudNotes(FakeClient(server), PostgresCloudStore(url, repo), secrets, now=lambda: 100)
            cloud.initialize()
            cloud.synchronize("Тестовый ник", "ВИС32", [date(2026, 12, 1)])
            cloud.save_note("ВИС32", repo.current_schedule("ВИС32")[0], "Неотправленная правка")
            before_cloud = copy.deepcopy(cloud.state)
            before_entries, before_archived = repo.current_schedule("ВИС32"), repo.detached_notes("ВИС32")
            document = AtomicDocument(Path(temporary) / "app-state.json")
            migrated = migrate(repo, document)
            files = FileRepository(document)
            self.assertEqual(files.local_nickname(), repo.local_nickname())
            self.assertEqual(files.ui_theme(), "dark")
            self.assertTrue(files.mobile_preview())
            self.assertEqual(files.current_schedule("ВИС32")[0].note_text, "Текущая локальная заметка")
            self.assertEqual(files.detached_notes("ВИС32")[0].note_text, "Старая локальная заметка")
            self.assertEqual(files.boundary_schedule("ВИС32")[0][0].lesson_date, old.lesson_date)
            self.assertEqual(FileTeacherRepository(document).cached_teachers(), [teacher])
            self.assertEqual(len(FileTeacherRepository(document).cached_month(1, "2026-12").lessons), 1)
            self.assertEqual(migrated["cloud"][url], before_cloud)
            self.assertEqual(repo.current_schedule("ВИС32"), before_entries)
            self.assertEqual(repo.detached_notes("ВИС32"), before_archived)
            # Вторая миграция не перезаписывает целевой кэш.
            before_file = document.path.read_bytes()
            with self.assertRaises(ValueError):
                migrate(repo, document)
            self.assertEqual(document.path.read_bytes(), before_file)
            # Очередь после переноса продолжает ту же операцию, не создавая другую личность.
            reopened = CloudNotes(FakeClient(server), FileCloudStore(url, document), secrets, now=lambda: 100)
            reopened.initialize()
            reopened.synchronize("Тестовый ник", "ВИС32", [date(2026, 12, 1)])
            self.assertEqual(reopened.pending_count, 0)
            self.assertEqual(reopened.profile_id, before_cloud["profile_id"])
            self.assertEqual(len(server.notes), 1)
            self.assertEqual(reopened.client.signups, 0)
