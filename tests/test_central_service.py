"""The central service (agents/jarvis): the 7am brief when something is down,
Telegram replies, and what the voice loop is told."""
import json
import os
import sys
import types
import unittest
from unittest import mock

from helpers import AGENTS, fake_message, isolated_modules, load_file
from router_under_test import get_router

PATH = os.path.join(AGENTS, "jarvis")
BRIEF = {"greeting": "Good morning!", "closing": "Have a good one.", "tasks": [1], "flights": "No flights."}
TASKS = {"response_text": "• Call dentist", "status": "list",
         "tasks": [{"id": 4, "task": "Call dentist", "owner": "Shared", "due": "2026-12-01"}]}


def overloaded(*a, **k):
    raise RuntimeError("overloaded")


class CentralService(unittest.TestCase):
    def setUp(self):
        get_router()   # first, so state uses the test database, never ~/jarvis_state.db
        env = mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "1:x", "ANTHROPIC_API_KEY": "k", "JARVIS_SECRET": "s3cret",
            "GIO_CHAT_ID": "11", "KENZ_CHAT_ID": "22"})
        env.start()
        self.addCleanup(env.stop)
        ctx = isolated_modules(path=PATH, drop=("agent", "speaker", "model_watch"))
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.m = load_file(os.path.join(PATH, "main.py"), "jarvis_main_test")
        import agent
        self.agent = agent

        self.sent = []
        self.m.send_message = lambda chat, text: bool(chat) and (self.sent.append((chat, text)) or True)
        self.m.requests = mock.Mock()
        self.replies = {"will_due": TASKS}          # agent id -> what it answers
        agent.registry_agent = lambda a: {"id": a, "display_name": a.replace("_", " ").title()}
        agent.router = types.SimpleNamespace(route=lambda text, speaker, **k: {"response_text": "Sure."},
                                             dispatch=lambda agent_id, *a, **k: self.replies.get(
                                                 agent_id, {"response_text": "none", "status": "chat"}))
        self.claude = lambda prompt: json.dumps(BRIEF) if "as JSON" in prompt else "Call the dentist today."
        client = types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **k: fake_message(self.claude(k["messages"][0]["content"]))))
        patch = mock.patch.object(sys.modules["anthropic"], "Anthropic", lambda **k: client)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, endpoint, body, secret="s3cret"):
        """The JSON an endpoint answers with, and its status code."""
        self.m.request = types.SimpleNamespace(headers={"X-Jarvis-Secret": secret}, get_json=lambda: body)
        self.m.jsonify = lambda x: x
        out = endpoint()
        return out if isinstance(out, tuple) else (out, 200)

    # ── the brief ──
    def test_each_person_gets_a_brief_and_the_speaker_a_short_one(self):
        self.m.run_morning_briefing()
        self.assertEqual([chat for chat, _ in self.sent], ["11", "22"])
        self.assertIn("#1 Call dentist — overdue since ", self.sent[0][1])
        out, _ = self.call(self.m.get_brief_text, {"speaker": "gio"})
        self.assertIn("#1 Call dentist", out["brief_text"])
        self.assertEqual(out["brief_audio_text"], "Call the dentist today.")
        self.assertEqual(out["date"], self.m.pt_today().isoformat())

    def test_one_failed_brief_doesnt_cost_the_other(self):
        name = self.m.household.display_name
        with mock.patch.object(self.m.household, "display_name", lambda who: name(who) if who == "kenz" else overloaded()):
            self.m.run_morning_briefing()
        self.assertTrue(self.sent[0][1].startswith("⚠️ I couldn't put your morning brief together today."))
        self.assertIn("#1 Call dentist", self.sent[1][1])

    def test_without_claude_the_plain_brief_goes_out(self):
        for claude in (overloaded, lambda prompt: '{"greeting": "Good mor'):      # down; cut off
            self.sent.clear()
            self.claude = claude
            self.m.run_morning_briefing()
            self.assertTrue(self.sent[0][1].startswith("Good morning, Gio!\n\n📋 *This week*\n#1 Call dentist"))
            self.assertEqual(self.m.state.get_brief_items("gio")["items"][0]["task"], "Call dentist", "\"1 done\" works")

    def test_without_a_spoken_version_the_written_one_is_kept(self):
        self.claude = lambda prompt: json.dumps(BRIEF) if "as JSON" in prompt else overloaded()
        self.m.run_morning_briefing()
        self.assertEqual(len(self.sent), 2)
        out, _ = self.call(self.m.get_brief_text, {"speaker": "gio"})
        self.assertEqual(out["brief_audio_text"], out["brief_text"])

    def test_an_agent_that_is_down_is_not_nothing_due(self):
        seen = []
        self.claude = lambda prompt: seen.append(prompt) or json.dumps(BRIEF)
        self.replies = {"will_due": {"response_text": "I couldn't reach Will Due.", "status": "error"}}
        self.m.run_morning_briefing()
        self.assertEqual(self.sent[0][1], "Good morning!\n\n⚠️ I couldn't reach Will Due this morning, so this may be "
                                          "incomplete.\n\n✈️ No flights.\n\nHave a good one.")
        self.assertIn("Tasks due this week:\n(couldn't be checked this morning)", seen[0])
        self.assertEqual(self.m.state.get_task_sources("gio"), {"will_due": "", "andy_mann": ""},
                         "the error isn't kept as if it were the list")

    def test_a_missing_part_is_named_under_the_rest(self):
        for agent_id in ("andy_mann", "drew_parture"):
            self.replies[agent_id] = {"response_text": "I couldn't reach it.", "status": "error"}
        text, items = self.agent.render_brief(BRIEF, "Gio", self.agent.get_morning_data()["gio"])
        self.assertEqual(len(items), 1)
        self.assertIn("tick them off._\n\n⚠️ I couldn't reach Andy Mann or Drew Parture this morning", text)
        self.assertNotIn("No flights", text, "nobody checked")

    def test_an_agent_that_isnt_installed_isnt_missing(self):
        self.agent.registry_agent = lambda a: {"id": a} if a == "will_due" else None
        data = self.agent.get_morning_data()
        self.assertEqual((data["gio"]["missing"], data["kenz"]["missing"]), ([], []))
        self.assertIn("Flights:\nNone.", self.agent.brief_prompt("Gio", data["gio"]))

    # ── the voice loop's requests ──
    def test_send_text_reports_what_happened(self):
        body = {"speaker": "kenz", "text": "eggs, milk"}
        self.assertEqual(self.call(self.m.send_text, body), ({"status": "sent"}, 200))
        self.assertEqual(self.sent, [("22", "eggs, milk")])
        self.m.send_message = lambda chat, text: False
        self.assertEqual(self.call(self.m.send_text, body), ({"status": "failed"}, 502))
        self.assertEqual(self.call(self.m.send_text, body, secret="wrong")[1], 401)

    def test_two_quick_messages_both_stay_in_the_history(self):
        def meanwhile(text, speaker, **k):
            self.m.state.set_history(33, [{"role": "user", "content": "add milk"},
                                          {"role": "assistant", "content": "Added milk."}])
            return {"response_text": "Added eggs."}
        self.agent.router.route = meanwhile
        self.m.process_message(33, "and eggs", "gio")
        self.assertEqual([h["content"] for h in self.m.state.get_history(33)],
                         ["add milk", "Added milk.", "and eggs", "Added eggs."])

    def test_a_voice_note_is_answered_with_a_hint_to_type(self):
        self.m.handle_telegram_update({"message": {"chat": {"id": 11}, "voice": {"file_id": "x"}}})
        self.assertIn("I can only read typed messages here", self.sent[0][1])
        self.m.handle_telegram_update({"message": {"chat": {"id": 99}, "voice": {"file_id": "x"}}})
        self.assertEqual(len(self.sent), 1, "strangers get no reply")

    # ── Google sign-in check ──
    def google_answers(self, status, error=""):
        self.sent.clear()
        response = types.SimpleNamespace(status_code=status, json=lambda: {"error": error}, text="")
        self.m.requests.post = lambda *a, **k: response if status else overloaded()
        with mock.patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "a", "GOOGLE_CLIENT_SECRET": "b",
                                          "GOOGLE_REFRESH_TOKEN": "c"}), mock.patch("time.sleep"):
            self.m.check_google_auth()
        return [text for _, text in self.sent]

    def test_google_alerts_only_when_there_is_something_to_fix(self):
        for status in (200, 503, 429, None):     # fine, outage, too busy, no network
            self.assertEqual(self.google_answers(status), [], status)
        self.assertIn("sign in again, on the Pi", self.google_answers(400, "invalid_grant")[0])


if __name__ == "__main__":
    unittest.main()
