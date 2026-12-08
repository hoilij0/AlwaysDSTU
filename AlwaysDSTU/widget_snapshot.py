"""Минимальная копия расписания для рабочего стола: без текста заметок/фото/сессий."""

from datetime import datetime,timedelta


def widget_snapshot(workspace,cloud=None):
    days={}
    entries=[*workspace.entries,*workspace.boundary_entries]
    if workspace.entries:
        first=min(e.lesson_date for e in workspace.entries).replace(day=1)
        last=(first.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
        for offset in range(-6,(last-first).days+7):
            day=first+timedelta(days=offset)
            if workspace.day_count(day) is not None:
                days[day.isoformat()]=[]
    seen=set()
    for entry in sorted(entries,key=lambda e:(e.lesson_date,e.start_time,e.subject)):
        key=(entry.lesson_date,entry.start_time,entry.end_time,entry.subject,entry.teacher,entry.room)
        if key in seen or entry.lesson_date.isoformat() not in days:
            continue
        seen.add(key)
        # Граничные дни приходят как Lesson, без полей локальной заметки.
        has_note=bool(getattr(entry,"note_text",""))
        if cloud:
            has_note=has_note or bool(cloud.notes_for(workspace.group,entry))
        days[entry.lesson_date.isoformat()].append(dict(
            start=entry.start_time.strftime("%H:%M"),end=entry.end_time.strftime("%H:%M"),
            subject=entry.subject[:180],room=entry.room[:80],has_note=has_note))
    sync=workspace.last_sync
    if sync:
        try:
            sync=datetime.fromisoformat(str(sync)).strftime("%d.%m %H:%M")
        except ValueError:
            sync=""
    return dict(schema=1,group=workspace.group[:100],theme=workspace.theme,
                last_sync=sync or "",days=days)
