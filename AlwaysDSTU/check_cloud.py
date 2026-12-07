"""По умолчанию только чтение. --roundtrip явно разрешает тестовую запись."""

import argparse
import copy
from datetime import date, time
from uuid import uuid4

from cloud_api import CloudApiError, CloudClient, CloudConfig


def roundtrip(config):
    """Два временных технических пользователя; никаких локальных пользовательских данных."""
    from cloud_notes import CloudNotes
    from database import ScheduleEntry

    class MemoryStore:
        def __init__(self):
            self.value = None

        def load(self):
            return copy.deepcopy(self.value)

        def save(self, payload):
            self.value = copy.deepcopy(payload)

    def device():
        result = CloudNotes(CloudClient(config), MemoryStore(), MemoryStore())
        result.initialize()
        return result

    a, b = device(), device()
    group = "__TEST_" + uuid4().hex[:16]
    day = date.today()
    entry = ScheduleEntry(-1, day, time(8, 30), time(10, 5), "Проверка облачной синхронизации", "", "", None, "")
    month = day.replace(day=1)
    sync = lambda service: service.synchronize("Тест синхронизации", group, [month])
    note_id = None
    try:
        sync(a)
        code = a.create_pair_code("Тест синхронизации")["code"]
        b.redeem_pair_code(code, "Тест второго устройства")
        sync(b)
        if a.profile_id != b.profile_id:
            raise ValueError("Тест: устройства не привязались к одному профилю.")
        note_id = a.save_note(group, entry, "Тестовая заметка. Будет удалена после проверки.")
        sync(a)
        sync(b)
        if len(b.notes_for(group, entry)) != 1:
            raise ValueError("Тест: второе устройство не получило заметку.")
        b.save_note(group, entry, "Тестовая правка со второго устройства.", note_id)
        sync(b)
        sync(a)
        if a.notes_for(group, entry)[0]["body"] != "Тестовая правка со второго устройства.":
            raise ValueError("Тест: обратная синхронизация не подтверждена.")
        print("Сквозная проверка: вход, привязка, публикация, чтение и правка со второго устройства — OK.")
    finally:
        if note_id:
            # Только собственная заметка в уникальной тестовой группе, не очистка чужих данных.
            try:
                # Перед удалением получаем последнюю ревизию после правки на B.
                sync(a)
                if not a.state["notes"][note_id]["deleted"]:
                    a.save_note(group, entry, "", note_id, deleted=True)
                    sync(a)
                sync(b)
                if b.notes_for(group, entry):
                    raise ValueError("Удаление не подтверждено")
                print("Тестовая заметка удалена, удаление получено вторым устройством.")
            except Exception:
                print(f"Проверьте тестовую заметку вручную: группа {group}, id {note_id}. Секреты не выводятся.")
                raise
    print("В Supabase остаются два тестовых анонимных пользователя и служебная история; содержимое заметки очищено.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    writes=parser.add_mutually_exclusive_group()
    writes.add_argument("--roundtrip", action="store_true", help="Создать 2 тестовых анонимных пользователя и тестовую заметку, затем удалить её")
    writes.add_argument("--photos-roundtrip", action="store_true", help="Создать 2 тестовых пользователя и 15 искусственных фото, проверить Storage/права/привязку и удалить тестовые данные")
    args = parser.parse_args()
    try:
        client = CloudClient(CloudConfig.load())
        client.health()
        print("Supabase: соединение и публичный API-ключ работают.")
        settings = client.auth_settings()
        enabled = settings.get("external", {}).get("anonymous_users", False)
        print("Анонимный вход: " + ("включён" if enabled else "ещё не включён"))
        try:
            version = client.rpc("cloud_api_version")
        except CloudApiError as exc:
            if exc.status == 404:
                print("Облачная схема: ещё не установлена. Нужна миграция из supabase/migrations.")
                return
            raise
        print(f"Облачная схема: версия {version}.")
        if args.roundtrip or args.photos_roundtrip:
            if not enabled:
                raise ValueError("Для сквозной проверки нужно включить анонимный вход.")
            if args.photos_roundtrip:
                from check_cloud_images import photo_roundtrip
                photo_roundtrip(client.config,output=lambda message:print(message,flush=True))
            else:
                roundtrip(client.config)
    except (CloudApiError, ValueError) as exc:
        print(str(exc))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
