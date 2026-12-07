"""Пилотный адаптивный клиент Always DSTU. Старая версия: main.py.

python flet_main.py --demo — демонстрационные данные без PostgreSQL и сети.
python flet_main.py        — существующая локальная PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import timedelta
from pathlib import Path

import flet as ft

from database import DatabaseUnavailable, ScheduleEntry
from demo_workspace import create_demo_workspace, create_demo_teacher_workspace
from schedule_api import ScheduleApiError
from schedule_workspace import ScheduleWorkspace, load_color, note_preview, week_dates
from teacher_workspace import TeacherWorkspace


MONTHS = ("", "январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август",
          "сентябрь", "октябрь", "ноябрь", "декабрь")
MONTH_DATES = ("", "января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
               "сентября", "октября", "ноября", "декабря")
WEEKDAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
DAY_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")

PALETTES = {
    "light": dict(bg="#F3F6FB", surface="#FFFFFF", text="#182A43", muted="#72829A",
                  accent="#3169DB", soft="#EAF0FF", note="#F0F6FF", line="#DFE7F2"),
    "dark": dict(bg="#111B2B", surface="#1A283D", text="#E9F0FC", muted="#9CAFC9",
                 accent="#8AB0FF", soft="#263D61", note="#20344E", line="#30435D"),
}


def event_for(action, *args):
    """Flet распознаёт именно async-обработчик, а не lambda с coroutine-результатом."""
    async def handler(_event):
        await action(*args)
    return handler


class AlwaysDSTUFlet:
    def __init__(self, page, workspace, teacher_workspace=None):
        self.page, self.workspace = page, workspace
        self.teacher_workspace = teacher_workspace if teacher_workspace is not None else (
            create_demo_teacher_workspace(workspace) if workspace.demo else TeacherWorkspace())
        self.route = "schedule"
        self.busy = False
        self.status = "Открываем сохранённое расписание…"
        self.status_kind = "busy"
        self.editor_entry = None
        self.note_field = None
        self.note_original = ""
        self.profile_fields = None
        self.profile_original = None
        self.compact = False
        self.comparison_versions = []
        self.changes = []
        self.group_dialog = None
        self.group_results = None
        self.group_query = None
        self.group_hint = None
        self.groups_loading = False
        self.teacher_dialog = None
        self.teacher_query = None
        self.teacher_results = None
        self.teacher_hint = None
        self.teachers_loading = False
        page.title = "Always DSTU · новый интерфейс"
        page.padding = 0
        page.spacing = 0
        page.theme = ft.Theme(color_scheme_seed="#3169DB", font_family="Segoe UI")
        page.window.width = 1180
        page.window.height = 820
        page.window.min_width = 360
        page.window.min_height = 560
        icon = Path(__file__).with_name("assets") / "icon.ico"
        if icon.is_file():
            page.window.icon = str(icon)
        page.on_resize = self.on_resize
        # Закрытие окна также защищает несохранённый текст, не только кнопка «Назад».
        page.window.prevent_close = True
        page.window.on_event = self.on_window_event

    @property
    def colors(self):
        return PALETTES[self.workspace.theme]

    @property
    def mobile_preview(self):
        return self.workspace.mobile_preview

    async def start(self):
        await self.perform(self.workspace.initialize, "Подключаем хранилище…")
        if self.workspace.ready:
            if self.workspace.demo:
                self.status = ""
            elif not self.workspace.nickname:
                self.status = "Задайте ник в профиле один раз, чтобы подписывать заметки."
                self.status_kind = "info"
                await self.navigate("profile")
            else:
                await self.synchronize(silent=True)
        self.render()

    async def perform(self, operation, status, *, success=None, notify=True):
        if self.busy:
            return False
        self.busy, self.status = True, status
        self.status_kind = "busy"
        self.render()
        ok = False
        try:
            result = await asyncio.to_thread(operation)
            self.status = success if success is not None else (result if isinstance(result, str) else "")
            self.status_kind = "success"
            ok = True
        except (DatabaseUnavailable, ScheduleApiError, ValueError, OSError) as exc:
            self.status = str(exc)
            self.status_kind = "error"
        except Exception:
            logging.exception("Ошибка нового клиента Always DSTU")
            self.status = "Не удалось завершить действие. Попробуйте ещё раз."
            self.status_kind = "error"
        finally:
            self.busy = False
            self.render()
        if ok and notify and self.status:
            self.page.show_dialog(ft.SnackBar(ft.Text(self.status), duration=2500))
        return ok

    def render(self):
        c = self.colors
        self.compact = self.mobile_preview or (self.page.width or 1180) < 800
        self.page.bgcolor = c["bg"]
        self.page.theme_mode = ft.ThemeMode.DARK if self.workspace.theme == "dark" else ft.ThemeMode.LIGHT
        if self.route == "note":
            content = self.note_view()
        elif self.route == "profile":
            content = self.profile_view()
        elif self.route == "changes":
            content = self.changes_view()
        elif self.route == "teacher":
            content = self.teacher_view()
        else:
            content = self.schedule_view()
        center = ft.Container(
            content=content, expand=True, padding=16 if self.compact else 32,
            alignment=ft.Alignment.TOP_CENTER,
        )
        body = ft.Row(
            [*([self.sidebar()] if not self.compact else []), center],
            expand=True, spacing=0, alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        status = ft.Container(
            ft.Row([
                ft.ProgressRing(width=14, height=14, stroke_width=2) if self.busy
                else ft.Icon(ft.Icons.ERROR_OUTLINE if self.status_kind == "error" else ft.Icons.INFO_OUTLINE,
                             size=16, color="#EF6464" if self.status_kind == "error" else c["muted"]),
                ft.Text(self.status, size=11, color=c["muted"], expand=True, max_lines=3),
            ], spacing=8), padding=ft.Padding.symmetric(horizontal=20, vertical=10),
        )
        # Успешный результат показываем коротким уведомлением, а не вечным подвалом.
        controls = [body]
        if self.busy or (self.status and self.status_kind in ("error", "info")):
            controls.append(status)
        if self.compact and self.route != "note":
            controls.append(ft.Row([
                ft.TextButton("Расписание", icon=ft.Icons.CALENDAR_MONTH_OUTLINED,
                              on_click=event_for(self.navigate, "schedule"), expand=True),
                ft.TextButton("Профиль", icon=ft.Icons.PERSON_OUTLINE,
                              on_click=event_for(self.navigate, "profile"), expand=True),
            ]))
        layout = ft.Column(controls, spacing=0, expand=True)
        if self.mobile_preview:
            layout = ft.Container(
                layout, width=420, bgcolor=c["bg"], border_radius=24,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            )
        self.page.controls = [ft.SafeArea(ft.Container(layout, alignment=ft.Alignment.TOP_CENTER,
                                                      expand=True), expand=True, disabled=self.busy)]
        self.page.update()

    def sidebar(self):
        c = self.colors
        return ft.Container(
            width=218, bgcolor=c["surface"], padding=24,
            content=ft.Column([
                ft.Row([ft.Icon(ft.Icons.SCHOOL_OUTLINED, color=c["accent"], size=27),
                        ft.Text("Always DSTU", size=18, weight=ft.FontWeight.W_700, color=c["text"])], spacing=10),
                ft.Container(height=28),
                ft.TextButton("Расписание", icon=ft.Icons.CALENDAR_MONTH_OUTLINED,
                              on_click=event_for(self.navigate, "schedule")),
                ft.TextButton("Профиль и настройки", icon=ft.Icons.PERSON_OUTLINE,
                              on_click=event_for(self.navigate, "profile")),
                ft.Container(expand=True),
                ft.Text("Новый интерфейс · Flet", color=c["muted"], size=11),
                ft.Text("Постепенный переход", color=c["muted"], size=11),
            ], spacing=12),
        )

    def heading(self, title, actions=()):
        return ft.Row([
            ft.Text(title, size=24 if self.compact else 30, weight=ft.FontWeight.W_700,
                    color=self.colors["text"], expand=True), *actions,
        ], spacing=2)

    def schedule_view(self):
        c, w = self.colors, self.workspace
        day = w.selected_day
        actions = [
            ft.IconButton(ft.Icons.TODAY_OUTLINED, tooltip="Перейти к сегодняшнему дню",
                          on_click=event_for(self.select_day, w.today)),
            ft.IconButton(ft.Icons.SYNC_ROUNDED, tooltip="Обновить расписание выбранного месяца",
                          on_click=event_for(self.synchronize), disabled=not w.ready),
        ]
        month_row = ft.Row([
            ft.Text(f"{MONTHS[day.month].capitalize()} {day.year}", size=16, color=c["text"],
                    weight=ft.FontWeight.W_600, expand=True),
            ft.IconButton(ft.Icons.CHEVRON_LEFT_ROUNDED, tooltip="Предыдущая неделя",
                          on_click=event_for(self.move_week, -1)),
            ft.IconButton(ft.Icons.CHEVRON_RIGHT_ROUNDED, tooltip="Следующая неделя",
                          on_click=event_for(self.move_week, 1)),
        ])
        days = []
        for item in week_dates(day):
            selected = item == day
            count = w.day_count(item)
            days.append(ft.Container(
                content=ft.Column([
                    ft.Container(width=18, height=3, border_radius=2,
                                 bgcolor=c["accent"] if item == w.today else ft.Colors.TRANSPARENT),
                    ft.Text(DAY_SHORT[item.weekday()], size=11, color=c["muted"]),
                    ft.Text(str(item.day), size=18, weight=ft.FontWeight.W_700, color=c["text"]),
                    ft.Text("—" if count is None else str(count), size=12, weight=ft.FontWeight.W_600,
                            color=load_color(count)),
                ], spacing=4, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding.symmetric(vertical=10), expand=True,
                bgcolor=c["soft"] if selected else None, border_radius=16,
                on_click=event_for(self.select_day, item),
                tooltip=f"{item:%d.%m.%Y}" + (" · Сегодня" if item == w.today else ""),
                ink=True,
            ))
        sync_label = "Нет сохранённых данных для этого месяца"
        if w.last_sync and w.month_loaded(day):
            sync_label = f"Последнее обновление: {w.last_sync:%d.%m в %H:%M}"
        if w.demo:
            sync_label = "Деморежим · данные вымышлены, сохраняются только до закрытия"
        entries = w.day_entries()
        cards = [self.lesson_card(entry) for entry in entries]
        if not cards:
            known = w.day_count(day) is not None
            cards = [ft.Container(ft.Column([
                ft.Icon(ft.Icons.EVENT_AVAILABLE_OUTLINED if known else ft.Icons.CLOUD_OFF_OUTLINED,
                        size=42, color=c["muted"]),
                ft.Text("На этот день занятий нет" if known else "Этот месяц ещё не загружен",
                        size=17, color=c["text"], text_align=ft.TextAlign.CENTER),
                ft.Text("Можно немного отдохнуть" if known else "Обновите расписание при подключении к интернету",
                        size=12, color=c["muted"], text_align=ft.TextAlign.CENTER),
                *([ft.TextButton("Повторить подключение к PostgreSQL", on_click=event_for(self.retry_storage))]
                  if not w.ready else []),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=14), padding=32,
                alignment=ft.Alignment.TOP_CENTER)]
        return ft.Container(max_width=980, expand=True, content=ft.Column([
            self.heading("Расписание", actions),
            ft.Text(sync_label, size=11, color=c["muted"]),
            ft.Container(height=4), month_row,
            ft.Row(days, spacing=4 if self.compact else 10),
            ft.Container(height=12),
            ft.Row([
                ft.Text(f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTH_DATES[day.month]}",
                        size=18, weight=ft.FontWeight.W_600, color=c["text"], expand=True),
                ft.TextButton("Изменения", icon=ft.Icons.HISTORY_ROUNDED,
                              on_click=event_for(self.open_changes), disabled=not w.ready),
            ], spacing=4),
            ft.ListView(cards, spacing=12, expand=True, padding=ft.Padding.only(top=6, bottom=12)),
        ], spacing=8))

    def lesson_card(self, entry):
        c = self.colors
        editable = isinstance(entry, ScheduleEntry)
        note = entry.note_text if editable else ""
        details = [
            ft.Text(entry.subject, color=c["text"], size=15, weight=ft.FontWeight.W_600),
            ft.TextButton(
                ft.Text(entry.teacher, color=c["accent"], size=12),
                on_click=event_for(self.open_teacher, entry.teacher),
                tooltip="Открыть расписание преподавателя",
                style=ft.ButtonStyle(padding=0, alignment=ft.Alignment.CENTER_LEFT),
            ) if entry.teacher.strip() else ft.Text("Преподаватель не указан", color=c["muted"], size=12),
            ft.Row([ft.Icon(ft.Icons.LOCATION_ON_OUTLINED, size=14, color=c["muted"]),
                    ft.Text(entry.room or "Аудитория не указана", color=c["muted"], size=12, expand=True)], spacing=4),
        ]
        if note:
            preview, shortened = note_preview(note)
            details.append(ft.Container(
                ft.Row([ft.Icon(ft.Icons.STICKY_NOTE_2_OUTLINED, color=c["accent"], size=17),
                        ft.Text(preview, size=12, color=c["text"], max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                        *([ft.Icon(ft.Icons.MORE_HORIZ_ROUNDED, size=20, color=c["accent"],
                                   tooltip="Есть продолжение — нажмите на пару, чтобы прочитать полностью")]
                          if shortened else []),
                        ], spacing=8),
                padding=12, bgcolor=c["note"], border_radius=12,
            ))
        else:
            details.append(ft.Text("Добавить заметку" if editable else "Соседний месяц · только просмотр",
                                   color=c["accent"] if editable else c["muted"], size=11))
        time_box = ft.Container(ft.Column([
            ft.Text(f"{entry.start_time:%H:%M}", color=c["accent"], size=13, weight=ft.FontWeight.W_700),
            ft.Text(f"{entry.end_time:%H:%M}", color=c["muted"], size=11),
        ], spacing=3, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            padding=10, width=64, border_radius=12, bgcolor=c["soft"])
        return ft.Container(
            ft.Row([time_box, ft.Column(details, spacing=9, expand=True)], spacing=14,
                   vertical_alignment=ft.CrossAxisAlignment.START),
            padding=16 if self.compact else 22, bgcolor=c["surface"], border_radius=20,
            on_click=event_for(self.open_note, entry) if editable else None,
            ink=editable, tooltip="Открыть заметку к занятию" if editable else None,
        )

    def note_view(self):
        c, entry = self.colors, self.editor_entry
        author = entry.author_name or "автор не указан"
        return ft.Container(max_width=900, expand=True, content=ft.Column([
            ft.Row([
                ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="Назад к расписанию",
                              on_click=event_for(self.navigate, "schedule")),
                ft.Text("Заметка", size=24, weight=ft.FontWeight.W_700, color=c["text"], expand=True),
                ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, tooltip="Удалить заметку",
                              visible=entry.note_id is not None, on_click=event_for(self.confirm_delete)),
                ft.FilledButton("Сохранить", icon=ft.Icons.CHECK_ROUNDED, on_click=event_for(self.save_note)),
            ], spacing=4),
            ft.Text(entry.subject, color=c["text"], size=17, weight=ft.FontWeight.W_600,
                    max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
            ft.Text(f"{entry.lesson_date:%d.%m.%Y} · {entry.start_time:%H:%M}–{entry.end_time:%H:%M}",
                    color=c["muted"], size=12),
            ft.Text(f"Сохранённая подпись: {author}" if entry.note_text else "Новая заметка",
                    size=11, color=c["muted"]),
            ft.Text(f"При сохранении: {self.workspace.nickname or 'задайте ник в профиле'}",
                    size=11, color=c["muted"]),
            ft.Container(self.note_field, expand=True, bgcolor=c["surface"], border_radius=20, padding=16),
        ], spacing=12))

    def changes_view(self):
        c = self.colors
        cards = []
        if len(self.comparison_versions) < 2:
            message = "Пока нечего сравнивать"
            detail = "Изменения появятся, когда будет сохранена новая версия расписания этого месяца."
        elif not self.changes:
            message, detail = "Изменений нет", "Занятия в двух сохранённых версиях совпадают."
        else:
            message = detail = ""
        for change in self.changes:
            label, color, icon = {
                "added": ("Добавлено", "#22C55E", ft.Icons.ADD_CIRCLE_OUTLINE),
                "cancelled": ("Отменено", "#EF6464", ft.Icons.EVENT_BUSY_OUTLINED),
                "changed": ("Изменено", "#E6AF20", ft.Icons.SWAP_HORIZ_ROUNDED),
            }[change.kind]
            entry = change.new or change.old
            blocks = [ft.Row([ft.Icon(icon, color=color, size=20),
                              ft.Text(label, color=color, size=13, weight=ft.FontWeight.W_600),
                              ft.Text(f"{entry.lesson_date:%d.%m.%Y}", color=c["muted"], size=12,
                                      expand=True, text_align=ft.TextAlign.RIGHT)])]
            for heading, lesson in (("Было", change.old), ("Стало", change.new)):
                if lesson is not None:
                    blocks.extend([
                        ft.Text(heading, size=11, color=c["muted"]),
                        ft.Text(f"{lesson.start_time:%H:%M}–{lesson.end_time:%H:%M} · {lesson.subject}",
                                color=c["text"], size=14, weight=ft.FontWeight.W_600),
                        ft.Text(f"{lesson.teacher or 'Преподаватель не указан'} · {lesson.room or 'Аудитория не указана'}",
                                color=c["muted"], size=12),
                    ])
            cards.append(ft.Container(ft.Column(blocks, spacing=8), bgcolor=c["surface"],
                                      border_radius=20, padding=18))
        if message:
            cards = [ft.Container(ft.Column([
                ft.Icon(ft.Icons.HISTORY_ROUNDED, size=40, color=c["muted"]),
                ft.Text(message, size=18, color=c["text"], text_align=ft.TextAlign.CENTER),
                ft.Text(detail, size=13, color=c["muted"], text_align=ft.TextAlign.CENTER),
            ], spacing=14, horizontal_alignment=ft.CrossAxisAlignment.CENTER), padding=24)]
        caption = "Сравнение двух последних сохранённых версий, не полный журнал за всё время."
        if len(self.comparison_versions) >= 2:
            current, previous = self.comparison_versions[:2]
            caption = (f"{previous.downloaded_at:%d.%m %H:%M} → {current.downloaded_at:%d.%m %H:%M}\n"
                       "Две последние сохранённые версии расписания.")
        return ft.Container(max_width=980, expand=True, content=ft.Column([
            ft.Row([
                ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="К расписанию",
                              on_click=event_for(self.navigate, "schedule")),
                ft.Text("Изменения", size=24, weight=ft.FontWeight.W_700, color=c["text"], expand=True),
            ]),
            ft.Text(caption, size=12, color=c["muted"]),
            ft.ListView(cards, expand=True, spacing=12, padding=ft.Padding.only(top=12, bottom=12)),
        ], spacing=12))

    async def open_changes(self):
        def read():
            self.comparison_versions, self.changes = self.workspace.load_changes()
        if await self.perform(read, "Загружаем изменения…", notify=False):
            self.route = "changes"
            self.render()

    def teacher_view(self):
        c, w = self.colors, self.teacher_workspace
        day = w.selected_day
        days = []
        for item in week_dates(day):
            count = w.day_count(item)
            days.append(ft.Container(ft.Column([
                ft.Container(width=18, height=3, border_radius=2,
                             bgcolor=c["accent"] if item == self.workspace.today else ft.Colors.TRANSPARENT),
                ft.Text(DAY_SHORT[item.weekday()], size=11, color=c["muted"]),
                ft.Text(str(item.day), size=17, weight=ft.FontWeight.W_700, color=c["text"]),
                ft.Text("—" if count is None else str(count), size=12, color=load_color(count)),
            ], spacing=4, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                expand=True, border_radius=16, padding=ft.Padding.symmetric(vertical=10),
                bgcolor=c["soft"] if item == day else None,
                tooltip=f"{item:%d.%m.%Y}", ink=True,
                on_click=event_for(self.select_teacher_day, item)))
        cards = []
        for entry in w.day_entries():
            cards.append(ft.Container(ft.Column([
                ft.Text(f"{entry.start_time:%H:%M}–{entry.end_time:%H:%M}", color=c["accent"], size=13,
                        weight=ft.FontWeight.W_700),
                ft.Text(entry.subject, color=c["text"], size=15, weight=ft.FontWeight.W_600),
                ft.Text(f"Группа: {entry.group_name or 'не указана'}", color=c["muted"], size=12),
                ft.Text(f"Аудитория: {entry.room or 'не указана'}", color=c["muted"], size=12),
            ], spacing=8), bgcolor=c["surface"], border_radius=20, padding=18))
        if not cards:
            text = "На этот день занятий нет" if w.day_count(day) is not None else "Этот месяц ещё не загружен"
            cards = [ft.Container(ft.Text(text, color=c["muted"], text_align=ft.TextAlign.CENTER), padding=24)]
        updated = (f"Последнее обновление: {w.snapshot.downloaded_at:%d.%m в %H:%M}"
                   if w.snapshot else "Для просмотра без интернета сначала загрузите этот месяц")
        if self.workspace.demo:
            updated = "Деморежим · вымышленные данные"
        return ft.Container(max_width=980, expand=True, content=ft.Column([
            ft.Row([
                ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="К расписанию группы",
                              on_click=event_for(self.navigate, "schedule")),
                ft.Text("Преподаватель", size=23, color=c["text"], weight=ft.FontWeight.W_700, expand=True),
                ft.IconButton(ft.Icons.SYNC_ROUNDED, tooltip="Обновить расписание преподавателя",
                              icon_color=c["accent"], on_click=event_for(self.refresh_teacher)),
            ], spacing=0),
            ft.Text(w.teacher.name, size=19, color=c["text"], weight=ft.FontWeight.W_600),
            *([ft.Text(w.teacher.department, size=12, color=c["muted"])] if w.teacher.department else []),
            ft.Text(updated, size=11, color=c["muted"]),
            ft.Row([
                ft.Text(f"{MONTHS[day.month].capitalize()} {day.year}", size=16, color=c["text"], expand=True),
                ft.IconButton(ft.Icons.CHEVRON_LEFT_ROUNDED, tooltip="Предыдущая неделя",
                              on_click=event_for(self.move_teacher_week, -1)),
                ft.IconButton(ft.Icons.CHEVRON_RIGHT_ROUNDED, tooltip="Следующая неделя",
                              on_click=event_for(self.move_teacher_week, 1)),
            ]),
            ft.Row(days, spacing=4 if self.compact else 10),
            ft.Text(f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTH_DATES[day.month]}", size=17,
                    color=c["text"], weight=ft.FontWeight.W_600),
            ft.ListView(cards, expand=True, spacing=12, padding=ft.Padding.only(top=6, bottom=12)),
        ], spacing=12))

    async def open_teacher(self, label):
        # Кнопка ФИО внутри карточки не должна открывать редактор заметки.
        if self.busy or self.route != "schedule":
            return
        candidates = []
        def read():
            nonlocal candidates
            candidates = self.teacher_workspace.candidates(label)
        if not await self.perform(read, "Ищем преподавателя…", notify=False):
            return
        if len(candidates) == 1:
            await self.choose_teacher(candidates[0])
        else:
            self.show_teacher_picker(label, candidates)

    def show_teacher_picker(self, label, candidates):
        self.teacher_query = ft.TextField(label="Фамилия или полное ФИО", value=label,
                                         on_change=self.filter_teachers)
        self.teacher_hint = ft.Text("Уточните преподавателя: по ФИО найдено несколько записей" if candidates
                                    else "Совпадение не найдено. Попробуйте фамилию или обновите справочник.", size=12)
        self.teacher_results = ft.ListView(expand=True, spacing=4)
        self.update_teacher_results(candidates)
        width = min(520, (420 if self.mobile_preview else (self.page.width or 1180)) - 80)
        self.teacher_dialog = ft.AlertDialog(
            modal=True, title=ft.Text("Выберите преподавателя"),
            content=ft.Container(ft.Column([self.teacher_query, self.teacher_hint, self.teacher_results],
                                           spacing=12, expand=True), width=width,
                                 height=max(220, min(380, (self.page.height or 820) - 280))),
            actions=[ft.TextButton("Обновить справочник", on_click=event_for(self.refresh_teachers)),
                     ft.TextButton("Отмена", on_click=event_for(self.cancel_teacher_picker))],
        )
        self.page.show_dialog(self.teacher_dialog)

    def update_teacher_results(self, teachers):
        self.teacher_results.controls = [ft.ListTile(title=ft.Text(teacher.name),
            subtitle=ft.Text(teacher.department) if teacher.department else None,
            on_click=event_for(self.choose_teacher, teacher)) for teacher in teachers[:30]]
        if not teachers:
            self.teacher_results.controls = [ft.Text("Нет подходящих преподавателей", size=13)]

    async def filter_teachers(self, _event):
        query = self.teacher_query.value.strip().casefold()
        teachers = [item for item in self.teacher_workspace.catalog if query in item.name.casefold()]
        self.update_teacher_results(teachers)
        self.page.update()

    async def refresh_teachers(self):
        if self.teachers_loading or self.teacher_dialog is None:
            return
        self.teachers_loading = True
        self.teacher_hint.value = "Обновляем справочник…"
        self.page.update()
        try:
            await asyncio.to_thread(self.teacher_workspace.refresh_catalog)
            if self.teacher_dialog:
                self.teacher_hint.value = "Выберите преподавателя"
                await self.filter_teachers(None)
        except (DatabaseUnavailable, ScheduleApiError, ValueError, OSError) as exc:
            if self.teacher_dialog:
                self.teacher_hint.value = str(exc)
                self.page.update()
        except Exception:
            logging.exception("Ошибка справочника преподавателей")
            if self.teacher_dialog:
                self.teacher_hint.value = "Не удалось обновить справочник. Попробуйте ещё раз."
                self.page.update()
        finally:
            self.teachers_loading = False

    async def cancel_teacher_picker(self):
        self.close_dialog()
        self.teacher_dialog = None

    async def choose_teacher(self, teacher):
        if self.teacher_dialog:
            await self.cancel_teacher_picker()
        if await self.perform(lambda: self.teacher_workspace.select(teacher, self.workspace.selected_day),
                              "Открываем расписание преподавателя…", notify=False):
            self.route = "teacher"
            self.render()
            # Уже сохранённый месяц открывается немедленно без обязательного запроса.
            if self.teacher_workspace.snapshot is None:
                await self.refresh_teacher(silent=True)

    async def refresh_teacher(self, silent=False):
        await self.perform(self.teacher_workspace.synchronize, "Обновляем расписание преподавателя…", notify=not silent)

    async def select_teacher_day(self, day):
        if self.busy:
            return
        w = self.teacher_workspace
        previous_month = w.selected_day.strftime("%Y-%m")
        w.selected_day = day
        if day.strftime("%Y-%m") != previous_month:
            w.snapshot = None
            await self.perform(w.load_cached_month, "Открываем сохранённый месяц…", notify=False)
        self.render()

    async def move_teacher_week(self, offset):
        await self.select_teacher_day(self.teacher_workspace.selected_day + timedelta(days=7 * offset))

    def profile_view(self):
        c, w = self.colors, self.workspace
        if self.profile_fields is None:
            self.prepare_profile()
        nick, group, dark = self.profile_fields
        return ft.Container(max_width=720, expand=True, content=ft.Column([
            self.heading("Профиль"),
            ft.ListView([
                ft.Text("Локальный профиль без регистрации. Ник вводится один раз и подписывает новые изменения заметок.",
                        color=c["muted"], size=13),
                ft.Container(ft.Column([nick, group, dark], spacing=20,
                                       horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                             bgcolor=c["surface"], border_radius=20, padding=24),
                ft.FilledButton("Сохранить настройки", icon=ft.Icons.CHECK_ROUNDED,
                                on_click=event_for(self.save_profile), disabled=not w.ready),
                ft.Text("Нажмите на группу и выберите её из подсказок. Доступные без интернета группы также будут в списке.",
                        color=c["muted"], size=12),
                ft.Divider(color=c["line"]),
                ft.Switch(label="Мобильный вид на компьютере", value=self.mobile_preview,
                          on_change=self.toggle_preview, disabled=not w.ready),
                ft.Text("Узкий макет включается автоматически при уменьшении окна. Этот переключатель ограничивает ширину для проверки на ПК.",
                        color=c["muted"], size=12),
                ft.Text("Нажмите на ФИО в карточке пары, чтобы открыть расписание преподавателя. Аналитика и архив заметок остаются в прежней версии.",
                        color=c["muted"], size=12),
                ft.Text("Заметки локальные. Между устройствами не синхронизируются.", color=c["muted"], size=12),
            ], spacing=22, expand=True, padding=ft.Padding.only(top=12, bottom=20)),
        ], spacing=12))

    def prepare_profile(self):
        w = self.workspace
        self.profile_fields = (
            ft.TextField(value=w.nickname, label="Никнейм", max_length=50),
            ft.TextField(value=w.group, label="Учебная группа", max_length=100,
                         read_only=True, on_click=event_for(self.open_group_picker),
                         suffix=ft.IconButton(ft.Icons.SEARCH_ROUNDED, tooltip="Найти учебную группу",
                                              on_click=event_for(self.open_group_picker))),
            ft.Switch(label="Тёмная тема", value=w.theme == "dark"),
        )
        self.profile_original = (w.nickname, w.group, w.theme == "dark")

    async def open_group_picker(self):
        if self.busy or self.group_dialog is not None:
            return
        self.group_query = ft.TextField(
            label="Поиск группы", hint_text="Например, ВИС", autofocus=True,
            prefix_icon=ft.Icons.SEARCH_ROUNDED, on_change=self.filter_groups,
        )
        self.group_results = ft.ListView(expand=True, spacing=2)
        self.group_hint = ft.Text("Начните вводить название или выберите группу ниже", size=12,
                                  color=self.colors["muted"])
        width = min(520, (420 if self.mobile_preview else (self.page.width or 1180)) - 80)
        height = max(220, min(380, (self.page.height or 820) - 280))
        self.group_dialog = ft.AlertDialog(
            title=ft.Text("Учебная группа"), modal=True,
            content=ft.Container(ft.Column([self.group_query, self.group_hint, self.group_results],
                                           spacing=12, expand=True), width=width, height=height),
            actions=[ft.TextButton("Обновить список", on_click=event_for(self.refresh_group_picker)),
                     ft.TextButton("Отмена", on_click=event_for(self.dismiss_group_picker))],
            on_dismiss=self.group_picker_dismissed,
        )
        self.refresh_group_results()
        self.page.show_dialog(self.group_dialog)
        if not self.workspace.groups_loaded:
            await self.refresh_group_picker()

    def refresh_group_results(self):
        names = self.workspace.suggest_groups(self.group_query.value or "")
        self.group_results.controls = [ft.ListTile(
            title=ft.Text(name),
            trailing=ft.Icon(ft.Icons.CHECK_ROUNDED, size=18) if name == self.profile_fields[1].value else None,
            on_click=event_for(self.choose_group, name),
        ) for name in names]
        if not names:
            self.group_results.controls = [ft.Text("Группы не найдены. Проверьте название или обновите список.", size=13)]

    async def filter_groups(self, _event):
        if self.group_dialog is not None:
            self.refresh_group_results()
            self.page.update()

    async def refresh_group_picker(self):
        if self.group_dialog is None:
            return
        self.group_hint.value = "Загружаем список ДГТУ…"
        self.page.update()
        if self.groups_loading:
            return
        self.groups_loading = True
        try:
            await asyncio.to_thread(self.workspace.load_group_catalog)
            hint = "Выберите группу из списка" if not self.workspace.demo else "В деморежиме доступна ВИС32"
        except (ScheduleApiError, OSError):
            hint = "Не удалось загрузить список. Показаны сохранённые группы; можно повторить попытку."
        except Exception:
            logging.exception("Ошибка справочника групп")
            hint = "Не удалось загрузить список. Попробуйте ещё раз."
        finally:
            self.groups_loading = False
        if self.group_dialog is not None:
            self.group_hint.value = hint
            self.refresh_group_results()
            self.page.update()

    async def choose_group(self, name):
        self.profile_fields[1].value = name
        await self.dismiss_group_picker()
        self.render()

    async def dismiss_group_picker(self):
        self.close_dialog()
        self.group_dialog = None

    async def group_picker_dismissed(self, _event):
        # Не очищаем ссылку на новый диалог, если событие старого пришло позднее.
        if self.group_dialog is not None and _event.control is self.group_dialog:
            self.group_dialog = None

    def dirty(self):
        if self.route == "note":
            return self.note_field.value != self.note_original
        if self.route == "profile" and self.profile_fields:
            return tuple(field.value for field in self.profile_fields) != self.profile_original
        return False

    async def navigate(self, route):
        if self.busy or self.route == route:
            return
        if self.dirty():
            self.confirm("Не сохранять изменения?", "Введённый текст будет потерян.",
                         "Не сохранять", event_for(self.navigate_confirmed, route))
            return
        await self.navigate_confirmed(route)

    async def navigate_confirmed(self, route):
        self.close_dialog()
        self.route = route
        if route == "profile":
            self.prepare_profile()
        self.render()

    async def open_note(self, entry):
        if self.busy:
            return
        self.editor_entry = entry
        self.note_original = entry.note_text
        self.note_field = ft.TextField(
            value=entry.note_text, multiline=True, expand=True, fit_parent_size=True,
            border=ft.NoInputBorder(), hint_text="Что нужно запомнить к этой паре?",
            text_size=15, content_padding=8,
        )
        self.route = "note"
        self.render()

    async def save_note(self):
        if await self.perform(lambda: self.workspace.save_note(self.editor_entry, self.note_field.value or ""),
                              "Сохраняем заметку…", success="Заметка сохранена локально."):
            self.route = "schedule"
            self.render()

    async def save_profile(self):
        nick, group, dark = self.profile_fields
        if await self.perform(lambda: self.workspace.save_profile(nick.value or "", group.value or "",
                                                                 "dark" if dark.value else "light"),
                              "Сохраняем профиль…", success="Профиль сохранён."):
            self.prepare_profile()
            self.render()

    async def synchronize(self, silent=False):
        await self.perform(self.workspace.synchronize, "Обновляем расписание…", notify=not silent)

    async def retry_storage(self):
        await self.start()

    async def select_day(self, day):
        if not self.busy:
            self.workspace.selected_day = day
            self.render()

    async def move_week(self, offset):
        await self.select_day(self.workspace.selected_day + timedelta(days=7 * offset))

    async def toggle_preview(self, event):
        await self.perform(lambda: self.workspace.save_mobile_preview(event.control.value),
                           "Сохраняем вид…", success="", notify=False)

    async def on_resize(self, _event):
        # Текстовые поля не пересоздаются: изменение размера не теряет черновик.
        self.render()

    def confirm(self, title, text, action, callback):
        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text(title), content=ft.Text(text),
            actions=[ft.TextButton("Отмена", on_click=event_for(self.cancel_dialog)),
                     ft.TextButton(action, on_click=callback)],
        ))

    def close_dialog(self):
        self.page.pop_dialog()

    async def cancel_dialog(self):
        self.close_dialog()

    async def confirm_delete(self):
        self.confirm("Удалить заметку?", "Восстановить её после удаления не получится.",
                     "Удалить", event_for(self.delete_note))

    async def delete_note(self):
        self.close_dialog()
        if await self.perform(lambda: self.workspace.delete_note(self.editor_entry),
                              "Удаляем заметку…", success="Заметка удалена."):
            self.route = "schedule"
            self.render()

    async def on_window_event(self, event):
        if event.type != ft.WindowEventType.CLOSE:
            return
        if self.busy:
            self.status = "Дождитесь завершения операции перед закрытием."
            self.render()
        elif self.dirty():
            self.confirm("Закрыть без сохранения?", "Введённый текст будет потерян.",
                         "Закрыть", event_for(self.close_window))
        else:
            await self.close_window()

    async def close_window(self):
        await self.page.window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Не подключаться к PostgreSQL и API")
    args = parser.parse_args()

    async def start(page: ft.Page):
        workspace = create_demo_workspace() if args.demo else ScheduleWorkspace()
        app = AlwaysDSTUFlet(page, workspace)
        await app.start()

    ft.run(start, assets_dir=str(Path(__file__).with_name("assets")))


if __name__ == "__main__":
    main()
