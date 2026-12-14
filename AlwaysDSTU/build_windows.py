"""Сборка внутренней Windows-беты из разрешённого списка исходников.

Не копирует .env, .local, отчёты, тесты, PostgreSQL и пользовательские данные.
В assets записывается только проверенная публичная конфигурация Supabase.
Отдельные staging/output не перезаписывают прежние EXE и чужой build/dist.
"""

import argparse
import hashlib
import importlib.metadata
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from cloud_api import CloudConfig
from prepare_release import VERSION


SOURCES = (
    "portable_main.py", "flet_main.py", "file_repository.py", "database.py", "schedule_api.py",
    "schedule_workspace.py", "schedule_analysis.py", "teacher_workspace.py", "teacher_repository.py",
    "cloud_api.py", "cloud_notes.py", "cloud_storage.py", "note_images.py", "demo_workspace.py", "widget_snapshot.py",
    "calendar_export.py",
)


def stage_sources(root, stage, config):
    stage.mkdir(parents=True, exist_ok=True)
    for name in SOURCES:
        shutil.copy2(root / name, stage / name)
    (stage / "assets").mkdir()
    for name in ("icon.ico", "icon.png"):
        shutil.copy2(root / "assets" / name, stage / "assets" / name)
    public = dict(SUPABASE_URL=config.url, SUPABASE_PUBLISHABLE_KEY=config.publishable_key)
    (stage / "assets" / "cloud_public.json").write_text(json.dumps(public), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="dist/windows-beta", help="Новый, ещё не существующий каталог результата")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Для сборки Windows нужен обычный Windows CPython, не MSYS Python.")
    root = Path(__file__).resolve().parent
    output = Path(args.output).resolve()
    if output.exists():
        parser.error("Каталог результата уже существует. Выберите новый --output; прежняя сборка не удаляется.")
    config = CloudConfig.load()
    (root / "build").mkdir(exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="windows-beta-", dir=root / "build"))
    stage_sources(root, stage, config)
    # flet pack работает только со staging, поэтому его временная очистка не затрагивает проект.
    subprocess.run([sys.executable, "-m", "flet.cli", "pack", "portable_main.py",
        "--name", "AlwaysDSTU-beta", "--icon", "assets/icon.ico", "--add-data", "assets:assets",
        "--product-name", "Always DSTU Beta", "--product-version", "0.3.0", "--file-version", "0.3.0.0",
        "--file-description", "Always DSTU - internal beta", "--company-name", "AlwaysDSTU",
        "--distpath", str(output), "--yes"], cwd=stage, check=True)
    executable = output / "AlwaysDSTU-beta.exe"
    manifest = dict(version=VERSION, artifact=executable.name,
                    sha256=hashlib.sha256(executable.read_bytes()).hexdigest(), source_files=list(SOURCES),
                    source_sha256={name: hashlib.sha256((stage / name).read_bytes()).hexdigest() for name in SOURCES},
                    tools={name: importlib.metadata.version(name) for name in ("flet", "flet-desktop", "pyinstaller", "truststore", "Pillow")},
                    private_data_included=False, local_postgresql_required=False, android_tested=False)
    (output / "build-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Готово: {executable}")


if __name__ == "__main__":
    main()
