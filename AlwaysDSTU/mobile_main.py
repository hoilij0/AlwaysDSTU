"""Точка входа APK: тот же клиент, файловый кэш и защищённая Android-сессия."""

import asyncio
import os
from pathlib import Path

import flet as ft

from cloud_api import CloudClient,CloudConfig
from cloud_notes import CloudNotes
from file_repository import AtomicDocument,FileRepository,FileTeacherRepository,FileCloudStore
from flet_main import AlwaysDSTUFlet
from mobile_storage import create_android_store
from note_images import ImageFiles,NoteImages
from schedule_workspace import ScheduleWorkspace
from teacher_workspace import TeacherWorkspace
from alwaysdstu_widget import ScheduleWidget


async def start(page):
    try:
        directory=Path(await ft.StoragePaths().get_application_support_directory())/"AlwaysDSTU"
        os.environ["ALWAYS_DSTU_DATA_DIR"]=str(directory)
        document=AtomicDocument(directory/"app-state.json")
        config=CloudConfig.load()
        secrets=create_android_store(config.url,asyncio.get_running_loop())
        cloud=CloudNotes(CloudClient(config),FileCloudStore(config.url,document),secrets,
                         images=NoteImages(ImageFiles(directory/"photos")))
        app=AlwaysDSTUFlet(page,ScheduleWorkspace(FileRepository(document)),
            teacher_workspace=TeacherWorkspace(FileTeacherRepository(document)),cloud=cloud,widget=ScheduleWidget())
        page.title="Always DSTU Beta"
        page.views[0].can_pop=False
        page.views[0].on_confirm_pop=app.on_mobile_back
        await app.start()
    except Exception:
        # Не показываем traceback/секреты в мобильном интерфейсе, не сбрасываем кэш.
        page.controls=[ft.SafeArea(ft.Container(ft.Column([
            ft.Text("Не удалось открыть Always DSTU",size=22),
            ft.Text("Данные не удалены. Перезапустите приложение. Если ошибка повторится, сообщите разработчикам; не очищайте данные приложения."),
        ],spacing=16),padding=24))]
        page.update()


if __name__=="__main__":
    ft.run(start,assets_dir=str(Path(__file__).with_name("assets")))
