"""Lengths of time as people say them: "an hour and a half", "until 9 pm"."""
import unittest
from datetime import datetime

from helpers import install_stubs

install_stubs()

from jarvis_core import lengths  # noqa: E402

MINUTE, HOUR = 60, 3600


class Lengths(unittest.TestCase):
    def test_heard(self):
        for text, want in {
            "for 30 minutes": 30 * MINUTE,
            "for thirty minutes": 30 * MINUTE,
            "for forty five minutes": 45 * MINUTE,
            "for forty-five minutes": 45 * MINUTE,
            "a 20-minute timer": 20 * MINUTE,
            "for 90 seconds": 90,
            "for 2 hrs": 2 * HOUR,
            "for an hour": HOUR,
            "for a minute": MINUTE,
            "for another hour": HOUR,
            "for the next hour": HOUR,
            "for 10 more minutes": 10 * MINUTE,
            "for half an hour": 30 * MINUTE,
            "for a quarter of an hour": 15 * MINUTE,
            "for three quarters of an hour": 45 * MINUTE,
            "for an hour and a half": 90 * MINUTE,
            "for one and a half hours": 90 * MINUTE,
            "for two and a half hours": 150 * MINUTE,
            "for 1.5 hours": 90 * MINUTE,
            "for an hour and a quarter": 75 * MINUTE,
            "for a couple of hours": 2 * HOUR,
            "for 1 hour and 15 minutes": 75 * MINUTE,
            "for an hour, twenty minutes": 80 * MINUTE,
            "FOR TWO HOURS": 2 * HOUR,
        }.items():
            self.assertEqual(lengths.seconds(text), want, text)

    def test_not_a_length_or_not_a_clear_one(self):
        for text in ("run the fan", "set it to 70", "in the last minute", "a second fan", "upstairs for 30",
                     "a hundred and twenty minutes", "for 2 1/2 hours", "for 10 minutes every 2 hours",
                     "30 minutes and an hour", "a few minutes"):
            self.assertIsNone(lengths.seconds(text), text)

    def test_tidy_puts_them_in_digits(self):
        for text, want in {
            "upstairs for an hour and a half and downstairs for an hour": "upstairs for 90 minutes and downstairs for 60 minutes",
            "for another hour": "for another 60 minutes",
            "for 5 more minutes": "for another 5 minutes",
            "for ninety seconds": "for 90 seconds",
            "set upstairs to 70": "set upstairs to 70",
        }.items():
            self.assertEqual(lengths.tidy(text), want)
            self.assertEqual(lengths.tidy(want), want, "tidying twice changes nothing")

    def test_said(self):
        for seconds, want in {30: "30 seconds", 60: "1 minute", 90: "1 minute and 30 seconds", 15 * MINUTE: "15 minutes",
                              HOUR: "1 hour", 90 * MINUTE: "1 hour and 30 minutes", 12 * HOUR: "12 hours"}.items():
            self.assertEqual(lengths.words(seconds), want)
        self.assertEqual(lengths.words(65 * MINUTE, as_name=True), "1 hour 5 minute")

    def test_until(self):
        evening = datetime(2026, 1, 5, 19, 30)
        for text, hours in {
            "until 9": 1.5, "until 9 pm": 1.5, "until 9 p.m.": 1.5, "until 9:45": 2.25, "till 10 tonight": 2.5,
            "until midnight": 4.5, "until 21:00": 1.5, "until 7": 11.5, "until 7 am": 11.5, "until 6 in the morning": 10.5,
            "until noon": 16.5, "until 9 o'clock": 1.5, "until 7:30 pm": 24,
        }.items():
            self.assertEqual(lengths.until("run the fan " + text, evening), hours * HOUR, text)
        for text in ("until bedtime", "until 70", "until it's 70", "at 9 pm", "until 9:75", "for 2 hours"):
            self.assertIsNone(lengths.until("run the fan " + text, evening), text)
        self.assertEqual(lengths.until("until 9", datetime(2026, 1, 5, 20, 59, 30)), 30)


if __name__ == "__main__":
    unittest.main()
