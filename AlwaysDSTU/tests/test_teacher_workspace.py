"""Сценарии преподавателей без сети и PostgreSQL."""

import unittest
from datetime import date, datetime, time
from unittest.mock import Mock

from database import SuspiciousScheduleUpdate
from schedule_api import ScheduleApiError, Teacher, TeacherLesson
from teacher_repository import TeacherMonth
from teacher_workspace import TeacherWorkspace, teacher_matches


class TeacherWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.teacher = Teacher(194, "Каныгин Георгий Иванович")
        self.day = date(2026, 12, 7)
        self.lesson = TeacherLesson(self.day, time(8, 30), time(10, 5), "Базы данных",
                                    "Каныгин Г.И.", "1-374", group_name="ВИС32")
        self.repo = Mock()
        self.repo.cached_teachers.return_value = [self.teacher]
        self.repo.cached_month.return_value = None
        self.api = Mock()
        self.workspace = TeacherWorkspace(self.repo, self.api)

    def test_initials_and_spacing_match_source_full_name(self):
        for label in ("Каныгин Г.И.", "каныгин Г. И.", "Каныгин Георгий Иванович"):
            self.assertEqual(teacher_matches(label, [self.teacher]), [self.teacher])
        self.assertEqual(teacher_matches("Каныгин А.И.", [self.teacher]), [])
        self.assertEqual(teacher_matches("", [self.teacher]), [])

    def test_ambiguous_names_are_not_automatically_selected(self):
        other = Teacher(999, "Каныгин Григорий Ильич")
        self.assertEqual(teacher_matches("Каныгин Г.И.", [self.teacher, other]), [self.teacher, other])
        self.assertEqual(teacher_matches(self.teacher.name, [self.teacher, other]), [self.teacher])

    def test_cached_catalog_resolves_without_network(self):
        self.assertEqual(self.workspace.candidates("Каныгин Г.И."), [self.teacher])
        self.api.fetch_teachers.assert_not_called()

    def test_missing_catalog_is_downloaded_and_saved(self):
        self.repo.cached_teachers.return_value = []
        self.api.fetch_teachers.return_value = [self.teacher]
        self.workspace.candidates("Каныгин Г.И.")
        self.repo.save_teachers.assert_called_once_with([self.teacher])

    def test_catalog_refresh_failure_does_not_replace_old_catalog(self):
        self.workspace.catalog = [self.teacher]
        self.api.fetch_teachers.side_effect = ScheduleApiError("Нет сети")
        with self.assertRaises(ScheduleApiError):
            self.workspace.refresh_catalog()
        self.assertEqual(self.workspace.catalog, [self.teacher])

    def test_teacher_selection_loads_only_its_month(self):
        self.workspace.select(self.teacher, self.day)
        self.repo.cached_month.assert_called_once_with(194, "2026-12")
        self.assertEqual(self.workspace.teacher, self.teacher)
        self.assertIsNone(self.workspace.snapshot)

    def test_failed_sync_keeps_visible_teacher_cache(self):
        cached = TeacherMonth(self.teacher, "2026-12", datetime(2026, 12, 7), [self.lesson])
        self.workspace.select(self.teacher, self.day)
        self.workspace.snapshot = cached
        self.api.fetch_teacher_schedule.side_effect = ScheduleApiError("Нет сети")
        with self.assertRaises(ScheduleApiError):
            self.workspace.synchronize()
        self.assertIs(self.workspace.snapshot, cached)
        self.repo.save_month.assert_not_called()

    def test_missing_requested_month_never_replaces_cache(self):
        self.workspace.select(self.teacher, self.day)
        self.api.fetch_teacher_schedule.return_value = []
        with self.assertRaises(ScheduleApiError):
            self.workspace.synchronize()
        self.repo.save_month.assert_not_called()

    def test_suspicious_shrink_does_not_replace_teacher_cache(self):
        self.workspace.select(self.teacher, self.day)
        cached = TeacherMonth(self.teacher, "2026-12", datetime(2026, 12, 7), [self.lesson] * 6)
        self.workspace.snapshot = cached
        self.api.fetch_teacher_schedule.return_value = [self.lesson]
        with self.assertRaises(SuspiciousScheduleUpdate):
            self.workspace.synchronize()
        self.assertIs(self.workspace.snapshot, cached)
        self.repo.save_month.assert_not_called()

    def test_sync_saves_one_month_in_separate_repository(self):
        self.workspace.select(self.teacher, self.day)
        self.api.fetch_teacher_schedule.return_value = [self.lesson,
            TeacherLesson(date(2027, 1, 11), time(8), time(9), "Другой месяц")]
        self.workspace.synchronize()
        self.repo.save_month.assert_called_once_with(self.teacher, "2026-12", [self.lesson])

    def test_empty_day_and_unknown_month_are_distinct(self):
        self.workspace.select(self.teacher, self.day)
        self.workspace.snapshot = TeacherMonth(self.teacher, "2026-12", datetime(2026, 12, 7), [self.lesson])
        self.assertEqual(self.workspace.day_count(self.day), 1)
        self.assertEqual(self.workspace.day_count(date(2026, 12, 8)), 0)
        self.assertIsNone(self.workspace.day_count(date(2027, 1, 1)))
        self.assertEqual(self.workspace.day_entries(), [self.lesson])


if __name__ == "__main__":
    unittest.main()
