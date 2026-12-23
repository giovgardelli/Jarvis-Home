"""The router, the morning brief and the real list services, wired together on
in-memory sheets: what one side sends has to be what the other side reads."""
import os
import types
import unittest
from datetime import timedelta
from unittest import mock

from helpers import AGENTS, FakeSheet, fake_message, isolated_modules, load_file
from router_under_test import get_router


def load_service(agent, tabs):
    """An agent's main.py with its real agent.py and sheets.py, on FakeSheets."""
    for k in ("ANTHROPIC_API_KEY", "JARVIS_SECRET", "TELEGRAM_BOT_TOKEN"):
        os.environ.setdefault(k, "test")
    path = os.path.join(AGENTS, agent)
    with isolated_modules(path=path, drop=("sheets", "agent", "main", "scheduler", "weather", "weather_triggers")):
        import sheets
        for name, value in tabs.items():
            setattr(sheets, name, value)
        import agent as brain
        main = load_file(os.path.join(path, "main.py"), f"{agent}_main_together_test")
    main.jsonify = lambda data: data
    main.brain = brain
    return main


class Together(unittest.TestCase):
    def setUp(self):
        self.r = get_router()
        from jarvis_core.config import today
        self.today = today()
        self.todo = FakeSheet(["ID", "Task", "Owner", "Priority", "Priority Score", "Added By", "Date Added", "Status"], [
            [1, "Call dentist", "Gio", "Urgent", 1, "Gio", self.day(-2), "Pending"],
            [2, "Book flights", "Kenz", "This week", 2, "Kenz", self.day(-4), "Pending"],
            [3, "Sort photos", "Shared", "No rush", 5, "Gio", self.day(-9), "Pending"]])
        library = FakeSheet(["Task", "System", "Frequency Value", "Frequency Unit", "Last Completed", "Next Due"], [
            ["Change filter", "HVAC", 3, "months", self.day(-90), self.day(1)],
            ["Test alarms", "Safety", 6, "months", self.day(-10), self.day(170)]])
        shopping = FakeSheet(["#", "Item", "Added By", "Date"], [[1, "Milk", "Gio", ""], [2, "Eggs", "Kenz", ""]])
        empty = FakeSheet(["Field"], [])
        self.library = library
        tabs = {"task_library": library, "property_profile": empty, "contractors": empty, "warranties": empty}
        self.services = {"5004": load_service("will_due", {"_tasks": lambda: self.todo}),
                         "5001": load_service("andy_mann", {"_tab": tabs.get}),
                         "5003": load_service("shawn_ping", {"_list": lambda: shopping})}
        patch = mock.patch.object(self.r.requests, "post", self.post)
        patch.start()
        self.addCleanup(patch.stop)

    def day(self, n):
        return (self.today + timedelta(days=n)).strftime("%m/%d/%Y")

    def post(self, url, json, headers, timeout):
        service = next((s for port, s in self.services.items() if port in url), None)
        if service is None:
            raise self.r.requests.exceptions.ConnectionError("not running")
        service.request = types.SimpleNamespace(headers=headers, get_json=lambda: json)
        answer = service.jarvis_handler()
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)

    def ask(self, text, who="gio", voice=False):
        return self.r.route(text, who, voice_mode=voice, channel="voice" if voice else "telegram")["response_text"]

    def test_an_overview(self):
        self.assertEqual(self.ask("what do I have this week"),
                         f"📋 *Overdue*\n• Call dentist — since {(self.today - timedelta(days=2)).strftime('%a %b %-d')}\n\n"
                         "*Next 7 days*\n• 🏠 Change filter — tomorrow")
        self.assertEqual(self.ask("what do I have this week", voice=True),
                         "You have 2 things due this week. Overdue: Call dentist. Tomorrow: Change filter.")
        self.assertRegex(self.ask("what do we have this week"), r"• Book flights — .*\(Kenz\)")
        self.assertIn("• Sort photos (shared)", self.ask("what are my priorities"))

    def test_the_brief_and_ticking_it_off(self):
        for k in ("TELEGRAM_BOT_TOKEN", "GIO_CHAT_ID", "KENZ_CHAT_ID"):
            os.environ.setdefault(k, "test")
        path = os.path.join(AGENTS, "jarvis")
        with isolated_modules(path=path, drop=("agent", "speaker")):
            brain = load_file(os.path.join(path, "agent.py"), "jarvis_agent_together_test")
        data = brain.get_morning_data()
        self.assertEqual([[t["task"] for t in data[who]["tasks"]] for who in ("gio", "kenz")],
                         [["Call dentist", "Change filter"], ["Change filter", "Book flights"]])
        self.assertEqual(data["gio"]["missing"], ["drew_parture"], "not running")
        text, items = brain.render_brief({}, "Gio", data["gio"])
        self.assertIn("#2 🏠 Change filter — tomorrow", text)
        self.r.state.set_brief_items("gio", {"date": self.today.isoformat(), "items": items})
        self.assertEqual(self.ask("1 and 2 are done"), "✅ Done: #1 Call dentist, #2 Change filter.")
        self.assertEqual((self.todo.rows[0][7], self.library.rows[0][4]),
                         ("Done", f"{self.today.month}/{self.today.day}/{self.today.year}"))

    def test_numbers_belong_to_the_brief(self):
        shawn = self.services["5003"]
        shawn.brain.client = types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **k: fake_message("Added jam.\nADD_ITEM|jam\nADD_ITEM|salt\nADD_ITEM|figs\nADD_ITEM|rice\nADD_ITEM|tea")))
        self.assertIn("• Milk\n• Eggs\n• jam\n", self.ask("add jam, salt, figs, rice and tea to the shopping list"))


if __name__ == "__main__":
    unittest.main()
