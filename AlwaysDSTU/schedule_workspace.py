"""Сценарии нового интерфейса, не зависящие от Tkinter или Flet.

Хранение и защита снимков остаются в существующем PostgresRepository.
Методы синхронные: интерфейс вызывает операции ввода-вывода вне UI-потока.
"""

from __future__ import annotations

from datetime import date, timedelta

from database import PostgresRepository, ScheduleEntry
from schedule_api import ScheduleApiClient, ScheduleApiError, filter_schedule_month
from schedule_analysis import compare_schedules


def note_preview(text: str, limit: int = 100) -> tuple[str, bool]:
    """Явный лимит позволяет честно показать значок продолжения на любом экране.

    Для визуального переноса строки дополнительно остаётся Flutter ellipsis.
    Полный оригинал всегда доступен в редакторе и здесь не изменяется.
    """
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized, False
    return normalized[:limit].rstrip() + "…", True


def week_dates(anchor: date) -> list[date]:
    monday = anchor - timedelta(days=anchor.weekday())
    return [monday + timedelta(days=offset) for offset in range(7)]


def load_color(count: int | None) -> str:
    if count is None or count == 0:
        return "#8492A6"
    return {1: "#22C55E", 2: "#B6BF32", 3: "#E6AF20"}.get(count, "#EF6464")


class ScheduleWorkspace:
    """Один открытый профиль и месячный кэш; не хранит секреты подключения."""

    def __init__(self, repository=None, api=None, *, today=None, demo=False):
        self.repository = repository if repository is not None else PostgresRepository()
        self.api = api if api is not None else ScheduleApiClient()
        self.today = today or date.today()
        self.selected_day = self.today
        self.group = "ВИС32"
        self.nickname = ""
        self.theme = "light"
        self.mobile_preview = False
        self.group_names = [self.group]
        self.groups_loaded = False
        self.entries = []
        self.boundary_entries = []
        self.boundary_coverage = None
        self.last_sync = None
        self.ready = False
        self.demo = demo

    def initialize(self):
        self.repository.initialize_schema()
        self.group = self.repository.selected_group() or "ВИС32"
        self.nickname = self.repository.local_nickname()
        self.theme = self.repository.ui_theme()
        self.mobile_preview = self.repository.mobile_preview()
        self.group_names = sorted(set([self.group, *self.repository.list_groups()]))
        self.reload()
        self.ready = True
        if self.entries and not self.month_loaded(self.selected_day):
            self.selected_day = max(entry.lesson_date for entry in self.entries)

    def reload(self):
        # Не заменяем видимый кэш частично, если один из запросов завершился ошибкой.
        entries = self.repository.current_schedule(self.group)
        last_sync = self.repository.last_successful_sync(self.group)
        boundary, coverage = self.repository.boundary_schedule(self.group)
        self.entries, self.last_sync = entries, last_sync
        self.boundary_entries, self.boundary_coverage = boundary, coverage

    def month_loaded(self, day: date) -> bool:
        return any(entry.lesson_date.strftime("%Y-%m") == day.strftime("%Y-%m")
                   for entry in self.entries)

    def day_count(self, day: date) -> int | None:
        if self.month_loaded(day):
            return sum(entry.lesson_date == day for entry in self.entries)
        if self.boundary_coverage and self.entries:
            first, last = self.boundary_coverage
            month_dates = [entry.lesson_date for entry in self.entries]
            first_week = week_dates(min(month_dates).replace(day=1))[0]
            # Последний день месяца, а не последний день с занятиями.
            next_month = (min(month_dates).replace(day=28) + timedelta(days=4)).replace(day=1)
            last_week = week_dates(next_month - timedelta(days=1))[-1]
            if first_week <= day <= last_week and first <= day <= last:
                return sum(entry.lesson_date == day for entry in self.boundary_entries)
        return None

    def day_entries(self):
        source = self.entries if self.month_loaded(self.selected_day) else self.boundary_entries
        return sorted((entry for entry in source if entry.lesson_date == self.selected_day),
                      key=lambda entry: (entry.start_time, entry.subject))

    def save_profile(self, nickname: str, group: str, theme: str):
        nickname, group = nickname.strip(), group.strip()
        if not nickname or len(nickname) > 50:
            raise ValueError("Укажите ник: от 1 до 50 символов.")
        if not group or len(group) > 100:
            raise ValueError("Укажите название группы: от 1 до 100 символов.")
        if theme not in ("light", "dark"):
            raise ValueError("Выберите светлую или тёмную тему.")
        if self.demo and group != self.group:
            raise ValueError("В деморежиме доступна только группа ВИС32.")
        if self.groups_loaded:
            canonical = next((name for name in self.group_names if name.casefold() == group.casefold()), None)
            if canonical is None:
                raise ValueError("Выберите группу из подсказок.")
            group = canonical
        self.repository.save_profile_settings(nickname, group, theme)
        changed_group = group != self.group
        self.nickname, self.group, self.theme = nickname, group, theme
        if changed_group:
            # Данные предыдущей группы никогда не показываются под новым названием.
            self.entries, self.boundary_entries = [], []
            self.boundary_coverage, self.last_sync = None, None
        self.reload()

    def save_mobile_preview(self, enabled: bool):
        self.repository.save_mobile_preview(bool(enabled))
        self.mobile_preview = bool(enabled)

    def load_group_catalog(self):
        if self.demo:
            self.group_names = [self.group]
            self.groups_loaded = True
            return
        groups = self.api.fetch_groups()
        self.group_names = sorted(set([self.group, *self.group_names, *(group.name for group in groups)]))
        self.groups_loaded = True

    def suggest_groups(self, query: str, limit: int = 20) -> list[str]:
        query = query.strip().casefold()
        return sorted((name for name in self.group_names if query in name.casefold()),
                      key=lambda name: (not name.casefold().startswith(query), name.casefold()))[:limit]

    def load_changes(self):
        versions = self.repository.latest_schedule_versions(self.group)
        month = self.selected_day.strftime("%Y-%m")
        versions = [version for version in versions if version.entries and
                    version.entries[0].lesson_date.strftime("%Y-%m") == month]
        changes = compare_schedules(versions[1].entries, versions[0].entries) if len(versions) >= 2 else []
        return versions, changes

    def synchronize(self) -> str:
        if not self.ready:
            raise ValueError("Сначала подключите PostgreSQL.")
        if self.demo:
            return "Деморежим: показан пример расписания."
        month = self.selected_day.strftime("%Y-%m")
        try:
            groups = self.api.fetch_groups()
            group = next((item for item in groups if item.name.casefold() == self.group.casefold()), None)
            if group is None:
                raise ScheduleApiError(f"Группа «{self.group}» не найдена в справочнике ДГТУ.")
            lessons = self.api.fetch_schedule(group.remote_id)
            selected = filter_schedule_month(lessons, month)
            if not selected:
                raise ScheduleApiError(f"В ответе нет занятий за {month}. Кэш сохранён.")
            # Не отключаем существующую защиту от подозрительного уменьшения ответа.
            previous_id = self.repository.current_snapshot_id(self.group)
            saved_id = self.repository.save_schedule(self.group, selected, full_response=lessons)
        except Exception as exc:
            try:
                self.repository.record_sync_failure(self.group, str(exc))
            except Exception:
                pass  # Ошибка журнала не должна скрывать исходную ошибку сети/БД.
            raise
        self.reload()
        if previous_id is None:
            return "Расписание загружено"
        return "Изменений нет" if previous_id == saved_id else "Расписание обновлено"

    def save_note(self, entry: ScheduleEntry, text: str):
        if not self.nickname:
            raise ValueError("Сначала задайте ник в профиле — повторно вводить его не потребуется.")
        if not text.strip():
            raise ValueError("Заметка не может быть пустой.")
        if not any(item.lesson_id == entry.lesson_id for item in self.entries):
            raise ValueError("Занятие уже не в текущем кэше. Скопируйте текст и обновите расписание.")
        self.repository.save_note(entry.lesson_id, text.strip(), self.nickname)
        self.reload()

    def delete_note(self, entry: ScheduleEntry):
        if entry.note_id is None:
            raise ValueError("У занятия нет сохранённой заметки.")
        if not self.repository.delete_note(entry.note_id):
            raise ValueError("Заметка уже удалена. Обновите расписание.")
        self.reload()
