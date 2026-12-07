"""Проверки реальных Flet-контролов и обработчиков без запуска Flutter-окна.

Без requirements-flet.txt эти тесты пропускаются: старая версия не зависит от Flet.
"""

import importlib.util
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

FLET_AVAILABLE = importlib.util.find_spec("flet") is not None
if FLET_AVAILABLE:
    import flet as ft
    from flet_main import AlwaysDSTUFlet
    from demo_workspace import create_demo_workspace


@unittest.skipUnless(FLET_AVAILABLE, "Установите requirements-flet.txt")
class FletClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = SimpleNamespace(
            window=SimpleNamespace(destroy=AsyncMock()), width=1180, height=820,
            update=Mock(), show_dialog=Mock(), pop_dialog=Mock(),
        )
        self.workspace = create_demo_workspace(date(2026, 12, 7))
        self.workspace.initialize()
        self.app = AlwaysDSTUFlet(self.page, self.workspace)

    async def test_wide_and_narrow_views_construct(self):
        self.app.render()
        self.assertFalse(self.app.compact)
        self.page.width = 390
        await self.app.on_resize(None)
        self.assertTrue(self.app.compact)
        self.assertEqual(len(self.page.controls), 1)

    async def test_preview_constrains_entire_layout(self):
        await self.app.toggle_preview(SimpleNamespace(control=SimpleNamespace(value=True)))
        self.assertTrue(self.app.compact)
        frame = self.page.controls[0].content.content
        self.assertIsInstance(frame, ft.Container)
        self.assertEqual(frame.width, 420)

    async def test_resize_keeps_note_draft_and_original(self):
        entry = self.workspace.day_entries()[0]
        await self.app.open_note(entry)
        field = self.app.note_field
        field.value = "Несохранённый текст"
        self.page.width = 390
        await self.app.on_resize(None)
        self.assertIs(field, self.app.note_field)
        self.assertEqual(field.value, "Несохранённый текст")
        self.assertTrue(self.app.dirty())
        self.assertEqual(self.app.note_original, entry.note_text)

    async def test_back_warns_about_unsaved_note(self):
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value = "Изменение"
        await self.app.navigate("schedule")
        self.assertEqual(self.app.route, "note")
        self.page.show_dialog.assert_called_once()
        await self.app.navigate_confirmed("schedule")
        self.assertEqual(self.app.route, "schedule")

    async def test_empty_note_stays_in_editor_with_draft(self):
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value = "  "
        await self.app.save_note()
        self.assertEqual(self.app.route, "note")
        self.assertIn("пустой", self.app.status)
        self.assertFalse(self.app.busy)

    async def test_save_returns_to_schedule_with_preview(self):
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value = "Сделать задание"
        await self.app.save_note()
        self.assertEqual(self.app.route, "schedule")
        self.assertEqual(self.workspace.day_entries()[0].note_text, "Сделать задание")

    async def test_profile_draft_survives_resize_and_warns_on_back(self):
        await self.app.navigate("profile")
        field = self.app.profile_fields[0]
        field.value = "Другой ник"
        self.page.width = 390
        await self.app.on_resize(None)
        self.assertIs(field, self.app.profile_fields[0])
        await self.app.navigate("schedule")
        self.assertEqual(self.app.route, "profile")
        self.page.show_dialog.assert_called_once()

    async def test_dark_theme_is_saved_and_applied(self):
        await self.app.navigate("profile")
        self.app.profile_fields[2].value = True
        await self.app.save_profile()
        self.assertEqual(self.page.theme_mode, ft.ThemeMode.DARK)
        self.assertFalse(self.app.dirty())

    async def test_close_event_protects_note_draft(self):
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value = "Черновик"
        await self.app.on_window_event(SimpleNamespace(type=ft.WindowEventType.CLOSE))
        self.page.show_dialog.assert_called_once()
        self.page.window.destroy.assert_not_called()

    async def test_clean_close_destroys_window(self):
        await self.app.on_window_event(SimpleNamespace(type=ft.WindowEventType.CLOSE))
        self.page.window.destroy.assert_awaited_once()

    async def test_busy_prevents_navigation_and_close(self):
        self.app.busy = True
        await self.app.navigate("profile")
        await self.app.on_window_event(SimpleNamespace(type=ft.WindowEventType.CLOSE))
        self.assertEqual(self.app.route, "schedule")
        self.page.window.destroy.assert_not_called()

    async def test_mobile_view_is_loaded_from_saved_workspace(self):
        self.workspace.save_mobile_preview(True)
        app = AlwaysDSTUFlet(self.page, self.workspace)
        app.render()
        self.assertTrue(app.mobile_preview)
        self.assertTrue(app.compact)

    async def test_successful_action_has_toast_but_no_permanent_footer(self):
        await self.app.synchronize()
        self.assertEqual(self.app.status_kind, "success")
        self.assertEqual(len(self.page.controls[0].content.content.controls), 1)
        self.page.show_dialog.assert_called_once()
        self.assertIsInstance(self.page.show_dialog.call_args.args[0], ft.SnackBar)

    async def test_group_picker_preserves_nickname_draft_and_saves_choice_only_on_profile_save(self):
        await self.app.navigate("profile")
        self.app.profile_fields[0].value = "Черновик ника"
        await self.app.open_group_picker()
        self.assertIsNotNone(self.app.group_dialog)
        self.assertEqual(len(self.app.group_results.controls), 1)
        await self.app.choose_group("ВИС32")
        self.assertEqual(self.app.profile_fields[0].value, "Черновик ника")
        self.assertEqual(self.workspace.nickname, "Студент")
        self.assertIsNone(self.app.group_dialog)

    async def test_group_search_filters_and_handles_no_matches(self):
        await self.app.navigate("profile")
        await self.app.open_group_picker()
        self.app.group_query.value = "нет такой группы"
        await self.app.filter_groups(None)
        self.assertIn("не найдены", self.app.group_results.controls[0].value)
        self.app.group_query.value = "вис"
        await self.app.filter_groups(None)
        self.assertEqual(self.app.group_results.controls[0].title.value, "ВИС32")

    async def test_group_search_offline_still_shows_saved_group(self):
        from schedule_api import ScheduleApiError
        self.workspace.demo = False
        self.workspace.api = Mock()
        self.workspace.api.fetch_groups.side_effect = ScheduleApiError("Нет сети")
        await self.app.navigate("profile")
        await self.app.open_group_picker()
        self.assertIn("сохранённые", self.app.group_hint.value)
        self.assertEqual(self.app.group_results.controls[0].title.value, "ВИС32")
        self.assertFalse(self.app.groups_loading)

    async def test_changes_screen_opens_without_inventing_a_previous_version(self):
        await self.app.open_changes()
        self.assertEqual(self.app.route, "changes")
        self.assertEqual(len(self.app.comparison_versions), 1)
        self.assertEqual(self.app.changes, [])
        self.app.render()

    async def test_actual_changes_construct_in_mobile_view(self):
        from dataclasses import replace
        from datetime import datetime
        from database import ScheduleVersion
        entry = self.workspace.day_entries()[0]
        previous = ScheduleVersion(1, datetime(2026, 12, 6), [entry])
        current = ScheduleVersion(2, datetime(2026, 12, 7), [replace(entry, room="2-201")])
        self.workspace.repository.latest_schedule_versions = Mock(return_value=[current, previous])
        self.page.width = 390
        await self.app.open_changes()
        self.assertEqual(self.app.changes[0].kind, "changed")
        self.assertTrue(self.app.compact)

    async def test_long_note_has_continuation_icon_and_full_editor_text(self):
        from dataclasses import replace
        entry = replace(self.workspace.day_entries()[0], note_text="Заметка " * 100)
        card = self.app.lesson_card(entry)
        note_row = card.content.controls[1].controls[-1].content
        self.assertEqual(note_row.controls[-1].icon, ft.Icons.MORE_HORIZ_ROUNDED)
        await self.app.open_note(entry)
        self.assertEqual(self.app.note_field.value, entry.note_text)

    async def test_teacher_button_opens_separate_schedule_not_note_editor(self):
        entry = self.workspace.day_entries()[0]
        group_day, group_name = self.workspace.selected_day, self.workspace.group
        await self.app.open_teacher(entry.teacher)
        self.assertEqual(self.app.route, "teacher")
        self.assertEqual(self.app.teacher_workspace.teacher.name, entry.teacher)
        self.assertIsNotNone(self.app.teacher_workspace.snapshot)
        self.assertIsNone(self.app.editor_entry)
        self.assertEqual(self.workspace.selected_day, group_day)
        self.assertEqual(self.workspace.group, group_name)

    async def test_cached_teacher_opens_without_network_request(self):
        teacher = self.workspace.day_entries()[0].teacher
        await self.app.open_teacher(teacher)
        await self.app.navigate("schedule")
        self.app.teacher_workspace.api.fetch_teacher_schedule = Mock(side_effect=RuntimeError("Must not call"))
        await self.app.open_teacher(teacher)
        self.assertEqual(self.app.route, "teacher")
        self.app.teacher_workspace.api.fetch_teacher_schedule.assert_not_called()

    async def test_teacher_month_navigation_does_not_change_group(self):
        await self.app.open_teacher(self.workspace.day_entries()[0].teacher)
        group_day = self.workspace.selected_day
        await self.app.select_teacher_day(date(2027, 1, 4))
        self.assertIsNone(self.app.teacher_workspace.snapshot)
        self.assertEqual(self.workspace.selected_day, group_day)
        self.assertEqual(self.app.route, "teacher")

    async def test_ambiguous_teacher_opens_picker_instead_of_guessing(self):
        from schedule_api import Teacher
        service = self.app.teacher_workspace
        service.initialized = True
        service.catalog = [Teacher(1, "Иванов Иван Иванович"), Teacher(2, "Иванов Илья Игоревич")]
        await self.app.open_teacher("Иванов И.И.")
        self.assertEqual(self.app.route, "schedule")
        self.assertIsNone(service.teacher)
        self.assertIsNotNone(self.app.teacher_dialog)
        self.assertEqual(len(self.app.teacher_results.controls), 2)

    async def test_teacher_failure_keeps_cached_view_and_group_notes(self):
        from schedule_api import ScheduleApiError
        note = self.workspace.day_entries()[0].note_text
        await self.app.open_teacher(self.workspace.day_entries()[0].teacher)
        snapshot = self.app.teacher_workspace.snapshot
        self.app.teacher_workspace.api.fetch_teacher_schedule = Mock(side_effect=ScheduleApiError("Нет сети"))
        await self.app.refresh_teacher()
        self.assertIs(self.app.teacher_workspace.snapshot, snapshot)
        self.assertEqual(self.app.status_kind, "error")
        self.assertEqual(self.workspace.day_entries()[0].note_text, note)


if __name__ == "__main__":
    unittest.main()
