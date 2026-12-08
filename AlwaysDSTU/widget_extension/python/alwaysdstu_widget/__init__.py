"""Android-only Flet service; Windows не импортирует это расширение."""
import json
import flet as ft


@ft.control("AlwaysDSTUWidget")
class ScheduleWidget(ft.Service):
    async def publish(self,snapshot):
        return await self._invoke_method("publish",{"snapshot":json.dumps(snapshot,ensure_ascii=False)})

    async def pin(self):
        return await self._invoke_method("pin")

    async def get_theme(self):
        return await self._invoke_method("get_theme")

    async def set_theme(self,theme):
        if theme not in ("system","light","dark"):
            raise ValueError("Неизвестная тема виджета")
        return await self._invoke_method("set_theme",{"theme":theme})
