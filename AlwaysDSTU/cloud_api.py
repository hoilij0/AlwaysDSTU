"""HTTPS-транспорт облачных RPC и пользовательских сессий.

Публичный ключ идентифицирует приложение. JWT пользователя передаётся отдельно.
Сессии и одноразовые коды этот модуль не сохраняет и не печатает.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from schedule_api import _tls_context


class CloudApiError(RuntimeError):
    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status, self.code = status, code


@dataclass(frozen=True)
class CloudConfig:
    url: str
    publishable_key: str = field(repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"https://[a-z0-9]+\.supabase\.co", self.url):
            raise ValueError("Укажите HTTPS-адрес проекта вида https://...supabase.co без пути.")
        if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", self.publishable_key):
            raise ValueError("Нужен Publishable key (sb_publishable_), не Secret key и не пароль БД.")

    @classmethod
    def load(cls, path=None):
        path = Path(path) if path is not None else Path(__file__).with_name(".env")
        values = {}
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                key, separator, value = line.partition("=")
                if separator:
                    values[key.strip()] = value.strip().strip("\"'")
        elif path.name == ".env":
            public = Path(__file__).with_name("assets") / "cloud_public.json"
            if public.is_file():
                try:
                    values = json.loads(public.read_text(encoding="utf-8"))
                    if not isinstance(values, dict):
                        raise ValueError()
                except (OSError, ValueError):
                    raise ValueError("Некорректная публичная конфигурация сборки.") from None
        url = os.environ.get("SUPABASE_URL", values.get("SUPABASE_URL", "")).rstrip("/")
        key = os.environ.get("SUPABASE_PUBLISHABLE_KEY", values.get("SUPABASE_PUBLISHABLE_KEY", ""))
        return cls(url, key)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise CloudApiError("Неожиданное перенаправление Supabase. Данные авторизации не пересланы.", status=code)


class CloudClient:
    def __init__(self, config: CloudConfig, timeout=15, opener=None):
        self.config, self.timeout = config, timeout
        self.opener = opener if opener is not None else build_opener(HTTPSHandler(context=_tls_context()), _NoRedirect())

    def _request(self, path, *, payload=None, access_token=None, method=None, binary=False):
        if not path.startswith(("/auth/v1/", "/rest/v1/rpc/", "/storage/v1/object/")) or ".." in path:
            raise ValueError("Недопустимый путь облачного API.")
        headers = {"apikey": self.config.publishable_key, "Accept": "application/json", "Content-Type": "application/json"}
        if access_token:
            headers["Authorization"] = "Bearer " + access_token
        if isinstance(payload, bytes):
            headers.update({"Content-Type": "image/jpeg", "x-upsert": "false"})
        request = Request(self.config.url + path, headers=headers, method=method,
                          data=payload if isinstance(payload, bytes) else (json.dumps(payload).encode("utf-8") if payload is not None else None))
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise CloudApiError("Ответ облака слишком большой; данные не заменены.")
                if binary:
                    if len(raw)>1_048_576:
                        raise CloudApiError("Фотография превышает допустимый размер.")
                    return raw
                return json.loads(raw.decode("utf-8"))
        except HTTPError as exc:
            # Не выводим сырой ответ: он может содержать значения пользовательского запроса.
            code = None
            try:
                error = json.loads(exc.read(4096))
                code = error.get("code")
                duplicate = str(error.get("statusCode")) == "409" or code in ("Duplicate", "KeyAlreadyExists")
            except (ValueError, UnicodeError, AttributeError):
                duplicate = False
            message = {401: "Облако отклонило ключ или сессию.", 403: "Недостаточно прав для облачной операции.",
                       404: "Облачная схема ещё не установлена или функция не найдена.",
                       429: "Слишком много запросов. Повторите позже."}.get(exc.code, "Облачная операция завершилась ошибкой.")
            raise CloudApiError(message, status=409 if duplicate else exc.code, code=code) from None
        except (URLError, TimeoutError, OSError):
            raise CloudApiError("Не удалось связаться с облаком. Локальные данные не изменены.") from None
        except (UnicodeError, json.JSONDecodeError):
            raise CloudApiError("Облако вернуло некорректный ответ. Данные не заменены.") from None

    def health(self):
        return self._request("/auth/v1/health")

    def auth_settings(self):
        return self._request("/auth/v1/settings")

    def sign_in_anonymously(self):
        return self._request("/auth/v1/signup", payload={})

    def refresh_session(self, refresh_token):
        return self._request("/auth/v1/token?grant_type=refresh_token",
                             payload={"refresh_token": refresh_token})

    def image_object(self, name, access_token, *, data=None, delete=False):
        if not re.fullmatch(r"[0-9a-f-]{36}/[0-9a-f-]{36}/[0-9a-f-]{36}\.jpg", name) or not access_token:
            raise ValueError("Некорректный адрес изображения или отсутствует сессия.")
        bucket = "alwaysdstu-note-images"
        if delete:
            return self._request("/storage/v1/object/" + bucket, payload={"prefixes": [name]},
                                 access_token=access_token, method="DELETE")
        if data is not None:
            if not isinstance(data, bytes) or not 1<=len(data)<=1_048_576:
                raise ValueError("Фотография превышает допустимый размер.")
            return self._request("/storage/v1/object/"+bucket+"/"+name,payload=data,access_token=access_token,method="POST")
        return self._request("/storage/v1/object/authenticated/"+bucket+"/"+name,access_token=access_token,binary=True)

    def rpc(self, name, parameters=None, *, access_token=None):
        if not re.fullmatch(r"cloud_[a-z_]+", name):
            raise ValueError("Недопустимое имя RPC.")
        if name != "cloud_api_version" and not access_token:
            raise CloudApiError("Для операции нужна отдельная пользовательская сессия.")
        return self._request("/rest/v1/rpc/" + name, payload=parameters or {}, access_token=access_token)
