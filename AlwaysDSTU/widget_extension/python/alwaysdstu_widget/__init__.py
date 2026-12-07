"""Android-only Flet service; Windows не импортирует это расширение."""
import json
import flet as ft


@ft.control("AlwaysDSTUWidget")
class ScheduleWidget(ft.Service):
    async def publish(self,snapshot):
        return await self._invoke_method("publish",{"snapshot":json.dumps(snapshot,ensure_ascii=False)})

    async def pin(self):
        return await self._invoke_method("pin")
