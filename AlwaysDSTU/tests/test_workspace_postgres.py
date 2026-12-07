"""Новый сценарий сохранения/перезапуска на изолированной схеме PostgreSQL."""

import os
import re
import unittest
from datetime import date, time
from unittest.mock import Mock, patch
from uuid import uuid4

from database import PostgresRepository
from schedule_api import Group, Lesson, ScheduleApiError
from schedule_workspace import ScheduleWorkspace


@unittest.skipUnless(os.environ.get("ALWAYS_DSTU_TEST_DB") == "1", "PostgreSQL test disabled")
class WorkspacePostgresTests(unittest.TestCase):
    def test_profile_note_restart_and_network_failure(self):
        repo = PostgresRepository()
        schema = "alwaysdstu_flet_test_" + uuid4().hex
        with repo._connect() as connection:
            from psycopg import sql
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def cleanup():
            if not re.fullmatch(r"alwaysdstu_flet_test_[0-9a-f]{32}", schema):
                raise AssertionError("Unexpected test schema")
            with repo._connect() as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(cleanup)
        options = os.environ.get("PGOPTIONS", "") + f" -c search_path={schema}"
        with patch.dict(os.environ, {"PGOPTIONS": options.strip()}):
            repo.initialize_schema()
            day = date(2026, 12, 7)
            repo.save_schedule("ВИС32", [Lesson(day, time(8, 30), time(10, 5), "Тестовая пара")])
            workspace = ScheduleWorkspace(repo, today=day)
            workspace.initialize()
            workspace.save_profile("Тестовый ник", "ВИС32", "dark")
            workspace.save_mobile_preview(True)
            workspace.save_note(workspace.day_entries()[0], "Заметка после перезапуска")

            api = Mock()
            api.fetch_groups.return_value = [Group(1, "ВИС32")]
            api.fetch_schedule.side_effect = ScheduleApiError("Тест: нет подключения")
            reopened = ScheduleWorkspace(PostgresRepository(), api, today=day)
            reopened.initialize()
            self.assertEqual(reopened.nickname, "Тестовый ник")
            self.assertEqual(reopened.theme, "dark")
            self.assertTrue(reopened.mobile_preview)
            reopened.save_mobile_preview(False)
            self.assertFalse(repo.mobile_preview())
            self.assertEqual(reopened.day_entries()[0].note_text, "Заметка после перезапуска")
            with self.assertRaises(ScheduleApiError):
                reopened.synchronize()
            self.assertEqual(repo.current_schedule("ВИС32")[0].note_text, "Заметка после перезапуска")
            reopened.save_note(reopened.day_entries()[0], "Исправленная заметка")
            reopened.delete_note(reopened.day_entries()[0])
            self.assertEqual(repo.current_schedule("ВИС32")[0].note_text, "")


if __name__ == "__main__":
    unittest.main()
