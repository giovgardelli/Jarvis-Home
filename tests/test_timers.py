"""Timers: firing, persistence across restarts, late announcements."""
import importlib
import json
import os
import tempfile
import time
import unittest

from helpers import install_stubs


def read_json(path):
    with open(path) as f:
        return json.load(f)


def fresh_timer_manager(path):
    install_stubs()
    import timer_manager
    tm = importlib.reload(timer_manager)
    tm.TIMERS_FILE = path
    return tm


class Timers(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "timers.json")
        self.said = []

    def start(self):
        tm = fresh_timer_manager(self.path)
        tm.init(play_fn=lambda audio: self.said.append(audio), synthesize_fn=lambda text: text)
        return tm

    def test_timer_fires_and_survives_restart(self):
        tm = self.start()
        tm.set_timer("pizza", 2)
        tm.set_alarm("wake up", time.time() + 3600)
        self.assertEqual(sorted(read_json(self.path)), ["pizza", "wake up"])
        for entry in tm._timers.values():      # simulate the process dying
            entry["cancel_event"].set()
        tm = self.start()                      # restart restores both
        self.assertIn("the pizza timer has", tm.list_timers())
        time.sleep(2.3)
        self.assertEqual(self.said, ["Time's up — your pizza timer is done."])
        self.assertEqual(sorted(read_json(self.path)), ["wake up"])
        tm.cancel_all()

    def test_late_timer_announced_stale_one_dropped(self):
        now = time.time()
        json.dump({"pasta": {"end_time": now - 300, "type": "timer"},
                   "old": {"end_time": now - 3600, "type": "timer"},
                   "tea": {"end_time": now + 60, "type": "timer"}}, open(self.path, "w"))  # noqa
        tm = self.start()
        time.sleep(0.3)
        self.assertEqual(self.said, ["Sorry, your pasta timer went off while I was restarting."])
        self.assertEqual(sorted(read_json(self.path)), ["tea"])
        tm.cancel_all()
        self.assertEqual(read_json(self.path), {})



class TimeLeft(unittest.TestCase):
    """ "How much time is left?" is answered from the running timers, in code."""
    def setUp(self):
        from router_under_test import get_router
        self.r = get_router()
        self.tm = fresh_timer_manager(os.path.join(tempfile.mkdtemp(), "timers.json"))
        self.tm.init(play_fn=lambda audio: None, synthesize_fn=lambda text: text)
        self.saved = (self.r.timer_manager, self.r._parse_timer_intent, self.r._route_with_haiku)
        self.r.timer_manager = self.tm
        self.r._parse_timer_intent = lambda text: self.fail(f"no Claude call for {text!r}")
        self.r._route_with_haiku = lambda *a, **k: ("jarvis", "chat", "I don't see a timer.", "haiku")

    def tearDown(self):
        self.tm.cancel_all()
        self.r.timer_manager, self.r._parse_timer_intent, self.r._route_with_haiku = self.saved

    def ask(self, text):
        return self.r.route(text, "kenz", channel="voice")["response_text"]

    def test_running_timer_is_found_however_it_is_asked(self):
        self.tm.set_timer("pasta", 600)
        for q in ("how much time is left", "How much time is left?", "how much longer",
                  "how long on the pasta timer", "is the timer still running"):
            self.assertRegex(self.ask(q), r"^The pasta timer has (9|10) minutes?.* left\.$", q)

    def test_spoken_list(self):
        self.tm.set_timer("timer", 125)
        self.assertRegex(self.tm.list_timers(), r"^Your timer has 2 minutes( and \d seconds?)? left\.$")
        self.tm.set_alarm("alarm", time.time() + 3600)
        self.assertRegex(self.tm.list_timers(),
                         r"^You have 2 timers: your timer has .* left and your alarm is set for \d+:\d\d [AP]M\.$")

    def test_without_a_timer_ordinary_questions_are_left_alone(self):
        self.assertEqual(self.ask("how much time is left"), "I don't see a timer.")
        self.assertEqual(self.ask("is the timer still running"), "There's no timer running.")


if __name__ == "__main__":
    unittest.main()
