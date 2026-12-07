"""Одноразовый перенос локальной PostgreSQL в файловый кэш; исходная БД только читается.

Перед запуском закрыть все экземпляры приложения. Существующий файловый кэш не перезаписывается.
Облачные UUID/операции/профиль сохраняются без изменений, старые заметки не публикуются.
"""

import argparse
import copy
from datetime import datetime
from pathlib import Path

from database import DatabaseUnavailable, PostgresRepository, ScheduleEntry
from file_repository import AtomicDocument, allocate, empty_payload, encode_lesson, group_state
from cloud_storage import WindowsSessionStore


def export_postgres(repository):
    payload = empty_payload()
    with repository._connect() as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        settings = dict(connection.execute("SELECT setting_key, setting_value FROM app_settings").fetchall())
        payload["settings"] = {key: value for key, value in settings.items() if key in ("nickname", "selected_group", "ui_theme")}
        payload["settings"]["mobile_preview"] = settings.get("mobile_preview") == "true"
        for group_id, name in connection.execute("SELECT group_id, group_name FROM groups ORDER BY group_name").fetchall():
            state = group_state(payload, name)
            snapshots = connection.execute("SELECT snapshot_id, downloaded_at FROM schedule_snapshots WHERE group_id = %s "
                "ORDER BY is_current DESC, downloaded_at DESC, snapshot_id DESC LIMIT 2", (group_id,)).fetchall()
            for snapshot_id, downloaded in snapshots:
                rows = connection.execute("SELECT l.lesson_id,l.lesson_date,l.start_time,l.end_time,l.subject,"
                    "coalesce(l.teacher,''),coalesce(l.room,''),n.note_id,coalesce(n.note_text,''),coalesce(n.author_name,'') "
                    "FROM lessons l LEFT JOIN LATERAL (SELECT note_id,note_text,author_name FROM notes WHERE lesson_id=l.lesson_id "
                    "ORDER BY updated_at DESC,note_id DESC LIMIT 1) n ON TRUE WHERE l.snapshot_id=%s ORDER BY l.lesson_date,l.start_time,l.lesson_id",
                    (snapshot_id,)).fetchall()
                entries = []
                for row in rows:
                    entry = encode_lesson(ScheduleEntry(*row))
                    # Локальные SQL id из разных таблиц могут совпадать: выделяем новые, облачные UUID не трогаем.
                    entry["lesson_id"] = allocate(payload)
                    entry["note_id"] = allocate(payload) if entry["note_id"] is not None else None
                    entries.append(entry)
                state["versions"].append(dict(id=allocate(payload), downloaded_at=downloaded.isoformat(), entries=entries))
            if snapshots:
                current = snapshots[0][0]
                boundary = connection.execute("SELECT lesson_date,start_time,end_time,subject,teacher,room FROM boundary_lessons "
                                              "WHERE snapshot_id=%s ORDER BY lesson_date,start_time", (current,)).fetchall()
                state["boundary"] = [dict(lesson_date=row[0].isoformat(), start_time=row[1].isoformat(), end_time=row[2].isoformat(),
                    subject=row[3], teacher=row[4], room=row[5], pair_number=None) for row in boundary]
                coverage = connection.execute("SELECT response_first_date,response_last_date FROM boundary_cache_state WHERE snapshot_id=%s",
                                              (current,)).fetchone()
                state["coverage"] = [value.isoformat() for value in coverage] if coverage else None
                stamp = connection.execute("SELECT sync_time FROM sync_log WHERE group_id=%s AND snapshot_id=%s AND status='Успешно' "
                                           "ORDER BY sync_time DESC,sync_id DESC LIMIT 1", (group_id, current)).fetchone()
                state["last_sync"] = stamp[0].isoformat() if stamp else None
            archived = connection.execute("SELECT lesson_date,start_time,end_time,subject,teacher,room,note_text,author_name,matching_unique "
                                          "FROM detached_notes WHERE group_id=%s", (group_id,)).fetchall()
            for row in archived:
                state["archive"].append(dict(lesson_id=allocate(payload), note_id=allocate(payload), lesson_date=row[0].isoformat(),
                    start_time=row[1].isoformat(), end_time=row[2].isoformat(), subject=row[3], teacher=row[4], room=row[5],
                    note_text=row[6], author_name=row[7], matching_unique=row[8]))
        for table in ("teacher_directory_cache", "teacher_schedule_cache", "cloud_client_state"):
            # Предыдущая версия схемы могла ещё не создавать необязательный кэш.
            exists = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]
            if not exists:
                continue
            if table == "teacher_directory_cache":
                row = connection.execute("SELECT payload FROM teacher_directory_cache WHERE cache_id=1").fetchone()
                payload["teachers"]["directory"] = row[0] if row else []
            elif table == "teacher_schedule_cache":
                rows = connection.execute("SELECT teacher_id,month,teacher_name,department,downloaded_at,payload "
                                          "FROM teacher_schedule_cache ORDER BY downloaded_at").fetchall()
                for teacher_id, month, name, department, stamp, lessons in rows:
                    payload["teachers"]["months"][str(teacher_id)] = dict(teacher=dict(remote_id=teacher_id, name=name, department=department),
                        month=month, downloaded_at=stamp.isoformat(), lessons=lessons)
            else:
                for url, state in connection.execute("SELECT project_url,payload FROM cloud_client_state").fetchall():
                    payload["cloud"][url] = state
                    payload["cloud_revisions"][url] = 1
    payload["migration"] = dict(source="local PostgreSQL", exported_at=datetime.now().isoformat())
    return payload


def migrate(repository, document, *, session_source=None):
    if document.read() != empty_payload():
        raise ValueError("Файловый кэш уже содержит данные. Перенос отменён, объединение автоматически не выполняется.")
    # Экспорт не выполняет DDL/DML даже в старой БД.
    exported = export_postgres(repository)
    if session_source is not None:
        # Копируются только сессии экспортированных профилей, только на этом Windows-пользователе.
        # Исходные зашифрованные файлы не удаляются, никакого копирования всей .local нет.
        for url, cloud in exported["cloud"].items():
            if not cloud.get("profile_id"):
                continue
            old = WindowsSessionStore(url, session_source)
            session = old.load()
            if not session:
                raise ValueError("У экспортируемого профиля отсутствует защищённая сессия. Перенос остановлен без сброса профиля.")
            new = WindowsSessionStore(url, document.path.parent / "cloud")
            existing = new.load()
            if existing is not None and existing != session:
                raise ValueError("В файловом хранилище уже другая защищённая сессия. Перезапись запрещена.")
            if existing is None:
                new.save(session)
    def install(payload):
        if payload != empty_payload():
            raise ValueError("Файловый кэш уже содержит данные. Перенос отменён, объединение автоматически не выполняется.")
        payload.update(copy.deepcopy(exported))
    document.update(install)
    return exported


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-apps-closed", action="store_true", help="Подтверждаю, что все экземпляры приложения закрыты")
    args = parser.parse_args()
    if not args.confirm_apps_closed:
        parser.error("Закройте все экземпляры приложения и повторите с --confirm-apps-closed.")
    try:
        document = AtomicDocument()
        payload = migrate(PostgresRepository(), document, session_source=Path(__file__).with_name(".local") / "cloud")
        print(f"Перенесено групп: {len(payload['groups'])}, облачных профилей: {len(payload['cloud'])}.")
        print(f"Кэш: {document.path}. Исходная PostgreSQL и исходные защищённые сессии не изменены.")
        print("Не запускайте старый и новый режимы для одновременного редактирования: очереди после переноса раздельные.")
    except (DatabaseUnavailable, ValueError, OSError) as exc:
        print(str(exc))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
