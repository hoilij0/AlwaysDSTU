"""Файловый кэш: перезапуск, атомарность, блокировки, архив и облачная очередь."""

import copy
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, time
from pathlib import Path
from unittest.mock import patch

from cloud_notes import CloudNotes
from database import DatabaseUnavailable, SuspiciousScheduleUpdate
from file_repository import AtomicDocument, FileRepository, FileCloudStore, FileTeacherRepository
from schedule_api import Lesson, Teacher, TeacherLesson
from schedule_workspace import ScheduleWorkspace
from teacher_workspace import TeacherWorkspace
from test_cloud_notes import FakeClient, FakeServer, MemoryStore


class FileRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "app-state.json"
        self.document = AtomicDocument(self.path)
        self.repo = FileRepository(self.document)
        self.day = date(2026, 12, 7)
        self.lesson = Lesson(self.day, time(8, 30), time(10, 5), "Тестовая пара", "Иванов И.И.", "1-1")
        self.repo.initialize_schema()

    def test_workspace_profile_schedule_note_restart_without_pg_driver(self):
        with patch("database.PostgresRepository._connect", side_effect=AssertionError("PostgreSQL не используется")):
            self.repo.save_schedule("ВИС32", [self.lesson], full_response=[self.lesson])
            workspace = ScheduleWorkspace(self.repo, today=self.day)
            workspace.initialize()
            workspace.save_profile("Мой ник", "ВИС32", "dark")
            workspace.save_mobile_preview(True)
            workspace.save_note(workspace.day_entries()[0], "Локальная заметка")
            reopened = ScheduleWorkspace(FileRepository(AtomicDocument(self.path)), today=self.day)
            reopened.initialize()
            self.assertEqual(reopened.nickname, "Мой ник")
            self.assertEqual(reopened.theme, "dark")
            self.assertTrue(reopened.mobile_preview)
            self.assertEqual(reopened.day_entries()[0].note_text, "Локальная заметка")
            reopened.delete_note(reopened.day_entries()[0])
            self.assertEqual(reopened.day_entries()[0].note_text, "")

    def test_unchanged_response_does_not_create_new_version(self):
        first = self.repo.save_schedule("ВИС32", [self.lesson])
        self.assertEqual(self.repo.save_schedule("ВИС32", [self.lesson, self.lesson]), first)
        self.assertEqual(len(self.repo.latest_schedule_versions("ВИС32")), 1)

    def test_two_versions_only_and_last_success_preserved_on_failure(self):
        for room in ("1", "2", "3"):
            self.repo.save_schedule("ВИС32", [replace(self.lesson, room=room)])
        versions = self.repo.latest_schedule_versions("ВИС32")
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[1].entries[0].room, "2")
        previous = self.repo.last_successful_sync("ВИС32")
        self.repo.record_sync_failure("ВИС32", "Нет сети")
        self.assertEqual(self.repo.last_successful_sync("ВИС32"), previous)

    def test_empty_invalid_and_shrunken_response_never_replaces_cache(self):
        lessons = [replace(self.lesson, lesson_date=date(2026, 12, index + 1)) for index in range(8)]
        self.repo.save_schedule("ВИС32", lessons)
        before = self.path.read_bytes()
        for invalid in ([], [replace(self.lesson, end_time=time(8))], [self.lesson, replace(self.lesson, lesson_date=date(2027, 1, 1))]):
            with self.assertRaises(ValueError):
                self.repo.save_schedule("ВИС32", invalid)
            self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaises(SuspiciousScheduleUpdate):
            self.repo.save_schedule("ВИС32", [self.lesson])
        self.assertEqual(self.path.read_bytes(), before)

    def test_month_replacement_archives_notes_and_restores_when_month_returns(self):
        self.repo.save_schedule("ВИС32", [self.lesson])
        self.repo.save_note(self.repo.current_schedule("ВИС32")[0].lesson_id, "Не терять", "Автор")
        january = replace(self.lesson, lesson_date=date(2027, 1, 4))
        self.repo.save_schedule("ВИС32", [january])
        self.assertEqual(len(self.repo.latest_schedule_versions("ВИС32")), 1)
        self.assertEqual(self.repo.detached_notes("ВИС32")[0].note_text, "Не терять")
        self.repo.save_schedule("ВИС32", [self.lesson])
        self.assertEqual(self.repo.current_schedule("ВИС32")[0].note_text, "Не терять")
        self.assertEqual(self.repo.detached_notes("ВИС32"), [])

    def test_unique_subject_note_can_follow_time_room_change(self):
        self.repo.save_schedule("ВИС32", [self.lesson])
        self.repo.save_note(self.repo.current_schedule("ВИС32")[0].lesson_id, "Связь")
        self.repo.save_schedule("ВИС32", [replace(self.lesson, start_time=time(10, 15), end_time=time(11, 50), room="2")])
        self.assertEqual(self.repo.current_schedule("ВИС32")[0].note_text, "Связь")

    def test_ambiguous_repeat_never_moves_note_to_wrong_pair(self):
        second = replace(self.lesson, start_time=time(10, 15), end_time=time(11, 50))
        self.repo.save_schedule("ВИС32", [self.lesson, second])
        self.repo.save_note(self.repo.current_schedule("ВИС32")[0].lesson_id, "Только первая")
        self.repo.save_schedule("ВИС32", [replace(self.lesson, room="Новая"), second])
        self.assertFalse(any(row.note_text for row in self.repo.current_schedule("ВИС32")))
        self.assertEqual(self.repo.detached_notes("ВИС32")[0].note_text, "Только первая")

    def test_boundary_days_and_coverage_survive_restart(self):
        november = replace(self.lesson, lesson_date=date(2026, 11, 30))
        january = replace(self.lesson, lesson_date=date(2027, 1, 1))
        self.repo.save_schedule("ВИС32", [self.lesson], full_response=[november, self.lesson, january])
        boundary, coverage = FileRepository(AtomicDocument(self.path)).boundary_schedule("ВИС32")
        # 1 декабря — вторник: 30 ноября входит в граничную неделю.
        self.assertEqual([item.lesson_date for item in boundary], [november.lesson_date, january.lesson_date])
        self.assertEqual(coverage, (november.lesson_date, january.lesson_date))

    def test_stale_local_lesson_id_cannot_be_edited_after_refresh(self):
        self.repo.save_schedule("ВИС32", [self.lesson])
        old = self.repo.current_schedule("ВИС32")[0]
        self.repo.save_schedule("ВИС32", [replace(self.lesson, room="2")])
        with self.assertRaises(ValueError):
            self.repo.save_note(old.lesson_id, "Устаревший редактор")

    def test_corrupt_primary_and_missing_primary_with_backup_fail_closed(self):
        self.repo.save_mobile_preview(True)
        self.repo.save_local_nickname("Ник")
        before = self.document.backup.read_bytes()
        with patch.object(AtomicDocument, "_read", side_effect=DatabaseUnavailable("Тест: повреждение")):
            with self.assertRaises(DatabaseUnavailable):
                self.repo.save_local_nickname("Другой")
        self.assertEqual(self.document.backup.read_bytes(), before)
        with patch.object(AtomicDocument, "_atomic_bytes") as save:
            # Подмена декодирования имитирует повреждённое содержимое основного файла.
            with patch("file_repository.json.loads", side_effect=ValueError("Некорректный JSON")):
                with self.assertRaises(DatabaseUnavailable):
                    self.repo.save_local_nickname("Не перезаписывать")
            save.assert_not_called()
        # Повреждение моделируем подменой чтения, не записью пользовательских файлов.
        with patch.object(Path, "open", side_effect=OSError("Нет доступа")):
            with self.assertRaises(OSError):
                self.document.read()

    def test_failed_replace_does_not_claim_success_or_erase_current_file(self):
        self.repo.save_local_nickname("До ошибки")
        before = self.path.read_bytes()
        real_replace = __import__("os").replace
        def fail_primary(source, target):
            if Path(target) == self.path:
                raise OSError("Тест: ошибка замены")
            return real_replace(source, target)
        with patch("file_repository.os.replace", side_effect=fail_primary), self.assertRaises(OSError):
            self.repo.save_local_nickname("Не сохранено")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.repo.local_nickname(), "До ошибки")
        self.assertFalse(list(self.path.parent.glob("cache-*.tmp")))

    def test_concurrent_instances_reload_before_update(self):
        self.document.update(lambda payload: payload.update(counter=0))
        def increment(_):
            AtomicDocument(self.path).update(lambda payload: payload.update(counter=payload["counter"] + 1))
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(increment, range(16)))
        self.assertEqual(self.document.read()["counter"], 16)

    def test_teacher_cache_is_independent_and_keeps_only_one_month(self):
        repo = FileTeacherRepository(self.document)
        teacher = Teacher(1, "Иванов Иван Иванович")
        repo.save_teachers([teacher])
        lesson = TeacherLesson(self.day, time(8, 30), time(10, 5), "Преподавательская пара", group_name="ВИС32")
        repo.save_month(teacher, "2026-12", [lesson])
        reopened = TeacherWorkspace(FileTeacherRepository(AtomicDocument(self.path)))
        self.assertEqual(reopened.candidates("Иванов И.И."), [teacher])
        reopened.select(teacher, self.day)
        self.assertEqual(len(reopened.day_entries()), 1)
        repo.save_month(teacher, "2027-01", [replace(lesson, lesson_date=date(2027, 1, 4))])
        self.assertIsNone(repo.cached_month(1, "2026-12"))
        self.assertEqual(self.repo.current_schedule("ВИС32"), [])

    def test_cloud_outbox_survives_file_restart_and_detects_other_writer(self):
        url = "https://test.supabase.co"
        server, secrets = FakeServer(), MemoryStore()
        cloud = CloudNotes(FakeClient(server), FileCloudStore(url, self.document), secrets, now=lambda: 100)
        cloud.initialize()
        cloud.synchronize("Ник", "ВИС32", [self.day.replace(day=1)])
        self.repo.save_schedule("ВИС32", [self.lesson])
        entry = self.repo.current_schedule("ВИС32")[0]
        cloud.save_note("ВИС32", entry, "Очередь файла")
        operations = copy.deepcopy(cloud.state["outbox"])
        other_store = FileCloudStore(url, AtomicDocument(self.path))
        self.assertEqual(other_store.load()["outbox"], operations)
        reopened = CloudNotes(FakeClient(server), FileCloudStore(url, AtomicDocument(self.path)), secrets, now=lambda: 100)
        reopened.initialize()
        reopened.synchronize("Ник", "ВИС32", [self.day.replace(day=1)])
        self.assertEqual(reopened.pending_count, 0)
        self.assertEqual(len(server.notes), 1)
        with self.assertRaises(ValueError):
            other_store.save(cloud.state)
        self.assertEqual(self.repo.current_schedule("ВИС32")[0].subject, self.lesson.subject)

    def test_existing_legacy_profile_requires_explicit_migration(self):
        repo = FileRepository(self.document, require_migration=True)
        with self.assertRaises(DatabaseUnavailable):
            repo.initialize_schema()
        self.assertFalse(self.path.exists())

    def test_invalid_nested_state_cannot_be_committed(self):
        self.repo.save_schedule("ВИС32", [self.lesson])
        previous = self.path.read_bytes()
        def corrupt(payload):
            payload["groups"]["ВИС32"]["versions"][0]["entries"][0]["start_time"] = "bad-time"
        with self.assertRaises(ValueError):
            self.document.update(corrupt)
        self.assertEqual(self.path.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
