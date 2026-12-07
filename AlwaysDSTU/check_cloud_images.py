"""Явный сквозной тест Storage: только искусственные JPEG и собственная тестовая группа.

Не открывает пользовательскую БД, файловый кэш, сессии или изображения.
Создаёт две технические личности; удалить их публичным ключом нельзя.
"""

import copy
import io
import tempfile
import time as clock
from datetime import datetime, timezone, timedelta, time
from pathlib import Path
from uuid import uuid4

from cloud_api import CloudApiError, CloudClient
from cloud_notes import CloudNotes, valid_note
from database import ScheduleEntry
from note_images import ImageFiles, NoteImages, prepare_photo, valid_image, MAX_IMAGES


class MemoryState:
    def __init__(self):
        self.value=None

    def load(self):
        return copy.deepcopy(self.value)

    def save(self,value):
        self.value=copy.deepcopy(value)


def cleanup_test_data(author,reader,group,entry,note_id,images):
    """Очистка не зависит от успешного завершения общей очереди/синхронизации фото."""
    if not group.startswith("__TEST_PHOTO_") or not images or any(
            image["note_id"]!=note_id or image["owner_profile_id"]!=author.profile_id for image in images):
        raise ValueError("Не подтверждены точные цели очистки тестовых данных.")
    month=entry.lesson_date.replace(day=1)
    values=author._rpc("cloud_list_notes",{"p_group_name":group,"p_month":month.isoformat()})
    remote=next((valid_note(note) for note in values if note.get("id")==note_id),None)
    if remote:
        if remote["group_name"]!=group or remote["owner_profile_id"]!=author.profile_id:
            raise ValueError("Тестовая заметка изменила владельца/группу. Очистка остановлена.")
        if not remote["deleted"]:
            result=author._rpc("cloud_put_note",dict(p_operation_id=str(uuid4()),p_note_id=note_id,
                p_expected_revision=remote["revision"],p_lesson_key=remote["lesson_key"],p_group_name=group,
                p_lesson_date=remote["lesson_date"],p_lesson_start=remote["lesson_start"],
                p_subject=remote["subject"],p_body="",p_deleted=True))
            if not result.get("ok") or not valid_note(result["note"])["deleted"]:
                raise ValueError("Сервер не подтвердил удаление тестовой заметки.")
    for image in images:
        result=author._rpc("cloud_delete_image",{"p_id":image["id"]})
        if result.get("code")=="image_not_found":
            continue  # Локальный файл так и не был зарезервирован в облаке.
        value=valid_image(result)
        if any(value[key]!=image[key] for key in ("id","note_id","owner_profile_id","object_name")) or not value["deleted"]:
            raise ValueError("Не подтверждена принадлежность тестового вложения. Очистка остановлена.")
        author._image_object(value["object_name"],delete=True)
        try:
            author._image_object(value["object_name"])
        except CloudApiError as exc:
            if exc.status!=404 and exc.code not in ("NoSuchKey","NotFound","not_found"):
                raise
        else:
            raise ValueError("Тестовый объект всё ещё доступен после удаления из Storage.")
    if reader.session:
        reader.synchronize("Тест фото",group,[month])
        if reader.notes_for(group,entry) or reader.images.for_note(reader,note_id):
            raise ValueError("Второй клиент не получил удаление тестовых данных.")


def photo_roundtrip(config,*,client_factory=CloudClient,output=print,now=clock.time,day=None):
    from PIL import Image
    day=day or datetime.now(timezone(timedelta(hours=3))).date()
    group="__TEST_PHOTO_"+uuid4().hex[:16]
    entry=ScheduleEntry(-1,day,time(8,30),time(10,5),"Проверка фото Always DSTU","","",None,"")
    month=day.replace(day=1)
    note_id=None
    images=[]
    with tempfile.TemporaryDirectory(prefix="alwaysdstu-cloud-photo-test-") as temporary:
        def device(name):
            service=CloudNotes(client_factory(config),MemoryState(),MemoryState(),now=now,
                images=NoteImages(ImageFiles(Path(temporary)/name)))
            service.initialize()
            return service
        author,reader=device("author"),device("reader")
        sync=lambda service:service.synchronize("Тест фото",group,[month])
        try:
            sync(author)
            if not author.images.supported or author.images.server_limit!=MAX_IMAGES:
                raise ValueError("Для теста 15 фото сначала выполните 202612080003_image_limit.sql.")
            photos=[]
            for index in range(MAX_IMAGES):
                stream=io.BytesIO()
                Image.new("RGB",(96,64),(30+index*10,90,160)).save(stream,format="PNG")
                photos.append(prepare_photo(stream.getvalue()))
            note_id=author.save_note(group,entry,"Тестовая заметка с искусственными фото; будет удалена.",image_additions=photos)
            images=author.images.for_note(author,note_id)
            sync(author)
            if author.pending_count or author.images.pending_count(author):
                raise ValueError("Не все тестовые вложения подтверждены сервером.")
            output("15 искусственных JPEG: загрузка и подтверждение — OK.")
            sync(reader)
            if author.profile_id==reader.profile_id:
                raise ValueError("Для проверки чужих прав нужны разные профили.")
            received=reader.images.for_note(reader,note_id)
            if len(received)!=MAX_IMAGES:
                raise ValueError("Второй профиль не получил метаданные всех фото.")
            expected={image["id"]:author.images.files.read(image) for image in images}
            for image in received:
                if reader.images.download(reader,image["id"])!=expected[image["id"]]:
                    raise ValueError("Байты фото на втором клиенте не совпали с отправленными.")
            class NoNetwork:
                def __getattr__(self,_name):
                    raise ValueError("Повторное открытие фото неожиданно потребовало сеть.")
            saved_client=reader.client
            reader.client=NoNetwork()
            try:
                for image in received:
                    if reader.images.download(reader,image["id"])!=expected[image["id"]]:
                        raise ValueError("Не совпало повторное чтение офлайн-копии.")
            finally:
                reader.client=saved_client
            output("Второй профиль: скачивание всех фото, SHA-256 и повторное чтение без сетевых вызовов — OK.")
            try:
                reader._rpc("cloud_delete_image",{"p_id":images[0]["id"]})
            except CloudApiError as exc:
                if exc.status not in (400,403):
                    raise
            else:
                raise ValueError("Ошибка безопасности: чужой профиль смог вызвать удаление фото.")
            sync(author)
            if len(author.images.for_note(author,note_id))!=MAX_IMAGES:
                raise ValueError("Чужая попытка изменила альбом.")
            output("Чужой профиль не может удалить фото — OK.")
            reader.redeem_pair_code(author.create_pair_code("Тест фото")["code"],"Тест фото")
            if reader.profile_id!=author.profile_id:
                raise ValueError("Тестовые устройства не связались.")
            reader.save_note(group,entry,"Тестовая правка с привязанного клиента.",note_id,image_removals=[images[0]["id"]])
            sync(reader)
            sync(author)
            if len(author.images.for_note(author,note_id))!=MAX_IMAGES-1:
                raise ValueError("Удаление фото привязанным клиентом не передалось автору.")
            output("Привязанный клиент: правка заметки и удаление фото получены автором — OK.")
        finally:
            try:
                if note_id:
                    cleanup_test_data(author,reader,group,entry,note_id,images)
                    output("Тестовая заметка очищена, JPEG удалены из Storage; второй клиент получил удаление — OK.")
            except Exception:
                output(f"Очистка не подтверждена полностью. Проверить ТОЛЬКО тестовую группу {group}, заметку {note_id}.")
                raise
            finally:
                count=sum(bool(service.session) for service in (author,reader))
                output(f"На сервере остаются технические анонимные пользователи: {count}; профили и служебная история. Сессии теста не сохраняются.")
    return {"ok":True,"images":MAX_IMAGES,"clients":2,"physical_devices_tested":False}
