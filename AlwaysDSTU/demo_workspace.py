"""Явный деморежим нового клиента: без PostgreSQL, сети и постоянных записей."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta

from database import ScheduleEntry, ScheduleVersion
from schedule_workspace import ScheduleWorkspace
from schedule_api import Teacher, TeacherLesson
from teacher_repository import TeacherMonth
from teacher_workspace import TeacherWorkspace


class DemoRepository:
    def __init__(self, today: date):
        self.nickname = "Студент"
        self.theme = "light"
        self.mobile = False
        self.saved_at = datetime.combine(today, time(8, 15))
        self.entries = []
        subjects = [
            ("Моделирование информационных систем", "Иванов И. И.", "1-388"),
            ("Управление данными", "Петрова А. С.", "1-374"),
            ("Разработка программных приложений", "Сидоров П. А.", "2-214"),
            ("Иностранный язык", "Смирнова Е. В.", "1-201"),
            ("Физическая культура", "Кузнецов Д. Н.", "Спортзал"),
        ]
        starts = [(8, 30), (10, 15), (12, 0), (14, 15), (16, 0)]
        month_start = today.replace(day=1)
        next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        for offset in range((next_month - month_start).days):
            day = month_start + timedelta(days=offset)
            count = [3, 2, 1, 4, 2, 0, 0][day.weekday()]
            # В день просмотра демо всегда есть карточки, даже в выходной.
            if day == today:
                count = 3
            for index in range(count):
                subject, teacher, room = subjects[index]
                hour, minute = starts[index]
                start = datetime.combine(day, time(hour, minute))
                end = start + timedelta(minutes=95)
                note = "Подготовить схему данных и повторить материал.\nВзять ноутбук для практической работы." if index == 0 else ""
                number = len(self.entries) + 1
                self.entries.append(ScheduleEntry(
                    number, day, start.time(), end.time(), subject, teacher, room,
                    number if note else None, note, "Студент" if note else "",
                ))

    def initialize_schema(self):
        pass

    def selected_group(self):
        return "ВИС32"

    def local_nickname(self):
        return self.nickname

    def ui_theme(self):
        return self.theme

    def list_groups(self):
        return ["ВИС32"]

    def mobile_preview(self):
        return self.mobile

    def save_mobile_preview(self, enabled):
        self.mobile = enabled

    def latest_schedule_versions(self, _group):
        # Один реальный для демо снимок: не придумываем несуществующие изменения.
        return [ScheduleVersion(1, self.saved_at, list(self.entries))]

    def current_snapshot_id(self, _group):
        return 1

    def current_schedule(self, _group):
        return list(self.entries)

    def last_successful_sync(self, _group):
        return self.saved_at

    def boundary_schedule(self, _group):
        return [], None

    def save_profile_settings(self, nickname, group, theme):
        self.nickname, self.theme = nickname, theme

    def save_note(self, lesson_id, text, author_name=""):
        for index, entry in enumerate(self.entries):
            if entry.lesson_id == lesson_id:
                self.entries[index] = replace(entry, note_id=lesson_id, note_text=text, author_name=author_name)
                return lesson_id
        raise ValueError("Занятие не найдено.")

    def delete_note(self, note_id):
        for index, entry in enumerate(self.entries):
            if entry.note_id == note_id:
                self.entries[index] = replace(entry, note_id=None, note_text="", author_name="")
                return True
        return False


def create_demo_workspace(today=None):
    today = today or date.today()
    return ScheduleWorkspace(DemoRepository(today), today=today, demo=True)


def create_demo_teacher_workspace(group_workspace):
    """Тот же сценарий преподавателя, но только в памяти и на вымышленных парах."""
    class MemoryTeachers:
        def __init__(self):
            self.months = {}
            self.teachers = [Teacher(index, name) for index, name in enumerate(
                sorted({entry.teacher for entry in group_workspace.repository.entries if entry.teacher}), 1)]

        def initialize_schema(self):
            pass

        def cached_teachers(self):
            return list(self.teachers)

        def save_teachers(self, teachers):
            self.teachers = list(teachers)

        def cached_month(self, teacher_id, month):
            snapshot = self.months.get(teacher_id)
            return snapshot if snapshot and snapshot.month == month else None

        def save_month(self, teacher, month, lessons):
            self.months[teacher.remote_id] = TeacherMonth(teacher, month, datetime.now(), list(lessons))

        def fetch_teachers(self):
            return self.cached_teachers()

        def fetch_teacher_schedule(self, teacher_id):
            teacher = next(item for item in self.teachers if item.remote_id == teacher_id)
            return [TeacherLesson(
                entry.lesson_date, entry.start_time, entry.end_time, entry.subject,
                entry.teacher, entry.room, group_name="ВИС32",
            ) for entry in group_workspace.repository.entries if entry.teacher == teacher.name]

    memory = MemoryTeachers()
    return TeacherWorkspace(memory, memory)
