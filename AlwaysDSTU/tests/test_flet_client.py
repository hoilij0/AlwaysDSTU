"""Проверки реальных Flet-контролов и обработчиков без запуска Flutter-окна.

Без requirements-flet.txt эти тесты пропускаются: старая версия не зависит от Flet.
"""

import importlib.util
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

FLET_AVAILABLE = importlib.util.find_spec("flet") is not None
if FLET_AVAILABLE:
    import flet as ft
    from flet_main import AlwaysDSTUFlet
    from demo_workspace import create_demo_workspace
    from cloud_notes import CloudNotes
    from test_cloud_notes import FakeServer, FakeClient, MemoryStore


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

    async def test_open_month_from_header_and_choose_group_then_teacher_day(self):
        from schedule_workspace import load_color
        def find_cell(day):
            rows = self.app.calendar_view().content.controls[1].controls[2:-1]
            return next(cell for row in rows for cell in row.controls if cell.data == day)
        await self.app.month_button(self.workspace.selected_day).on_click(None)
        cell = find_cell(date(2026, 12, 8))
        count = self.workspace.day_count(cell.data)
        self.assertEqual(cell.content.controls[-1].value, str(count))
        self.assertEqual(cell.content.controls[-1].color, load_color(count))
        self.assertEqual(find_cell(date(2026, 12, 6)).content.controls[-1].value, "0")
        await self.app.shift_calendar(1)
        self.assertEqual(find_cell(date(2027, 1, 15)).content.controls[-1].value, "—")
        await self.app.shift_calendar(-1)
        await cell.on_click(None)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 8))
        await self.app.open_teacher("")
        await self.app.teacher_results.controls[0].on_click(None)
        await self.app.open_calendar(True)
        await find_cell(date(2026, 12, 22)).on_click(None)
        self.assertEqual(self.app.teacher_workspace.selected_day, date(2026, 12, 22))
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 8))

    async def test_mini_preserves_window_and_selected_day_for_either_source(self):
        for teacher in (False, True):
            if teacher:
                await self.app.open_teacher(self.workspace.day_entries()[0].teacher)
            self.page.window.maximized = True
            await self.app.open_mini()
            self.assertTrue(self.page.window.always_on_top)
            await self.app.move_mini(-1)
            self.assertEqual(self.app.mini_day, date(2026, 12, 6))
            self.assertEqual(self.workspace.selected_day, date(2026, 12, 7))
            await self.app.close_mini()
            self.assertTrue(self.page.window.maximized)
            self.assertFalse(self.page.window.always_on_top)
            self.assertEqual(self.page.window.width, 1180)

    async def test_export_passes_bytes_to_system_picker_and_handles_cancel(self):
        picker = SimpleNamespace(save_file=AsyncMock(return_value=None))
        with patch("flet_main.ft.FilePicker", return_value=picker):
            await self.app.save_calendar(False, "ics")
            self.assertTrue(picker.save_file.call_args.kwargs["src_bytes"].startswith(b"BEGIN:VCALENDAR"))
            self.page.show_dialog.assert_not_called()
            await self.app.open_teacher(self.workspace.day_entries()[0].teacher)
            await self.app.save_calendar(True, "xml")
            self.assertIn(b"vevent", picker.save_file.call_args.kwargs["src_bytes"])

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


@unittest.skipUnless(FLET_AVAILABLE, "Установите requirements-flet.txt")
class MobileFletTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page=SimpleNamespace(window=SimpleNamespace(destroy=AsyncMock()),width=390,height=780,
            platform=ft.PagePlatform.ANDROID,update=Mock(),show_dialog=Mock(),pop_dialog=Mock())
        self.workspace=create_demo_workspace(date(2026,12,8))
        self.workspace.initialize()
        self.app=AlwaysDSTUFlet(self.page,self.workspace)
        self.view=SimpleNamespace(confirm_pop=AsyncMock())

    async def test_swipe_schedule_and_month(self):
        async def swipe(delta):
            control = self.app.swipe_surface(ft.Container())
            await control.on_horizontal_drag_start(SimpleNamespace(global_position=ft.Offset(200, 80)))
            await control.on_horizontal_drag_end(SimpleNamespace(global_position=ft.Offset(200 + delta, 80),
                                                                velocity=ft.Offset(0, 0)))
        await swipe(-120)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 9))
        await swipe(8)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 9))
        await self.app.open_calendar()
        await swipe(-100)
        self.assertEqual(self.app.calendar_month, date(2027, 1, 1))
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        await swipe(70)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 8))

    async def test_photo_swipe_ignores_pinch_and_zoom_and_downloads_to_gallery(self):
        self.app.widget = SimpleNamespace(save_to_gallery=AsyncMock(return_value="saved"))
        self.app.photo_additions = [{"data": b"one"}, {"data": b"two"}]
        await self.app.open_draft_photo(0)
        async def swipe(scale, pointers):
            v = self.app.viewer
            await v.on_transform_changed(SimpleNamespace(control=v, scale=scale))
            await v.on_interaction_start(SimpleNamespace(control=v, global_focal_point=ft.Offset(230, 120), pointer_count=1))
            await v.on_interaction_update(SimpleNamespace(control=v, global_focal_point=ft.Offset(20, 140),
                                                          pointer_count=pointers, scale=1))
            await v.on_interaction_end(SimpleNamespace(control=v))
        await swipe(2, 1)
        await swipe(1, 2)
        self.assertEqual(self.app.gallery_index, 0)
        await swipe(1, 1)
        self.assertEqual(self.app.gallery_index, 1)
        with patch("flet_main.ft.FilePicker") as picker:
            await self.app.save_photo()
            picker.assert_not_called()
        self.app.widget.save_to_gallery.assert_awaited_once_with(b"two")
        self.assertIn("галерею", self.app.photo_message)
        self.app.widget.save_to_gallery.return_value = "picker"
        with patch("flet_main.ft.FilePicker", return_value=SimpleNamespace(save_file=AsyncMock())) as picker:
            await self.app.save_photo()
            self.assertEqual(picker.return_value.save_file.await_args.kwargs["src_bytes"], b"two")

    async def test_first_run_help_persistence_and_profile_draft(self):
        import tempfile
        from pathlib import Path
        from file_repository import FileRepository, AtomicDocument
        from schedule_workspace import ScheduleWorkspace
        with tempfile.TemporaryDirectory() as folder:
            def client():
                repo = FileRepository(AtomicDocument(Path(folder) / "state.json"))
                return AlwaysDSTUFlet(self.page, ScheduleWorkspace(repo))
            app = client()
            await app.start()
            self.assertTrue(app.help_open)
            app.help_checkbox.value = True
            await app.close_help()
            other = client()
            await other.start()
            self.assertFalse(other.help_open)
            self.assertEqual(other.route, "profile")
            other.profile_fields[0].value = "Черновик"
            await other.open_help()
            other.help_checkbox.value = False
            await other.on_mobile_back(SimpleNamespace(control=self.view))
            self.assertFalse(other.help_open)
            self.assertEqual(other.profile_fields[0].value, "Черновик")
            self.assertFalse(other.workspace.repository.help_hidden())

    async def test_refresh_leaves_navigation_enabled_and_preserves_input(self):
        import asyncio
        import threading
        started, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        def slow():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
        self.workspace.synchronize = Mock(side_effect=slow)
        task = asyncio.create_task(self.app.synchronize())
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.assertFalse(self.page.controls[0].disabled)
            self.assertTrue(self.app.refreshing)
            await self.app.synchronize()
            self.workspace.synchronize.assert_called_once()
            await self.app.select_day(date(2026, 12, 7))
            await self.app.open_note(self.workspace.day_entries()[0])
            self.app.note_field.value = "Пока загружается"
        finally:
            release.set()
            await task
        self.assertFalse(self.app.refreshing)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 7))
        self.assertEqual(self.app.note_field.value, "Пока загружается")

    async def test_mobile_does_not_configure_desktop_window(self):
        self.assertTrue(self.app.native_mobile)
        self.assertFalse(hasattr(self.page.window,"min_width"))
        self.assertEqual(self.page.on_app_lifecycle_state_change,self.app.on_mobile_lifecycle)
        self.app.render()
        self.assertTrue(self.app.compact)

    async def test_teacher_navigation_while_fetching_ignores_response_for_previous_month(self):
        import asyncio
        import threading
        await self.app.open_teacher(self.workspace.day_entries()[0].teacher)
        teacher = self.app.teacher_workspace
        original = teacher.api.fetch_teacher_schedule
        started, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        def delayed(*args):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return original(*args)
        teacher.api.fetch_teacher_schedule = delayed
        task = asyncio.create_task(self.app.refresh_teacher())
        try:
            await asyncio.wait_for(started.wait(), 2)
            await self.app.select_teacher_day(date(2027, 1, 15))
        finally:
            release.set()
            await task
        self.assertEqual(teacher.selected_day, date(2027, 1, 15))
        self.assertIsNone(teacher.snapshot)
        self.assertEqual(self.workspace.selected_day, date(2026, 12, 8))

    async def test_mobile_back_from_zoom_preserves_draft_and_no_desktop_actions(self):
        await self.app.open_mini()
        self.assertIsNone(self.app.mini_window)
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value = "Черновик"
        self.app.photo_additions = [{"data": b"jpeg"}]
        await self.app.open_draft_photo(0)
        self.assertIsInstance(self.app.viewer, ft.InteractiveViewer)
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        self.view.confirm_pop.assert_awaited_once_with(False)
        self.assertFalse(self.app.gallery)
        self.assertEqual(self.app.note_field.value, "Черновик")
        self.assertEqual(self.app.route, "note")

    async def test_system_back_warns_about_unsaved_draft(self):
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value="Несохранённый мобильный черновик"
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        self.view.confirm_pop.assert_awaited_once_with(False)
        self.assertEqual(self.app.route,"note")
        self.page.show_dialog.assert_called_once()

    async def test_back_from_profile_returns_to_schedule_and_root_can_exit(self):
        await self.app.navigate("profile")
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        self.assertEqual(self.app.route,"schedule")
        self.view.confirm_pop.assert_awaited_with(False)
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        self.view.confirm_pop.assert_awaited_with(True)
        self.page.window.destroy.assert_not_called()

    async def test_busy_mobile_back_cannot_exit_mid_save(self):
        self.app.busy=True
        await self.app.on_mobile_back(SimpleNamespace(control=self.view))
        self.view.confirm_pop.assert_awaited_once_with(False)

    async def test_resume_syncs_only_clean_visible_schedule(self):
        self.app.synchronize=AsyncMock()
        await self.app.on_mobile_lifecycle(SimpleNamespace(state=ft.AppLifecycleState.PAUSE))
        self.assertFalse(self.app.app_active)
        self.app.synchronize.assert_not_called()
        await self.app.on_mobile_lifecycle(SimpleNamespace(state=ft.AppLifecycleState.RESUME))
        self.app.synchronize.assert_awaited_once_with(silent=True)
        await self.app.open_note(self.workspace.day_entries()[0])
        self.app.note_field.value="Черновик"
        await self.app.on_mobile_lifecycle(SimpleNamespace(state=ft.AppLifecycleState.RESUME))
        self.assertEqual(self.app.synchronize.await_count,1)


@unittest.skipUnless(FLET_AVAILABLE, "Установите requirements-flet.txt")
class CloudFletTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = SimpleNamespace(window=SimpleNamespace(destroy=AsyncMock()), width=1180, height=820,
                                    update=Mock(), show_dialog=Mock(), pop_dialog=Mock())
        self.workspace = create_demo_workspace(date(2026, 12, 7))
        self.workspace.initialize()
        self.cloud = CloudNotes(FakeClient(FakeServer()), MemoryStore(), MemoryStore(), now=lambda: 100)
        self.cloud.initialize()
        self.cloud.synchronize(self.workspace.nickname, self.workspace.group, [date(2026, 12, 1)])
        self.app = AlwaysDSTUFlet(self.page, self.workspace, cloud=self.cloud)
        self.app.photo_prefetch_enabled = False  # Каждый тест явно контролирует фоновые задачи и JPEG.
        self.app.cloud_ready = True
        self.entry = self.workspace.day_entries()[0]

    async def test_shared_views_build_at_mobile_width_and_preserve_local_note(self):
        self.page.width = 390
        await self.app.open_note(self.entry)
        self.assertEqual(self.app.route, "notes")
        self.assertEqual(self.entry.note_text, self.workspace.day_entries()[0].note_text)
        await self.app.navigate("profile")
        await self.app.show_pair_input()
        self.assertEqual(self.app.pair_field.max_length, 40)
        self.assertTrue(self.app.compact)

    async def test_cloud_refresh_cannot_overwrite_draft_or_save_over_newer_revision(self):
        import asyncio
        import threading
        note_id = self.cloud.save_note("ВИС32", self.entry, "Версия 1")
        await self.app.sync_cloud(silent=True)
        original = self.cloud.synchronize
        started, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        def delayed(*args):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return original(*args)
        self.cloud.synchronize = delayed
        task = asyncio.create_task(self.app.sync_cloud(silent=True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            await self.app.open_note(self.entry)
            await self.app.edit_shared_note(self.cloud.notes_for("ВИС32", self.entry)[0])
            self.app.note_field.value = "Черновик"
            self.cloud.client.server.notes[note_id].update(body="Правка с ПК", revision=2)
            await self.app.save_note()
            self.assertEqual(self.app.route, "note")
        finally:
            release.set()
            await task
        await self.app.save_note()
        self.assertIn("другом устройстве", self.app.status)
        self.assertEqual(self.app.note_field.value, "Черновик")
        self.assertEqual(self.cloud.state["notes"][note_id]["body"], "Правка с ПК")
        self.assertEqual(self.cloud.pending_count, 0)

    async def test_sync_finishing_does_not_reset_unsaved_profile(self):
        import asyncio
        import threading
        await self.app.navigate("profile")
        started, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        def delayed(*args):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return "OK"
        self.cloud.synchronize = delayed
        task = asyncio.create_task(self.app.sync_cloud(silent=True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.app.profile_fields[0].value = "Новое имя"
            await self.app.open_help()
        finally:
            release.set()
            await task
        await self.app.close_help()
        self.assertTrue(self.app.dirty())
        self.assertEqual(self.app.profile_fields[0].value, "Новое имя")

    async def test_shared_save_is_persistent_offline_and_editor_not_recreated_on_resize(self):
        self.cloud.client.offline = True
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(None)
        field = self.app.note_field
        field.value = "Общая заметка без сети"
        self.page.width = 390
        await self.app.on_resize(None)
        self.assertIs(self.app.note_field, field)
        await self.app.save_note()
        self.assertEqual(self.app.route, "notes")
        self.assertEqual(self.cloud.pending_count, 1)
        self.assertEqual(self.cloud.notes_for("ВИС32", self.entry)[0]["body"], "Общая заметка без сети")
        self.assertEqual(self.app.status_kind, "error")

    async def test_shared_save_reaches_cloud_and_shows_preview_in_schedule(self):
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(None)
        self.app.note_field.value = "Заметка " * 100
        await self.app.save_note()
        self.assertEqual(self.cloud.pending_count, 0)
        card = self.app.lesson_card(self.entry)
        preview = card.content.controls[1].controls[-2].content
        self.assertEqual(preview.controls[-1].icon, ft.Icons.MORE_HORIZ_ROUNDED)
        self.assertEqual(len(self.cloud.client.server.notes), 1)

    async def test_other_authors_can_be_read_but_never_opened_as_editable(self):
        other = CloudNotes(FakeClient(self.cloud.client.server), MemoryStore(), MemoryStore(), now=lambda: 100)
        other.initialize()
        other.synchronize("Другой автор", "ВИС32", [date(2026, 12, 1)])
        other.save_note("ВИС32", self.entry, "Чужая заметка")
        other.synchronize("Другой автор", "ВИС32", [date(2026, 12, 1)])
        await self.app.sync_cloud()
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(self.cloud.notes_for("ВИС32", self.entry)[0])
        self.assertEqual(self.app.route, "notes")
        self.assertIsNone(self.app.note_field)

    async def test_local_editor_does_not_publish_legacy_note(self):
        await self.app.open_local_note(self.entry)
        self.app.note_field.value = "Изменение только на ПК"
        await self.app.save_note()
        self.assertEqual(self.workspace.day_entries()[0].note_text, "Изменение только на ПК")
        self.assertEqual(self.cloud.client.server.notes, {})

    async def test_conflict_screen_includes_orphaned_notes_and_resolves_without_overwriting(self):
        note_id = self.cloud.save_note("ВИС32", self.entry, "Исходный")
        await self.app.sync_cloud()
        self.cloud.save_note("ВИС32", self.entry, "Локальная версия", note_id)
        self.cloud.client.server.notes[note_id].update(body="Другая версия", revision=2)
        await self.app.sync_cloud()
        self.assertEqual(self.cloud.conflict_count, 1)
        self.page.width = 390
        await self.app.navigate("conflicts")
        self.app.render()
        await self.app.resolve_conflict(note_id, True)
        self.assertEqual(self.cloud.conflict_count, 0)
        self.assertEqual(len(self.cloud.client.server.notes), 2)

    async def test_deleted_shared_note_disappears_after_sync(self):
        note_id = self.cloud.save_note("ВИС32", self.entry, "Исходный")
        await self.app.sync_cloud()
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(self.cloud.state["notes"][note_id])
        await self.app.delete_note()
        self.assertEqual(self.app.route, "notes")
        self.assertEqual(self.cloud.notes_for("ВИС32", self.entry), [])
        self.assertTrue(self.cloud.client.server.notes[note_id]["deleted"])

    async def test_pair_code_dialog_builds_without_storing_code_in_public_state(self):
        await self.app.show_pair_code()
        self.assertIsInstance(self.page.show_dialog.call_args.args[0], ft.AlertDialog)
        self.assertNotIn("code", self.cloud.state)

    async def test_empty_shared_note_remains_in_editor(self):
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(None)
        self.app.note_field.value = " "
        await self.app.save_note()
        self.assertEqual(self.app.route, "note")
        self.assertEqual(self.cloud.pending_count, 0)

    async def test_photo_draft_survives_resize_and_saved_offline(self):
        import tempfile
        from note_images import ImageFiles, NoteImages
        from test_note_images import ImageClient
        with tempfile.TemporaryDirectory() as folder:
            self.cloud.images = NoteImages(ImageFiles(folder))
            self.cloud.client = ImageClient(self.cloud.client.server)
            self.cloud.client.offline = True
            await self.app.open_note(self.entry)
            await self.app.edit_shared_note(None)
            # Контрол проверяем без Pillow: подготовка байтов отдельно покрыта тестами реальных JPEG.
            import hashlib
            photo = dict(data=b"prepared-test-jpeg", width=100, height=50, byte_size=18,
                         sha256=hashlib.sha256(b"prepared-test-jpeg").hexdigest())
            self.app.photo_additions.append(photo)
            self.app.note_field.value = "Заметка с фото"
            self.page.width = 390
            await self.app.on_resize(None)
            self.assertTrue(self.app.dirty())
            self.assertEqual(len(self.app.photo_additions), 1)
            controls = self.app.photo_editor_controls()
            self.assertIsInstance(controls[1],ft.GridView)
            self.assertEqual(controls[1].controls[0].content.controls[0].content.src,photo["data"])
            await self.app.save_note()
            self.assertEqual(self.app.route, "notes")
            self.assertEqual(self.cloud.images.pending_count(self.cloud), 1)
            note = self.cloud.notes_for("ВИС32", self.entry)[0]
            self.assertEqual(len(self.app.photo_blocks(note)), 2)
            self.assertIn("ожидает", self.app.photo_blocks(note)[1].value)

    async def test_removing_existing_photo_is_only_a_draft_until_save(self):
        import tempfile
        from note_images import ImageFiles, NoteImages
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as folder:
            self.cloud.images = NoteImages(ImageFiles(folder))
            note_id = self.cloud.save_note("ВИС32", self.entry, "Исходный")
            image_id = str(uuid4())
            self.cloud.state["images"] = {image_id: dict(id=image_id, note_id=note_id, deleted=False)}
            await self.app.open_note(self.entry)
            await self.app.edit_shared_note(self.cloud.state["notes"][note_id])
            await self.app.remove_existing_photo(image_id)
            self.assertFalse(self.cloud.state["images"][image_id]["deleted"])
            self.assertTrue(self.app.dirty())
            await self.app.navigate("schedule")
            self.assertEqual(self.app.route, "note")
            self.assertIsInstance(self.page.show_dialog.call_args.args[0], ft.AlertDialog)

    def install_test_album(self,count):
        import tempfile
        import hashlib
        from note_images import ImageFiles,NoteImages
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.cloud.images=NoteImages(ImageFiles(temporary.name))
        photo=dict(data=b"prepared-test-jpeg",preview=b"small-jpeg",width=100,height=50,byte_size=18,
                   sha256=hashlib.sha256(b"prepared-test-jpeg").hexdigest())
        note_id=self.cloud.save_note("ВИС32",self.entry,"Альбом",image_additions=[photo]*count)
        return self.cloud.state["notes"][note_id],photo

    async def test_album_mosaic_and_overflow_opens_all_fifteen(self):
        note,_=self.install_test_album(15)
        await self.app.open_note(self.entry)
        for image in self.cloud.images.for_note(self.cloud,note["id"]):
            self.app.remember_photo_preview(image["id"],b"small-jpeg")
        blocks=self.app.photo_blocks(note)
        rows=blocks[0].content.controls
        self.assertEqual(len(rows),2)
        self.assertEqual([len(row.controls) for row in rows],[2,2])
        last_tile=rows[1].controls[1]
        self.assertEqual(last_tile.content.controls[1].content.value,"+11")
        self.assertIsInstance(rows[0].controls[0].content.controls[0].content,ft.Image)
        await last_tile.on_click(None)
        dialog=self.page.show_dialog.call_args.args[0]
        self.assertEqual(len(dialog.content.controls),15)
        self.app.open_photo=AsyncMock()
        await dialog.content.controls[-1].on_click(None)
        self.app.open_photo.assert_awaited_once()
        self.assertIsNone(self.app.album_dialog)

    async def test_full_photo_zoom_resize_switch_save_and_close(self):
        note, photo = self.install_test_album(3)
        await self.app.open_note(self.entry)
        ids = [image["id"] for image in self.cloud.images.for_note(self.cloud, note["id"])]
        await self.app.open_photo(ids[1])
        self.assertEqual(self.app.gallery_index, 1)
        self.assertEqual(self.app.viewer.content.src, photo["data"])
        viewer = self.app.viewer
        self.page.width, self.page.height = 760, 340
        await self.app.on_resize(None)
        self.assertIs(viewer, self.app.viewer)
        with patch.object(ft.InteractiveViewer, "zoom", new_callable=AsyncMock) as zoom:
            await self.app.scale_photo(1.5)
            zoom.assert_awaited_once_with(1.5)
        await self.app.photo_key(SimpleNamespace(key="Arrow Right"))
        self.assertEqual(self.app.gallery_index, 2)
        self.assertIsNot(viewer, self.app.viewer)
        await self.app.load_photo(3)
        self.assertEqual(self.app.gallery_index, 2)
        picker = SimpleNamespace(save_file=AsyncMock(return_value="saved.jpg"))
        with patch("flet_main.ft.FilePicker", return_value=picker):
            await self.app.save_photo()
            self.assertEqual(picker.save_file.call_args.kwargs["src_bytes"], photo["data"])
            self.assertTrue(picker.save_file.call_args.kwargs["file_name"].endswith(".jpg"))
        await self.app.photo_key(SimpleNamespace(key="Escape"))
        self.assertEqual(self.app.route, "notes")
        self.assertIsNone(self.app.viewed_photo)

    async def test_offline_missing_photo_can_retry_without_losing_album(self):
        note, photo = self.install_test_album(2)
        await self.app.open_note(self.entry)
        image_id = self.cloud.images.for_note(self.cloud, note["id"])[0]["id"]
        self.cloud.images.download = Mock(side_effect=[OSError("offline"), photo["data"]])
        await self.app.open_photo(image_id)
        self.assertIn("недоступно", self.app.photo_message)
        self.assertIsNone(self.app.viewer)
        await self.app.load_photo(0)
        self.assertEqual(self.app.viewed_photo, photo["data"])

    async def test_late_photo_cannot_reopen_closed_viewer(self):
        import asyncio
        note, photo = self.install_test_album(1)
        await self.app.open_note(self.entry)
        image_id = self.cloud.images.for_note(self.cloud, note["id"])[0]["id"]
        pending = asyncio.get_running_loop().create_future()
        async def delayed(*args):
            return await pending
        with patch("flet_main.asyncio.to_thread", side_effect=delayed):
            task = asyncio.create_task(self.app.open_photo(image_id))
            await asyncio.sleep(0)
            await self.app.close_photo()
            pending.set_result(photo["data"])
            await task
        self.assertFalse(self.app.gallery)
        self.assertIsNone(self.app.viewer)
        self.assertIsNone(self.app.viewed_photo)

    async def test_album_one_two_and_three_have_compact_mosaic(self):
        from uuid import uuid4
        from note_images import NoteImages,ImageFiles
        self.cloud.images=NoteImages(ImageFiles("unused-test-folder"))
        for count,lengths in ((1,[1]),(2,[2]),(3,[1,2])):
            note_id=str(uuid4())
            self.cloud.state["images"]={str(index):dict(id=str(index),note_id=note_id,deleted=False) for index in range(count)}
            blocks=self.app.photo_blocks({"id":note_id})
            self.assertEqual([len(row.controls) for row in blocks[0].content.controls],lengths)

    async def test_editor_fifteen_uses_bounded_scroll_grid_in_both_widths(self):
        note,_=self.install_test_album(15)
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(note)
        for width,columns in ((1180,6),(390,3)):
            self.page.width=width
            await self.app.on_resize(None)
            header,grid=self.app.photo_editor_controls()
            self.assertTrue(header.controls[0].disabled)
            self.assertIn("15/15",header.controls[1].value)
            self.assertEqual(grid.runs_count,columns)
            self.assertEqual(grid.height,150)
            self.assertEqual(len(grid.controls),15)

    async def test_multi_select_respects_remaining_slots_and_keeps_old_draft(self):
        note,photo=self.install_test_album(13)
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(note)
        selected=SimpleNamespace(size=100,bytes=b"test-image",path=None)
        picker=SimpleNamespace(pick_files=AsyncMock(return_value=[selected]*3))
        with patch("flet_main.ft.FilePicker",return_value=picker),patch("flet_main.prepare_photo",return_value=photo) as prepare:
            await self.app.pick_photo()
            prepare.assert_not_called()
            self.assertIn("ещё 2",self.app.status)
            picker.pick_files.return_value=[selected]*2
            await self.app.pick_photo()
            self.assertTrue(picker.pick_files.call_args.kwargs["allow_multiple"])
            self.assertEqual(len(self.app.photo_additions),2)
            await self.app.pick_photo()
            self.assertEqual(picker.pick_files.await_count,2)

    async def test_bad_file_in_selection_does_not_partially_add_batch(self):
        _,photo=self.install_test_album(1)
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(None)
        self.app.photo_additions=[photo]
        selected=SimpleNamespace(size=100,bytes=b"test-image",path=None)
        picker=SimpleNamespace(pick_files=AsyncMock(return_value=[selected]*2))
        with patch("flet_main.ft.FilePicker",return_value=picker),patch("flet_main.prepare_photo",side_effect=[photo,ValueError("Плохой файл")]):
            await self.app.pick_photo()
        self.assertEqual(self.app.photo_additions,[photo])
        self.assertEqual(self.app.status_kind,"error")

    async def test_background_previews_do_not_replace_editor_or_download_on_schedule(self):
        note,_=self.install_test_album(2)
        self.cloud.images.thumbnail=Mock(return_value=b"small-jpeg")
        await self.app.load_photo_previews()
        self.cloud.images.thumbnail.assert_not_called()
        await self.app.open_note(self.entry)
        await self.app.edit_shared_note(note)
        field=self.app.note_field
        field.value="Несохранённый текст"
        await self.app.load_photo_previews()
        self.assertEqual(self.cloud.images.thumbnail.call_count,2)
        self.assertIs(self.app.note_field,field)
        self.assertEqual(field.value,"Несохранённый текст")
        await self.app.load_photo_previews()
        self.assertEqual(self.cloud.images.thumbnail.call_count,2)

    async def test_failed_preview_is_not_retried_on_every_render(self):
        from cloud_api import CloudApiError
        note,_=self.install_test_album(1)
        self.cloud.images.thumbnail=Mock(side_effect=CloudApiError("Нет сети"))
        await self.app.open_note(self.entry)
        await self.app.load_photo_previews()
        await self.app.load_photo_previews()
        self.assertEqual(self.cloud.images.thumbnail.call_count,1)
        self.assertEqual(len(self.app.photo_errors),1)
        await self.app.open_note(self.entry)
        await self.app.load_photo_previews()
        self.assertEqual(self.cloud.images.thumbnail.call_count,2)

    async def test_schedule_failure_is_not_hidden_by_successful_cloud_sync(self):
        from schedule_api import ScheduleApiError
        self.workspace.synchronize = Mock(side_effect=ScheduleApiError("Тест: ДГТУ недоступен"))
        await self.app.synchronize()
        self.assertEqual(self.app.status_kind, "error")
        self.assertIn("ДГТУ недоступен", self.app.status)
        self.assertEqual(self.cloud.pending_count, 0)
        self.assertIn("Заметки: синхронизированы", self.app.status)

    @staticmethod
    def sync_buttons(control):
        result = []
        if isinstance(control, ft.IconButton) and control.icon == ft.Icons.SYNC_ROUNDED:
            result.append(control)
        for child in getattr(control, "controls", None) or []:
            result.extend(CloudFletTests.sync_buttons(child))
        content = getattr(control, "content", None)
        if isinstance(content, ft.Control):
            result.extend(CloudFletTests.sync_buttons(content))
        return result

    async def test_one_schedule_button_updates_both_sources_and_shows_only_final_toast(self):
        self.workspace.synchronize = Mock(return_value="Изменений нет")
        self.cloud.synchronize = Mock(wraps=self.cloud.synchronize)
        buttons = self.sync_buttons(self.app.schedule_view())
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].tooltip, "Обновить расписание и заметки")
        await buttons[0].on_click(None)
        self.workspace.synchronize.assert_called_once()
        self.cloud.synchronize.assert_called_once()
        self.assertEqual(self.app.status_kind, "success")
        self.assertIn("Расписание: изменений нет", self.app.status)
        self.assertIn("Заметки: синхронизированы", self.app.status)
        self.page.show_dialog.assert_called_once()

    async def test_notes_screen_refresh_uses_same_combined_action(self):
        await self.app.open_note(self.entry)
        self.workspace.synchronize = Mock(return_value="Расписание обновлено")
        self.cloud.synchronize = Mock(wraps=self.cloud.synchronize)
        buttons = self.sync_buttons(self.app.notes_view())
        self.assertEqual(len(buttons), 1)
        await buttons[0].on_click(None)
        self.workspace.synchronize.assert_called_once()
        self.cloud.synchronize.assert_called_once()

    async def test_cloud_failure_does_not_hide_schedule_result_or_show_premature_success(self):
        from cloud_api import CloudApiError
        self.workspace.synchronize = Mock(return_value="Расписание обновлено")
        self.cloud.synchronize = Mock(side_effect=CloudApiError("Тест: облако недоступно"))
        await self.app.synchronize()
        self.assertEqual(self.app.status_kind, "error")
        self.assertIn("Расписание: обновлено", self.app.status)
        self.assertIn("Заметки: Тест: облако недоступно", self.app.status)
        self.page.show_dialog.assert_not_called()

    async def test_both_failures_are_reported_and_busy_refresh_does_nothing(self):
        from schedule_api import ScheduleApiError
        from cloud_api import CloudApiError
        self.workspace.synchronize = Mock(side_effect=ScheduleApiError("Нет ДГТУ"))
        self.cloud.synchronize = Mock(side_effect=CloudApiError("Нет Supabase"))
        self.app.busy = True
        await self.app.synchronize()
        self.workspace.synchronize.assert_not_called()
        self.app.busy = False
        await self.app.synchronize()
        self.assertIn("Нет ДГТУ", self.app.status)
        self.assertIn("Нет Supabase", self.app.status)

    async def test_background_retry_skips_editor_but_runs_on_schedule(self):
        import asyncio
        for route, expected in (("note", 0), ("profile", 0), ("schedule", 1), ("notes", 1)):
            self.app.route = route
            self.app.sync_cloud = AsyncMock()
            # Пустой редактор не должен вообще опрашиваться, пока route=note.
            self.app.dirty = Mock(return_value=False)
            with patch("flet_main.asyncio.sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()])):
                await self.app.cloud_loop()
            self.assertEqual(self.app.sync_cloud.await_count, expected)


if __name__ == "__main__":
    unittest.main()
