"""Точка входа автономного Windows-клиента: файловый кэш, PostgreSQL только в облаке."""

import json
import os
import sys
import tempfile
from datetime import date, time
from pathlib import Path


def storage_location():
    configured = os.environ.get("ALWAYS_DSTU_DATA_DIR") or os.environ.get("FLET_APP_STORAGE_DATA")
    if configured:
        return Path(configured)
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise ValueError("Не найден постоянный каталог данных Windows.")
        return Path(base) / "AlwaysDSTU" / "data"
    return Path(__file__).with_name(".local") / "data"


def self_test(report):
    """Проверка внутри собранного EXE без PostgreSQL, сети и пользовательских данных."""
    from file_repository import AtomicDocument, FileRepository, FileCloudStore
    from cloud_storage import WindowsSessionStore
    from schedule_api import Lesson
    from note_images import ImageFiles, prepare_photo
    from PIL import Image
    import io
    with tempfile.TemporaryDirectory(prefix="alwaysdstu-selftest-") as temporary:
        document = AtomicDocument(Path(temporary) / "app-state.json")
        repository = FileRepository(document)
        repository.initialize_schema()
        repository.save_profile_settings("Тест", "ТЕСТ", "dark")
        repository.save_schedule("ТЕСТ", [Lesson(date(2026, 12, 7), time(8, 30), time(10, 5), "Тестовая пара")])
        entry = repository.current_schedule("ТЕСТ")[0]
        repository.save_note(entry.lesson_id, "Тест офлайн", "Тест")
        reopened = FileRepository(AtomicDocument(document.path))
        if reopened.current_schedule("ТЕСТ")[0].note_text != "Тест офлайн":
            raise ValueError("Не пройдена проверка перезапуска кэша")
        queue = FileCloudStore("https://test.supabase.co", document)
        queue.load()
        queue.save({"test": "queue"})
        secrets = WindowsSessionStore("https://test.supabase.co", Path(temporary) / "sessions")
        secrets.save({"test": "protected"})
        if secrets.load() != {"test": "protected"}:
            raise ValueError("Не пройдена проверка DPAPI")
        source = io.BytesIO()
        Image.new("RGB", (2000, 1000), "blue").save(source, format="PNG")
        photo = prepare_photo(source.getvalue())
        files = ImageFiles(Path(temporary) / "photos")
        from uuid import uuid4
        photo["id"] = str(uuid4())
        files.save(photo["id"], photo["data"])
        if files.read(photo) != photo["data"] or photo["width"] != 1600:
            raise ValueError("Не пройдена проверка фотографий")
    Path(report).write_text(json.dumps({"ok": True, "frozen": bool(getattr(sys, "frozen", False)),
                                      "checks": ["file_cache_restart", "cloud_queue", "windows_dpapi", "photo_compression_cache"],
                                      "network_used": False, "postgres_used": False}), encoding="utf-8")


def main():
    if "--self-test-output" in sys.argv:
        index = sys.argv.index("--self-test-output")
        self_test(sys.argv[index + 1])
        return
    os.environ["ALWAYS_DSTU_DATA_DIR"] = str(storage_location())
    # Упакованный клиент никогда не выбирает PostgreSQL даже при ошибочном аргументе.
    if "--storage" in sys.argv:
        index = sys.argv.index("--storage")
        del sys.argv[index:index + 2]
    sys.argv.extend(["--storage", "files"])
    from flet_main import main as flet_main
    flet_main()


if __name__ == "__main__":
    main()
