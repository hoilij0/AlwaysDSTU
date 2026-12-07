"""Локальный кэш/очередь — PostgreSQL; секрет сессии — Windows DPAPI.

JWT и код незавершённой привязки не пишутся в SQL, .env, журналы или git.
DPAPI привязывает зашифрованный файл к текущему пользователю Windows.
Для Android нужен отдельный адаптер защищённого хранилища, не plaintext-fallback.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import tempfile
from pathlib import Path

from database import PostgresRepository


class PostgresCloudStore:
    def __init__(self, project_url, repository=None):
        self.project_url = project_url
        self.repository = repository or PostgresRepository()
        self.generation = None

    def load(self):
        with self.repository._connect() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS cloud_client_state ("
                               "project_url text PRIMARY KEY, payload jsonb NOT NULL, generation bigint NOT NULL DEFAULT 0)")
            connection.execute("ALTER TABLE cloud_client_state ADD COLUMN IF NOT EXISTS generation bigint NOT NULL DEFAULT 0")
            row = connection.execute("SELECT payload, generation FROM cloud_client_state WHERE project_url = %s",
                                     (self.project_url,)).fetchone()
            self.generation = row[1] if row else None
            return row[0] if row else None

    def save(self, payload):
        # Один commit сохраняет текст и неизменяемый запрос outbox вместе.
        with self.repository._connect() as connection:
            if self.generation is None:
                row = connection.execute("INSERT INTO cloud_client_state(project_url, payload) VALUES (%s, %s::jsonb) "
                    "ON CONFLICT(project_url) DO NOTHING RETURNING generation",
                    (self.project_url, json.dumps(payload, ensure_ascii=False))).fetchone()
            else:
                row = connection.execute("UPDATE cloud_client_state SET payload = %s::jsonb, generation = generation + 1 "
                    "WHERE project_url = %s AND generation = %s RETURNING generation",
                    (json.dumps(payload, ensure_ascii=False), self.project_url, self.generation)).fetchone()
            if not row:
                raise ValueError("Облачный кэш изменён другим экземпляром приложения. Закройте лишнее окно и перезапустите приложение.")
            generation = row[0]
        self.generation = generation


class WindowsSessionStore:
    def __init__(self, project_url, directory=None):
        durable = os.environ.get("ALWAYS_DSTU_DATA_DIR") or os.environ.get("FLET_APP_STORAGE_DATA")
        root = Path(directory) if directory else (Path(durable) / "cloud" if durable else Path(__file__).with_name(".local") / "cloud")
        self.path = root / (hashlib.sha256(project_url.encode()).hexdigest()[:24] + ".session")

    @staticmethod
    def _crypt(data, *, decrypt=False):
        if os.name != "nt":
            raise ValueError("Облачные сессии этой сборки требуют Windows DPAPI. Незащищённое хранение запрещено.")

        class Blob(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]

        source = ctypes.create_string_buffer(data)
        incoming = Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
        outgoing = Blob()
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
        function.restype = ctypes.c_int
        # CRYPTPROTECT_UI_FORBIDDEN: никогда не показывает системный диалог из рабочего потока.
        if not function(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
            raise ValueError("Не удалось открыть защищённую сессию Windows. Не удаляйте её: это доступ к профилю.")
        try:
            return ctypes.string_at(outgoing.data, outgoing.size)
        finally:
            kernel.LocalFree(outgoing.data)

    def load(self):
        if not self.path.exists():
            return None
        try:
            return json.loads(self._crypt(self.path.read_bytes(), decrypt=True))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("Файл облачной сессии повреждён или недоступен. Автоматически новый профиль не создаётся.") from None

    def save(self, payload):
        encrypted = self._crypt(json.dumps(payload).encode())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix="session-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)  # Только собственный временный зашифрованный файл.
