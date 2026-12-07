"""Просмотр преподавателя: без изменений выбранной группы и её заметок."""

import re
from datetime import date

from database import SuspiciousScheduleUpdate
from schedule_api import ScheduleApiClient, ScheduleApiError, Teacher, filter_schedule_month
from teacher_repository import TeacherRepository


def person_key(name: str):
    parts = re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", name.casefold())
    return (parts[0], tuple(part[0] for part in parts[1:])) if parts else ("", ())


def teacher_matches(label: str, teachers: list[Teacher]) -> list[Teacher]:
    """Совпадение полного ФИО либо фамилии и всех указанных инициалов.

    Однофамильцев возвращаем вместе: решение принимает пользователь.
    """
    surname, initials = person_key(label)
    if not surname:
        return []
    normalized = " ".join(label.casefold().split())
    exact = [item for item in teachers if " ".join(item.name.casefold().split()) == normalized]
    if exact:
        return exact
    return [item for item in teachers if person_key(item.name)[0] == surname and
            (not initials or person_key(item.name)[1] == initials)]


class TeacherWorkspace:
    def __init__(self, repository=None, api=None):
        self.repository = repository if repository is not None else TeacherRepository()
        self.api = api if api is not None else ScheduleApiClient()
        self.catalog = []
        self.initialized = False
        self.teacher = None
        self.selected_day = date.today()
        self.snapshot = None

    def candidates(self, label: str):
        if not self.initialized:
            self.repository.initialize_schema()
            self.catalog = self.repository.cached_teachers()
            self.initialized = True
        if not self.catalog:
            self.refresh_catalog()
        return teacher_matches(label, self.catalog)

    def refresh_catalog(self):
        teachers = self.api.fetch_teachers()
        self.repository.save_teachers(teachers)
        self.catalog = teachers

    def select(self, teacher: Teacher, day: date):
        self.teacher = teacher
        self.selected_day = day
        self.snapshot = None
        self.load_cached_month()

    def load_cached_month(self):
        if self.teacher is None:
            return
        self.snapshot = self.repository.cached_month(self.teacher.remote_id, self.selected_day.strftime("%Y-%m"))

    def synchronize(self):
        if self.teacher is None:
            raise ValueError("Сначала выберите преподавателя.")
        month = self.selected_day.strftime("%Y-%m")
        all_lessons = self.api.fetch_teacher_schedule(self.teacher.remote_id)
        lessons = filter_schedule_month(all_lessons, month)
        if not lessons:
            raise ScheduleApiError("В полученном расписании нет занятий за этот месяц. Предыдущая версия не заменена.")
        if self.snapshot and self.snapshot.month == month and len(self.snapshot.lessons) >= 6 and len(lessons) * 2 < len(self.snapshot.lessons):
            raise SuspiciousScheduleUpdate(len(self.snapshot.lessons), len(lessons))
        self.repository.save_month(self.teacher, month, lessons)
        self.load_cached_month()
        return "Расписание преподавателя обновлено"

    def day_count(self, day):
        if self.snapshot is None or day.strftime("%Y-%m") != self.snapshot.month:
            return None
        return sum(item.lesson_date == day for item in self.snapshot.lessons)

    def day_entries(self):
        if self.snapshot is None:
            return []
        return sorted((item for item in self.snapshot.lessons if item.lesson_date == self.selected_day),
                      key=lambda item: (item.start_time, item.group_name, item.subject))
