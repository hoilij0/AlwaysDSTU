"""Сборка APK из allowlist, без Windows-данных/паролей/psycopg и публикации в магазин."""

import argparse
import hashlib
import importlib.metadata
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from build_windows import SOURCES,stage_sources
from cloud_api import CloudConfig
from android_signing import sign_apk,signing_environment
from build_widget import build_widget_wheel,widget_sources,WIDGET_ROOT
from prepare_release import VERSION, ARCHITECTURES

ANDROID_SOURCES=tuple(name for name in SOURCES if name!="portable_main.py")+("mobile_main.py","mobile_storage.py")


def stage_android(root,stage,config):
    stage_sources(root,stage,config)
    # Единственный созданный этим же staging вызовом Windows entrypoint не нужен в APK.
    (stage/"portable_main.py").unlink()
    for name in ("mobile_main.py","mobile_storage.py"):
        shutil.copy2(root/name,stage/name)
    shutil.copy2(root/"pyproject-android.toml",stage/"pyproject.toml")
    wheel=build_widget_wheel(stage/"wheels")
    config_path=stage/"pyproject.toml"
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        '"alwaysdstu-widget==0.1.0"','"alwaysdstu-widget @ '+wheel.resolve().as_uri()+'"'),encoding="utf-8")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",default="dist/android-beta")
    parser.add_argument("--arch",nargs="+",choices=("armeabi-v7a","arm64-v8a","x86_64"),default=["armeabi-v7a","arm64-v8a","x86_64"])
    parser.add_argument("--split-per-abi",action="store_true",help="Отдельные тестовые APK вместо одного универсального")
    parser.add_argument("--release-sign",action="store_true",help="Подписать постоянным локальным ключом; секреты не передаются Flet")
    args=parser.parse_args()
    root=Path(__file__).resolve().parent
    output=Path(args.output).resolve()
    if output.exists():
        parser.error("Результат уже существует. Выберите новый --output; прежние APK не удаляются.")
    if args.release_sign:
        signing_environment(root)  # Проверить наличие ключа до длительной сборки.
    (root/"build").mkdir(exist_ok=True)
    # Android Gradle отказывается собирать проект из Windows-пути с кириллицей.
    # TEMP — отдельный каталог этой сборки, не меняет путь рабочего проекта.
    stage=Path(tempfile.mkdtemp(prefix="AlwaysDSTU-android-"))
    stage_android(root,stage,CloudConfig.load())
    print(f"Android staging: {stage}",flush=True)
    command=[sys.executable,"-m","flet.cli","build","apk","--arch",*args.arch,
        "--output",str(output),"--yes","--no-rich-output","--skip-flutter-doctor"]
    if args.split_per_abi:
        command.append("--split-per-abi")
    subprocess.run(command,cwd=stage,check=True)
    artifacts=list(output.glob("*.apk"))
    if not artifacts:
        raise ValueError("Сборщик не вернул APK.")
    universal = not args.split_per_abi and set(args.arch) == ARCHITECTURES
    certificate=None
    if args.release_sign:
        signed=[]
        for path in artifacts:
            suffix = path.stem if args.split_per_abi else "universal" if universal else "-".join(args.arch)
            target=output/f"AlwaysDSTU-{VERSION}-android-{suffix}.apk"
            certificate=sign_apk(path,target,root)
            signed.append(target)
        artifacts=signed
    manifest=dict(version=VERSION,architectures=args.arch,universal=universal,
        signing="release" if args.release_sign else "debug",certificate_sha256=certificate,
        artifacts={path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in artifacts},
        source_sha256={name:hashlib.sha256((stage/name).read_bytes()).hexdigest() for name in ANDROID_SOURCES},
        config_sha256=hashlib.sha256((stage/"pyproject.toml").read_bytes()).hexdigest(),
        widget_source_sha256={p.relative_to(WIDGET_ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in widget_sources()},
        tools={name:importlib.metadata.version(name) for name in ("flet","flet-cli","flet-secure-storage")},
        private_data_included=False,physical_device_tested=False,public_release=False)
    (output/"build-manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    print(f"APK готов: {output}",flush=True)


if __name__=="__main__":
    main()
