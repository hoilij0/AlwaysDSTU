"""Проверки нового клиента без UI, PostgreSQL и сети."""

import unittest
from datetime import date, time, timedelta
from unittest.mock import Mock

from database import DatabaseUnavailable, ScheduleVersion, SuspiciousScheduleUpdate
from demo_workspace import create_demo_workspace
from schedule_api import Group, Lesson, ScheduleApiError
from schedule_workspace import ScheduleWorkspace, load_color, note_preview, week_dates


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 7)
        self.workspace = create_demo_workspace(self.day)
        self.workspace.initialize()

    def test_week_starts_on_monday_across_months(self):
        week = week_dates(date(2026, 12, 1))
        self.assertEqual(week[0], date(2026, 11, 30))
        self.assertEqual(week[-1], date(2026, 12, 6))

    def test_load_colors_match_user_decision(self):
        self.assertEqual(load_color(1), "#22C55E")
        self.assertEqual(load_color(2), "#B6BF32")
        self.assertEqual(load_color(3), "#E6AF20")
        self.assertEqual(load_color(4), load_color(8))
        self.assertNotEqual(load_color(None), load_color(1))

    def test_unknown_day_not_shown_as_zero(self):
        self.assertEqual(self.workspace.day_count(self.day), 3)
        self.assertEqual(self.workspace.day_count(date(2026, 12, 12)), 0)
        self.assertIsNone(self.workspace.day_count(date(2027, 1, 1)))

    def test_boundary_week_can_be_counted_without_an_editable_lesson(self):
        boundary_day = date(2026, 11, 30)
        self.workspace.boundary_entries = [Lesson(boundary_day, time(8), time(9), "Практика")]
        self.workspace.boundary_coverage = (boundary_day, date(2027, 1, 3))
        self.assertEqual(self.workspace.day_count(boundary_day), 1)
        self.assertIsNone(self.workspace.day_count(boundary_day - timedelta(days=1)))

    def test_note_roundtrip_in_repository_and_reopened_workspace(self):
        entry = self.workspace.day_entries()[0]
        self.workspace.save_note(entry, "  Сдать работу  ")
        reopened = ScheduleWorkspace(self.workspace.repository, today=self.day, demo=True)
        reopened.initialize()
        updated = reopened.day_entries()[0]
        self.assertEqual(updated.note_text, "Сдать работу")
        self.assertEqual(updated.author_name, "Студент")
        reopened.delete_note(updated)
        self.assertEqual(reopened.day_entries()[0].note_text, "")

    def test_empty_note_and_missing_nickname_preserve_data(self):
        entry = self.workspace.day_entries()[0]
        with self.assertRaises(ValueError):
            self.workspace.save_note(entry, " \n ")
        self.workspace.nickname = ""
        with self.assertRaises(ValueError):
            self.workspace.save_note(entry, "Новый текст")
        self.assertEqual(self.workspace.day_entries()[0].note_text, entry.note_text)

    def test_profile_saves_once_and_does_not_rewrite_old_note_author(self):
        self.workspace.save_profile(" Новый ник ", "ВИС32", "dark")
        self.assertEqual(self.workspace.nickname, "Новый ник")
        self.assertEqual(self.workspace.theme, "dark")
        self.assertEqual(self.workspace.day_entries()[0].author_name, "Студент")

    def test_invalid_profile_not_saved(self):
        for nick, group, theme in [("", "ВИС32", "light"), ("А" * 51, "ВИС32", "light"),
                                   ("Имя", "", "light"), ("Имя", "ВИС32", "auto")]:
            with self.subTest(nick=nick, group=group, theme=theme), self.assertRaises(ValueError):
                self.workspace.save_profile(nick, group, theme)
        self.assertEqual(self.workspace.nickname, "Студент")

    def test_stale_entry_not_saved(self):
        entry = self.workspace.day_entries()[0]
        self.workspace.entries = []
        with self.assertRaisesRegex(ValueError, "кэше"):
            self.workspace.save_note(entry, "Текст")

    def test_reload_failure_preserves_visible_cache(self):
        old = self.workspace.entries
        self.workspace.repository = Mock()
        self.workspace.repository.current_schedule.side_effect = DatabaseUnavailable("Нет БД")
        with self.assertRaises(DatabaseUnavailable):
            self.workspace.reload()
        self.assertIs(self.workspace.entries, old)

    def real_mode(self):
        self.workspace.demo = False
        self.workspace.api = Mock()
        self.workspace.api.fetch_groups.return_value = [Group(123, "ВИС32")]
        return self.workspace

    def test_network_failure_keeps_cache(self):
        workspace = self.real_mode()
        workspace.repository.record_sync_failure = Mock()
        workspace.api.fetch_schedule.side_effect = ScheduleApiError("Нет сети")
        old = workspace.entries
        with self.assertRaises(ScheduleApiError):
            workspace.synchronize()
        self.assertIs(workspace.entries, old)
        workspace.repository.record_sync_failure.assert_called_once()

    def test_empty_month_is_never_saved(self):
        workspace = self.real_mode()
        workspace.api.fetch_schedule.return_value = []
        workspace.repository.save_schedule = Mock()
        with self.assertRaises(ScheduleApiError):
            workspace.synchronize()
        workspace.repository.save_schedule.assert_not_called()

    def test_successful_sync_reuses_existing_repository_and_month_filter(self):
        workspace = self.real_mode()
        current = Lesson(self.day, time(8), time(9), "Текущий месяц")
        other = Lesson(date(2027, 1, 11), time(8), time(9), "Другой месяц")
        workspace.api.fetch_schedule.return_value = [current, other]
        workspace.repository.save_schedule = Mock()
        self.assertEqual("Расписание обновлено", workspace.synchronize())
        workspace.repository.save_schedule.assert_called_once_with(
            "ВИС32", [current], full_response=[current, other],
        )

    def test_group_change_read_failure_never_shows_old_group_entries(self):
        workspace = self.real_mode()
        workspace.repository = Mock()
        workspace.repository.current_schedule.side_effect = DatabaseUnavailable("Нет БД")
        with self.assertRaises(DatabaseUnavailable):
            workspace.save_profile("Студент", "ВИС31", "light")
        self.assertEqual(workspace.group, "ВИС31")
        self.assertEqual(workspace.entries, [])
        self.assertIsNone(workspace.last_sync)

    def test_suspicious_shrink_is_not_forced(self):
        workspace = self.real_mode()
        lessons = [Lesson(self.day, time(8), time(9), "Тест")]
        workspace.api.fetch_schedule.return_value = lessons
        workspace.repository.save_schedule = Mock(side_effect=SuspiciousScheduleUpdate(20, 1))
        with self.assertRaises(SuspiciousScheduleUpdate):
            workspace.synchronize()
        workspace.repository.save_schedule.assert_called_once_with("ВИС32", lessons, full_response=lessons)

    def test_demo_sync_never_contacts_api(self):
        self.workspace.api = Mock()
        self.assertIn("Деморежим", self.workspace.synchronize())
        self.workspace.api.fetch_groups.assert_not_called()

    def test_mobile_preview_survives_reopening_workspace(self):
        self.workspace.save_mobile_preview(True)
        reopened = ScheduleWorkspace(self.workspace.repository, today=self.day, demo=True)
        reopened.initialize()
        self.assertTrue(reopened.mobile_preview)
        reopened.save_mobile_preview(False)
        self.assertFalse(self.workspace.repository.mobile_preview())

    def test_failed_mobile_setting_write_does_not_change_active_mode(self):
        self.workspace.repository.save_mobile_preview = Mock(side_effect=DatabaseUnavailable("Ошибка"))
        with self.assertRaises(DatabaseUnavailable):
            self.workspace.save_mobile_preview(True)
        self.assertFalse(self.workspace.mobile_preview)

    def test_note_preview_boundary_and_original_are_preserved(self):
        self.assertEqual(note_preview("x" * 100), ("x" * 100, False))
        text = "x" * 101
        self.assertEqual(note_preview(text), ("x" * 100 + "…", True))
        self.assertEqual(len(text), 101)
        self.assertEqual(note_preview("a\n\n b\t c"), ("a b c", False))

    def test_group_catalog_search_is_case_insensitive_and_prefix_first(self):
        workspace = self.real_mode()
        workspace.api.fetch_groups.return_value = [Group(1, "АВИС1"), Group(2, "ВИС31"), Group(3, "ВИС32")]
        workspace.load_group_catalog()
        self.assertEqual(workspace.suggest_groups("вИс"), ["ВИС31", "ВИС32", "АВИС1"])
        self.assertEqual(workspace.suggest_groups("НЕСУЩЕСТВУЮЩАЯ"), [])
        self.assertEqual(len(workspace.suggest_groups("", limit=1)), 1)

    def test_group_catalog_failure_keeps_local_suggestions(self):
        workspace = self.real_mode()
        workspace.api.fetch_groups.side_effect = ScheduleApiError("Нет сети")
        with self.assertRaises(ScheduleApiError):
            workspace.load_group_catalog()
        self.assertEqual(workspace.suggest_groups("ВИС"), ["ВИС32"])

    def test_sync_unchanged_has_short_result(self):
        workspace = self.real_mode()
        workspace.api.fetch_schedule.return_value = [Lesson(self.day, time(8), time(9), "Тест")]
        workspace.repository.save_schedule = Mock(return_value=1)
        self.assertEqual(workspace.synchronize(), "Изменений нет")

    def test_comparison_uses_two_versions_and_ignores_note_edits(self):
        from dataclasses import replace
        from datetime import datetime
        entry = self.workspace.day_entries()[0]
        previous = ScheduleVersion(1, datetime(2026, 12, 6), [entry])
        current = ScheduleVersion(2, datetime(2026, 12, 7), [replace(entry, note_text="Другая заметка")])
        self.workspace.repository.latest_schedule_versions = Mock(return_value=[current, previous])
        versions, changes = self.workspace.load_changes()
        self.assertEqual(len(versions), 2)
        self.assertEqual(changes, [])
        current.entries[0] = replace(entry, room="Другая аудитория")
        self.assertEqual(self.workspace.load_changes()[1][0].kind, "changed")

    def test_comparison_not_shown_under_another_month(self):
        self.workspace.selected_day = date(2027, 1, 4)
        self.assertEqual(self.workspace.load_changes(), ([], []))


if __name__ == "__main__":
    unittest.main()
