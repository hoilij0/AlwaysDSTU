"""Переносимый офлайн-кэш JSON, не замена серверной PostgreSQL.

Запись атомарна: временный файл, fsync, резервная копия, replace.
Межпроцессная блокировка и перечитывание перед изменением защищают от lost update.
Повреждённый файл никогда не заменяется пустым, резервная копия не откатывается молча.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time as timer
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

from database import DatabaseUnavailable, DetachedNote, ScheduleEntry, ScheduleVersion, SuspiciousScheduleUpdate, _normalize_subject
from schedule_api import Lesson, Teacher, TeacherLesson
from teacher_repository import TeacherMonth


def data_directory():
    configured = os.environ.get("ALWAYS_DSTU_DATA_DIR") or os.environ.get("FLET_APP_STORAGE_DATA")
    return Path(configured).resolve() if configured else Path(__file__).with_name(".local") / "data"


def empty_payload():
    return dict(settings={}, groups={}, teachers=dict(directory=[], months={}), cloud={}, cloud_revisions={}, next_id=1)


def encode_lesson(lesson):
    value = asdict(lesson)
    for key in ("lesson_date", "start_time", "end_time"):
        value[key] = value[key].isoformat()
    return value


def decode_lesson(raw, cls=ScheduleEntry):
    raw = dict(raw)
    raw["lesson_date"] = date.fromisoformat(raw["lesson_date"])
    raw["start_time"] = time.fromisoformat(raw["start_time"])
    raw["end_time"] = time.fromisoformat(raw["end_time"])
    return cls(**raw)


def row_key(raw):
    return tuple(raw[key] for key in ("lesson_date", "start_time", "end_time", "subject", "teacher", "room"))


class AtomicDocument:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_directory() / "app-state.json"
        self.backup = self.path.with_suffix(".json.bak")
        self.lock = threading.RLock()

    @contextmanager
    def _locked(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_suffix(".lock").open("a+b") as stream:
                # Для msvcrt нужен хотя бы один байт; файл блокировки не удаляется.
                if stream.seek(0, 2) == 0:
                    stream.write(b"0")
                    stream.flush()
                started = timer.monotonic()
                while True:
                    try:
                        stream.seek(0)
                        if os.name == "nt":
                            import msvcrt
                            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if timer.monotonic() - started > 4:
                            raise DatabaseUnavailable("Локальное хранилище занято другим экземпляром. Повторите действие.") from None
                        timer.sleep(0.05)
                try:
                    yield
                finally:
                    stream.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def _read(self):
        if not self.path.exists():
            if self.backup.exists():
                raise DatabaseUnavailable("Основной файл кэша отсутствует, но есть резервная копия. Автоматический откат запрещён: проверьте данные.")
            return dict(format=1, generation=0, payload=empty_payload())
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(64_000_001)
            if len(raw) > 64_000_000:
                raise ValueError()
            document = json.loads(raw)
            if document["format"] != 1 or type(document["generation"]) is not int or document["generation"] < 0:
                raise ValueError()
            self._validate(document["payload"])
            return document
        except (OSError, KeyError, TypeError, ValueError):
            raise DatabaseUnavailable("Локальный кэш повреждён или недоступен. Файл и резервная копия сохранены; пустой кэш поверх них не создаётся.") from None

    @staticmethod
    def _validate(payload):
        if not all(isinstance(payload[key], dict) for key in ("settings", "groups", "teachers", "cloud", "cloud_revisions")):
            raise ValueError("Некорректная структура кэша")
        if type(payload["next_id"]) is not int or payload["next_id"] < 1:
            raise ValueError("Некорректный счётчик кэша")
        for state in payload["groups"].values():
            if not isinstance(state["versions"], list) or len(state["versions"]) > 2 or not isinstance(state["archive"], list):
                raise ValueError("Некорректная история кэша")
            for version in state["versions"]:
                datetime.fromisoformat(version["downloaded_at"])
                if type(version["id"]) is not int or version["id"] < 1:
                    raise ValueError("Некорректный идентификатор снимка")
                for raw in version["entries"]:
                    entry = decode_lesson(raw)
                    if entry.end_time <= entry.start_time or entry.lesson_id < 1:
                        raise ValueError("Некорректное занятие")
            for raw in state["archive"]:
                decode_lesson({key: value for key, value in raw.items() if key != "matching_unique"})
            for raw in state["boundary"]:
                decode_lesson(raw, Lesson)
            if state["coverage"] is not None:
                if len(state["coverage"]) != 2 or date.fromisoformat(state["coverage"][0]) > date.fromisoformat(state["coverage"][1]):
                    raise ValueError("Некорректные границы кэша")
            if state["last_sync"] is not None:
                datetime.fromisoformat(state["last_sync"])
        for raw in payload["teachers"]["directory"]:
            Teacher(**raw)
        for raw in payload["teachers"]["months"].values():
            Teacher(**raw["teacher"])
            datetime.fromisoformat(raw["downloaded_at"])
            for lesson in raw["lessons"]:
                decode_lesson(lesson, TeacherLesson)

    def read(self):
        with self._locked():
            return copy.deepcopy(self._read()["payload"])

    def _atomic_bytes(self, target, content):
        descriptor, name = tempfile.mkstemp(prefix="cache-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, target)
        finally:
            if os.path.exists(name):
                os.unlink(name)  # Только собственный временный файл, не пользовательский кэш.

    def update(self, action):
        with self._locked():
            document = self._read()
            result = action(document["payload"])
            self._validate(document["payload"])
            document["generation"] += 1
            content = json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2).encode()
            if len(content) > 64_000_000:
                raise DatabaseUnavailable("Кэш превышает безопасный размер. Данные не заменены.")
            if self.path.exists():
                self._atomic_bytes(self.backup, self.path.read_bytes())
            self._atomic_bytes(self.path, content)
            return result


def allocate(payload):
    value = payload["next_id"]
    payload["next_id"] += 1
    return value


def group_state(payload, group):
    return payload["groups"].setdefault(group.strip(), dict(versions=[], boundary=[], coverage=None, last_sync=None, archive=[]))


class FileRepository:
    def __init__(self, document=None, *, require_migration=False):
        self.document = document or AtomicDocument()
        self.require_migration = require_migration

    def initialize_schema(self):
        if self.require_migration and not self.document.path.exists():
            raise DatabaseUnavailable("Найдена прежняя облачная сессия. Сначала закройте приложение и перенесите кэш командой "
                                      "python migrate_cache.py --confirm-apps-closed. Новый пустой профиль не создаётся.")
        self.document.read()

    def list_groups(self):
        return sorted(self.document.read()["groups"])

    def _setting(self, key, default=None):
        return self.document.read()["settings"].get(key, default)

    def selected_group(self):
        return self._setting("selected_group")

    def local_nickname(self):
        return self._setting("nickname", "")

    def ui_theme(self):
        value = self._setting("ui_theme", "light")
        return value if value in ("light", "dark") else "light"

    def mobile_preview(self):
        return self._setting("mobile_preview", False) is True

    def save_mobile_preview(self, enabled):
        self.document.update(lambda payload: payload["settings"].update(mobile_preview=bool(enabled)))

    def help_hidden(self):
        return self._setting("help_hidden", False) is True

    def save_help_hidden(self, hidden):
        self.document.update(lambda payload: payload["settings"].update(help_hidden=bool(hidden)))

    def save_widget_teacher(self, teacher_id):
        def action(payload):
            if teacher_id is not None and str(teacher_id) not in payload["teachers"]["months"]:
                raise ValueError("Сначала загрузите расписание преподавателя.")
            payload["settings"]["widget_teacher_id"] = teacher_id
        self.document.update(action)

    def widget_teacher_month(self):
        payload = self.document.read()
        teacher_id = payload["settings"].get("widget_teacher_id")
        if teacher_id is None:
            return None
        raw = payload["teachers"]["months"].get(str(teacher_id))
        if not raw:
            raise ValueError("Выбранное расписание преподавателя недоступно.")
        return decode_teacher_month(raw)

    def save_profile_settings(self, nickname, group_name, theme):
        nickname, group_name = nickname.strip(), group_name.strip()
        if not 1 <= len(nickname) <= 50 or not 1 <= len(group_name) <= 100 or theme not in ("light", "dark"):
            raise ValueError("Проверьте ник, группу и тему профиля.")
        self.document.update(lambda payload: payload["settings"].update(nickname=nickname, selected_group=group_name, ui_theme=theme))

    def save_local_nickname(self, nickname):
        if not 1 <= len(nickname.strip()) <= 50:
            raise ValueError("Укажите ник от 1 до 50 символов.")
        self.document.update(lambda payload: payload["settings"].update(nickname=nickname.strip()))

    def _group(self, group):
        return self.document.read()["groups"].get(group.strip(), dict(versions=[], archive=[], boundary=[], coverage=None, last_sync=None))

    def current_schedule(self, group):
        versions = self._group(group)["versions"]
        return [decode_lesson(row) for row in versions[0]["entries"]] if versions else []

    def current_snapshot_id(self, group):
        versions = self._group(group)["versions"]
        return versions[0]["id"] if versions else None

    def latest_schedule_versions(self, group):
        return [ScheduleVersion(item["id"], datetime.fromisoformat(item["downloaded_at"]),
                                [decode_lesson(row) for row in item["entries"]]) for item in self._group(group)["versions"]]

    def last_successful_sync(self, group):
        value = self._group(group)["last_sync"]
        return datetime.fromisoformat(value) if value else None

    def boundary_schedule(self, group):
        state = self._group(group)
        coverage = tuple(date.fromisoformat(item) for item in state["coverage"]) if state["coverage"] else None
        return [decode_lesson(item, Lesson) for item in state["boundary"]], coverage

    def record_sync_failure(self, group, details):
        def action(payload):
            group_state(payload, group)["last_error"] = str(details)[:2000]
        self.document.update(action)

    def save_schedule(self, group_name, lessons, *, allow_large_decrease=False, full_response=None):
        if not group_name.strip() or not lessons:
            raise ValueError("Нельзя заменить кэш пустым расписанием.")
        incoming = sorted({row_key(encode_lesson(lesson)) for lesson in lessons})
        months = {row[0][:7] for row in incoming}
        if len(months) != 1 or any(row[1] >= row[2] or not row[3].strip() for row in incoming):
            raise ValueError("Нужны корректные занятия одного месяца.")
        month = next(iter(months))

        def action(payload):
            state = group_state(payload, group_name)
            versions = state["versions"]
            previous = versions[0]["entries"] if versions else []
            same_month = all(row["lesson_date"][:7] == month for row in previous)
            if (not allow_large_decrease and same_month and len(previous) >= 6 and len(incoming) * 2 < len(previous)):
                raise SuspiciousScheduleUpdate(len(previous), len(incoming))
            unchanged = versions and sorted(row_key(row) for row in previous) == incoming
            if not unchanged:
                self._archive(state, previous)
                rows = []
                for values in incoming:
                    raw = dict(zip(("lesson_date", "start_time", "end_time", "subject", "teacher", "room"), values))
                    raw.update(lesson_id=allocate(payload), note_id=None, note_text="", author_name="")
                    rows.append(raw)
                self._restore(state, rows)
                version = dict(id=allocate(payload), downloaded_at=datetime.now().isoformat(), entries=rows)
                state["versions"] = [version, *versions[:1]] if same_month else [version]
                state["boundary"], state["coverage"] = [], None
            if full_response is not None:
                if not full_response:
                    raise ValueError("Пустой ответ не заменяет граничный кэш.")
                first = date.fromisoformat(month + "-01")
                next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
                last = next_month - timedelta(days=1)
                first_week, last_week = first - timedelta(days=first.weekday()), last + timedelta(days=6 - last.weekday())
                boundary = {row_key(encode_lesson(item)) for item in full_response
                            if first_week <= item.lesson_date <= last_week and item.lesson_date.strftime("%Y-%m") != month}
                state["boundary"] = [dict(zip(("lesson_date", "start_time", "end_time", "subject", "teacher", "room"), row),
                                           pair_number=None) for row in sorted(boundary)]
                dates = [item.lesson_date for item in full_response]
                state["coverage"] = [min(dates).isoformat(), max(dates).isoformat()]
            state["last_sync"] = datetime.now().isoformat()
            return state["versions"][0]["id"]
        return self.document.update(action)

    @staticmethod
    def _archive(state, previous):
        counts = Counter((row["lesson_date"], _normalize_subject(row["subject"])) for row in previous)
        for row in previous:
            if not row["note_text"]:
                continue
            saved = dict(row, matching_unique=counts[(row["lesson_date"], _normalize_subject(row["subject"]))] == 1)
            state["archive"] = [item for item in state["archive"] if row_key(item) != row_key(saved)]
            state["archive"].append(saved)

    @staticmethod
    def _restore(state, rows):
        archived = list(state["archive"])
        counts = Counter((row["lesson_date"], _normalize_subject(row["subject"])) for row in archived)
        new_counts = Counter((row["lesson_date"], _normalize_subject(row["subject"])) for row in rows)
        remaining = list(rows)
        for exact_only in (True, False):
            for note in list(archived):
                key = (note["lesson_date"], _normalize_subject(note["subject"]))
                if exact_only:
                    candidates = [row for row in remaining if row_key(row) == row_key(note)]
                elif note.get("matching_unique", False) and counts[key] == new_counts[key] == 1:
                    candidates = [row for row in remaining if (row["lesson_date"], _normalize_subject(row["subject"])) == key]
                else:
                    continue
                if len(candidates) == 1:
                    row = candidates[0]
                    row.update(note_id=note["note_id"], note_text=note["note_text"], author_name=note["author_name"])
                    remaining.remove(row)
                    archived.remove(note)
                    state["archive"].remove(note)

    def save_note(self, lesson_id, text, author_name=""):
        if not text.strip():
            raise ValueError("Заметка не может быть пустой.")
        def action(payload):
            for state in payload["groups"].values():
                for row in state["versions"][0]["entries"] if state["versions"] else []:
                    if row["lesson_id"] == lesson_id:
                        row.update(note_id=row["note_id"] or allocate(payload), note_text=text.strip(), author_name=author_name)
                        if author_name.strip():
                            payload["settings"]["nickname"] = author_name.strip()
                        return row["note_id"]
            raise ValueError("Занятие уже не в текущем снимке. Скопируйте текст и откройте пару заново.")
        return self.document.update(action)

    def delete_note(self, note_id):
        def action(payload):
            for state in payload["groups"].values():
                for row in state["versions"][0]["entries"] if state["versions"] else []:
                    if row["note_id"] == note_id:
                        row.update(note_id=None, note_text="", author_name="")
                        return True
            return False
        return self.document.update(action)

    def detached_notes(self, group_name):
        return [DetachedNote(row["note_id"], date.fromisoformat(row["lesson_date"]), time.fromisoformat(row["start_time"]),
                             row["subject"], row["note_text"], row["author_name"]) for row in self._group(group_name)["archive"]]


def decode_teacher_month(raw):
    return TeacherMonth(Teacher(**raw["teacher"]), raw["month"], datetime.fromisoformat(raw["downloaded_at"]),
                        [decode_lesson(item, TeacherLesson) for item in raw["lessons"]])


class FileTeacherRepository:
    def __init__(self, document):
        self.document = document

    def initialize_schema(self):
        self.document.read()

    def cached_teachers(self):
        return [Teacher(**raw) for raw in self.document.read()["teachers"]["directory"]]

    def save_teachers(self, teachers):
        if not teachers:
            raise ValueError("Пустой справочник не заменяет сохранённый.")
        self.document.update(lambda payload: payload["teachers"].update(directory=[asdict(item) for item in teachers]))

    def cached_month(self, teacher_id, month):
        raw = self.document.read()["teachers"]["months"].get(str(teacher_id))
        if not raw or raw["month"] != month:
            return None
        return decode_teacher_month(raw)

    def save_month(self, teacher, month, lessons):
        if date.fromisoformat(month + "-01").strftime("%Y-%m") != month or not lessons or any(
                item.lesson_date.strftime("%Y-%m") != month or item.end_time <= item.start_time for item in lessons):
            raise ValueError("Нужно непустое корректное расписание одного месяца.")
        def action(payload):
            payload["teachers"]["months"][str(teacher.remote_id)] = dict(teacher=asdict(teacher), month=month,
                downloaded_at=datetime.now().isoformat(), lessons=[encode_lesson(item) for item in lessons])
        self.document.update(action)


class FileCloudStore:
    def __init__(self, project_url, document):
        self.project_url, self.document, self.revision = project_url, document, 0

    def load(self):
        payload = self.document.read()
        self.revision = payload["cloud_revisions"].get(self.project_url, 0)
        return copy.deepcopy(payload["cloud"].get(self.project_url))

    def save(self, state):
        def action(payload):
            if payload["cloud_revisions"].get(self.project_url, 0) != self.revision:
                raise ValueError("Облачный кэш изменён другим экземпляром. Закройте лишнее окно и перезапустите приложение.")
            payload["cloud"][self.project_url] = copy.deepcopy(state)
            payload["cloud_revisions"][self.project_url] = self.revision + 1
        self.document.update(action)
        self.revision += 1
