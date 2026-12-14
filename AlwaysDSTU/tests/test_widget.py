"""Офлайн-контракт виджета, приватность, wheel и обработчики без сети/аккаунтов."""
import base64
import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import date,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock

from build_widget import build_widget_wheel,WIDGET_ROOT
from demo_workspace import create_demo_workspace
from widget_snapshot import widget_snapshot


class WidgetSnapshotTests(unittest.TestCase):
    def test_pinned_teacher_survives_restart_and_can_return_to_group(self):
        from file_repository import AtomicDocument, FileRepository, FileTeacherRepository
        from schedule_api import Teacher, TeacherLesson
        from widget_snapshot import teacher_widget_snapshot
        teacher = Teacher(47, "Иванов И. И.", "SECRET_DEPARTMENT")
        lesson = TeacherLesson(date(2026, 12, 7), time(8, 30), time(10, 5), "Алгебра", group_name="ВИС32")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "app-state.json"
            doc = AtomicDocument(path)
            repo = FileRepository(doc)
            self.assertIsNone(repo.widget_teacher_month())
            FileTeacherRepository(doc).save_month(teacher, "2026-12", [lesson, lesson])
            repo.save_widget_teacher(47)
            with self.assertRaises(ValueError):
                repo.save_widget_teacher(48)
            restored = FileRepository(AtomicDocument(path))
            value = teacher_widget_snapshot(restored.widget_teacher_month(), "dark")
            self.assertEqual(value["group"], teacher.name)
            self.assertEqual(value["theme"], "dark")
            self.assertNotIn("SECRET_", json.dumps(value))
            self.assertEqual(value["days"]["2026-12-06"], [])
            self.assertNotIn("2027-01-01", value["days"])
            rows = value["days"]["2026-12-07"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["subject"], "ВИС32 · Алгебра")
            self.assertFalse(rows[0]["has_note"])
            restored.save_widget_teacher(None)
            self.assertIsNone(FileRepository(AtomicDocument(path)).widget_teacher_month())

    def setUp(self):
        self.workspace=create_demo_workspace(date(2026,12,7))
        self.workspace.initialize()

    def test_only_saved_schedule_and_note_marker_no_private_content(self):
        cloud=SimpleNamespace(notes_for=lambda group,entry:[{"body":"SECRET_BODY","jwt":"SECRET_TOKEN"}])
        value=widget_snapshot(self.workspace,cloud)
        raw=json.dumps(value)
        self.assertNotIn("SECRET_",raw)
        self.assertEqual(set(value),{"schema","group","theme","last_sync","days"})
        rows=value["days"]["2026-12-07"]
        self.assertTrue(rows)
        self.assertTrue(all(row["has_note"] for row in rows))
        self.assertEqual(set(rows[0]),{"start","end","subject","room","has_note"})

    def test_no_data_is_not_falsely_reported_as_free_day(self):
        self.workspace.entries=[]
        self.workspace.boundary_entries=[]
        self.assertEqual(widget_snapshot(self.workspace)["days"],{})

    def test_complete_cached_month_includes_free_days_and_excludes_other_months(self):
        days=widget_snapshot(self.workspace)["days"]
        self.assertIn("2026-12-31",days)
        self.assertNotIn("2027-01-15",days)
        self.assertEqual(days["2026-12-06"],[])
        self.assertLessEqual(len(days),45)

    def test_duplicates_in_boundary_do_not_duplicate_lessons(self):
        original=widget_snapshot(self.workspace)["days"]
        self.workspace.boundary_entries=list(self.workspace.entries)
        self.assertEqual(widget_snapshot(self.workspace)["days"],original)

    def test_theme_and_last_sync(self):
        self.workspace.theme="dark"
        self.workspace.last_sync="2026-12-08T12:34:56+03:00"
        value=widget_snapshot(self.workspace)
        self.assertEqual(value["theme"],"dark")
        self.assertEqual(value["last_sync"],"08.12 12:34")
        self.workspace.last_sync="not-a-date"
        self.assertEqual(widget_snapshot(self.workspace)["last_sync"],"")

    def test_real_boundary_lesson_without_note_text_does_not_break_snapshot(self):
        from schedule_api import Lesson
        self.workspace.boundary_entries=[Lesson(date(2026,11,30),time(8,30),time(10,5),"Граничная пара")]
        self.workspace.boundary_coverage=(date(2026,11,30),date(2027,1,3))
        value=widget_snapshot(self.workspace)
        self.assertTrue(value["days"]["2026-12-07"])
        self.assertEqual(value["days"]["2026-11-30"][0]["subject"],"Граничная пара")
        self.assertFalse(value["days"]["2026-11-30"][0]["has_note"])

    def test_snapshot_after_real_file_repository_reload_with_boundary(self):
        from schedule_api import Lesson
        from file_repository import AtomicDocument,FileRepository
        from schedule_workspace import ScheduleWorkspace
        lessons=[Lesson(date(2026,12,7),time(8,30),time(10,5),"Декабрь"),
                 Lesson(date(2026,11,30),time(8,30),time(10,5),"Ноябрь")]
        with tempfile.TemporaryDirectory() as temporary:
            repo=FileRepository(AtomicDocument(Path(temporary)/"app-state.json"))
            repo.save_schedule("ВИС32",lessons[:1],full_response=lessons)
            workspace=ScheduleWorkspace(repo,today=date(2026,12,7))
            workspace.initialize()
            value=widget_snapshot(workspace)
            self.assertEqual(len(value["days"]["2026-12-07"]),1)
            self.assertEqual(value["days"]["2026-11-30"][0]["subject"],"Ноябрь")
            self.assertTrue(value["last_sync"])


class WidgetWheelTests(unittest.TestCase):
    def test_navigation_and_empty_day_resources_are_in_wheel(self):
        from xml.etree import ElementTree as ET
        with tempfile.TemporaryDirectory() as temporary:
            with zipfile.ZipFile(build_widget_wheel(Path(temporary))) as archive:
                def resource(suffix):
                    return ET.fromstring(archive.read(next(n for n in archive.namelist() if n.endswith(suffix))))
                layout = resource("/layout/alwaysdstu_widget.xml")
                android = "{http://schemas.android.com/apk/res/android}"
                views = {v.get(android+"id"): v for v in layout.iter()}
                for name in ("prev", "next", "date", "empty_block", "footer", "rest"):
                    self.assertIn("@+id/widget_"+name, views)
                self.assertEqual(views["@+id/widget_rest"].get(android+"src"), "@drawable/alwaysdstu_rest")
                self.assertEqual(resource("/drawable/alwaysdstu_rest.xml").tag, "vector")

    def test_reproducible_wheel_record_and_native_resources(self):
        with tempfile.TemporaryDirectory() as temporary:
            a=build_widget_wheel(Path(temporary)/"a")
            b=build_widget_wheel(Path(temporary)/"b")
            self.assertEqual(a.read_bytes(),b.read_bytes())
            with zipfile.ZipFile(a) as archive:
                names=archive.namelist()
                self.assertIn("alwaysdstu_widget/__init__.py",names)
                self.assertTrue(any(n.endswith("ScheduleWidgetProvider.java") for n in names))
                self.assertTrue(any(n.endswith("AndroidManifest.xml") for n in names))
                self.assertFalse(any(".local" in n or n.endswith(".env") or "/build/" in n for n in names))
                record=archive.read("alwaysdstu_widget-0.1.0.dist-info/RECORD").decode()
                for name,digest,size in csv.reader(io.StringIO(record)):
                    if not digest:
                        continue
                    value=archive.read(name)
                    self.assertEqual(int(size),len(value))
                    self.assertEqual(digest,"sha256="+base64.urlsafe_b64encode(hashlib.sha256(value).digest()).decode().rstrip("="))

    def test_receiver_is_private_no_additional_permissions_and_update_is_not_network_polling(self):
        import xml.etree.ElementTree as ET
        path=WIDGET_ROOT/"flutter/alwaysdstu_widget/android/src/main"
        manifest=ET.parse(path/"AndroidManifest.xml").getroot()
        self.assertEqual(manifest.findall("uses-permission"),[])
        receiver=manifest.find("application/receiver")
        self.assertEqual(receiver.attrib["{http://schemas.android.com/apk/res/android}exported"],"false")
        info=ET.parse(path/"res/xml/alwaysdstu_widget_info.xml").getroot()
        self.assertGreaterEqual(int(info.attrib["{http://schemas.android.com/apk/res/android}updatePeriodMillis"]),1800000)


class WidgetFletTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from flet_main import AlwaysDSTUFlet
        self.page=SimpleNamespace(window=SimpleNamespace(),width=390,update=Mock(),show_dialog=Mock(),pop_dialog=Mock())
        workspace=create_demo_workspace(date(2026,12,7))
        workspace.initialize()
        self.widget=SimpleNamespace(publish=AsyncMock(),pin=AsyncMock(return_value="requested"),
                                    get_theme=AsyncMock(return_value="system"),set_theme=AsyncMock(return_value=True))
        self.app=AlwaysDSTUFlet(self.page,workspace,widget=self.widget)

    async def test_select_teacher_publish_and_restore_group_without_changing_profile(self):
        app = self.app
        group = app.workspace.group
        saved = Mock()
        app.workspace.repository.save_widget_teacher = saved
        await app.open_teacher(app.workspace.day_entries()[0].teacher)
        snapshot = app.teacher_workspace.snapshot
        button = app.teacher_view().content.controls[1].controls[1]
        self.assertFalse(button.disabled)
        await button.on_click(None)
        saved.assert_called_once_with(snapshot.teacher.remote_id)
        published = self.widget.publish.await_args.args[0]
        self.assertEqual(published["group"], snapshot.teacher.name)
        self.assertEqual(app.workspace.group, group)
        self.assertTrue(all(not row["has_note"] for rows in published["days"].values() for row in rows))
        await app.set_widget_source(False)
        saved.assert_called_with(None)
        self.assertIsNone(app.widget_teacher)
        self.assertEqual(self.widget.publish.await_args.args[0]["group"], group)

    async def test_gallery_bridge_sends_only_the_jpeg_in_the_built_wheel(self):
        import sys
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            path = build_widget_wheel(Path(folder))
            with patch.object(sys, "path", [str(path), *sys.path]):
                from alwaysdstu_widget import ScheduleWidget
                jpeg = b"\xff\xd8" + bytes(range(256)) + b"\xff\xd9"
                with patch.object(ScheduleWidget, "_invoke_method", new_callable=AsyncMock, return_value="saved") as invoke:
                    self.assertEqual(await ScheduleWidget().save_to_gallery(jpeg), "saved")
                    invoke.assert_awaited_once_with("save_to_gallery", {"jpeg": base64.b64encode(jpeg).decode("ascii")})

    async def test_updates_after_successful_operation_without_changing_result(self):
        self.assertTrue(await self.app.perform(lambda:"done","busy",notify=False))
        self.widget.publish.assert_awaited_once()
        self.assertEqual(self.app.status,"done")

    async def test_widget_failure_does_not_fail_main_save(self):
        self.widget.publish.side_effect=RuntimeError("SECRET_TEST")
        self.assertTrue(await self.app.perform(lambda:"saved","busy",notify=False))
        self.assertEqual(self.app.status,"saved")
        self.assertNotIn("SECRET",self.app.widget_message)

    async def test_pin_requests_os_confirmation_not_fake_success(self):
        await self.app.add_home_widget()
        self.widget.pin.assert_awaited_once()
        self.assertIn("Подтвердите",self.app.widget_message)

    async def test_unsupported_launcher_has_manual_instructions(self):
        self.widget.pin.return_value="unsupported"
        await self.app.add_home_widget()
        self.assertIn("Виджеты",self.app.widget_message)

    async def test_busy_or_absent_widget_does_not_request_pin(self):
        self.app.busy=True
        await self.app.add_home_widget()
        self.widget.pin.assert_not_awaited()
        self.app.widget=None
        self.app.busy=False
        self.assertFalse(await self.app.publish_widget())

    async def test_theme_is_independent_and_preserves_profile_draft(self):
        await self.app.navigate("profile")
        field=self.app.profile_fields[0]
        field.value="Черновик ника"
        await self.app.change_widget_theme(SimpleNamespace(control=SimpleNamespace(value="dark")))
        self.widget.set_theme.assert_awaited_once_with("dark")
        self.assertEqual(self.app.widget_theme,"dark")
        self.assertEqual(self.app.workspace.theme,"light")
        self.assertEqual(field.value,"Черновик ника")
        self.assertEqual(self.app.widget_theme_field.value,"dark")

    async def test_theme_save_failure_keeps_previous_theme(self):
        self.widget.set_theme.side_effect=RuntimeError("SECRET_TEST")
        await self.app.change_widget_theme(SimpleNamespace(control=SimpleNamespace(value="dark")))
        self.assertEqual(self.app.widget_theme,"system")
        self.assertNotIn("SECRET",self.app.widget_message)

    async def test_theme_restores_from_native_preferences_at_start(self):
        self.widget.get_theme.return_value="dark"
        await self.app.start()
        self.assertEqual(self.app.widget_theme,"dark")

    async def test_publish_failure_is_visible_not_silently_reported_as_widget_success(self):
        self.widget.publish.side_effect=RuntimeError("SECRET_TEST")
        with self.assertLogs(level="WARNING") as records:
            result=await self.app.perform(lambda:"saved","saving",notify=True)
        self.assertTrue(result)
        self.assertTrue(self.app.widget_failed)
        self.page.show_dialog.assert_called_once()
        self.assertNotIn("SECRET",str(records.output))
