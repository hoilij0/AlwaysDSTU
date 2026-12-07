"""Сжатие фото, неизменяемые локальные JPEG и очередь Storage; оригиналы не меняются."""

from __future__ import annotations

import copy
import hashlib
import io
import os
import re
import tempfile
import warnings
from pathlib import Path
from uuid import UUID, uuid4

from cloud_api import CloudApiError

MAX_BYTES = 1_000_000
MAX_IMAGES = 15


def thumbnail_bytes(data):
    """Небольшой локальный preview; не отправляем полный JPEG во Flutter на каждой перерисовке."""
    from PIL import Image
    with Image.open(io.BytesIO(data)) as original:
        picture=original.convert("RGB")
        picture.thumbnail((320,320))
        output=io.BytesIO()
        picture.save(output,format="JPEG",quality=75)
        return output.getvalue()


def prepare_photo(data):
    from PIL import Image, ImageOps, UnidentifiedImageError
    if not isinstance(data, bytes) or not 1<=len(data)<=25_000_000:
        raise ValueError("Выберите фото размером не более 25 МБ.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format not in ("JPEG", "PNG", "WEBP") or getattr(original,"n_frames",1)!=1:
                    raise ValueError("Поддерживаются обычные JPEG, PNG и WebP, без анимации.")
                if original.width*original.height>36_000_000:
                    raise ValueError("Слишком большое разрешение фото (более 36 мегапикселей).")
                image = ImageOps.exif_transpose(original)
                if image.mode in ("RGBA","LA") or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    image = Image.new("RGB",rgba.size,"white")
                    image.paste(rgba,mask=rgba.getchannel("A"))
                else:
                    image = image.convert("RGB")
                image.thumbnail((1600,1600))
                for quality in (88,80,70,60):
                    output=io.BytesIO()
                    # Новый JPEG без EXIF/GPS, исходное имя/путь тоже не передаются в облако.
                    image.save(output,format="JPEG",quality=quality,optimize=True)
                    content=output.getvalue()
                    if len(content)<=MAX_BYTES:
                        return dict(data=content,preview=thumbnail_bytes(content),width=image.width,height=image.height,byte_size=len(content),
                                    sha256=hashlib.sha256(content).hexdigest())
                image.thumbnail((1200,1200))
                output=io.BytesIO()
                image.save(output,format="JPEG",quality=60,optimize=True)
                content=output.getvalue()
                if len(content)>MAX_BYTES:
                    raise ValueError("Не удалось сжать фото до 1 МБ.")
                return dict(data=content,preview=thumbnail_bytes(content),width=image.width,height=image.height,byte_size=len(content),
                            sha256=hashlib.sha256(content).hexdigest())
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError,Image.DecompressionBombWarning):
        raise ValueError("Не удалось прочитать фото. Выберите неповреждённый JPEG, PNG или WebP.") from None


def valid_image(raw):
    try:
        value=copy.deepcopy(raw)
        for key in ("id","note_id","owner_profile_id"):
            if str(UUID(value[key]))!=value[key]:
                raise ValueError()
        expected=f"{value['owner_profile_id']}/{value['note_id']}/{value['id']}.jpg"
        if value["object_name"]!=expected or not re.fullmatch("[0-9a-f]{64}",value["sha256"]):
            raise ValueError()
        for key,limit in (("byte_size",1_048_576),("width",1600),("height",1600)):
            if type(value[key]) is not int or not 1<=value[key]<=limit:
                raise ValueError()
        if type(value["ready"]) is not bool or type(value["deleted"]) is not bool:
            raise ValueError()
    except (KeyError,ValueError,TypeError,AttributeError):
        raise CloudApiError("Некорректные данные фотографии. Локальные файлы сохранены.") from None
    return value


class ImageFiles:
    def __init__(self, directory):
        self.directory=Path(directory)

    def path(self, image_id):
        if str(UUID(image_id))!=image_id:
            raise ValueError("Некорректный идентификатор фото.")
        return self.directory/(image_id+".jpg")

    def save(self, image_id, data):
        target=self.path(image_id)
        self.directory.mkdir(parents=True,exist_ok=True)
        descriptor,name=tempfile.mkstemp(prefix="photo-",dir=self.directory)
        try:
            with os.fdopen(descriptor,"wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name,target)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def read(self, image):
        path=self.path(image["id"])
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            data=stream.read(1_048_577)
        if len(data)!=image["byte_size"] or hashlib.sha256(data).hexdigest()!=image["sha256"]:
            raise ValueError("Локальная копия фото повреждена. Исходная фотография не затронута.")
        return data

    def delete(self, image_id):
        self.path(image_id).unlink(missing_ok=True)


class NoteImages:
    def __init__(self, files):
        self.files=files
        self.supported=None
        self.message=""
        self.server_limit=None

    def for_note(self, cloud, note_id):
        return [copy.deepcopy(value) for value in (cloud.state or {}).get("images",{}).values()
                if value["note_id"]==note_id and not value["deleted"]]

    def apply(self, state, note, additions=(), removals=()):
        additions, removals = list(additions), set(removals)
        for photo in additions:
            data = photo.get("data")
            if (not isinstance(data, bytes) or not 1 <= len(data) <= MAX_BYTES or
                    len(data) != photo.get("byte_size") or hashlib.sha256(data).hexdigest() != photo.get("sha256")):
                raise ValueError("Повреждена подготовленная фотография. Выберите её ещё раз.")
        images=state.setdefault("images",{})
        if any(image_id not in images or images[image_id]["note_id"]!=note["id"] or
               images[image_id]["owner_profile_id"]!=note["owner_profile_id"] for image_id in removals):
            raise ValueError("Можно удалять только свои фото этой заметки.")
        active=[image for image in images.values() if image["note_id"]==note["id"] and not image["deleted"] and image["id"] not in removals]
        if len(active)+len(additions)>MAX_IMAGES:
            raise ValueError(f"В заметке может быть не более {MAX_IMAGES} фото.")
        for image_id in removals:
            images[image_id].update(deleted=True,pending="delete")
        for photo in additions:
            image_id=str(uuid4())
            image=dict(id=image_id,note_id=note["id"],owner_profile_id=note["owner_profile_id"],
                       object_name=f"{note['owner_profile_id']}/{note['id']}/{image_id}.jpg",
                       **{key:photo[key] for key in ("sha256","byte_size","width","height")},ready=False,deleted=False,pending="upload")
            valid_image(image)
            # Байты сохраняем ДО фиксации очереди. При сбое JSON возможен только лишний файл, не потеря правки.
            self.files.save(image_id,photo["data"])
            images[image_id]=image

    def resolve(self, state, note_id, clone=None):
        """Новые неотправленные фото переносим только в явно выбранную локальную копию.

        Старые UUID не переиспользуем: резервирование в облаке могло уже состояться.
        Отменённые удаления восстановит следующий снимок метаданных сервера.
        """
        additions=[]
        for image in list(state.get("images",{}).values()):
            if image["note_id"]!=note_id or not image.get("pending"):
                continue
            if image["pending"]=="upload":
                if clone is not None:
                    data=self.files.read(image)
                    if data is None:
                        raise ValueError("Не найдено фото локальной версии. Конфликт и очередь сохранены.")
                    additions.append(dict(data=data,**{key:image[key] for key in ("sha256","byte_size","width","height")}))
                image.update(deleted=True,pending="delete")
            else:
                image.update(deleted=False,pending=None)
        if clone is not None:
            self.apply(state,clone,additions)

    @staticmethod
    def _acknowledgement(result, expected):
        result=valid_image(result)
        if any(result[key]!=expected[key] for key in
               ("id","note_id","owner_profile_id","object_name","sha256","byte_size","width","height")):
            raise CloudApiError("Облако подтвердило другую фотографию. Очередь сохранена.")
        return result

    @staticmethod
    def pending_count(cloud):
        return sum(bool(image.get("pending")) for image in (cloud.state or {}).get("images",{}).values())

    def _store(self, cloud, image, pending=None):
        value=dict(image,pending=pending)
        if cloud.state.get("images",{}).get(image["id"])==value:
            return
        new=copy.deepcopy(cloud.state)
        new.setdefault("images",{})[image["id"]]=value
        cloud._commit(new)

    def synchronize(self, cloud, group, months):
        try:
            self.supported=cloud._rpc("cloud_image_api_version")==1
        except CloudApiError as exc:
            if exc.status!=404:
                raise
            self.supported=False
        if not self.supported:
            self.message="Для отправки фото нужно установить облачную схему вложений. Фото сохранены на устройстве."
            return self.message if self.pending_count(cloud) else ""
        try:
            limit=cloud._rpc("cloud_image_limits")
            if not isinstance(limit,dict) or type(limit.get("max_images")) is not int or limit["max_images"] not in (3,15):
                raise CloudApiError("Некорректный лимит вложений. Очередь фото сохранена.")
            self.server_limit=limit["max_images"]
        except CloudApiError as exc:
            if exc.status!=404:
                raise
            self.server_limit=3  # Совместимость с уже установленной первой схемой фото.
        blocked=set()
        for image in cloud.state.get("images",{}).values():
            if image.get("pending")=="upload" and len(self.for_note(cloud,image["note_id"]))>self.server_limit:
                blocked.add(image["note_id"])
        for image in sorted(cloud.state.get("images",{}).values(),key=lambda value:value.get("pending")!="delete"):
            note=cloud.state["notes"].get(image["note_id"])
            if image["note_id"] in cloud.state["conflicts"] or cloud.is_pending(image["note_id"]):
                continue
            pending=image.get("pending")
            if note and note["deleted"] and image["owner_profile_id"]==cloud.profile_id and not image["deleted"]:
                image=dict(image,deleted=True)
                pending="delete"
                self._store(cloud,image,pending)
            if pending=="delete":
                result=cloud._rpc("cloud_delete_image",{"p_id":image["id"]})
                if result.get("code")!="image_not_found":
                    self._acknowledgement(result,image)
                    if not result["deleted"]:
                        raise CloudApiError("Удаление фото не подтверждено. Очередь сохранена.")
                    cloud._image_object(image["object_name"],delete=True)
                self._store(cloud,dict(image,deleted=True,cleaned=True),None)
                self.files.delete(image["id"])
            elif pending=="upload" and note is not None and image["note_id"] not in blocked:
                result=self._acknowledgement(cloud._rpc("cloud_begin_image",dict(p_id=image["id"],p_note_id=image["note_id"],
                    p_sha256=image["sha256"],p_byte_size=image["byte_size"],p_width=image["width"],p_height=image["height"])),image)
                if result["deleted"]:
                    self._store(cloud,result,"delete")
                    continue
                if not result["ready"]:
                    data=self.files.read(image)
                    if data is None:
                        raise ValueError("Не найдено неотправленное фото. Очередь сохранена, исходное фото не затронуто.")
                    try:
                        cloud._image_object(result["object_name"],data=data)
                    except CloudApiError as exc:
                        if exc.status!=409:
                            raise
                    result=self._acknowledgement(cloud._rpc("cloud_finish_image",{"p_id":image["id"]}),image)
                if not result["ready"] or result["deleted"]:
                    raise CloudApiError("Загрузка фото не подтверждена. Очередь сохранена.")
                self._store(cloud,result,None)
        for month in sorted(set(months)):
            values=cloud._rpc("cloud_list_images",{"p_group_name":group,"p_month":month.replace(day=1).isoformat()})
            if not isinstance(values,list):
                raise CloudApiError("Некорректный список фото. Кэш сохранён.")
            values=[valid_image(value) for value in values]
            if len({value["id"] for value in values})!=len(values):
                raise CloudApiError("В списке фото повторяются идентификаторы. Кэш сохранён.")
            for image in values:
                note=cloud.state["notes"].get(image["note_id"])
                if (not note or note["group_name"]!=group or note["lesson_date"][:7]!=month.isoformat()[:7]
                        or note["owner_profile_id"]!=image["owner_profile_id"]):
                    raise CloudApiError("Фото относится к другой группе или месяцу. Кэш сохранён.")
            for image in values:
                local=cloud.state.get("images",{}).get(image["id"])
                if local and local.get("pending") and not image["deleted"]:
                    continue
                if image["deleted"] and image["owner_profile_id"]==cloud.profile_id:
                    # Другой авторский девайс мог удалить метаданные, но не успеть удалить объект.
                    if not local or not local.get("cleaned"):
                        cloud._image_object(image["object_name"],delete=True)
                    image["cleaned"]=True
                self._store(cloud,image,None)
                if image["deleted"]:
                    self.files.delete(image["id"])
        self.message=("Облачный лимит пока 3 фото. Выполните миграцию 202612080003_image_limit.sql для 15 фото; очередь сохранена."
                      if blocked else "")
        return self.message

    def thumbnail(self, cloud, image_id):
        return thumbnail_bytes(self.download(cloud,image_id))

    def download(self, cloud, image_id):
        with cloud.lock:
            image=cloud.state.get("images",{}).get(image_id)
            if not image or image["deleted"]:
                raise ValueError("Фотография удалена или недоступна.")
            cached=self.files.read(image)
            if cached is not None:
                return cached
            if not image["ready"]:
                raise ValueError("Фотография ещё не отправлена с устройства автора.")
            data=cloud._image_object(image["object_name"])
            if len(data)!=image["byte_size"] or hashlib.sha256(data).hexdigest()!=image["sha256"]:
                raise CloudApiError("Содержимое фото не совпало с контрольной суммой. Кэш не заменён.")
            # Проверка формата/размеров перед показом; скачанные байты не перекодируются.
            from PIL import Image
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error",Image.DecompressionBombWarning)
                    with Image.open(io.BytesIO(data)) as picture:
                        if picture.format!="JPEG" or picture.size!=(image["width"],image["height"]):
                            raise ValueError()
                        picture.verify()
            except (OSError,ValueError,Image.DecompressionBombError,Image.DecompressionBombWarning):
                raise CloudApiError("Полученный файл не является корректной фотографией.") from None
            self.files.save(image_id,data)
            return data
