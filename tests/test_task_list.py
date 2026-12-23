"""Task lists as people see and hear them (jarvis_core/task_list.py)."""
import unittest
from datetime import date
from unittest import mock

from helpers import install_stubs

install_stubs()
from jarvis_core import task_list  # noqa: E402

TASKS = [
    {"task": "Plan the trip", "due": None, "owner": "Shared"},
    {"task": "Renew passport", "due": "2027-01-31", "owner": "Gio"},
    {"task": "Pick up the cake", "due": "2026-12-24", "owner": "Kenz"},
    {"task": "Change filter", "due": "2026-12-22", "owner": "Home", "home": True},
    {"task": "Call the electrician", "due": "2026-12-14", "owner": "Gio"},
    {"task": "Book the vet", "due": "2026-12-23", "owner": "gio"},
]


class Lists(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(task_list, "today", lambda: date(2026, 12, 22))      # a Tuesday
        patch.start()
        self.addCleanup(patch.stop)

    def test_in_writing(self):
        self.assertEqual(task_list.render(TASKS, "Gio", numbered=True), "\n".join([
            "📋 *Overdue*", "#1 Call the electrician — since Mon Dec 14", "",
            "*Today*", "#2 🏠 Change filter", "",
            "*Next 7 days*", "#3 Book the vet — tomorrow", "#4 Pick up the cake — Thu Dec 24 (Kenz)", "",
            "*Later*", "#5 Renew passport — Sun Jan 31", "",
            "*No date*", "#6 Plan the trip (shared)", "", task_list.HOW_TO_TICK_OFF]))
        self.assertEqual(task_list.render(TASKS[4:5], "Kenz"), "📋 *Overdue*\n• Call the electrician — since Mon Dec 14 (Gio)")
        self.assertEqual(task_list.render([], "Gio", numbered=True), "")

    def test_out_loud(self):
        def say(days, who="Gio"):
            return task_list.spoken(task_list.due_within(TASKS, days), who, days)
        self.assertEqual(say(-1), "You have 1 thing overdue. Overdue: Call the electrician.")
        self.assertEqual(say(7), "You have 4 things due this week. Overdue: Call the electrician. Today: Change filter. "
                                 "Tomorrow: Book the vet. Thursday: Pick up the cake, for Kenz.")
        self.assertEqual(say(None), "You have 6 things on the list. Overdue: Call the electrician. Today: Change filter. "
                                    "Tomorrow: Book the vet. There are a few more — want to hear them?")
        self.assertEqual(task_list.spoken(TASKS[:2], "Gio", None),
                         "You have 2 things on the list. January 31: Renew passport. No rush: Plan the trip.")
        self.assertEqual(task_list.spoken([], "Gio", 0), "Nothing due today!")

    def test_how_far_ahead_a_question_looks(self):
        for text, days in {"What do I have today?": 0, "how does my day look": 0, "what's on tonight": 0,
                           "anything tomorrow": 1, "what do we have this week": 7, "this weekend": 7,
                           "what's due next week": 14, "what's due this month": 31, "and next month?": 62,
                           "anything overdue?": -1, "what are my priorities": None, "my holiday list": None}.items():
            self.assertEqual(task_list.days_asked(text), days, text)

    def test_dates_from_a_sheet(self):
        day = date(2026, 12, 5)
        for text in ("12/5/2026", " 12/05/26 ", "2026-12-05", "Dec 5, 2026", "December 5, 2026"):
            self.assertEqual(task_list.parse_date(text), day, text)
        for text in ("", None, "Friday", "12/30/1899", "#VALUE!", "2/30/2026"):
            self.assertIsNone(task_list.parse_date(text), text)


if __name__ == "__main__":
    unittest.main()
