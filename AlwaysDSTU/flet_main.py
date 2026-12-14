"""Пилотный адаптивный клиент Always DSTU. Старая версия: main.py.

python flet_main.py --demo — демонстрационные данные без PostgreSQL и сети.
python flet_main.py        — существующая локальная PostgreSQL.
python flet_main.py --storage files — файловый кэш без локального сервера БД.
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
from copy import copy
import logging
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

import flet as ft

from database import DatabaseUnavailable, ScheduleEntry
from demo_workspace import create_demo_workspace, create_demo_teacher_workspace
from schedule_api import ScheduleApiError
from schedule_workspace import ScheduleWorkspace, load_color, note_preview, week_dates
from teacher_workspace import TeacherWorkspace
from cloud_api import CloudApiError, CloudClient, CloudConfig
from cloud_notes import CloudNotes
from cloud_storage import PostgresCloudStore, WindowsSessionStore
from file_repository import AtomicDocument, FileRepository, FileTeacherRepository, FileCloudStore
from note_images import NoteImages, ImageFiles, prepare_photo, MAX_IMAGES
from widget_snapshot import widget_snapshot, teacher_widget_snapshot
from calendar_export import export_calendar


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
    def __init__(self, page, workspace, teacher_workspace=None, cloud=None, widget=None):
        self.page, self.workspace = page, workspace
        self.widget = widget
        self.widget_message = "Расписание из кэша, без текста заметок и фотографий."
        self.widget_theme = "system"
        self.widget_theme_field = None
        self.widget_failed = False
        self.widget_teacher = None
        self.widget_source_ready = widget is None or not hasattr(workspace.repository, "widget_teacher_month")
        self.mini_window = None
        self.mini_day = None
        self.cloud = cloud
        self.cloud_ready = False
        self.cloud_message = "Облако ещё не подключено"
        self.editor_cloud_note = None
        self.notes_entry = None
        self.cloud_task = None
        self.photo_additions = []
        self.photo_removals = set()
        self.photo_previews = OrderedDict()
        self.photo_errors = set()
        self.photo_loading = set()
        self.photo_task = None
        self.photo_prefetch_enabled = True
        self.closing = False
        self.native_mobile = getattr(page,"platform",None) in (ft.PagePlatform.ANDROID,ft.PagePlatform.IOS)
        self.app_active = True
        self.album_note_id = None
        self.album_dialog = None
        self.viewer = None
        self.viewed_photo = None
        self.gallery = []
        self.gallery_index = 0
        self.photo_request = 0
        self.photo_loading_full = False
        self.photo_message = ""
        self.photo_saving = False
        self.photo_scale = 1.0
        self.photo_drag = None
        self.help_checkbox = ft.Checkbox(label="Больше не показывать", value=False)
        self.help_open = False
        self.calendar_month = None
        self.calendar_teacher = False
        self.refreshing = False
        self.refresh_label = ""
        self.pending_teacher = None
        self.pending_cloud = False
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
        page.title = "Always DSTU"
        ru = ft.Locale("ru", "RU")
        page.locale_configuration = ft.LocaleConfiguration(supported_locales=[ru], current_locale=ru)
        page.padding = 0
        page.spacing = 0
        page.theme = ft.Theme(color_scheme_seed="#3169DB", font_family="Segoe UI")
        if not self.native_mobile:
            page.window.width = 1180
            page.window.height = 820
            page.window.min_width = 360
            page.window.min_height = 560
            icon = Path(__file__).with_name("assets") / "icon.ico"
            if icon.is_file():
                page.window.icon = str(icon)
        page.on_resize = self.on_resize
        # Закрытие окна также защищает несохранённый текст, не только кнопка «Назад».
        if self.native_mobile:
            page.on_app_lifecycle_state_change=self.on_mobile_lifecycle
        else:
            page.window.prevent_close = True
            page.window.on_event = self.on_window_event
            page.on_keyboard_event = self.photo_key

    @property
    def colors(self):
        return PALETTES[self.workspace.theme]

    @property
    def mobile_preview(self):
        return self.workspace.mobile_preview

    async def start(self):
        await self.perform(self.workspace.initialize, "Подключаем хранилище…")
        if self.widget is not None:
            if self.workspace.ready and hasattr(self.workspace.repository, "widget_teacher_month"):
                try:
                    self.widget_teacher = await asyncio.to_thread(self.workspace.repository.widget_teacher_month)
                    self.widget_source_ready = True
                    await self.publish_widget()
                except (DatabaseUnavailable, OSError, ValueError):
                    self.widget_message = "Не удалось восстановить источник виджета. Выберите его заново."
                    self.widget_failed = True
            try:
                theme=await self.widget.get_theme()
                if theme in ("system","light","dark"):
                    self.widget_theme=theme
            except Exception:
                self.widget_message="Не удалось прочитать тему виджета. Повторите выбор темы в профиле."
        if self.workspace.ready:
            if hasattr(self.workspace.repository, "help_hidden"):
                try:
                    hidden = await asyncio.to_thread(self.workspace.repository.help_hidden)
                    self.help_checkbox.value = hidden
                    self.help_open = not hidden
                except (DatabaseUnavailable, OSError, ValueError):
                    self.help_open = True
            if self.cloud:
                self.cloud_ready = await self.perform(self.cloud.initialize, "Открываем кэш общих заметок…", notify=False)
            if self.workspace.demo:
                self.status = ""
            elif not self.workspace.nickname:
                self.status = "Задайте ник в профиле один раз, чтобы подписывать заметки."
                self.status_kind = "info"
                await self.navigate("profile")
            else:
                await self.synchronize(silent=True)
        self.render()
        if self.cloud_ready and self.cloud_task is None:
            self.cloud_task = asyncio.create_task(self.cloud_loop())

    async def cloud_loop(self):
        # Повтор после восстановления сети; без сетевых операций во время ввода текста.
        try:
            while True:
                await asyncio.sleep(45)
                if (self.app_active and not self.busy and not self.refreshing and not self.gallery and self.workspace.nickname and self.route in ("schedule", "notes")
                        and not self.dirty()):
                    await self.sync_cloud(silent=True)
        except asyncio.CancelledError:
            pass

    async def perform(self, operation, status, *, success=None, notify=True, background=False):
        if self.busy or (background and self.refreshing):
            return False
        if background:
            self.refreshing, self.refresh_label = True, status
        else:
            self.busy, self.status = True, status
            self.status_kind = "busy"
        self.render()
        ok = False
        try:
            result = await asyncio.to_thread(operation)
            self.status = success if success is not None else (result if isinstance(result, str) else "")
            self.status_kind = "success"
            ok = True
        except (DatabaseUnavailable, ScheduleApiError, CloudApiError, ValueError, OSError) as exc:
            self.status = str(exc)
            self.status_kind = "error"
        except Exception:
            logging.exception("Ошибка нового клиента Always DSTU")
            self.status = "Не удалось завершить действие. Попробуйте ещё раз."
            self.status_kind = "error"
        finally:
            if background:
                self.refreshing, self.refresh_label = False, ""
            else:
                self.busy = False
            self.render()
        widget_ok=await self.publish_widget()
        if background and not self.closing:
            teacher, self.pending_teacher = self.pending_teacher, None
            if teacher and self.route == "teacher" and self.teacher_workspace.teacher == teacher:
                await self.refresh_teacher(silent=True)
            if self.pending_cloud and not self.refreshing:
                self.pending_cloud = False
                await self.sync_cloud(silent=True)
        if self.gallery or self.help_open or self.calendar_month or self.busy:
            return ok
        if ok and self.widget is not None and self.workspace.ready and not widget_ok and notify:
            self.page.show_dialog(ft.SnackBar(ft.Text("Данные приложения сохранены, но виджет не обновился. Проверьте раздел «Виджет» в профиле."),duration=4500))
        elif ok and notify and self.status:
            self.page.show_dialog(ft.SnackBar(ft.Text(self.status), duration=2500))
        return ok

    async def publish_widget(self):
        if self.widget is None or not self.workspace.ready:
            return False
        if not self.widget_source_ready:
            return True  # До восстановления источника не заменять преподавателя группой.
        try:
            snapshot = (teacher_widget_snapshot(self.widget_teacher, self.workspace.theme)
                        if self.widget_teacher else widget_snapshot(self.workspace, self.cloud if self.cloud_ready else None))
            result=await self.widget.publish(snapshot)
            if result is False:
                raise ValueError("Widget update was not confirmed")
            self.widget_failed=False
            self.widget_message="Стрелки меняют день. Нажмите на дату, чтобы вернуться к сегодняшнему дню."
            return True
        except Exception as exc:
            # Не сбрасывать основной кэш и не выдавать проблему виджета за потерю заметок.
            self.widget_message = "Виджет не обновился. Откройте приложение повторно; данные расписания сохранены."
            self.widget_failed=True
            logging.warning("Не обновлён виджет: %s",type(exc).__name__)
            return False

    async def change_widget_theme(self,event):
        selected=event.control.value
        if self.widget is None or selected not in ("system","light","dark"):
            return
        try:
            await self.widget.set_theme(selected)
            self.widget_theme=selected
            self.widget_message="Тема виджета сохранена. Она не меняет тему приложения."
        except Exception:
            self.widget_message="Не удалось сохранить тему виджета. Повторите выбор."
        if self.widget_theme_field:
            self.widget_theme_field.value=self.widget_theme
        self.render()

    def widget_profile_controls(self):
        if self.widget is None:
            return []
        if self.widget_theme_field is None:
            self.widget_theme_field=ft.Dropdown(label="Тема виджета",value=self.widget_theme,
                options=[ft.DropdownOption(key="system",text="Как в системе"),
                         ft.DropdownOption(key="light",text="Светлая"),ft.DropdownOption(key="dark",text="Тёмная")],
                on_select=self.change_widget_theme)
        self.widget_theme_field.value=self.widget_theme
        source = self.widget_teacher.teacher.name if self.widget_teacher else self.workspace.group
        return [ft.Text("Виджет",size=19,weight=ft.FontWeight.W_600),
                ft.Text(f"Расписание · {source}", size=14, color=self.colors["text"]),
                  *([ft.TextButton("Вернуть расписание группы", disabled=self.refreshing,
                                   on_click=event_for(self.set_widget_source, False))]
                  if self.widget_teacher or not self.widget_source_ready else []),
                self.widget_theme_field,
                ft.FilledTonalButton("Добавить на рабочий стол",icon=ft.Icons.WIDGETS_OUTLINED,on_click=event_for(self.add_home_widget)),
                ft.Text(self.widget_message,color="#EF6464" if self.widget_failed else self.colors["muted"],size=12)]

    async def add_home_widget(self):
        if self.widget is None or self.busy:
            return
        await self.publish_widget()
        try:
            state=await self.widget.pin()
            self.widget_message=("Подтвердите добавление в окне Android. Если отменили — можно повторить."
                if state=="requested" else "Зажмите свободное место на рабочем столе → Виджеты → Always DSTU → Расписание.")
        except Exception:
            self.widget_message="Добавьте вручную: рабочий стол → Виджеты → Always DSTU → Расписание."
        self.render()

    def render(self):
        c = self.colors
        self.compact = self.mobile_preview or (self.page.width or 1180) < 800
        if self.gallery:
            self.page.bgcolor = "#0C111B"
            self.page.controls = [ft.SafeArea(self.photo_view(), expand=True)]
            self.page.update()
            return
        if self.mini_window is not None:
            self.page.bgcolor = c["bg"]
            self.page.controls = [self.mini_view()]
            self.page.update()
            return
        self.page.bgcolor = c["bg"]
        self.page.theme_mode = ft.ThemeMode.DARK if self.workspace.theme == "dark" else ft.ThemeMode.LIGHT
        if self.help_open:
            content = self.help_view()
        elif self.calendar_month:
            content = self.calendar_view()
        elif self.route == "note":
            content = self.note_view()
        elif self.route == "notes":
            content = self.notes_view()
        elif self.route == "conflicts":
            content = self.conflicts_view()
        elif self.route == "profile":
            content = self.profile_view()
        elif self.route == "changes":
            content = self.changes_view()
        elif self.route == "teacher":
            content = self.teacher_view()
        else:
            content = self.schedule_view()
        overlay = self.help_open or self.calendar_month is not None
        if not self.help_open and (self.calendar_month or self.route in ("schedule", "teacher")):
            content = self.swipe_surface(content)
        center = ft.Container(
            content=content, expand=True, padding=16 if self.compact else 32,
            alignment=ft.Alignment.TOP_CENTER,
        )
        body = ft.Row(
            [*([self.sidebar()] if not self.compact and not overlay else []), center],
            expand=True, spacing=0, alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        status = ft.Container(
            ft.Row([
                ft.ProgressRing(width=14, height=14, stroke_width=2) if self.busy or self.refreshing
                else ft.Icon(ft.Icons.ERROR_OUTLINE if self.status_kind == "error" else ft.Icons.INFO_OUTLINE,
                             size=16, color="#EF6464" if self.status_kind == "error" else c["muted"]),
                ft.Text(self.refresh_label if self.refreshing and not self.busy else self.status,
                        size=11, color=c["muted"], expand=True, max_lines=3),
            ], spacing=8), padding=ft.Padding.symmetric(horizontal=20, vertical=10),
        )
        # Успешный результат показываем коротким уведомлением, а не вечным подвалом.
        controls = [body]
        if not overlay and (self.busy or self.refreshing or (self.status and self.status_kind in ("error", "info"))):
            controls.append(status)
        if self.compact and self.route != "note" and not overlay:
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
        self.queue_photo_previews()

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
            ], spacing=12),
        )

    def heading(self, title, actions=()):
        return ft.Row([
            ft.Text(title, size=24 if self.compact else 30, weight=ft.FontWeight.W_700,
                    color=self.colors["text"], expand=True), *actions,
        ], spacing=2)

    def month_button(self, day, *, teacher=False):
        return ft.TextButton(
            f"{MONTHS[day.month].capitalize()} {day.year}",
            icon=ft.Icons.CALENDAR_MONTH_OUTLINED, tooltip="Выбрать день в календаре",
            on_click=event_for(self.open_calendar, teacher),
            style=ft.ButtonStyle(padding=4, alignment=ft.Alignment.CENTER_LEFT), expand=True)

    def schedule_menu(self, teacher=False):
        def item(label, icon, action, *args):
            return ft.PopupMenuItem(content=label, icon=icon, on_click=event_for(action, *args))
        items = []
        if not teacher:
            items.append(item("Найти преподавателя", ft.Icons.PERSON_SEARCH_OUTLINED, self.open_teacher, ""))
        if self.widget is not None and not teacher:
            items.append(ft.PopupMenuItem(content="Показать группу в виджете", icon=ft.Icons.WIDGETS_OUTLINED,
                                         disabled=self.refreshing, on_click=event_for(self.set_widget_source, False)))
        if not self.native_mobile:
            items.append(item("Мини-окно поверх других окон", ft.Icons.PICTURE_IN_PICTURE_ALT, self.open_mini))
        items.extend([
            item("Сохранить месяц · ICS", ft.Icons.CALENDAR_MONTH_OUTLINED, self.save_calendar, teacher, "ics"),
            item("Сохранить месяц · XML", ft.Icons.DOWNLOAD_OUTLINED, self.save_calendar, teacher, "xml")])
        return ft.PopupMenuButton(items=items, icon=ft.Icons.MORE_VERT, tooltip="Действия с расписанием")

    async def save_calendar(self, teacher, fmt):
        workspace = self.teacher_workspace if teacher else self.workspace
        month = workspace.selected_day.strftime("%Y-%m")
        if teacher:
            entries = workspace.snapshot.lessons if workspace.snapshot else []
            source = workspace.teacher.name
        else:
            entries, source = workspace.entries, workspace.group
        try:
            data = export_calendar(entries, source, month, fmt)
            result = await ft.FilePicker().save_file(dialog_title="Сохранить расписание за месяц",
                file_name=f"AlwaysDSTU-{month}.{fmt}", src_bytes=data)
            if result:
                self.page.show_dialog(ft.SnackBar(ft.Text("Расписание сохранено")))
        except ValueError as exc:
            self.page.show_dialog(ft.SnackBar(ft.Text(str(exc))))
        except Exception:
            self.page.show_dialog(ft.SnackBar(ft.Text("Не удалось сохранить файл. Выберите другую папку.")))

    async def set_widget_source(self, teacher):
        if not self.widget or self.busy or self.refreshing:
            return
        snapshot = self.teacher_workspace.snapshot if teacher else None
        if teacher and snapshot is None:
            self.page.show_dialog(ft.SnackBar(ft.Text("Сначала загрузите месяц преподавателя.")))
            return
        def save():
            self.workspace.repository.save_widget_teacher(snapshot.teacher.remote_id if snapshot else None)
            self.widget_teacher = snapshot
            self.widget_source_ready = True
        await self.perform(save, "Сохраняем источник…", success="Источник виджета сохранён")

    async def open_mini(self):
        if self.native_mobile or self.mini_window is not None or self.route not in ("teacher", "schedule"):
            return
        window = self.page.window
        self.mini_window = {key: getattr(window, key, False) for key in
                            ("width", "height", "min_width", "min_height", "maximized", "always_on_top")}
        self.mini_day = (self.teacher_workspace if self.route == "teacher" else self.workspace).selected_day
        window.maximized = False
        window.min_width, window.min_height = 300, 225
        window.width, window.height = 380, 420
        window.always_on_top = True
        self.render()

    async def close_mini(self):
        if self.mini_window is not None:
            for key, value in self.mini_window.items():
                setattr(self.page.window, key, value)
            self.mini_window = self.mini_day = None
            self.render()

    async def move_mini(self, offset):
        self.mini_day = self.mini_day + timedelta(days=offset) if offset else date.today()
        self.render()

    def mini_view(self):
        c, day = self.colors, self.mini_day
        teacher = self.route == "teacher"
        w = self.teacher_workspace if teacher else self.workspace
        source = w.teacher.name if teacher else w.group
        entries = (w.snapshot.lessons if w.snapshot else []) if teacher else (
            w.entries if w.month_loaded(day) else w.boundary_entries)
        cards = []
        for entry in sorted((e for e in entries if e.lesson_date == day), key=lambda e: e.start_time):
            details = " · ".join(filter(None, (entry.group_name if teacher else entry.teacher, entry.room)))
            cards.append(ft.Container(ft.Row([
                ft.Text(f"{entry.start_time:%H:%M}\n{entry.end_time:%H:%M}", color=c["accent"], size=12),
                ft.Column([ft.Text(entry.subject, color=c["text"], weight=ft.FontWeight.W_600, size=13),
                           ft.Text(details, color=c["muted"], size=12)], spacing=3, expand=True)
            ], spacing=12), padding=12, border_radius=14, bgcolor=c["surface"]))
        if not cards:
            known = w.day_count(day) is not None
            cards = [ft.Column([ft.Icon(ft.Icons.COFFEE_OUTLINED if known else ft.Icons.CLOUD_OFF_OUTLINED,
                                        size=40, color=c["accent"]),
                                ft.Text("Свободный день" if known else "Нет данных на этот день", color=c["muted"])],
                               horizontal_alignment=ft.CrossAxisAlignment.CENTER)]
        return ft.Container(ft.Column([
            ft.Row([ft.Text(source, expand=True, weight=ft.FontWeight.W_700, color=c["text"],
                            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.IconButton(ft.Icons.OPEN_IN_FULL, tooltip="Вернуть полное окно", on_click=event_for(self.close_mini))]),
            ft.Row([ft.IconButton(ft.Icons.CHEVRON_LEFT_ROUNDED, on_click=event_for(self.move_mini, -1)),
                    ft.TextButton(f"{DAY_SHORT[day.weekday()]}, {day.day} {MONTH_DATES[day.month]}",
                                  expand=True, tooltip="Сегодня", on_click=event_for(self.move_mini, 0)),
                    ft.IconButton(ft.Icons.CHEVRON_RIGHT_ROUNDED, on_click=event_for(self.move_mini, 1))]),
            ft.ListView(cards, expand=True, spacing=6)
        ], expand=True, spacing=4), padding=12, expand=True)

    def swipe_surface(self, content):
        start = None
        route, month = self.route, self.calendar_month
        async def begin(event):
            nonlocal start
            start = event.global_position.x
        async def end(event):
            nonlocal start
            origin, start = start, None
            if (self.busy or self.help_open or self.gallery or origin is None or
                    (route, month) != (self.route, self.calendar_month)):
                return
            dx = event.global_position.x - origin
            if abs(dx) < 44 and abs(event.velocity.x) < 420:
                return
            step = 1 if (dx if abs(dx) >= 44 else event.velocity.x) < 0 else -1
            if month:
                await self.shift_calendar(step)
            elif route == "teacher":
                await self.select_teacher_day(self.teacher_workspace.selected_day + timedelta(days=step))
            else:
                await self.select_day(self.workspace.selected_day + timedelta(days=step))
        return ft.GestureDetector(content=ft.Container(content, bgcolor=ft.Colors.TRANSPARENT, expand=True),
                                  expand=True, on_horizontal_drag_start=begin,
                                  on_horizontal_drag_end=end)

    async def open_calendar(self, teacher=False):
        self.calendar_teacher = teacher
        workspace = self.teacher_workspace if teacher else self.workspace
        self.calendar_month = workspace.selected_day.replace(day=1)
        self.render()

    async def close_calendar(self):
        self.calendar_month = None
        self.render()

    async def shift_calendar(self, months):
        if self.calendar_month is None:
            return
        current = self.calendar_month
        year, month = divmod(current.year * 12 + current.month - 1 + months, 12)
        if 2000 <= year <= 2100:
            self.calendar_month = date(year, month + 1, 1)
            self.render()

    async def choose_date(self, day):
        if not self.calendar_month or self.busy:
            return
        self.calendar_month = None
        await (self.select_teacher_day(day) if self.calendar_teacher else self.select_day(day))

    def calendar_view(self):
        w = self.teacher_workspace if self.calendar_teacher else self.workspace
        month, c = self.calendar_month, self.colors
        def cell(day):
            if day.month != month.month:
                return ft.Container(expand=True)
            count = w.day_count(day)
            today = day == self.workspace.today
            return ft.Container(ft.Column([
                ft.Container(width=16, height=3, border_radius=2,
                             bgcolor=c["accent"] if today else ft.Colors.TRANSPARENT),
                ft.Text(str(day.day), color=c["text"], size=16, weight=ft.FontWeight.W_600),
                ft.Text("—" if count is None else str(count), color=load_color(count),
                        size=12, weight=ft.FontWeight.W_600),
            ], spacing=2, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                expand=True, padding=ft.Padding.symmetric(vertical=6), border_radius=13, ink=True,
                bgcolor=c["soft"] if day == w.selected_day else None,
                tooltip=f"{day:%d.%m.%Y} · " + ("Нет данных" if count is None else f"Занятий {count}"),
                data=day, on_click=event_for(self.choose_date, day))
        weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)
        return ft.Container(max_width=620, expand=True, content=ft.Column([
            ft.Row([ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="Назад", on_click=event_for(self.close_calendar)),
                    ft.Text("Календарь", expand=True, size=21, weight=ft.FontWeight.W_700, color=c["text"]),
                    ft.TextButton("Сегодня", on_click=event_for(self.choose_date, date.today()))]),
            ft.ListView([
                ft.Row([
                    ft.IconButton(ft.Icons.KEYBOARD_DOUBLE_ARROW_LEFT, tooltip="Год назад", on_click=event_for(self.shift_calendar, -12)),
                    ft.IconButton(ft.Icons.CHEVRON_LEFT_ROUNDED, tooltip="Месяц назад", on_click=event_for(self.shift_calendar, -1)),
                    ft.Text(f"{MONTHS[month.month].capitalize()} {month.year}", expand=True, text_align=ft.TextAlign.CENTER,
                            color=c["text"], size=16, weight=ft.FontWeight.W_600),
                    ft.IconButton(ft.Icons.CHEVRON_RIGHT_ROUNDED, tooltip="Месяц вперёд", on_click=event_for(self.shift_calendar, 1)),
                    ft.IconButton(ft.Icons.KEYBOARD_DOUBLE_ARROW_RIGHT, tooltip="Год вперёд", on_click=event_for(self.shift_calendar, 12)),
                ], spacing=0),
                ft.Row([ft.Text(label, expand=True, text_align=ft.TextAlign.CENTER, size=12, color=c["muted"])
                        for label in DAY_SHORT], spacing=3),
                *[ft.Row([cell(day) for day in week], spacing=3) for week in weeks],
                ft.Text("Под датой — число пар. Прочерк означает, что расписание ещё не загружено.",
                        color=c["muted"], size=12, text_align=ft.TextAlign.CENTER),
            ], spacing=7, expand=True)
        ]))

    def schedule_view(self):
        c, w = self.colors, self.workspace
        day = w.selected_day
        actions = [
            ft.IconButton(ft.Icons.TODAY_OUTLINED, tooltip="Перейти к сегодняшнему дню",
                          on_click=event_for(self.select_day, w.today)),
            ft.IconButton(ft.Icons.SYNC_ROUNDED, tooltip="Обновить расписание и заметки",
                          on_click=event_for(self.synchronize), disabled=not w.ready or self.refreshing),
            self.schedule_menu(),
        ]
        month_row = ft.Row([
            self.month_button(day),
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
                *([ft.TextButton("Повторить открытие хранилища", on_click=event_for(self.retry_storage))]
                  if not w.ready else []),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=14), padding=32,
                alignment=ft.Alignment.TOP_CENTER)]
        return ft.Container(max_width=980, expand=True, content=ft.Column([
            self.heading("Расписание", actions),
            ft.Text(sync_label, size=11, color=c["muted"]),
            *([ft.Row([
                ft.Icon(ft.Icons.CLOUD_OUTLINED, size=14, color=c["muted"]),
                ft.Text(self.cloud_caption(), size=11, color=c["muted"], expand=True, max_lines=2),
            ], spacing=6)] if self.cloud else []),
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
        shared = self.cloud.notes_for(self.workspace.group, entry) if self.cloud and editable else []
        if shared:
            note = shared[0]["body"] or "Есть конфликт удаления — проверьте правки в профиле"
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
            if shared:
                details.append(ft.Text(f"{shared[0]['author_name']} · заметок: {len(shared)}",
                                       size=11, color=c["muted"]))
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
        shared = self.editor_cloud_note
        author = shared["author_name"] if shared else entry.author_name or "автор не указан"
        cloud_editor = self.cloud is not None and self.editor_cloud_note is not None
        back_route = "notes" if cloud_editor else "schedule"
        return ft.Container(max_width=900, expand=True, content=ft.Column([
            ft.Row([
                ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="Назад к расписанию",
                              on_click=event_for(self.navigate, back_route)),
                ft.Text("Заметка", size=24, weight=ft.FontWeight.W_700, color=c["text"], expand=True),
                ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, tooltip="Удалить заметку",
                              visible=bool(shared.get("id")) if shared else entry.note_id is not None,
                              on_click=event_for(self.confirm_delete), disabled=self.refreshing),
                ft.FilledButton("Сохранить", icon=ft.Icons.CHECK_ROUNDED, on_click=event_for(self.save_note),
                                disabled=self.refreshing),
            ], spacing=4),
            ft.Text(entry.subject, color=c["text"], size=17, weight=ft.FontWeight.W_600,
                    max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
            ft.Text(f"{entry.lesson_date:%d.%m.%Y} · {entry.start_time:%H:%M}–{entry.end_time:%H:%M}",
                    color=c["muted"], size=12),
            ft.Text(f"Всем, кто выбрал группу {self.workspace.group} · {author}" if cloud_editor else
                    (f"Только на этом устройстве · {author}" if entry.note_text else "Локальная заметка"),
                    size=11, color=c["muted"]),
            *(self.photo_editor_controls() if cloud_editor and self.cloud.images else []),
            ft.Container(self.note_field, expand=True, bgcolor=c["surface"], border_radius=20, padding=16),
        ], spacing=12))

    def photo_editor_controls(self):
        existing=self.cloud.images.for_note(self.cloud,self.editor_cloud_note.get("id"))
        visible=[image for image in existing if image["id"] not in self.photo_removals]
        controls=[ft.Row([
            ft.IconButton(ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,tooltip=f"Прикрепить фото (до {MAX_IMAGES}, сжатие до 1 МБ)",
                          disabled=len(visible)+len(self.photo_additions)>=MAX_IMAGES,on_click=event_for(self.pick_photo)),
            ft.Text(f"Фото: {len(visible)+len(self.photo_additions)}/{MAX_IMAGES} · JPEG, PNG, WebP",size=11,color=self.colors["muted"]),
        ])]
        thumbs=[self.photo_tile(image,remove=event_for(self.remove_existing_photo,image["id"])) for image in visible]
        for index,photo in enumerate(self.photo_additions):
            thumbs.append(self.photo_tile(None,preview=photo.get("preview",photo["data"]),
                click=event_for(self.open_draft_photo,index),remove=event_for(self.remove_draft_photo,index)))
        if thumbs:
            # Собственная прокрутка, чтобы 15 фото не отняли место у текста заметки.
            controls.append(ft.GridView(thumbs,runs_count=3 if self.compact else 6,height=150,
                                         spacing=6,run_spacing=6,padding=0))
        return controls

    async def pick_photo(self):
        if self.busy:
            return
        available=MAX_IMAGES-len(self.photo_additions)-len(self.cloud.images.for_note(self.cloud,self.editor_cloud_note.get("id")))+len(self.photo_removals)
        if available<=0:
            return
        editor=self.editor_cloud_note
        try:
            selected=await ft.FilePicker().pick_files(allow_multiple=True,file_type=ft.FilePickerFileType.CUSTOM,
                                                      allowed_extensions=["jpg","jpeg","png","webp"])
            if not selected or self.route!="note" or self.editor_cloud_note is not editor:
                return
            if len(selected)>available:
                raise ValueError(f"Можно выбрать ещё {available} фото. Всего в заметке — не более {MAX_IMAGES}.")
            if any(chosen.size>25_000_000 for chosen in selected):
                raise ValueError("Выберите фото размером не более 25 МБ.")
            def compress():
                prepared=[]
                for chosen in selected:
                    if chosen.bytes is not None:
                        data=chosen.bytes
                    elif chosen.path:
                        with Path(chosen.path).open("rb") as stream:
                            data=stream.read(25_000_001)
                    else:
                        raise ValueError("Платформа не предоставила доступ к файлу. Выберите локальный JPEG или PNG.")
                    prepared.append(prepare_photo(data))
                self.photo_additions.extend(prepared)
            await self.perform(compress,"Подготавливаем фото…",success="Фото добавлены в черновик. Для отправки сохраните заметку.")
        except (ValueError,OSError) as exc:
            self.status,self.status_kind=str(exc),"error"
            self.render()

    async def remove_draft_photo(self,index):
        self.photo_additions.pop(index)
        self.render()

    async def remove_existing_photo(self,image_id):
        self.photo_removals.add(image_id)
        self.render()

    def photo_blocks(self,note):
        if not self.cloud.images:
            return []
        images=self.cloud.images.for_note(self.cloud,note["id"])
        if not images:
            return []
        tiles=[]
        for index,image in enumerate(images[:4]):
            extra=len(images)-4 if index==3 else 0
            tile=self.photo_tile(image,extra=extra,click=event_for(self.open_album,note["id"]) if extra else None)
            tile.expand=True
            tile.aspect_ratio=1
            tiles.append(tile)
        if len(tiles)==1:
            tiles[0].aspect_ratio=1.5
            rows=[ft.Row(tiles,spacing=4)]
        elif len(tiles)==3:
            tiles[0].aspect_ratio=2
            rows=[ft.Row(tiles[:1],spacing=4),ft.Row(tiles[1:],spacing=4)]
        else:
            rows=[ft.Row(tiles[index:index+2],spacing=4) for index in range(0,len(tiles),2)]
        pending=sum(image.get("pending")=="upload" for image in images)
        blocks = [ft.Container(ft.Column(rows,spacing=4),max_width=360)]
        if pending:
            blocks.append(ft.Text(f"Фото · ожидает отправки: {pending}", size=11, color=self.colors["muted"]))
        return blocks

    def photo_tile(self,image,*,preview=None,click=None,remove=None,extra=0):
        image_id=image["id"] if image else None
        preview=preview or self.photo_previews.get(image_id)
        if preview:
            content=ft.Image(src=preview,fit=ft.BoxFit.COVER,width=float("inf"),height=float("inf"))
        elif image_id in self.photo_loading:
            content=ft.Container(ft.ProgressRing(width=20,height=20,stroke_width=2),alignment=ft.Alignment.CENTER)
        else:
            content=ft.Container(ft.Icon(ft.Icons.IMAGE_OUTLINED,color=self.colors["muted"]),alignment=ft.Alignment.CENTER)
        layers=[ft.Container(content,left=0,right=0,top=0,bottom=0)]
        if extra:
            layers.append(ft.Container(ft.Text(f"+{extra}",size=30,color="#FFFFFF",weight=ft.FontWeight.W_600),
                bgcolor="#80000000",alignment=ft.Alignment.CENTER,left=0,right=0,top=0,bottom=0))
        if image and image.get("pending")=="upload":
            layers.append(ft.Container(ft.Icon(ft.Icons.CLOUD_UPLOAD_OUTLINED,size=15,color="#FFFFFF"),
                                      bgcolor="#80000000",border_radius=6,padding=3,left=4,bottom=4))
        if remove:
            layers.append(ft.Container(ft.IconButton(ft.Icons.CLOSE_ROUNDED,icon_size=14,width=26,height=26,
                tooltip="Убрать фото при сохранении",on_click=remove),bgcolor=self.colors["surface"],border_radius=20,right=3,top=3))
        return ft.Container(ft.Stack(layers),bgcolor=self.colors["soft"],border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,on_click=click or (event_for(self.open_photo,image_id) if image else None),
            tooltip="Открыть все фото" if extra else "Открыть фото")

    def visible_photos(self):
        if self.closing or not self.cloud_ready or not self.cloud or not self.cloud.images:
            return []
        if self.route=="notes" and self.notes_entry:
            notes=self.cloud.notes_for(self.workspace.group,self.notes_entry)
            return [image for note in notes for image in self.cloud.images.for_note(self.cloud,note["id"])][:120]
        if self.route=="note" and self.editor_cloud_note:
            return [image for image in self.cloud.images.for_note(self.cloud,self.editor_cloud_note.get("id"))
                    if image["id"] not in self.photo_removals]
        return []

    def queue_photo_previews(self):
        if not self.photo_prefetch_enabled or self.busy or self.closing or (self.photo_task and not self.photo_task.done()):
            return
        if not any(image["id"] not in self.photo_previews and image["id"] not in self.photo_errors for image in self.visible_photos()):
            return
        try:
            self.photo_task=asyncio.get_running_loop().create_task(self.load_photo_previews())
        except RuntimeError:
            pass  # Конструирование контролов в синхронном тесте не запускает сеть.

    def remember_photo_preview(self,image_id,preview):
        self.photo_previews[image_id]=preview
        self.photo_previews.move_to_end(image_id)
        while len(self.photo_previews)>120:
            self.photo_previews.popitem(last=False)

    async def load_photo_previews(self):
        if self.photo_task is None:
            self.photo_task=asyncio.current_task()
        try:
            while not self.busy and not self.closing and not self.gallery:
                image=next((image for image in self.visible_photos() if image["id"] not in self.photo_previews
                            and image["id"] not in self.photo_errors),None)
                if image is None:
                    return
                image_id=image["id"]
                self.photo_loading.add(image_id)
                self.render()
                try:
                    preview=await asyncio.to_thread(self.cloud.images.thumbnail,self.cloud,image_id)
                    self.remember_photo_preview(image_id,preview)
                except (CloudApiError,OSError,ValueError,ImportError):
                    self.photo_errors.add(image_id)  # Без повторов на каждой перерисовке, можно открыть вручную.
                finally:
                    self.photo_loading.discard(image_id)
                if not self.closing:
                    self.render()
                    self.refresh_album()
        finally:
            self.photo_task=None

    async def open_album(self,note_id):
        self.album_note_id=note_id
        self.album_dialog=ft.AlertDialog(modal=True,title=ft.Text("Фото к заметке"),content=self.album_content(),
            actions=[ft.TextButton("Закрыть",on_click=event_for(self.cancel_album))],
            on_dismiss=self.album_dismissed)
        self.page.show_dialog(self.album_dialog)

    def album_content(self):
        images=self.cloud.images.for_note(self.cloud,self.album_note_id)
        width = max(150, min(600, (self.page.width or 1180) - 100))
        return ft.GridView([self.photo_tile(image,click=event_for(self.open_album_photo,image["id"])) for image in images],
            runs_count=max(2, min(5, int(width // 88))), spacing=6, run_spacing=6, width=width,
            height=min(460, max(90, (self.page.height or 820) - 220)))

    def refresh_album(self):
        if self.album_dialog:
            self.album_dialog.content=self.album_content()
            self.page.update()

    async def album_dismissed(self,event=None):
        if event is not None and event.control is not self.album_dialog:
            return
        self.album_dialog,self.album_note_id=None,None

    async def cancel_album(self):
        self.close_dialog()
        await self.album_dismissed()

    async def open_album_photo(self,image_id):
        await self.cancel_album()
        await self.open_photo(image_id)

    def photo_view(self):
        def button(icon, title, action, *args, disabled=False):
            return ft.IconButton(icon, tooltip=title, icon_color="#F2F6FF", disabled=disabled,
                                 on_click=event_for(action, *args))
        count = len(self.gallery)
        position = self.gallery_index
        header = ft.Row([
            button(ft.Icons.CLOSE_ROUNDED, "Закрыть фото", self.close_photo),
            ft.Text(f"{position + 1} / {count}", expand=True, text_align=ft.TextAlign.CENTER,
                    color="#F2F6FF", size=15),
            button(ft.Icons.DOWNLOAD_OUTLINED, "Сохранить в галерею" if self.native_mobile else "Сохранить копию JPEG",
                   self.save_photo, disabled=self.viewed_photo is None or self.photo_saving),
        ], spacing=0)
        if self.viewer is not None:
            body = self.viewer
        elif self.photo_loading_full:
            body = ft.Container(ft.ProgressRing(), expand=True, alignment=ft.Alignment.CENTER)
        else:
            body = ft.Container(ft.TextButton("Повторить загрузку", on_click=event_for(self.load_photo, position)),
                                expand=True, alignment=ft.Alignment.CENTER)
        actions = [
            button(ft.Icons.CHEVRON_LEFT_ROUNDED, "Предыдущее фото", self.load_photo, position - 1,
                   disabled=position == 0),
            button(ft.Icons.REMOVE_ROUNDED, "Уменьшить", self.scale_photo, 1 / 1.5, disabled=not self.viewer),
            button(ft.Icons.FIT_SCREEN_OUTLINED, "Вписать в экран", self.scale_photo, 0, disabled=not self.viewer),
            button(ft.Icons.ADD_ROUNDED, "Увеличить", self.scale_photo, 1.5, disabled=not self.viewer),
            button(ft.Icons.CHEVRON_RIGHT_ROUNDED, "Следующее фото", self.load_photo, position + 1,
                   disabled=position + 1 == count),
        ]
        return ft.Column([header, body,
            *([ft.Text(self.photo_message, color="#D9E5FA", size=12, text_align=ft.TextAlign.CENTER)]
              if self.photo_message else []),
            ft.Row(actions, alignment=ft.MainAxisAlignment.SPACE_EVENLY, spacing=0)],
            spacing=0, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

    async def photo_transform(self, event):
        if event.control is self.viewer:
            self.photo_scale = event.scale
            if event.scale > 1.01:
                self.photo_drag = None

    async def photo_swipe_start(self, event):
        if event.control is self.viewer:
            self.photo_drag = (event.global_focal_point, event.global_focal_point) if (
                self.photo_scale <= 1.01 and event.pointer_count == 1) else None

    async def photo_swipe_update(self, event):
        if event.control is self.viewer and self.photo_drag:
            if event.pointer_count != 1 or abs(event.scale - 1) > 0.01:
                self.photo_drag = None
            else:
                self.photo_drag = (self.photo_drag[0], event.global_focal_point)

    async def photo_swipe_end(self, event):
        if event.control is not self.viewer or not self.photo_drag:
            return
        start, end = self.photo_drag
        self.photo_drag = None
        dx, dy = end.x - start.x, end.y - start.y
        if self.photo_scale <= 1.01 and abs(dx) >= 48 and abs(dx) > 1.5 * abs(dy):
            await self.load_photo(self.gallery_index + (1 if dx < 0 else -1))

    async def scale_photo(self, factor):
        if self.viewer is not None:
            if factor:
                await self.viewer.zoom(factor)
            else:
                await self.viewer.reset()

    async def photo_key(self, event):
        if not self.gallery:
            return
        if event.key == "Escape":
            await self.close_photo()
        elif event.key in ("Arrow Left", "Arrow Right"):
            await self.load_photo(self.gallery_index + (1 if event.key == "Arrow Right" else -1))
        elif event.key in ("+", "=", "-", "0"):
            await self.scale_photo({"-": 1 / 1.5, "0": 0}.get(event.key, 1.5))

    async def close_photo(self):
        self.photo_request += 1
        self.gallery = []
        self.viewed_photo = self.viewer = None
        self.photo_loading_full = False
        self.render()

    async def open_draft_photo(self, index):
        self.gallery = [photo["data"] for photo in self.photo_additions]
        await self.load_photo(index)

    async def open_photo(self, image_id):
        image = self.cloud.state.get("images", {}).get(image_id)
        if not image or image["deleted"]:
            self.page.show_dialog(ft.SnackBar(ft.Text("Фотография уже недоступна.")))
            return
        self.gallery = [item["id"] for item in self.cloud.images.for_note(self.cloud, image["note_id"])
                        if self.route != "note" or item["id"] not in self.photo_removals]
        if image_id in self.gallery:
            await self.load_photo(self.gallery.index(image_id))

    async def load_photo(self, index):
        if not 0 <= index < len(self.gallery):
            return
        self.photo_request += 1
        request = self.photo_request
        self.gallery_index = index
        self.photo_scale, self.photo_drag = 1.0, None
        item = self.gallery[index]
        self.viewer = self.viewed_photo = None
        self.photo_loading_full = True
        self.photo_message = ""
        self.render()
        try:
            data = item if isinstance(item, bytes) else await asyncio.to_thread(
                self.cloud.images.download, self.cloud, item)
            if request != self.photo_request:
                return
            self.viewed_photo = data
            self.viewer = ft.InteractiveViewer(
                content=ft.Image(src=data, fit=ft.BoxFit.CONTAIN, expand=True),
                min_scale=1, max_scale=8, expand=True, trackpad_scroll_causes_scale=True,
                interaction_update_interval=16, on_transform_changed=self.photo_transform,
                on_interaction_start=self.photo_swipe_start, on_interaction_update=self.photo_swipe_update,
                on_interaction_end=self.photo_swipe_end,
                key=f"photo-{request}")
        except (CloudApiError, OSError, ValueError):
            if request == self.photo_request:
                self.photo_message = "Фото недоступно. Проверьте подключение и повторите."
        finally:
            if request == self.photo_request:
                self.photo_loading_full = False
                self.render()

    async def save_photo(self):
        if self.viewed_photo is None or self.photo_saving:
            return
        request, jpeg, number = self.photo_request, self.viewed_photo, self.gallery_index + 1
        self.photo_saving = True
        self.render()
        gallery = self.native_mobile and self.widget is not None
        try:
            target = await self.widget.save_to_gallery(jpeg) if gallery else "picker"
            if target == "saved":
                message = "Сохранено в галерею · Always DSTU"
            elif target == "picker":
                result = await ft.FilePicker().save_file(
                    dialog_title="Сохранить копию фото", file_name=f"AlwaysDSTU-{datetime.now():%Y%m%d-%H%M%S}-{number}.jpg",
                    src_bytes=jpeg)
                message = "Копия сохранена" if result else ""
            else:
                raise ValueError()
        except Exception:
            message = ("Не удалось сохранить в галерею. Проверьте свободное место." if gallery
                       else "Не удалось сохранить копию. Выберите другую папку.")
        finally:
            self.photo_saving = False
        if request == self.photo_request:
            self.photo_message = message
        self.render()

    def cloud_caption(self):
        if not self.cloud_ready:
            return "Облако недоступно · локальные заметки сохранены"
        cloud = self.cloud
        if not cloud.profile_id:
            return "Подключите общие заметки в профиле"
        if cloud.conflict_count:
            return f"Требуют проверки: {cloud.conflict_count} · обе версии сохранены"
        if cloud.pending_count:
            return f"Правок к отправке: {cloud.pending_count} · сохранены на устройстве"
        if cloud.images and cloud.images.pending_count(cloud):
            return f"Фото к отправке: {cloud.images.pending_count(cloud)} · сохранены на устройстве"
        key = self.workspace.group + "|" + self.workspace.selected_day.strftime("%Y-%m")
        stamp = cloud.state["synced"].get(key)
        return f"Заметки обновлены: {datetime.fromtimestamp(stamp):%d.%m в %H:%M}" if stamp else "Заметки этого месяца ещё не загружены"

    def notes_view(self):
        c, entry = self.colors, self.notes_entry
        notes = self.cloud.notes_for(self.workspace.group, entry)
        blocks = []
        for note in notes:
            own = note["owner_profile_id"] == self.cloud.profile_id
            conflict = note["id"] in self.cloud.state["conflicts"]
            label = "Конфликт · обе версии сохранены" if conflict else (
                "Ожидает отправки" if self.cloud.is_pending(note["id"]) else "")
            actions = []
            if own and not conflict and not note["deleted"]:
                actions.append(ft.IconButton(ft.Icons.EDIT_OUTLINED, tooltip="Изменить свою заметку",
                                              on_click=event_for(self.edit_shared_note, note)))
            blocks.append(ft.Container(ft.Column([
                ft.Row([ft.Text(note["author_name"] + (" · вы" if own else ""), color=c["accent"],
                                expand=True, weight=ft.FontWeight.W_600), *actions]),
                ft.Text(note["body"] or "Локально запрошено удаление", color=c["text"], selectable=True),
                *self.photo_blocks(note),
                *([ft.Text(label, size=11, color=c["muted"])] if label else []),
            ], spacing=10), padding=18, bgcolor=c["surface"], border_radius=18))
        if entry.note_text:
            blocks.append(ft.Container(ft.Column([
                ft.Text("Старая локальная заметка · только это устройство", size=12, color=c["muted"]),
                ft.Text(entry.note_text, color=c["text"], selectable=True),
                ft.TextButton("Открыть локальную заметку", on_click=event_for(self.open_local_note, entry)),
                ft.Text("Автоматически не публикуется. Для общего доступа создайте новую заметку.",
                        size=11, color=c["muted"]),
            ], spacing=10), padding=18, bgcolor=c["note"], border_radius=18))
        if not blocks:
            blocks.append(ft.Text("Пока нет заметок. Здесь будут видны заметки всех авторов этой группы.", color=c["muted"]))
        return ft.Container(max_width=900, expand=True, content=ft.Column([
            ft.Row([
                ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, tooltip="К расписанию",
                              on_click=event_for(self.navigate, "schedule")),
                ft.Text("Заметки к паре", size=23, color=c["text"], expand=True),
                ft.IconButton(ft.Icons.SYNC_ROUNDED, tooltip="Обновить расписание и заметки",
                              on_click=event_for(self.synchronize), disabled=self.refreshing),
            ]),
            ft.Text(entry.subject, color=c["text"], size=16, weight=ft.FontWeight.W_600),
            ft.Text(f"{entry.lesson_date:%d.%m.%Y} · {entry.start_time:%H:%M}", color=c["muted"], size=12),
            ft.Text(self.cloud_caption(), size=11, color=c["muted"]),
            ft.FilledButton("Добавить свою заметку", icon=ft.Icons.ADD_ROUNDED,
                            disabled=not self.cloud_ready or not self.cloud.profile_id,
                            on_click=event_for(self.edit_shared_note, None)),
            ft.ListView(blocks, expand=True, spacing=12, padding=ft.Padding.only(top=8, bottom=12)),
        ], spacing=12))

    def conflicts_view(self):
        c = self.colors
        cards = []
        for note_id, conflict in self.cloud.state["conflicts"].items():
            local, remote = conflict["local"], conflict["remote"]
            cards.append(ft.Container(ft.Column([
                ft.Text(f"{local['group_name']} · {local['lesson_date']} · {local['subject']}", color=c["text"],
                        weight=ft.FontWeight.W_600),
                ft.Text("На этом устройстве", color=c["accent"], size=12),
                ft.Text(local["body"] if not local["deleted"] else "Запрошено удаление", color=c["text"], selectable=True),
                ft.Text("В облаке", color=c["accent"], size=12),
                ft.Text(remote["body"] if remote and not remote["deleted"] else "Заметка удалена или недоступна",
                        color=c["text"], selectable=True),
                ft.Text("Автоматической перезаписи не было. Выберите серверную версию либо сохраните свой текст отдельной заметкой.",
                        color=c["muted"], size=12),
                ft.Column([
                    ft.TextButton("Оставить облачную версию", on_click=event_for(self.confirm_resolve, note_id, False)),
                    ft.FilledButton("Свой текст — отдельной заметкой", disabled=local["deleted"],
                                    on_click=event_for(self.confirm_resolve, note_id, True)),
                ], spacing=8),
            ], spacing=12), bgcolor=c["surface"], border_radius=20, padding=20))
        return ft.Container(max_width=900, expand=True, content=ft.Column([
            ft.Row([ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, on_click=event_for(self.navigate, "profile")),
                    ft.Text("Проверить правки", size=24, color=c["text"])]),
            ft.ListView(cards or [ft.Text("Конфликтов нет", color=c["muted"])], expand=True, spacing=16),
        ], spacing=16))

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
                              icon_color=c["accent"], on_click=event_for(self.refresh_teacher), disabled=self.refreshing),
                self.schedule_menu(teacher=True),
            ], spacing=0),
            ft.Row([ft.Text(w.teacher.name, size=19, color=c["text"], weight=ft.FontWeight.W_600, expand=True),
                    *([ft.TextButton("В виджет", icon=ft.Icons.WIDGETS_OUTLINED,
                                     on_click=event_for(self.set_widget_source, True),
                                     disabled=self.refreshing or not w.snapshot)] if self.widget is not None else [])]),
            *([ft.Text(w.teacher.department, size=12, color=c["muted"])] if w.teacher.department else []),
            ft.Text(updated, size=11, color=c["muted"]),
            ft.Row([
                self.month_button(day, teacher=True),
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
            self.show_teacher_picker(label, candidates if label else self.teacher_workspace.catalog)

    def show_teacher_picker(self, label, candidates):
        self.teacher_query = ft.TextField(label="Фамилия или полное ФИО", value=label,
                                         on_change=self.filter_teachers)
        self.teacher_hint = ft.Text("Введите фамилию" if not label else "Уточните преподавателя: по ФИО найдено несколько записей" if candidates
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
        if self.refreshing:
            self.pending_teacher = self.teacher_workspace.teacher
            return
        requested = copy(self.teacher_workspace)
        def update():
            result = requested.synchronize()
            visible = self.teacher_workspace
            if (visible.teacher == requested.teacher and
                    visible.selected_day.strftime("%Y-%m") == requested.snapshot.month):
                visible.snapshot = requested.snapshot
            if self.widget_teacher and self.widget_teacher.teacher.remote_id == requested.teacher.remote_id:
                self.widget_teacher = requested.snapshot
            return result
        await self.perform(update, "Обновляем расписание преподавателя…", notify=not silent, background=True)

    def sync_widget_teacher(self):
        # Отдельный выбор дня: обновление группы не меняет открытого преподавателя.
        source = self.widget_teacher
        pinned = TeacherWorkspace(self.teacher_workspace.repository, self.teacher_workspace.api)
        pinned.select(source.teacher, date.today())
        result = pinned.synchronize()
        self.widget_teacher = pinned.snapshot
        visible = self.teacher_workspace
        if (visible.teacher == source.teacher and
                visible.selected_day.strftime("%Y-%m") == pinned.snapshot.month):
            visible.snapshot = pinned.snapshot
        return result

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

    async def open_help(self):
        self.help_open = True
        self.render()

    async def close_help(self):
        if hasattr(self.workspace.repository, "save_help_hidden"):
            try:
                await asyncio.to_thread(self.workspace.repository.save_help_hidden, self.help_checkbox.value)
            except (DatabaseUnavailable, ValueError, OSError):
                self.status, self.status_kind = "Не удалось запомнить настройку справки.", "error"
        self.help_open = False
        self.render()

    def help_view(self):
        c = self.colors
        def tip(icon, title, text):
            return ft.Row([
                ft.Container(ft.Icon(icon, color=c["accent"], size=22), bgcolor=c["soft"], padding=10, border_radius=14),
                ft.Column([
                    ft.Text(title, color=c["text"], weight=ft.FontWeight.W_600, size=16),
                    ft.Text(text, color=c["text"], size=14),
                ], expand=True, spacing=6)
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.START)
        widget = tip(ft.Icons.WIDGETS_OUTLINED, "Преподаватель на рабочем столе",
            "1. В профиле откройте «Виджет» и нажмите «Добавить на рабочий стол».\n"
            "2. В расписании нажмите ⋮ → «Найти преподавателя». Введите фамилию и выберите нужное ФИО.\n"
            "3. Когда появятся занятия, нажмите «В виджет» на странице преподавателя.\n"
            "4. Чтобы снова видеть свою группу, нажмите «Вернуть расписание группы» в профиле.\n\n"
            "На виджете стрелки меняют день. Нажмите на дату для возврата к сегодняшним парам.")
        desktop = tip(ft.Icons.PICTURE_IN_PICTURE_ALT, "Расписание поверх других окон",
            "В меню ⋮ выберите «Мини-окно поверх других окон». Для преподавателя сначала нажмите "
            "«Найти преподавателя» и выберите ФИО, затем откройте меню ⋮ на его странице.")
        return ft.Container(max_width=680, expand=True, content=ft.Column([
            self.heading("Как пользоваться"),
            ft.ListView([
                tip(ft.Icons.PERSON_OUTLINE, "Выберите группу",
                    "В профиле укажите ник, найдите группу и сохраните настройки. Откройте расписание "
                    "и нажмите ↻. После первой загрузки пары можно смотреть без интернета."),
                tip(ft.Icons.CALENDAR_MONTH_OUTLINED, "Перейдите к нужной дате",
                    "Проведите влево, чтобы открыть следующий день, вправо — предыдущий. "
                    "Нажмите на название месяца. В календаре свайп меняет месяц, а цифра под датой показывает число пар."),
                widget if self.widget is not None else desktop,
                tip(ft.Icons.PHOTO_LIBRARY_OUTLINED, "Заметки и фотографии",
                    "Нажмите на пару, чтобы прочитать заметки и добавить свою. Заметки и фото видны всем, "
                    "кто выберет группу. Листайте фото свайпом, увеличивайте двумя пальцами. "
                    + ("Стрелка вниз сохраняет копию в галерею. На Android до 10 выберите папку вручную."
                       if self.native_mobile else "Стрелка вниз сохраняет копию в выбранную папку.")),
                tip(ft.Icons.DEVICES_OUTLINED, "Один профиль на двух устройствах",
                    "До создания заметок на втором устройстве получите код в профиле первого. "
                    "На втором нажмите «Привязать устройство по коду». Ник сам по себе не даёт доступ к правкам."),
                ft.Text("Справка всегда доступна в профиле.", size=13, color=c["muted"]),
            ], spacing=22, expand=True, padding=ft.Padding.symmetric(vertical=12)),
            self.help_checkbox,
            ft.FilledButton("К профилю" if self.route == "profile" else "К расписанию",
                            on_click=event_for(self.close_help), width=680),
        ], spacing=6))

    def profile_view(self):
        c, w = self.colors, self.workspace
        if self.profile_fields is None:
            self.prepare_profile()
        nick, group, dark = self.profile_fields
        return ft.Container(max_width=720, expand=True, content=ft.Column([
            self.heading("Профиль", [ft.TextButton("Помощь", icon=ft.Icons.HELP_OUTLINE_ROUNDED,
                                                 on_click=event_for(self.open_help))]),
            ft.ListView([
                ft.Text("Профиль без email и пароля. Ник вводится один раз и подписывает ваши заметки."
                        if self.cloud else "Локальный профиль без регистрации. Ник вводится один раз и подписывает новые изменения заметок.",
                        color=c["muted"], size=13),
                ft.Container(ft.Column([nick, group, dark], spacing=20,
                                       horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                             bgcolor=c["surface"], border_radius=20, padding=24),
                ft.FilledButton("Сохранить настройки", icon=ft.Icons.CHECK_ROUNDED,
                                on_click=event_for(self.save_profile), disabled=not w.ready or self.refreshing),
                ft.Divider(color=c["line"]),
                ft.Switch(label="Мобильный вид на компьютере", value=self.mobile_preview,
                          on_change=self.toggle_preview, disabled=not w.ready,visible=not self.native_mobile),
                *self.widget_profile_controls(),
                *self.cloud_profile_controls(),
            ], spacing=22, expand=True, padding=ft.Padding.only(top=12, bottom=20)),
        ], spacing=12))

    def cloud_profile_controls(self):
        c = self.colors
        if not self.cloud:
            return [ft.Text("Демо: заметки локальные." if self.workspace.demo else
                            "Облако не настроено: добавьте публичные SUPABASE_URL и SUPABASE_PUBLISHABLE_KEY в .env.",
                            color=c["muted"], size=12)]
        connected = bool(self.cloud.profile_id)
        return [
            ft.Text("Общие заметки", size=19, color=c["text"], weight=ft.FontWeight.W_600),
            ft.Text("Любой пользователь может выбрать группу и увидеть её заметки и фото. Изменять можно только свои записи.",
                    color=c["muted"], size=12),
            ft.Text(self.cloud_caption(), color=c["muted"], size=12),
            ft.Text(self.cloud_message, color=c["muted"], size=12),
            ft.FilledButton("Обновить расписание и заметки" if connected else "Подключить общие заметки",
                            icon=ft.Icons.CLOUD_SYNC_OUTLINED, disabled=not self.cloud_ready or self.refreshing,
                            on_click=event_for(self.synchronize if connected else self.sync_cloud)),
            ft.TextButton(f"Проверить правки ({self.cloud.conflict_count})", icon=ft.Icons.DIFFERENCE_OUTLINED,
                          visible=self.cloud.conflict_count > 0, on_click=event_for(self.navigate, "conflicts")),
            ft.TextButton("Получить код для другого устройства", icon=ft.Icons.LINK_ROUNDED,
                          disabled=not connected or not self.cloud_ready or self.refreshing, on_click=event_for(self.show_pair_code)),
            ft.TextButton("Привязать устройство по коду", icon=ft.Icons.DEVICES_OUTLINED,
                          disabled=not self.cloud_ready or self.refreshing, on_click=event_for(self.show_pair_input)),
            ft.Text("Код одноразовый, действует 10 минут. На новом устройстве выполните привязку до создания собственных облачных заметок. "
                    "Код даёт права владельца: не передавайте его одногруппникам. Для чтения их заметок код не нужен.",
                    color=c["muted"], size=12),
            ft.Text("При потере всех привязанных устройств и сессий восстановление без регистрации невозможно. "
                    "Не удаляйте папку .local и не выходите из профиля перед привязкой второго устройства.",
                    color=c["muted"], size=12),
        ]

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
            return self.note_field.value != self.note_original or bool(self.photo_additions or self.photo_removals)
        if self.route == "profile" and self.profile_fields:
            return tuple(field.value for field in self.profile_fields) != self.profile_original
        return False

    async def navigate(self, route):
        if self.busy or self.gallery or self.route == route:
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
        if self.cloud:
            self.photo_errors.clear()
            self.notes_entry = entry
            self.route = "notes"
            self.render()
            return
        await self.open_local_note(entry)

    async def open_local_note(self, entry):
        self.photo_additions,self.photo_removals=[],set()
        self.editor_cloud_note = None
        self.editor_entry = entry
        self.note_original = entry.note_text
        self.note_field = ft.TextField(
            value=entry.note_text, multiline=True, expand=True, fit_parent_size=True,
            border=ft.NoInputBorder(), hint_text="Что нужно запомнить к этой паре?",
            text_size=15, content_padding=8,
        )
        self.route = "note"
        self.render()

    async def edit_shared_note(self, note):
        if self.busy or not self.cloud_ready:
            return
        if note and (note["owner_profile_id"] != self.cloud.profile_id or
                     note["id"] in self.cloud.state["conflicts"] or note["deleted"]):
            return
        self.editor_entry = self.notes_entry
        self.photo_additions,self.photo_removals=[],set()
        self.editor_cloud_note = note or dict(id=None, author_name=self.cloud.nickname)
        self.note_original = note["body"] if note else ""
        self.note_field = ft.TextField(value=self.note_original, multiline=True, expand=True, fit_parent_size=True,
                                       border=ft.NoInputBorder(), hint_text="Заметка будет видна всем читателям группы",
                                       text_size=15, content_padding=8, max_length=20000)
        self.route = "note"
        self.render()

    async def save_note(self):
        if self.refreshing or self.stale_editor():
            return
        if self.editor_cloud_note is not None:
            # Текст читается в UI-потоке до отправки фоновой задачи.
            text = self.note_field.value or ""
            if await self.perform(lambda: self.cloud.save_note(self.workspace.group, self.editor_entry, text,
                                                              self.editor_cloud_note.get("id"),
                                                              image_additions=self.photo_additions,image_removals=self.photo_removals),
                                  "Сохраняем на устройстве…", success="Заметка сохранена. Отправим при наличии сети."):
                self.route = "notes"
                self.render()
                await self.sync_cloud(silent=True)
            return
        if await self.perform(lambda: self.workspace.save_note(self.editor_entry, self.note_field.value or ""),
                              "Сохраняем заметку…", success="Заметка сохранена локально."):
            self.route = "schedule"
            self.render()

    async def save_profile(self):
        if self.refreshing:
            return
        nick, group, dark = self.profile_fields
        new_nick, new_group, new_theme = nick.value or "", group.value or "", "dark" if dark.value else "light"
        changed_nick = new_nick.strip() != self.workspace.nickname
        def save():
            self.workspace.save_profile(new_nick, new_group, new_theme)
            if self.cloud_ready and changed_nick:
                self.cloud.request_nickname(new_nick)
        if await self.perform(save,
                              "Сохраняем профиль…", success="Профиль сохранён."):
            self.prepare_profile()
            self.render()
            if self.cloud_ready:
                await self.sync_cloud(silent=True)

    async def synchronize(self, silent=False):
        if self.busy or self.refreshing:
            return False
        requested = copy(self.workspace)

        def operation():
            results, failed = [], False

            def update(label, action):
                nonlocal failed
                try:
                    result = str(action() or "Готово")
                    if result.casefold().startswith(label.casefold() + " "):
                        result = result[len(label):].lstrip()
                    result = result[0].lower() + result[1:]
                    results.append(f"{label}: {result}")
                except (DatabaseUnavailable, ScheduleApiError, CloudApiError, ValueError, OSError) as exc:
                    failed = True
                    results.append(f"{label}: {exc}")
                except Exception:
                    logging.exception("Ошибка общего обновления: %s", label)
                    failed = True
                    results.append(f"{label}: не удалось завершить обновление")

            # Один UI-цикл и итог, но независимые источники: ошибка одного не блокирует другой.
            update("Расписание", requested.synchronize)
            if requested.group == self.workspace.group:
                for field in ("entries", "last_sync", "boundary_entries", "boundary_coverage"):
                    setattr(self.workspace, field, getattr(requested, field))
            if self.widget is not None and self.widget_teacher is not None:
                update("Виджет", self.sync_widget_teacher)
            if self.cloud_ready and self.workspace.nickname:
                update("Заметки", self.synchronize_cloud_data)
            elif self.cloud:
                failed = True
                results.append("Заметки: задайте ник в профиле" if self.cloud_ready else
                               "Заметки: облачное хранилище недоступно")
            message = " · ".join(results)
            if failed:
                raise ValueError(message)
            return message

        ok = await self.perform(operation, "Обновляем расписание и заметки…", notify=not silent, background=True)
        if self.route == "profile" and not self.dirty():
            self.prepare_profile()
            self.render()
        return ok

    def synchronize_cloud_data(self):
        """Общая операция данных: используется кнопкой и отдельными фоновыми повторами."""
        w = self.workspace
        months = {day.replace(day=1) for day in [w.selected_day, *week_dates(w.selected_day)]}
        try:
            message = self.cloud.synchronize(w.nickname, w.group, months)
            self.cloud_message = message
            # Подпись профиля едина на связанных устройствах; старые подписи не переписываем.
            if self.cloud.nickname != w.nickname:
                w.repository.save_local_nickname(self.cloud.nickname)
                w.nickname = self.cloud.nickname
            return message
        except (CloudApiError, ValueError, DatabaseUnavailable, OSError) as exc:
            self.cloud_message = str(exc)
            raise

    async def sync_cloud(self, silent=False):
        if self.busy or not self.cloud_ready:
            return
        if self.refreshing:
            self.pending_cloud = True
            return
        ok = await self.perform(self.synchronize_cloud_data, "Синхронизируем общие заметки…", notify=not silent, background=True)
        if self.route == "profile" and not self.dirty():
            self.prepare_profile()
            self.render()
        return ok

    async def show_pair_code(self):
        result = None
        def create():
            nonlocal result
            result = self.cloud.create_pair_code(self.workspace.nickname)
        if await self.perform(create, "Создаём код привязки…", notify=False):
            self.page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text("Привязка другого устройства"),
                content=ft.Container(ft.Column([
                    ft.Text("На втором устройстве откройте профиль → «Привязать по коду». Код даёт доступ к изменению ваших заметок."),
                    ft.Text(result["code"], selectable=True, size=17, weight=ft.FontWeight.W_600),
                    ft.Text("Действует 10 минут, только для одного устройства. Не публикуйте его и не отправляйте в общий чат.", size=12),
                ], spacing=16, tight=True), width=300 if self.compact else 440),
                actions=[ft.TextButton("Закрыть", on_click=event_for(self.cancel_dialog))]))

    async def show_pair_input(self):
        if self.busy:
            return
        self.pair_field = ft.TextField(label="Код с другого устройства", max_length=40, password=True,
                                       can_reveal_password=True)
        self.page.show_dialog(ft.AlertDialog(modal=True, title=ft.Text("Привязать устройство"),
            content=ft.Container(ft.Column([
                ft.Text("Вставьте код своего основного устройства. На этом устройстве не должно быть собственных облачных заметок и неотправленных правок.", size=13),
                self.pair_field,
            ], spacing=16, tight=True), width=300 if self.compact else 440),
            actions=[ft.TextButton("Отмена", on_click=event_for(self.cancel_dialog)),
                     ft.FilledButton("Привязать", on_click=event_for(self.redeem_pair))]))

    async def redeem_pair(self):
        code = self.pair_field.value or ""
        self.close_dialog()
        if await self.perform(lambda: self.cloud.redeem_pair_code(code, self.workspace.nickname),
                              "Привязываем устройство…", success="Устройство привязано."):
            await self.sync_cloud(silent=True)

    async def confirm_resolve(self, note_id, keep_local):
        if self.refreshing:
            self.page.show_dialog(ft.SnackBar(ft.Text("Закончим синхронизацию, и можно будет выбрать версию.")))
            return
        self.confirm("Разрешить конфликт?", "Ваш текст и новые неотправленные фото останутся отдельной заметкой. Уже общие фото останутся у облачной версии."
                     if keep_local else "Неотправленные правки и новые фото этой заметки будут отброшены в пользу облачной версии.",
                     "Продолжить", event_for(self.resolve_conflict, note_id, keep_local))

    async def resolve_conflict(self, note_id, keep_local):
        self.close_dialog()
        if self.refreshing:
            return
        if await self.perform(lambda: self.cloud.resolve(note_id, keep_local_copy=keep_local),
                              "Сохраняем выбор…", success="Конфликт разрешён."):
            await self.sync_cloud(silent=True)

    async def retry_storage(self):
        await self.start()

    async def select_day(self, day):
        if not self.busy:
            previous_month = self.workspace.selected_day.replace(day=1)
            self.workspace.selected_day = day
            self.render()
            if day.replace(day=1) != previous_month and self.cloud_ready and self.cloud.profile_id:
                await self.sync_cloud(silent=True)

    async def move_week(self, offset):
        await self.select_day(self.workspace.selected_day + timedelta(days=7 * offset))

    async def toggle_preview(self, event):
        await self.perform(lambda: self.workspace.save_mobile_preview(event.control.value),
                           "Сохраняем вид…", success="", notify=False)

    async def on_resize(self, _event):
        # Текстовые поля не пересоздаются: изменение размера не теряет черновик.
        self.render()
        self.refresh_album()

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
        if self.refreshing or self.stale_editor():
            return
        if self.editor_cloud_note is not None:
            if await self.perform(lambda: self.cloud.save_note(self.workspace.group, self.editor_entry, "",
                                                               self.editor_cloud_note["id"], deleted=True),
                                  "Сохраняем удаление…", success="Удаление сохранено на устройстве."):
                self.route = "notes"
                self.render()
                await self.sync_cloud(silent=True)
            return
        if await self.perform(lambda: self.workspace.delete_note(self.editor_entry),
                              "Удаляем заметку…", success="Заметка удалена."):
            self.route = "schedule"
            self.render()

    def stale_editor(self):
        draft = self.editor_cloud_note
        if not draft or not draft.get("id"):
            return False
        current = self.cloud.state["notes"].get(draft["id"])
        if current and not current["deleted"] and current["revision"] == draft["revision"]:
            return False
        self.status_kind = "error"
        self.status = "Заметка изменилась на другом устройстве. Скопируйте черновик и откройте её заново."
        self.render()
        return True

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

    async def on_mobile_back(self,event):
        if self.help_open or self.calendar_month:
            await event.control.confirm_pop(False)
            if self.help_open:
                await self.close_help()
            else:
                await self.close_calendar()
            return
        if self.gallery:
            await event.control.confirm_pop(False)
            await self.close_photo()
            return
        if self.route=="schedule" and not self.busy:
            await event.control.confirm_pop(True)
            return
        await event.control.confirm_pop(False)
        if self.busy:
            return
        target="notes" if self.route=="note" and self.editor_cloud_note is not None else "schedule"
        await self.navigate(target)

    async def on_mobile_lifecycle(self,event):
        self.app_active=event.state==ft.AppLifecycleState.RESUME
        if (self.app_active and not self.gallery and not self.help_open and not self.calendar_month
                and self.workspace.ready and self.workspace.nickname and not self.busy
                and not self.dirty() and self.route in ("schedule","notes")):
            await self.synchronize(silent=True)

    async def close_window(self):
        self.closing=True
        if self.photo_task:
            self.photo_task.cancel()
        if self.cloud_task:
            self.cloud_task.cancel()
        await self.page.window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Не подключаться к PostgreSQL и API")
    parser.add_argument("--storage", choices=("postgres", "files"), default="postgres", help="Локальное хранилище; серверная PostgreSQL в Supabase не меняется")
    args = parser.parse_args()

    async def start(page: ft.Page):
        document = AtomicDocument() if args.storage == "files" and not args.demo else None
        legacy_sessions = Path(__file__).with_name(".local") / "cloud"
        migration_required = bool(document and not document.path.exists() and list(legacy_sessions.glob("*.session")))
        workspace = create_demo_workspace() if args.demo else ScheduleWorkspace(
            FileRepository(document, require_migration=migration_required) if document else None)
        teachers = TeacherWorkspace(FileTeacherRepository(document)) if document else None
        cloud = None
        if not args.demo:
            try:
                config = CloudConfig.load()
                store = FileCloudStore(config.url, document) if document else PostgresCloudStore(config.url, workspace.repository)
                secrets = WindowsSessionStore(config.url, document.path.parent / "cloud" if document else None)
                cloud = CloudNotes(CloudClient(config), store, secrets)
                cloud.images=NoteImages(ImageFiles((document.path.parent if document else Path(__file__).with_name(".local"))/"photos"))
            except ValueError:
                pass  # Без публичного конфига прежний локальный сценарий продолжает работать.
        app = AlwaysDSTUFlet(page, workspace, teacher_workspace=teachers, cloud=cloud)
        await app.start()

    ft.run(start, assets_dir=str(Path(__file__).with_name("assets")))


if __name__ == "__main__":
    main()
