"""Offline-first заметки группы, не зависящие от Flet.

Локальные lesson_id и snapshot_id никогда не используются как облачный ключ.
Неизменяемые операции сохраняются ДО сети и повторяются с тем же operation_id.
Конфликт не разрешается по времени часов клиента: пользователь выбирает версию.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
import unicodedata
from datetime import date
from uuid import UUID, uuid4

from cloud_api import CloudApiError


def canonical(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def lesson_key(group, entry):
    parts = [canonical(group), entry.lesson_date.isoformat(), entry.start_time.isoformat(), canonical(entry.subject)]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def valid_note(raw):
    """Проверяем весь ответ перед заменой кэша; ошибочный снимок не стирает заметки."""
    if not isinstance(raw, dict):
        raise CloudApiError("Некорректная заметка в ответе облака. Локальный кэш сохранён.")
    note = copy.deepcopy(raw)
    try:
        for field in ("id", "owner_profile_id"):
            UUID(note[field])
        if not re.fullmatch("[0-9a-f]{64}", note["lesson_key"]):
            raise ValueError()
        date.fromisoformat(note["lesson_date"])
        from datetime import time as clock_time
        clock_time.fromisoformat(note["lesson_start"])
        if type(note["revision"]) is not int or note["revision"] < 1 or type(note["deleted"]) is not bool:
            raise ValueError()
        for field, limit in (("group_name", 50), ("subject", 150), ("author_name", 50), ("body", 20000)):
            if not isinstance(note[field], str) or len(note[field]) > limit:
                raise ValueError()
            if not note[field].strip() and (field != "body" or not note["deleted"]):
                raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise CloudApiError("Некорректная заметка в ответе облака. Локальный кэш сохранён.") from None
    return note


class CloudNotes:
    def __init__(self, client, store, secrets, *, now=time.time, images=None):
        self.client, self.store, self.secrets, self.now = client, store, secrets, now
        self.lock = threading.RLock()
        self.state = None
        self.session = None
        self.images = images

    def initialize(self):
        with self.lock:
            state = self.store.load()
            if state is None:
                state = dict(version=1, profile_id=None, nickname="", desired_nickname=None,
                             notes={}, outbox=[], conflicts={}, synced={})
            if state.get("version") != 1 or not all(key in state for key in (
                    "profile_id", "nickname", "notes", "outbox", "conflicts", "synced")):
                raise ValueError("Неизвестный формат облачного кэша. Данные не перезаписаны.")
            self.session = self.secrets.load()
            self.state = state
            if state["profile_id"] and not self.session:
                raise ValueError("Сессия профиля отсутствует. Не создаём другой профиль поверх ваших заметок.")

    def _commit(self, state):
        self.store.save(state)
        self.state = state

    @property
    def profile_id(self):
        return self.state["profile_id"] if self.state else None

    @property
    def nickname(self):
        return (self.state.get("desired_nickname") or self.state["nickname"]) if self.state else ""

    @property
    def pending_count(self):
        return len(self.state["outbox"]) if self.state else 0

    @property
    def conflict_count(self):
        return len(self.state["conflicts"]) if self.state else 0

    def _save_session(self, response):
        try:
            access, refresh = response["access_token"], response["refresh_token"]
            user = response["user"]["id"]
            UUID(user)
            if not access or not refresh or not isinstance(access, str) or not isinstance(refresh, str):
                raise ValueError()
            if self.session and self.session.get("user_id") != user:
                raise ValueError()
            expires = float(response["expires_at"]) if "expires_at" in response else self.now() + float(response["expires_in"])
            new = dict(access_token=access, refresh_token=refresh, user_id=user, expires_at=expires)
            if self.session and self.session.get("pair_code"):
                new["pair_code"] = self.session["pair_code"]
        except (KeyError, TypeError, ValueError):
            raise CloudApiError("Некорректный ответ авторизации. Существующая сессия сохранена.") from None
        self.secrets.save(new)
        self.session = new

    def _refresh(self):
        self._save_session(self.client.refresh_session(self.session["refresh_token"]))

    def _rpc(self, name, parameters=None):
        if self.session["expires_at"] <= self.now() + 60:
            self._refresh()
        try:
            return self.client.rpc(name, parameters, access_token=self.session["access_token"])
        except CloudApiError as exc:
            if exc.status != 401:
                raise
            # Не создаём новую анонимную личность при истечении/отзыве сессии.
            self._refresh()
            return self.client.rpc(name, parameters, access_token=self.session["access_token"])

    def _image_object(self, name, **kwargs):
        if self.session["expires_at"]<=self.now()+60:
            self._refresh()
        try:
            return self.client.image_object(name,self.session["access_token"],**kwargs)
        except CloudApiError as exc:
            if exc.status!=401:
                raise
            self._refresh()
            return self.client.image_object(name,self.session["access_token"],**kwargs)

    def _identity(self, nickname):
        if self.state is None:
            raise ValueError("Облачное хранилище ещё не открыто.")
        nickname = nickname.strip()
        if not 1 <= len(nickname) <= 50:
            raise ValueError("Сначала сохраните ник в профиле.")
        if not self.session:
            if self.profile_id:
                raise ValueError("Нет сессии существующего профиля. Автоматический сброс запрещён.")
            self._save_session(self.client.sign_in_anonymously())
        profile = self._rpc("cloud_bootstrap_profile", {"p_nickname": nickname})
        self._accept_profile(profile, allow_change=bool(self.session.get("pair_code")))
        if self.session.get("pair_code"):
            self._finish_pair()
        if self.state.get("desired_nickname"):
            profile = self._rpc("cloud_set_nickname", {"p_nickname": self.state["desired_nickname"]})
            self._accept_profile(profile)
            new = copy.deepcopy(self.state)
            new["desired_nickname"] = None
            self._commit(new)

    def _accept_profile(self, profile, *, allow_change=False):
        try:
            UUID(profile["profile_id"])
            if not isinstance(profile["nickname"], str) or not 1 <= len(profile["nickname"].strip()) <= 50:
                raise ValueError()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise CloudApiError("Некорректный ответ профиля.") from None
        if self.profile_id and self.profile_id != profile["profile_id"] and not allow_change:
            raise ValueError("Профиль на сервере изменился. Локальные правки сохранены; нужна проверка привязки.")
        new = copy.deepcopy(self.state)
        new.update(profile_id=profile["profile_id"], nickname=profile["nickname"])
        self._commit(new)

    def request_nickname(self, nickname):
        with self.lock:
            if not 1 <= len(nickname.strip()) <= 50:
                raise ValueError("Ник должен содержать от 1 до 50 символов.")
            new = copy.deepcopy(self.state)
            new["desired_nickname"] = nickname.strip()
            self._commit(new)

    def notes_for(self, group, entry):
        if not self.state:
            return []
        key = lesson_key(group, entry)
        return sorted((copy.deepcopy(note) for note in self.state["notes"].values()
                       if note["lesson_key"] == key and (not note["deleted"] or note["id"] in self.state["conflicts"])),
                      key=lambda note: (note["owner_profile_id"] != self.profile_id, note["id"]))

    def is_pending(self, note_id):
        return any(op["p_note_id"] == note_id for op in self.state["outbox"])

    def save_note(self, group, entry, body, note_id=None, *, deleted=False, image_additions=(), image_removals=()):
        with self.lock:
            if not self.profile_id or self.session.get("pair_code"):
                raise ValueError("Сначала подключите облачный профиль в настройках при наличии сети.")
            if not deleted and not 1 <= len(body.strip()) <= 20000:
                raise ValueError("Заметка должна содержать от 1 до 20000 символов.")
            new = copy.deepcopy(self.state)
            previous = new["notes"].get(note_id) if note_id else None
            if note_id and (previous is None or previous["owner_profile_id"] != self.profile_id):
                raise ValueError("Можно изменять только свои заметки.")
            if note_id in new["conflicts"]:
                raise ValueError("Сначала разрешите конфликт этой заметки. Обе версии сохранены.")
            if previous and (previous["deleted"] or previous["lesson_key"] != lesson_key(group, entry)):
                raise ValueError("Нельзя изменить удалённую заметку или её занятие.")
            if deleted and previous is None:
                raise ValueError("Удаляемая заметка не найдена.")
            note_id = note_id or str(uuid4())
            note = previous or dict(id=note_id, owner_profile_id=self.profile_id, lesson_key=lesson_key(group, entry),
                                    group_name=group.strip(), lesson_date=entry.lesson_date.isoformat(),
                                    lesson_start=entry.start_time.isoformat(), subject=entry.subject.strip(), revision=0)
            operation = dict(p_operation_id=str(uuid4()), p_note_id=note_id, p_expected_revision=note["revision"],
                             p_lesson_key=note["lesson_key"], p_group_name=note["group_name"],
                             p_lesson_date=note["lesson_date"], p_lesson_start=note["lesson_start"],
                             p_subject=note["subject"], p_body="" if deleted else body.strip(), p_deleted=deleted)
            note.update(body=operation["p_body"], deleted=deleted, revision=note["revision"] + 1,
                        author_name=self.nickname)
            valid_note(note)
            new["notes"][note_id] = note
            new["outbox"].append(operation)
            if image_additions or image_removals:
                if self.images is None:
                    raise ValueError("Вложения не настроены в этой сборке.")
                self.images.apply(new,note,image_additions,image_removals)
            self._commit(new)
            return note_id

    def synchronize(self, nickname, group, months):
        with self.lock:
            months=list(months)
            self._identity(nickname)
            # Копия очереди; результат каждого запроса надёжно фиксируется отдельно.
            for operation in list(self.state["outbox"]):
                note_id = operation["p_note_id"]
                if note_id in self.state["conflicts"]:
                    continue
                result = self._rpc("cloud_put_note", operation)
                if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                    raise CloudApiError("Некорректное подтверждение облака. Очередь сохранена.")
                remote = valid_note(result["note"]) if result.get("note") else None
                if remote and remote["id"] != note_id:
                    raise CloudApiError("Облако вернуло другую заметку. Очередь сохранена.")
                if result["ok"] and (remote is None or remote["id"] != note_id or
                                     remote["owner_profile_id"] != self.profile_id or
                                     remote["revision"] != operation["p_expected_revision"] + 1):
                    raise CloudApiError("Облако подтвердило другую операцию. Очередь сохранена.")
                new = copy.deepcopy(self.state)
                if result["ok"]:
                    new["outbox"] = [op for op in new["outbox"] if op["p_operation_id"] != operation["p_operation_id"]]
                    if not any(op["p_note_id"] == note_id for op in new["outbox"]):
                        new["notes"][note_id] = remote
                else:
                    new["conflicts"][note_id] = dict(local=copy.deepcopy(new["notes"][note_id]),
                                                     remote=remote, reason=result.get("code", "unknown"))
                self._commit(new)
            for month in sorted(set(months)):
                month = month.replace(day=1)
                raw = self._rpc("cloud_list_notes", {"p_group_name": group, "p_month": month.isoformat()})
                if not isinstance(raw, list):
                    raise CloudApiError("Некорректный снимок заметок. Кэш сохранён.")
                notes = [valid_note(item) for item in raw]
                if len({item["id"] for item in notes}) != len(notes) or any(
                        item["group_name"] != group or item["lesson_date"][:7] != month.isoformat()[:7] for item in notes):
                    raise CloudApiError("Облако вернуло заметки другой группы/месяца. Кэш сохранён.")
                new = copy.deepcopy(self.state)
                # Tombstone явный; отсутствие строки не считается удалением.
                for note in notes:
                    note_id = note["id"]
                    if note_id in new["conflicts"]:
                        previous_remote = new["conflicts"][note_id]["remote"]
                        if previous_remote is None or note["revision"] >= previous_remote["revision"]:
                            new["conflicts"][note_id]["remote"] = note
                    if not self.is_pending(note_id) and note_id not in new["conflicts"]:
                        old = new["notes"].get(note_id)
                        if old is None or note["revision"] >= old["revision"]:
                            new["notes"][note_id] = note
                new["synced"][group + "|" + month.isoformat()[:7]] = self.now()
                self._commit(new)
            message=(f"Есть конфликты заметок: {self.conflict_count}. Откройте раздел «Проверить правки» в профиле."
                    if self.conflict_count else "Заметки синхронизированы")
            if self.images:
                warning=self.images.synchronize(self,group,months)
                if warning:
                    message+=". "+warning
            return message

    def resolve(self, note_id, *, keep_local_copy):
        """Выбрать серверную версию либо сохранить свой текст отдельной новой заметкой."""
        with self.lock:
            conflict = self.state["conflicts"].get(note_id)
            if conflict is None:
                raise ValueError("Конфликт уже разрешён.")
            local = conflict["local"]
            if keep_local_copy and (local["deleted"] or not local["body"].strip()):
                raise ValueError("Локальная версия — удаление. Можно оставить серверную версию.")
            new = copy.deepcopy(self.state)
            new["outbox"] = [op for op in new["outbox"] if op["p_note_id"] != note_id]
            new["conflicts"].pop(note_id)
            if conflict["remote"]:
                new["notes"][note_id] = conflict["remote"]
            else:
                new["notes"].pop(note_id, None)
            clone=None
            if keep_local_copy:
                clone = copy.deepcopy(local)
                clone.update(id=str(uuid4()), revision=1, author_name=self.nickname)
                new["notes"][clone["id"]] = clone
                new["outbox"].append(dict(p_operation_id=str(uuid4()), p_note_id=clone["id"],
                    p_expected_revision=0, p_lesson_key=clone["lesson_key"], p_group_name=clone["group_name"],
                    p_lesson_date=clone["lesson_date"], p_lesson_start=clone["lesson_start"],
                    p_subject=clone["subject"], p_body=clone["body"], p_deleted=False))
            if self.images:
                self.images.resolve(new,note_id,clone)
            self._commit(new)

    def create_pair_code(self, nickname):
        with self.lock:
            self._identity(nickname)
            result = self._rpc("cloud_create_pair_code")
            if not isinstance(result, dict) or not re.fullmatch("[0-9a-f]{32}", result.get("code", "")):
                raise CloudApiError("Некорректный код привязки.")
            return result

    def redeem_pair_code(self, code, nickname):
        with self.lock:
            code = code.strip().replace("-", "").lower()
            if not re.fullmatch("[0-9a-f]{32}", code):
                raise ValueError("Вставьте полный 32-символьный код с другого устройства.")
            if self.pending_count or self.conflict_count or (self.images and self.images.pending_count(self)):
                raise ValueError("Сначала синхронизируйте правки и разрешите конфликты. Привязка не удаляет их.")
            self._identity(nickname)
            # Код остаётся зашифрованным при обрыве связи: повторный redeem идемпотентен.
            new = dict(self.session, pair_code=code)
            self.secrets.save(new)
            self.session = new
            self._finish_pair()

    def _finish_pair(self):
        result = self._rpc("cloud_redeem_pair_code", {"p_code": self.session["pair_code"]})
        if not result.get("ok"):
            messages = dict(invalid_pair_code="Код неверный, истёк или уже использован другим устройством.",
                            device_profile_not_empty="На этом устройстве уже есть собственные облачные заметки. Смена профиля запрещена.",
                            pair_rate_limit="Слишком много попыток привязки. Подождите 10 минут.")
            # Окончательный отказ безопасно снимает незавершённую привязку.
            new = dict(self.session)
            new.pop("pair_code", None)
            self.secrets.save(new)
            self.session = new
            raise ValueError(messages.get(result.get("code"), "Привязка не выполнена."))
        self._accept_profile(result, allow_change=True)
        new = copy.deepcopy(self.state)
        new["desired_nickname"] = None
        self._commit(new)
        session = dict(self.session)
        session.pop("pair_code", None)
        self.secrets.save(session)
        self.session = session
