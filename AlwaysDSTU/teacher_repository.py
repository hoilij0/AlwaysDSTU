"""Отдельный офлайн-кэш преподавателей в существующей PostgreSQL."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time

from database import PostgresRepository
from schedule_api import Teacher, TeacherLesson


@dataclass(frozen=True, slots=True)
class TeacherMonth:
    teacher: Teacher
    month: str
    downloaded_at: datetime
    lessons: list[TeacherLesson]


class TeacherRepository(PostgresRepository):
    def cached_teachers(self) -> list[Teacher]:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM teacher_directory_cache WHERE cache_id = 1").fetchone()
        return [Teacher(**item) for item in row[0]] if row else []

    def save_teachers(self, teachers: list[Teacher]):
        if not teachers:
            raise ValueError("Пустой справочник не заменяет сохранённый.")
        payload = json.dumps([asdict(item) for item in teachers], ensure_ascii=False)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO teacher_directory_cache (cache_id, payload) VALUES (1, %s::jsonb) "
                "ON CONFLICT (cache_id) DO UPDATE SET payload = EXCLUDED.payload, downloaded_at = CURRENT_TIMESTAMP",
                (payload,),
            )

    def cached_month(self, teacher_id: int, month: str) -> TeacherMonth | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT teacher_name, department, downloaded_at, payload FROM teacher_schedule_cache "
                "WHERE teacher_id = %s AND month = %s", (teacher_id, month),
            ).fetchone()
        if not row:
            return None
        lessons = [TeacherLesson(
            lesson_date=date.fromisoformat(item["lesson_date"]),
            start_time=time.fromisoformat(item["start_time"]),
            end_time=time.fromisoformat(item["end_time"]),
            subject=item["subject"], teacher=item["teacher"], room=item["room"],
            pair_number=item["pair_number"], group_name=item["group_name"],
        ) for item in row[3]]
        return TeacherMonth(Teacher(teacher_id, row[0], row[1]), month, row[2], lessons)

    def save_month(self, teacher: Teacher, month: str, lessons: list[TeacherLesson]):
        first = date.fromisoformat(month + "-01")
        if first.strftime("%Y-%m") != month or not lessons or any(
            item.lesson_date.strftime("%Y-%m") != month or item.end_time <= item.start_time
            for item in lessons
        ):
            raise ValueError("Сохранить можно только непустое корректное расписание одного месяца.")
        payload = json.dumps([{
            **asdict(item), "lesson_date": item.lesson_date.isoformat(),
            "start_time": item.start_time.isoformat(), "end_time": item.end_time.isoformat(),
        } for item in lessons], ensure_ascii=False)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO teacher_schedule_cache (teacher_id, month, teacher_name, department, payload) "
                "VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (teacher_id, month) DO UPDATE SET "
                "teacher_name = EXCLUDED.teacher_name, department = EXCLUDED.department, "
                "payload = EXCLUDED.payload, downloaded_at = CURRENT_TIMESTAMP",
                (teacher.remote_id, month, teacher.name, teacher.department, payload),
            )
            # У одного преподавателя хранится один месяц. Замена атомарна.
            connection.execute("DELETE FROM teacher_schedule_cache WHERE teacher_id = %s AND month <> %s",
                               (teacher.remote_id, month))
