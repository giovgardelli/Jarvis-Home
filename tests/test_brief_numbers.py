"""The morning brief numbers this week's tasks, and "1 is done" ticks them off
on the list each came from (Will Due or Andy Mann)."""
import os
import unittest
from datetime import datetime, timedelta

from helpers import AGENTS, install_stubs, isolated_modules, load_file
from router_under_test import get_router

PARSES = {
    "1 is done": [1],
    "1 done": [1],
    "#1 done": [1],
    "mark 1 done": [1],
    "Mark #2 as done.": [2],
    "mark 2 and 3 done": [2, 3],
    "1, 3 and 4 are done": [1, 3, 4],
    "1 3": [1, 3],
    "3": [3],
    "number 2 is done": [2],
    "done 4": [4],
    "i did 2": [2],
    "tick off 1 please": [1],
    "Hey Jarvis, one is done": [1],
    "two and three are finished": [2, 3],
    # not brief numbers
    "set it to 70": None,
    "add 2 eggs to the list": None,
    "set a timer for 10 minutes": None,
    "is 1 done?x": None,
    "the one in the kitchen is done": None,
    "done": None,
}

TASKS = [
    {"n": 1, "task": "Call the electrician", "list": "will_due", "done": False},
    {"n": 2, "task": "Replace the HVAC filter", "list": "andy_mann", "done": False},
    {"n": 3, "task": "Book the vet", "list": "will_due", "done": False},
]


class Parsing(unittest.TestCase):
    def test_phrase_table(self):
        install_stubs()
        from jarvis_core.task_list import done_numbers
        failures = [f"{t!r}: got {done_numbers(t)}, want {want}"
                    for t, want in PARSES.items() if done_numbers(t) != want]
        self.assertEqual(failures, [], "\n" + "\n".join(failures))


class TickOff(unittest.TestCase):
    def setUp(self):
        self.r = get_router()
        self.saved = (self.r.dispatch, self.r._route_with_haiku)
        self.sent = []

        def dispatch(agent_id, intent, params, speaker, voice_mode=True, chat_id=0):
            self.sent.append((agent_id, params["original_message"], speaker))
            found = "vet" not in params["original_message"]
            return {"response_text": "Done!" if found else "I couldn't find that task.",
                    "status": "completed" if found else "not_found", "tasks": []}
        self.r.dispatch = dispatch
        self.r._route_with_haiku = lambda *a, **k: ("jarvis", "chat", "Hello.", "haiku")
        self.brief(TASKS)

    def tearDown(self):
        self.r.dispatch, self.r._route_with_haiku = self.saved
        self.r._pending_owner.clear()

    def brief(self, items, date=None):
        date = date or datetime.now(self.r.PT).date().isoformat()
        self.r.state.set_brief_items("gio", {"date": date, "items": [dict(i) for i in items]})

    def say(self, text, speaker="gio"):
        return self.r.route(text, speaker, channel="telegram", voice_mode=False)["response_text"]

    def test_each_number_goes_to_its_own_list(self):
        out = self.say("mark 1 and 2 done")
        self.assertEqual(self.sent, [("will_due", "Mark Call the electrician as done", "gio"),
                                     ("andy_mann", "Mark Replace the HVAC filter as done", "gio")])
        self.assertEqual(out, "✅ Done: #1 Call the electrician, #2 Replace the HVAC filter.")

    def test_done_twice_is_not_sent_twice(self):
        self.say("1 done")
        self.assertEqual(self.say("1 is done"), "#1 Call the electrician was already ticked off.")
        self.assertEqual(len(self.sent), 1)

    def test_a_task_the_list_cant_find_says_so(self):
        out = self.say("3 done")
        self.assertEqual(out, "I couldn't tick off #3 Book the vet: I couldn't find that task.")
        self.assertFalse(self.r.state.get_brief_items("gio")["items"][2]["done"])

    def test_numbers_outside_the_brief_or_old_briefs_are_ordinary_requests(self):
        self.assertEqual(self.say("7 done"), "Hello.")
        self.brief(TASKS, date="2020-01-01")
        self.assertEqual(self.say("1 done"), "Hello.")
        self.assertEqual(self.sent, [])

    def test_by_voice_a_bare_number_ticks_nothing(self):
        # overheard after a false wake: "three", "I did two", "Mark two"
        for text in ("3", "three", "1 3", "mark 2", "I did 2", "number 2"):
            out = self.r.route(text, "gio", channel="voice")["response_text"]
            self.assertEqual(out, "Hello.", text)
        self.assertEqual(self.sent, [])
        self.assertFalse(any(i["done"] for i in self.r.state.get_brief_items("gio")["items"]))

    def test_by_voice_saying_done_ticks_it_off(self):
        out = self.r.route("Two is done.", "gio", channel="voice")["response_text"]
        self.assertEqual(out, "✅ Done: #2 Replace the HVAC filter.")
        self.r.route("mark 1 and 3 as finished", "gio", channel="voice")
        self.assertEqual([s[1] for s in self.sent],
                         ["Mark Replace the HVAC filter as done",
                          "Mark these as done: Call the electrician; Book the vet"])

    def test_typed_a_bare_number_is_enough(self):
        self.assertEqual(self.say("2"), "✅ Done: #2 Replace the HVAC filter.")

    def test_unknown_voice_asks_whose_list_first(self):
        out = self.r.route("one is done", None, channel="voice", voice_mode=True)
        self.assertEqual(out["response_text"], self.r.OWNER_QUESTION)
        self.assertEqual(self.sent, [])
        self.r.route("Gio", None, channel="voice", voice_mode=True)
        self.assertEqual(self.sent, [("will_due", "Mark Call the electrician as done", "gio")])


class BriefLayout(unittest.TestCase):
    def setUp(self):
        get_router()   # first, so state uses the test database, never ~/jarvis_state.db
        for k in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "JARVIS_SECRET"):
            os.environ.setdefault(k, "test")
        path = os.path.join(AGENTS, "jarvis")
        with isolated_modules(path=path, drop=("agent",)):
            self.agent = load_file(os.path.join(path, "agent.py"), "jarvis_agent_brief_test")
        from jarvis_core import config
        self.now = config.today()

    def data(self, *tasks, **more):
        """tasks: (name, list, days from today)"""
        return {"flights": "", "missing": [], **more, "tasks": [
            {"task": name, "list": on, "due": (self.now + timedelta(days=days)).isoformat(), "home": on == "andy_mann"}
            for name, on, days in tasks]}

    WEEK = ("Call the electrician", "will_due", -3), ("Replace the HVAC filter", "andy_mann", 0), ("Book the vet", "will_due", 1)
    BRIEF = {"greeting": "Good morning, Gio!", "tasks": [3, 1], "flights": None, "closing": "Have a great day."}

    def test_claude_picks_by_number_and_code_writes_names_and_dates(self):
        prompt = self.agent.brief_prompt("Gio", self.data(*self.WEEK))
        since = (self.now - timedelta(days=3)).strftime("%a %b %-d")
        self.assertIn(f"1. Call the electrician (to-do, overdue since {since})\n"
                      "2. Replace the HVAC filter (home maintenance, today)\n3. Book the vet (to-do, tomorrow)\n", prompt)
        text, items = self.agent.render_brief(self.BRIEF, "Gio", self.data(*self.WEEK))
        self.assertEqual(text, "Good morning, Gio!\n\n📋 *This week*\n#1 Book the vet — tomorrow\n"
                               f"#2 Call the electrician — overdue since {since}\n"
                               f"{self.agent.task_list.HOW_TO_TICK_OFF}\n\nHave a great day.")
        self.assertEqual([(i["n"], i["task"], i["list"]) for i in items],
                         [(1, "Book the vet", "will_due"), (2, "Call the electrician", "will_due")])

    def test_numbers_that_dont_exist_are_left_out(self):
        _, items = self.agent.render_brief({**self.BRIEF, "tasks": [2, 9, 0, 2]}, "Gio", self.data(*self.WEEK))
        self.assertEqual([i["task"] for i in items], ["Replace the HVAC filter"])
        _, items = self.agent.render_brief({**self.BRIEF, "tasks": []}, "Gio", self.data(*self.WEEK))
        self.assertEqual(len(items), 3, "never \"nothing due\" when something is")

    def test_without_claude_the_brief_still_goes_out(self):
        text, items = self.agent.render_brief({}, "Gio", self.data(*self.WEEK, flights="Your flight is on Friday."))
        self.assertTrue(text.startswith("Good morning, Gio!\n\n📋 *This week*\n#1 Call the electrician"))
        self.assertTrue(text.endswith("\n\n✈️ Your flight is on Friday."))
        self.assertEqual(len(items), 3)

    def test_at_most_ten_and_nothing_due(self):
        many = self.data(*[(f"Task {n}", "will_due", n) for n in range(15)])
        _, items = self.agent.render_brief({**self.BRIEF, "tasks": list(range(1, 16))}, "Gio", many)
        self.assertEqual(len(items), self.agent.MAX_BRIEF_TASKS)
        text, items = self.agent.render_brief({**self.BRIEF, "tasks": [1], "flights": "No flights."}, "Gio", self.data())
        self.assertEqual((items, "Nothing due this week" in text, "✈️ No flights." in text), ([], True, True))


if __name__ == "__main__":
    unittest.main()
