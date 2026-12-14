from dataclasses import replace
from datetime import date, datetime, time, timezone
from xml.etree import ElementTree as ET
import unittest

from calendar_export import export_calendar, XCAL
from schedule_api import Lesson
from demo_workspace import create_demo_workspace


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.lesson = Lesson(date(2026, 12, 8), time(10, 15), time(11, 50),
                             "Физика, электричество; <М> & А " * 5 + "\r\nEND:VEVENT", "Иванов", "1-111")
        self.stamp = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)

    def test_ics_folding_escaping_timezone_and_month(self):
        other = replace(self.lesson, lesson_date=date(2027, 1, 8))
        data = export_calendar([self.lesson, self.lesson, other], "ВИС32", "2026-12", "ics", now=self.stamp)
        lines = data.split(b"\r\n")
        self.assertTrue(all(len(line) <= 75 and isinstance(line.decode(), str) for line in lines))
        self.assertEqual(lines.count(b"END:VEVENT"), 1)
        unfolded = data.replace(b"\r\n ", b"").decode()
        self.assertIn("DTSTART:20261208T071500Z", unfolded)
        self.assertIn("DTEND:20261208T085000Z", unfolded)
        self.assertIn(r"Физика\, электричество\;", unfolded)
        self.assertIn(r"\nEND:VEVENT", unfolded)
        self.assertNotIn("20270108", unfolded)

    def test_xcal_parses_with_same_uid_and_utc_times(self):
        xml = export_calendar([self.lesson], "ВИС32", "2026-12", "xml", now=self.stamp)
        ics = export_calendar([self.lesson], "ВИС32", "2026-12", "ics", now=self.stamp)
        root = ET.fromstring(xml)
        self.assertEqual(root.tag, "{" + XCAL + "}icalendar")
        ns = {"": XCAL}
        uid = root.findtext(".//uid/text", namespaces=ns)
        self.assertIn(("UID:" + uid).encode(), ics)
        self.assertEqual(root.findtext(".//dtstart/date-time", namespaces=ns), "2026-12-08T07:15:00Z")
        self.assertEqual(root.findtext(".//summary/text", namespaces=ns), self.lesson.subject.replace("\r\n", "\n"))

    def test_private_fields_not_in_export(self):
        w = create_demo_workspace(date(2026, 12, 7))
        w.initialize()
        entry = replace(w.day_entries()[0], note_text="SECRET_NOTE", author_name="SECRET_NICK")
        for fmt in ("ics", "xml"):
            self.assertNotIn(b"SECRET", export_calendar([entry], w.group, "2026-12", fmt))
        with self.assertRaises(ValueError):
            export_calendar([entry], w.group, "2027-01", "ics")
        with self.assertRaises(ValueError):
            export_calendar([entry], w.group, "2026-12", "unknown")
