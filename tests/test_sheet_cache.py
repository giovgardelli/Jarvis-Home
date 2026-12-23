"""The copy the agents keep of a Google Sheet: re-read once it's an hour old,
and still there when Google isn't."""
import os
import types
import unittest
from unittest import mock

from helpers import AGENTS, FakeSheet, install_stubs, isolated_modules
from jarvis_core import sheet_cache

HOUR = 60 * 60


class HourOldCopy(unittest.TestCase):
    def setUp(self):
        self.now, self.rows, self.reads = 1000.0, ["a"], 0
        clock = mock.patch.object(sheet_cache, "time", types.SimpleNamespace(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.cache = sheet_cache.SheetCache("Test", self.read)

    def read(self):
        self.reads += 1
        if self.rows is None:
            raise ConnectionError("Google is down")
        return list(self.rows)

    def test_read_again_after_an_hour(self):
        self.assertEqual(self.cache.get(), ["a"])
        self.rows = ["a", "typed in by hand"]
        self.now += HOUR - 1
        self.assertEqual((self.cache.get(), self.reads), (["a"], 1))
        self.now += 1
        self.assertEqual((self.cache.get(), self.reads), (self.rows, 2))
        self.now += HOUR - 1
        self.cache.get()
        self.assertEqual(self.reads, 2)

    def test_a_change_made_here_shows_at_once(self):
        self.cache.get()
        self.rows = ["b"]
        self.cache.load()
        self.assertEqual(self.cache.get(), ["b"])

    def test_google_down_after_an_hour_leaves_the_older_copy(self):
        self.cache.get()
        self.rows, self.now = None, self.now + HOUR
        self.assertEqual(self.cache.get(), ["a"])
        self.assertEqual((self.cache.get(), self.reads), (["a"], 2), "not asked again straight away")
        self.rows, self.now = ["b"], self.now + sheet_cache.RETRY_SECONDS
        self.assertEqual(self.cache.get(), ["b"])

    def test_nothing_to_show_is_an_error(self):
        self.rows = None
        with self.assertRaises(ConnectionError):
            self.cache.get()

    def test_the_morning_refresh_never_falls_back_to_yesterday(self):
        self.cache.get()
        self.rows = None
        for ask in (self.cache.refresh, self.cache.get):
            with self.assertRaises(ConnectionError):
                ask()

    def test_whoever_asks_during_a_re_read_doesnt_wait(self):
        self.cache.get()
        meanwhile = []

        def slow():
            meanwhile.append(self.cache.get())
            return ["b"]
        self.cache._read, self.now = slow, self.now + HOUR
        self.assertEqual((self.cache.get(), meanwhile), (["b"], [["a"]]))

    def test_a_slow_read_never_undoes_a_newer_one(self):
        """Gio's read starts, Kenz adds a task and re-reads, Gio's read ends."""
        def slow():
            old = list(self.rows)
            self.rows, self.cache._read = ["a", "added by Kenz"], self.read
            self.cache.load()
            return old
        self.cache._read = slow
        self.cache.load()
        self.assertEqual(self.cache.get(), ["a", "added by Kenz"])


class AndysTabs(unittest.TestCase):
    def setUp(self):
        install_stubs()
        with isolated_modules(path=os.path.join(AGENTS, "andy_mann"), drop=("sheets",)):
            import sheets
        self.sheets, self.opened = sheets, []
        tabs = {"Task_Library": FakeSheet(["Task", "Last Completed"], [["Water plants", ""]]),
                "Contractors": FakeSheet(["Name"], [["Sam"]]), "Property_Profile": FakeSheet(["Field", "Value"], [])}
        self.tabs = tabs
        book = types.SimpleNamespace(worksheet=lambda title: self.opened.append(title) or tabs[title])
        sheets.get_sheet = lambda: book

    def test_a_missing_tab_doesnt_cost_the_others(self):
        self.sheets.refresh()
        self.assertEqual(self.sheets.get_rows("contractors"), [{"Name": "Sam"}])
        self.assertIsNone(self.sheets.get_rows("warranties"))

    def test_each_tab_is_opened_once(self):
        self.sheets.refresh()
        self.sheets.refresh()
        self.assertTrue(self.sheets.update_last_completed("water plants"))
        self.assertEqual(self.opened.count("Task_Library"), 1)
        self.assertNotEqual(self.sheets.get_rows("task_library")[0]["Last Completed"], "", "read again after the change")


if __name__ == "__main__":
    unittest.main()
