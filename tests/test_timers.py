"""Timers and alarms: going off, ringing until stopped, surviving restarts, and
which one a request means."""
import json
import os
import tempfile
import time
import types
import unittest
from unittest import mock

from helpers import REPO, install_stubs, load_file


def read_json(path):
    with open(path) as f:
        return json.load(f)


def fresh_timer_manager(path):
    """A copy of its own for each test, like a new start of Jarvis: a thread that
    is still ending the last test's alarm can't write to this one's file."""
    install_stubs()
    tm = load_file(os.path.join(REPO, "timer_manager.py"), "timer_manager_under_test")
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
        self.assertRegex(tm.list_timers(), r"^The pizza timer has 1 second left, and the wake up alarm is set for ")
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

    def test_never_ends_in_silence(self):
        """No internet (or ElevenLabs down) when it goes off: a local sound."""
        tm = fresh_timer_manager(self.path)

        def offline(text):
            raise ConnectionError("ElevenLabs unreachable")
        tm.init(play_fn=self.said.append, synthesize_fn=offline, fallback_fn=lambda: self.said.append("beeps"))
        tm.set_timer("eggs", 0)
        time.sleep(0.3)
        self.assertEqual(self.said, ["beeps"])


class Ringing(unittest.TestCase):
    """An alarm goes on until someone stops it."""

    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "timers.json")
        self.heard = []
        self.start()

    def start(self, synthesize=lambda text: text):
        self.tm = tm = fresh_timer_manager(self.path)
        tm.RING_PAUSE_SECONDS, tm.RING_FOR_SECONDS = 0.02, 60
        self.addCleanup(tm.cancel_all)
        tm.init(play_fn=lambda audio, cut=None: self.heard.append(audio), synthesize_fn=synthesize,
                fallback_fn=lambda cut=None: self.heard.append("beeps"))

    def wait(self, for_what, seconds=3):
        end = time.time() + seconds
        while not for_what():
            self.assertLess(time.time(), end, f"heard so far: {self.heard}")
            time.sleep(0.01)

    def silent(self):
        """Is it quiet from now on?"""
        time.sleep(0.05)
        before = len(self.heard)
        time.sleep(0.4)
        return len(self.heard) == before

    WORDS = "It's time — your medicine alarm."

    def test_rings_until_stopped(self):
        self.tm.set_alarm("medicine", time.time())
        self.wait(lambda: self.heard.count(self.WORDS) >= 3)
        self.assertEqual(self.heard[0], "beeps", "at once: the words come from the internet")
        self.assertEqual(self.tm.list_timers(), "The medicine alarm is ringing.")
        self.assertEqual(self.tm.stop_ringing(), "Alarm off.")
        self.assertTrue(self.silent())
        self.assertEqual((self.tm.stop_ringing(), read_json(self.path)), ("", {}))

    def test_a_timer_is_said_once(self):
        self.tm.set_timer("pasta", 0)
        self.wait(lambda: self.heard)
        self.assertTrue(self.silent())
        self.assertEqual(self.heard, ["Time's up — your pasta timer is done."])

    def test_rings_without_internet(self):
        def offline(text):
            raise ConnectionError("ElevenLabs unreachable")
        self.start(offline)
        self.tm.set_alarm("", time.time())
        self.wait(lambda: len(self.heard) >= 3)
        self.assertEqual(set(self.heard), {"beeps"})

    def test_waits_while_someone_talks_to_jarvis(self):
        cuts = []
        self.tm._fallback_callback = lambda cut: cuts.append(cut) or self.heard.append("beeps")
        self.tm.set_alarm("medicine", time.time())
        self.wait(lambda: self.heard)
        self.assertFalse(cuts[0].is_set())
        self.tm.hush()
        self.assertTrue(cuts[0].is_set(), "a beep that has begun is cut short")
        self.assertTrue(self.silent())
        before = len(self.heard)
        self.tm.unhush()
        self.wait(lambda: len(self.heard) > before)

    def test_gives_up_in_the_end(self):
        self.tm.RING_FOR_SECONDS = 0.1
        self.tm.set_alarm("medicine", time.time())
        self.wait(lambda: self.heard and read_json(self.path) == {})
        self.assertEqual(self.tm._timers, {})

    def test_rings_on_after_a_restart(self):
        self.tm.set_alarm("medicine", time.time())
        self.wait(lambda: self.heard)
        saved = read_json(self.path)
        self.assertEqual(list(saved), ["medicine"])
        self.tm.stop_ringing()                      # what a process that dies leaves is the file
        self.assertTrue(self.silent())
        with open(self.path, "w") as f:
            json.dump(saved, f)
        self.heard.clear()
        self.start()
        self.wait(lambda: self.heard.count("Sorry, your medicine alarm went off while I was restarting.") >= 2)

    def test_an_alarm_stopped_and_set_again_is_kept(self):
        self.tm.set_alarm("", time.time())
        self.wait(lambda: self.heard)
        self.tm.stop_ringing()
        self.tm.set_alarm("", time.time() + 86400)
        self.assertTrue(self.silent())
        self.assertEqual(len(self.tm._timers), 1)

    def test_follows_the_clock_when_it_is_corrected(self):
        """After a power cut the Pi starts with an old time."""
        self.tm.CLOCK_CHECK_SECONDS = 0.02
        clock = [time.time()]
        with mock.patch.object(self.tm, "time", types.SimpleNamespace(time=lambda: clock[0])):
            self.tm.set_alarm("medicine", clock[0] + 3600)
            self.assertTrue(self.silent())
            clock[0] += 3600
            self.wait(lambda: self.heard)
            self.tm.stop_ringing()


class StopWords(unittest.TestCase):
    """What stops a ringing alarm, once Jarvis is listening."""

    def setUp(self):
        from router_under_test import get_router
        self.r = get_router()
        self.stopped = []
        fake = types.SimpleNamespace(stop_ringing=lambda: self.stopped.append(1) or self.answer)
        for name, value in (("timer_manager", fake), ("_handle_music", lambda text: "music"),
                            ("_handle_timer", lambda text: "timer"),
                            ("_route_with_haiku", lambda *a, **k: ("jarvis", "chat", "Claude", "haiku"))):
            patch = mock.patch.object(self.r, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.answer = "Alarm off."

    def ask(self, text, channel="voice"):
        return self.r.route(text, "gio", channel=channel, voice_mode=channel == "voice")["response_text"]

    def test_these_do(self):
        for text in ("Stop.", "stop it", "Okay, stop!", "Turn it off.", "turn off the alarm", "shut the alarm off, please",
                     "I'm up", "I’m awake!", "Okay. I'm up, I'm up.", "all right, all right", "Be quiet.", "shut up",
                     "Cancel the alarm.", "thanks", "Hey Jarvis, stop", "That's enough", "Good morning!"):
            self.assertEqual(self.ask(text), "Alarm off.", text)

    def test_these_are_other_requests(self):
        for text, answer in (("stop the music", "music"), ("turn it up", "music"), ("cancel all alarms", "timer"),
                             ("cancel the pasta timer", "timer"), ("change my alarm to 7:30", "timer"),
                             ("is the alarm off?", "timer"), ("Hey Jarvis", "Claude"), ("so I told her no", "Claude")):
            self.assertEqual(self.ask(text), answer, text)
        self.assertEqual(self.stopped, [])

    def test_when_none_is_ringing_stop_means_the_music(self):
        self.answer = ""
        self.assertEqual((self.ask("stop"), self.ask("cancel the alarm")), ("music", "timer"))
        self.stopped.clear()
        self.ask("stop", channel="telegram")
        self.assertEqual(self.stopped, [], "alarms ring on the speaker")


class NamesAndCancelling(unittest.TestCase):
    """Claude parses the request; what it names is matched to what's running."""

    def setUp(self):
        from router_under_test import get_router
        self.r = get_router()
        self.tm = fresh_timer_manager(os.path.join(tempfile.mkdtemp(), "timers.json"))
        self.tm.init(play_fn=lambda audio: None, synthesize_fn=lambda text: text)
        self.saved = (self.r.timer_manager, self.r._parse_timer_intent)
        self.r.timer_manager = self.tm

    def tearDown(self):
        self.tm.cancel_all()
        self.r.timer_manager, self.r._parse_timer_intent = self.saved

    def ask(self, text, action, name=None, **parsed):
        self.r._parse_timer_intent = lambda _: {"action": action, "name": name, **parsed}
        return self.r.route(text, "gio")["response_text"]

    def test_a_second_one_without_a_name_doesnt_replace_the_first(self):
        said = [self.ask("set a timer for 5 minutes", "set_timer", None, seconds=300),
                self.ask("set a 90 minute timer", "set_timer", "90 minute", seconds=5400),
                self.ask("set another timer for five minutes", "set_timer", "timer", seconds=300)]
        self.assertEqual(said, ["Timer set — I'll let you know in 5 minutes.",
                                "Timer set — I'll let you know in 1 hour and 30 minutes. The 5 minute timer is still running.",
                                "Timer set — I'll let you know in 5 minutes. The 5 minute timer and the "
                                "1 hour 30 minute timer are still running."])
        self.assertEqual(self.ask("set an alarm for 7", "set_alarm", "timer", alarm_time="07:00"), "Alarm set for 7:00 AM.")
        self.assertEqual(self.ask("set an alarm for 7:30", "set_alarm", "7:30 am", alarm_time="07:30"),
                         "Alarm set for 7:30 AM. The 7:00 AM alarm is still on.")
        self.assertEqual(self.ask("set an alarm for 7", "set_alarm", alarm_time="07:00"),
                         "Alarm set for 7:00 AM. The 7:30 AM alarm is still on.")
        self.assertEqual(self.ask("set a pasta timer for 10 minutes", "set_timer", "pasta", seconds=600),
                         "Pasta timer set for 10 minutes.")
        self.assertEqual(sorted(self.tm._timers), ["1 hour 30 minute", "5 minute", "7:00 AM", "7:30 AM", "pasta",
                                                   "second 5 minute"])
        self.assertRegex(self.tm.list_timers(), r", and your alarms are set for (7:00 AM and 7:30|7:30 AM and 7:00) AM\.$")

    def test_cancelling_one_by_its_length_or_time(self):
        for seconds in (300, 600, 300):
            self.ask("set a timer", "set_timer", seconds=seconds)
        for at in ("07:00", "19:30"):
            self.ask("set an alarm", "set_alarm", alarm_time=at)
        self.assertEqual(self.ask("cancel the timer", "cancel"),
                         "You have the 5 minute timer, the second 5 minute timer and the 10 minute timer. "
                         "Tell me which one to cancel.")
        for request, parsed, answer in (
                ("cancel the 10 minute timer", {"seconds": 600}, "10 minute timer cancelled."),
                ("cancel the second 5 minute timer", {"name": "second 5 minute", "seconds": 300}, "Second 5 minute timer cancelled."),
                ("cancel the five minute timer", {"name": "five minute", "seconds": 300}, "5 minute timer cancelled."),
                ("cancel my 7:30 alarm", {"alarm_time": "07:30"}, "7:30 PM alarm cancelled."),
                ("cancel my 8 o'clock alarm", {"name": "8 o'clock"}, "I don't see that one. Your alarm is set for 7:00 AM."),
                ("cancel the 7 am alarm", {"name": "7 am"}, "7:00 AM alarm cancelled.")):
            self.assertEqual(self.ask(request, "cancel", **parsed), answer, request)

    def test_changing_the_one_there_is(self):
        self.ask("set an alarm for 7", "set_alarm", alarm_time="07:00")
        self.assertEqual(self.ask("change my alarm to 7:30", "set_alarm", alarm_time="07:30"), "Alarm set for 7:30 AM.")
        self.ask("set a pasta timer for 10 minutes", "set_timer", "pasta", seconds=600)
        self.assertEqual(self.ask("make the timer 12 minutes", "set_timer", seconds=720), "Pasta timer set for 12 minutes.")
        self.ask("set a timer for 5 minutes", "set_timer", seconds=300)
        self.assertEqual(self.ask("change the timer to 6 minutes", "set_timer", seconds=360),
                         "Timer set — I'll let you know in 6 minutes. The 5 minute timer is still running.",
                         "which of the two isn't clear, so none is lost")
        self.assertEqual(len(self.tm._timers), 4)

    def test_what_an_older_version_saved_is_understood(self):
        json.dump({"alarm": {"end_time": time.time() + 3600, "type": "alarm"},
                   "timer": {"end_time": time.time() + 60, "type": "timer"}}, open(self.tm.TIMERS_FILE, "w"))  # noqa
        self.tm._restore()
        self.assertRegex(self.tm.list_timers(), r"^Your timer has .* left, and your alarm is set for \d+:\d\d [AP]M\.$")
        self.assertEqual(self.ask("cancel my alarm", "cancel"), "Alarm cancelled.")
        self.assertRegex(self.ask("set a timer for 5 minutes", "set_timer", seconds=300), r"\. Your timer is still running\.$")

    def test_cancel_the_timer_means_the_one_running(self):
        self.ask("set a pasta timer for 10 minutes", "set_timer", "pasta timer", seconds=600)
        self.ask("set an alarm for 7", "set_alarm", alarm_time="07:00")
        self.assertEqual(self.ask("cancel the timer", "cancel", "timer"), "Pasta timer cancelled.")
        self.assertEqual(self.ask("cancel my alarm", "cancel", "my alarm"), "7:00 AM alarm cancelled.")
        self.assertEqual(self.ask("cancel the timer", "cancel"), "There's no timer running.")

    def test_two_timers_need_a_name(self):
        for name in ("pasta", "eggs"):
            self.ask(f"set a {name} timer for 10 minutes", "set_timer", name, seconds=600)
        self.assertEqual(self.ask("cancel the timer", "cancel"),
                         "You have the pasta timer and the eggs timer. Tell me which one to cancel.")
        self.assertEqual(self.ask("cancel the eggs timer", "cancel", "eggs"), "Eggs timer cancelled.")
        self.assertRegex(self.ask("cancel the rice timer", "cancel", "rice"), r"^I don't see that one\. The pasta timer has ")

    def test_cancel_all_timers_keeps_the_alarm(self):
        self.ask("set an alarm for 7", "set_alarm", alarm_time="07:00")
        for name in ("pasta", "eggs"):
            self.ask(f"set a {name} timer for 10 minutes", "set_timer", name, seconds=600)
        self.assertEqual(self.ask("cancel all my timers", "cancel_all"), "Cancelled the pasta timer and the eggs timer.")
        self.assertEqual(list(self.tm._timers), ["7:00 AM"])
        self.assertEqual(self.ask("cancel all alarms", "cancel_all"), "Cancelled the 7:00 AM alarm.")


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

    def test_a_request_that_mentions_checking_still_sets_one(self):
        for text in ("set a timer for 10 minutes to check if the chicken is done",
                     "set a 5 minute timer so I can see if the bread is ready"):
            self.assertFalse(self.r._is_timer_status(text), text)

    def test_a_question_never_sets_or_cancels_one(self):
        self.tm.set_timer("pasta", 600)
        for text in ("did you cancel the pasta timer?", "did you set a timer for 10 minutes",
                     "is there an alarm set for 7", "why did the timer stop"):
            self.assertIn("pasta", self.r.route(text, "gio")["response_text"], text)
        self.assertEqual(len(self.tm._timers), 1)

    def test_spoken_list(self):
        self.tm.set_timer("", 125)
        self.assertRegex(self.tm.list_timers(), r"^The 2 minute 5 second timer has 2 minutes( and \d seconds?)? left\.$")
        self.tm.set_alarm("", time.time() + 3600)
        self.tm.set_alarm("medicine", time.time() + 7200)
        self.assertRegex(self.tm.list_timers(), r"^The 2 minute 5 second timer has .* left, the medicine alarm is set for "
                                                r"\d+:\d\d [AP]M, and your alarm is set for \d+:\d\d [AP]M\.$")

    def test_without_a_timer_ordinary_questions_are_left_alone(self):
        self.assertEqual(self.ask("how much time is left"), "I don't see a timer.")
        self.assertEqual(self.ask("is the timer still running"), "There's no timer running.")


if __name__ == "__main__":
    unittest.main()
