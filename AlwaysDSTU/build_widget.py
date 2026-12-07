"""Deterministic pure-Python wheel containing our Python/Flutter/Android extension."""
import base64
import csv
import hashlib
import io
import zipfile
from pathlib import Path

WIDGET_ROOT=Path(__file__).with_name("widget_extension")


def widget_sources(root=WIDGET_ROOT):
    # Only tracked code/resource suffixes, never Gradle/build caches or private files.
    allowed={".py",".dart",".java",".yaml",".gradle",".xml"}
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in allowed
                  and not {"build",".gradle","__pycache__"}.intersection(p.relative_to(root).parts))


def build_widget_wheel(destination):
    destination.mkdir(parents=True,exist_ok=True)
    wheel=destination/"alwaysdstu_widget-0.1.0-py3-none-any.whl"
    files={}
    for path in widget_sources():
        name=path.relative_to(WIDGET_ROOT).as_posix()
        if name.startswith("python/"):
            name=name.removeprefix("python/")
        files[name]=path.read_bytes()
    files["flutter/__init__.py"]=b""
    metadata="alwaysdstu_widget-0.1.0.dist-info/"
    files[metadata+"METADATA"]=b"Metadata-Version: 2.1\nName: alwaysdstu-widget\nVersion: 0.1.0\nRequires-Python: >=3.12\n"
    files[metadata+"WHEEL"]=b"Wheel-Version: 1.0\nGenerator: AlwaysDSTU\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    record=io.StringIO(newline="")
    writer=csv.writer(record,lineterminator="\n")
    for name,value in sorted(files.items()):
        writer.writerow([name,"sha256="+base64.urlsafe_b64encode(hashlib.sha256(value).digest()).decode().rstrip("="),len(value)])
    writer.writerow([metadata+"RECORD","",""])
    files[metadata+"RECORD"]=record.getvalue().encode()
    with zipfile.ZipFile(wheel,"x",compression=zipfile.ZIP_DEFLATED) as archive:
        for name,value in sorted(files.items()):
            entry=zipfile.ZipInfo(name,date_time=(2026,12,8,0,0,0))
            entry.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(entry,value)
    return wheel
