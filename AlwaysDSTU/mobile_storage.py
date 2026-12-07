"""Мост sync cloud-сервиса к async Android Keystore, без plaintext-fallback и сброса."""

import asyncio
import hashlib
import json


class AndroidSessionStore:
    def __init__(self,project_url,storage,loop,*,timeout=30):
        self.storage,self.loop,self.timeout=storage,loop,timeout
        self.key="alwaysdstu.session.v1."+hashlib.sha256(project_url.encode()).hexdigest()

    def _call(self,operation):
        try:
            on_ui=asyncio.get_running_loop() is self.loop
        except RuntimeError:
            on_ui=False
        if on_ui:
            raise ValueError("Защищённое хранилище вызывается только из рабочего потока, чтобы не блокировать интерфейс.")
        if self.loop.is_closed() or not self.loop.is_running():
            raise ValueError("Интерфейс недоступен. Сессия не сбрасывалась.")
        future=asyncio.run_coroutine_threadsafe(operation(),self.loop)
        try:
            return future.result(timeout=self.timeout)
        except Exception:
            future.cancel()
            # Не выводим текст PlatformException: он может содержать значения ключей.
            raise ValueError("Не удалось открыть защищённый профиль Android. Не очищайте данные приложения; повторите позже.") from None

    def load(self):
        raw=self._call(lambda:self.storage.get(self.key))
        if raw is None:
            return None
        try:
            if not isinstance(raw,str) or len(raw)>64000:
                raise ValueError()
            value=json.loads(raw)
            if not isinstance(value,dict):
                raise ValueError()
            return value
        except (ValueError,TypeError):
            raise ValueError("Защищённый профиль Android повреждён. Автоматический сброс запрещён.") from None

    def save(self,payload):
        if not isinstance(payload,dict):
            raise ValueError("Некорректная сессия; запись отменена.")
        raw=json.dumps(payload,ensure_ascii=False,separators=(",",":"))
        if len(raw)>64000:
            raise ValueError("Сессия превышает допустимый размер.")

        async def write():
            await self.storage.set(self.key,raw)
            if await self.storage.get(self.key)!=raw:
                raise ValueError("Secure storage did not confirm the write")
        self._call(write)


def create_android_store(project_url,loop):
    import flet_secure_storage as fss
    # Значение по умолчанию у плагина reset_on_error=True: для нашего профиля неприемлемо.
    storage=fss.SecureStorage(android_options=fss.AndroidOptions(reset_on_error=False,enforce_biometrics=False))
    return AndroidSessionStore(project_url,storage,loop)
