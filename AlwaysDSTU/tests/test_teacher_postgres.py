"""Сохранение преподавателей на изолированной временной схеме PostgreSQL."""

import os
import re
import unittest
from datetime import date, time
from unittest.mock import patch
from uuid import uuid4

from database import PostgresRepository
from schedule_api import Teacher, TeacherLesson
from teacher_repository import TeacherRepository


@unittest.skipUnless(os.environ.get("ALWAYS_DSTU_TEST_DB") == "1", "PostgreSQL test disabled")
class TeacherPostgresTests(unittest.TestCase):
    def setUp(self):
        self.base = PostgresRepository()
        schema = "alwaysdstu_teacher_test_" + uuid4().hex
        with self.base._connect() as connection:
            from psycopg import sql
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def cleanup():
            if not re.fullmatch(r"alwaysdstu_teacher_test_[0-9a-f]{32}", schema):
                raise AssertionError("Unexpected test schema")
            with self.base._connect() as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.addCleanup(cleanup)
        environment = patch.dict(os.environ, {"PGOPTIONS": (os.environ.get("PGOPTIONS", "") +
                                                            f" -c search_path={schema}").strip()})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = TeacherRepository()
        self.repo.initialize_schema()

    def test_catalog_month_restart_and_group_data_are_independent(self):
        teacher = Teacher(194, "Тестовый преподаватель")
        self.repo.save_teachers([teacher])
        first = TeacherLesson(date(2026, 12, 7), time(8), time(9), "Тест", group_name="ВИС32")
        self.repo.save_month(teacher, "2026-12", [first])
        reopened = TeacherRepository()
        self.assertEqual(reopened.cached_teachers(), [teacher])
        self.assertEqual(reopened.cached_month(194, "2026-12").lessons, [first])
        self.assertIsNone(reopened.cached_month(999, "2026-12"))
        self.assertEqual(self.base.list_groups(), [])
        self.assertIsNone(self.base.selected_group())
        with self.assertRaises(ValueError):
            self.repo.save_month(teacher, "2027-01", [])
        self.assertIsNotNone(self.repo.cached_month(194, "2026-12"))
        second = TeacherLesson(date(2027, 1, 11), time(8), time(9), "Тест 2", group_name="ВИС31")
        self.repo.save_month(teacher, "2027-01", [second])
        self.assertIsNone(self.repo.cached_month(194, "2026-12"))
        self.assertEqual(self.repo.cached_month(194, "2027-01").lessons, [second])

    def test_empty_or_wrong_month_does_not_destroy_old_cache(self):
        teacher = Teacher(1, "Преподаватель")
        lesson = TeacherLesson(date(2026, 12, 7), time(8), time(9), "Тест")
        self.repo.save_month(teacher, "2026-12", [lesson])
        with self.assertRaises(ValueError):
            self.repo.save_month(teacher, "2027-01", [lesson])
        self.assertEqual(self.repo.cached_month(1, "2026-12").lessons, [lesson])


if __name__ == "__main__":
    unittest.main()
