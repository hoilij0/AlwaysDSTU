"""Выгрузка загруженного месяца без заметок, фото и данных профиля."""
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree as ET
import json

XCAL = "urn:ietf:params:xml:ns:icalendar-2.0"
MOSCOW = timezone(timedelta(hours=3))


def _utc(day, clock):
    return datetime.combine(day, clock, MOSCOW).astimezone(timezone.utc)


def _escape(text):
    return (text.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n")
            .replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;"))


def _fold(line):
    # RFC 5545: не разрываем многобайтные символы на 75-м октете.
    part = bytearray()
    for char in line:
        raw = char.encode("utf-8")
        if len(part) + len(raw) > 75:
            yield bytes(part)
            part = bytearray(b" ")
        part.extend(raw)
    yield bytes(part)


def export_calendar(entries, source, month, fmt, *, now=None):
    if fmt not in ("ics", "xml"):
        raise ValueError("Выберите ICS или XML.")
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    events = {}
    for entry in entries:
        if entry.lesson_date.strftime("%Y-%m") != month:
            continue
        start = _utc(entry.lesson_date, entry.start_time)
        end = _utc(entry.lesson_date, entry.end_time)
        if end <= start:
            raise ValueError("Проверьте время занятий.")
        details = " · ".join(filter(None, (source, entry.teacher, getattr(entry, "group_name", ""))))
        identity = json.dumps([source, start.isoformat(), end.isoformat(), entry.subject,
                               entry.room, details], ensure_ascii=False)
        uid = str(uuid5(NAMESPACE_URL, "alwaysdstu:" + identity))
        events[uid] = dict(uid=uid, dtstamp=stamp, dtstart=start, dtend=end,
                           summary=entry.subject, location=entry.room, description=details)
    if not events:
        raise ValueError("Сначала загрузите расписание за выбранный месяц.")
    ordered = sorted(events.values(), key=lambda event: (event["dtstart"], event["uid"]))
    header = dict(version="2.0", prodid="-//Always DSTU//Schedule//RU")
    if fmt == "xml":
        root = ET.Element("icalendar", xmlns=XCAL)
        calendar = ET.SubElement(root, "vcalendar")

        def properties(parent, values):
            props = ET.SubElement(parent, "properties")
            for key, value in values.items():
                field = ET.SubElement(props, key)
                if isinstance(value, datetime):
                    ET.SubElement(field, "date-time").text = value.strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    ET.SubElement(field, "text").text = value

        properties(calendar, header)
        components = ET.SubElement(calendar, "components")
        for event in ordered:
            properties(ET.SubElement(components, "vevent"), event)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    lines = ["BEGIN:VCALENDAR", *(f"{k.upper()}:{v}" for k, v in header.items())]
    for event in ordered:
        lines.append("BEGIN:VEVENT")
        for key, value in event.items():
            text = value.strftime("%Y%m%dT%H%M%SZ") if isinstance(value, datetime) else _escape(value)
            lines.append(f"{key.upper()}:{text}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return b"\r\n".join(chunk for line in lines for chunk in _fold(line)) + b"\r\n"
