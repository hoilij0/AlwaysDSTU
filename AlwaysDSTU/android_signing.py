"""Локальная подпись APK: ключ/пароль только в игнорируемых закрытых каталогах.

Flet/Gradle получают сборку без секретов. apksigner получает пароль через окружение,
не аргументы командной строки; подписанный APK создаётся отдельным файлом.
Резервная копия на том же диске НЕ заменяет копию на внешнем носителе.
"""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path


def locations(root):
    return root/".local"/"android-signing",root/".local"/"android-signing-backup"


def java_home():
    configured=os.environ.get("ALWAYS_DSTU_JAVA_HOME")
    directory=Path(configured) if configured else Path.home()/"java"/"17.0.13+11"
    if not (directory/"bin"/"java.exe").is_file():
        raise ValueError("Укажите JDK 17 в ALWAYS_DSTU_JAVA_HOME.")
    return directory


def close_directory(directory):
    if os.name!="nt":
        directory.chmod(0o700)
        return
    account=os.environ.get("USERDOMAIN","")+"\\"+os.environ["USERNAME"]
    subprocess.run(["icacls",str(directory),"/inheritance:r","/grant:r",
                    account+":(OI)(CI)F","*S-1-5-18:(OI)(CI)F"],check=True,capture_output=True)


def create_key(root):
    primary,backup=locations(root)
    if primary.exists() or backup.exists():
        raise ValueError("Ключ или резервный каталог уже существует. Автоматическая замена запрещена.")
    for directory in (primary,backup):
        directory.mkdir(parents=True,exist_ok=False)
        close_directory(directory)
    password=secrets.token_urlsafe(36)
    config={"alias":"alwaysdstu","password":password,"keystore":"alwaysdstu-release.jks"}
    key=primary/config["keystore"]
    environment={**os.environ,"ALWAYS_DSTU_SIGNING_PASSWORD":password}
    subprocess.run([str(java_home()/"bin"/"keytool.exe"),"-genkeypair","-keystore",str(key),
        "-storetype","JKS","-keyalg","RSA","-keysize","3072","-validity","10000",
        "-alias",config["alias"],"-dname","CN=Always DSTU, O=AlwaysDSTU Project",
        "-storepass:env","ALWAYS_DSTU_SIGNING_PASSWORD","-keypass:env","ALWAYS_DSTU_SIGNING_PASSWORD",
        "-noprompt"],env=environment,check=True,capture_output=True)
    # x-mode: не перезаписывать даже собственный прежний файл при повторном запуске.
    for directory in (primary,backup):
        with (directory/"signing.json").open("x",encoding="utf-8") as stream:
            json.dump(config,stream)
    shutil.copy2(key,backup/key.name)
    if hashlib.sha256(key.read_bytes()).digest()!=hashlib.sha256((backup/key.name).read_bytes()).digest():
        raise ValueError("Резервная копия ключа не совпала. Публикация запрещена.")
    print("Постоянный ключ и локальная резервная копия созданы. Пароль не выводится.")


def signing_environment(root):
    primary,_=locations(root)
    config=json.loads((primary/"signing.json").read_text(encoding="utf-8"))
    if config.get("keystore")!="alwaysdstu-release.jks" or not config.get("password") or not config.get("alias"):
        raise ValueError("Некорректная локальная конфигурация подписи.")
    environment={**os.environ,"ALWAYS_DSTU_SIGNING_PASSWORD":config["password"]}
    return primary/config["keystore"],config["alias"],environment


def sign_apk(source,target,root):
    if target.exists() or source.resolve()==target.resolve():
        raise ValueError("Подписанный APK уже существует. Перезапись запрещена.")
    key,alias,environment=signing_environment(root)
    sdk=Path(os.environ.get("ANDROID_HOME") or Path.home()/"AppData"/"Local"/"Android"/"Sdk")
    signer=sdk/"build-tools"/"36.0.0"/"lib"/"apksigner.jar"
    java=str(java_home()/"bin"/"java.exe")
    subprocess.run([java,"-jar",str(signer),"sign","--ks",str(key),"--ks-key-alias",alias,
        "--ks-pass","env:ALWAYS_DSTU_SIGNING_PASSWORD","--key-pass","env:ALWAYS_DSTU_SIGNING_PASSWORD",
        "--v4-signing-enabled","false","--out",str(target),str(source)],env=environment,check=True,capture_output=True)
    verified=subprocess.run([java,"-jar",str(signer),"verify","--verbose","--print-certs",str(target)],
                            check=True,capture_output=True,text=True)
    lines=verified.stdout.splitlines()
    digest=next((line.split(": ",1)[1] for line in lines if line.startswith("Signer #1 certificate SHA-256 digest: ")),None)
    if not digest or any("Android Debug" in line for line in lines):
        raise ValueError("Подпись APK не прошла проверку постоянного сертификата.")
    # Сертификат публичный, приватный ключ и пароль в отчёт не попадают.
    return digest


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-key",action="store_true",required=True)
    parser.parse_args()
    create_key(Path(__file__).resolve().parent)
