"""Собрать только публичные APK/EXE и контрольные суммы в новый каталог релиза."""

import argparse
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

VERSION="0.3.0-beta.6"
ARCHITECTURES={"armeabi-v7a","arm64-v8a","x86_64"}


def verify_universal_apk(path):
    """Check actual packaged libraries, not just the requested ABI list."""
    required={"libapp.so","libflutter.so","libpython3.12.so"}
    with zipfile.ZipFile(path) as apk:
        names=set(apk.namelist())
        if not {"AndroidManifest.xml","classes.dex","resources.arsc"} <= names:
            raise ValueError("Неполный APK.")
        if len(names)!=len(apk.infolist()) or apk.testzip() is not None:
            raise ValueError("Нарушена целостность APK.")
        for abi in ARCHITECTURES:
            for lib in required:
                name=f"lib/{abi}/{lib}"
                if name not in names or apk.getinfo(name).compress_type!=zipfile.ZIP_DEFLATED:
                    raise ValueError("Не найдена сжатая библиотека "+name)
                with apk.open(name) as stream:
                    if stream.read(4)!=b"\x7fELF":
                        raise ValueError("Некорректная библиотека "+name)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def validate_builds(android,windows):
    apk_manifest=json.loads((android/"build-manifest.json").read_text(encoding="utf-8"))
    exe_manifest=json.loads((windows/"build-manifest.json").read_text(encoding="utf-8"))
    if apk_manifest["version"]!=VERSION or exe_manifest["version"]!=VERSION:
        raise ValueError("Версии APK и EXE не соответствуют релизу.")
    if not apk_manifest.get("universal") or set(apk_manifest["architectures"])!=ARCHITECTURES:
        raise ValueError("Для релиза требуется универсальный APK всех трёх архитектур.")
    if apk_manifest.get("signing")!="release" or len(apk_manifest.get("certificate_sha256") or "")!=64:
        raise ValueError("Debug APK нельзя включать в релиз.")
    if len(apk_manifest["artifacts"])!=1:
        raise ValueError("Ожидается ровно один подписанный APK.")
    name,digest=next(iter(apk_manifest["artifacts"].items()))
    if name!=Path(name).name or not name.endswith(".apk") or sha256(android/name)!=digest:
        raise ValueError("Контрольная сумма APK не совпала.")
    exe_name=exe_manifest["artifact"]
    if exe_name!=Path(exe_name).name or not exe_name.endswith(".exe") or sha256(windows/exe_name)!=exe_manifest["sha256"]:
        raise ValueError("Контрольная сумма EXE не совпала.")
    for source,digest in exe_manifest["source_sha256"].items():
        if source!="portable_main.py" and apk_manifest["source_sha256"].get(source)!=digest:
            raise ValueError("APK и EXE собраны из разных общих исходников: "+source)
    return android/name,windows/exe_name,apk_manifest,exe_manifest


def prepare(android,windows,output):
    if output.exists():
        raise ValueError("Каталог релиза уже существует. Перезапись запрещена.")
    apk,exe,apk_manifest,exe_manifest=validate_builds(android,windows)
    artifacts={apk.name:apk,f"AlwaysDSTU-{VERSION}-windows-x64.exe":exe}
    output.mkdir(parents=True,exist_ok=False)
    for name,source in artifacts.items():
        shutil.copy2(source,output/name)
    (output/"SHA256SUMS.txt").write_text("".join(f"{sha256(output/name)}  {name}\n" for name in artifacts),encoding="utf-8")
    manifest={"version":VERSION,"prerelease":True,"published":False,
              "android":apk_manifest,"windows":exe_manifest}
    (output/"release-manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    (output/"START-HERE.txt").write_text(
        f"Always DSTU {VERSION} — тестовая версия\n\n"
        "Android: установите файл android-universal.apk. Android 7.0+; ARM32, ARM64, x86-64.\n"
        "Windows x64: запустите EXE. Python и локальный PostgreSQL не нужны.\n"
        "На первом запуске нужен интернет. Выберите ник и группу в профиле.\n"
        "Для своих заметок на обоих устройствах получите код в профиле ПК и привяжите телефон.\n"
        "Сделайте привязку до создания собственных заметок на новом устройстве. Ник не подтверждает владельца.\n"
        "Одна кнопка обновляет расписание, заметки и вложения. Загруженные данные доступны офлайн.\n"
        "Android: Профиль → Виджет → Добавить на рабочий стол. Стрелки меняют день, дата возвращает к сегодняшнему дню.\n"
        "Откройте расписание → ⋮ → Найти преподавателя. Выберите ФИО и нажмите «В виджет» после загрузки пар.\n"
        "Чтобы вернуться к группе, нажмите «Вернуть расписание группы» в профиле. Виджет читает локальный кэш.\n"
        "Справка доступна через Профиль → Помощь. Галочка «Больше не показывать» отключает подсказки при запуске.\n"
        "Листайте дни, месяцы и фото свайпами. В календаре 0 означает свободный день, прочерк — нет данных.\n"
        "На Android 10 и новее копии JPEG сохраняются в галерею, в альбом Always DSTU.\n"
        "Windows: откройте мини-окно из меню расписания. Нажмите на месяц для выбора дня в обеих версиях.\n"
        "Заметки и фотографии видны любому пользователю, выбравшему группу. Не публикуйте личные данные.\n"
        "Тема виджета настраивается отдельно: Как в системе / Светлая / Тёмная.\n"
        "До 15 сжатых фото на заметку; ещё не скачанные фото без сети недоступны.\n"
        "Не очищайте данные и не удаляйте приложение при неотправленных изменениях.\n"
        "Закрывайте предыдущую Windows-версию перед запуском новой. Не удаляйте каталог данных.\n"
        "APK подписан ключом Always DSTU. EXE не имеет подписи издателя Authenticode.\n"
        "Не отключайте защиту ОС; при предупреждении остановитесь и проверьте источник/хеш файла.\n"
        "Это бета, не стабильный релиз. Проверка на Xiaomi 13T и синхронизации ПК ↔ телефон ещё требуется.\n"
        "Текущая анонимная облачная бета не рассчитана на массовую публичную нагрузку.\n",
        encoding="utf-8")
    print(f"Локальный набор релиза: {output}. На GitHub автоматически не публиковался.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--android",default="dist/android-release-beta6",type=Path)
    parser.add_argument("--windows",default="dist/windows-release-beta6",type=Path)
    parser.add_argument("--output",default="dist/release-"+VERSION,type=Path)
    args=parser.parse_args()
    prepare(args.android,args.windows,args.output)
