"""Passing a message on to someone in the household: "text Kenz I'm late"."""
import json
import time
import types
import unittest
from unittest import mock

from helpers import fake_message, install_stubs
from router_under_test import get_router

install_stubs()


class WhatCounts(unittest.TestCase):
    def test_messages(self):
        r = get_router()
        for text, want in {
            "Text Kenz I'm late": ("Kenz", "I'm late"),
            "text Kenz, I'm running late.": ("Kenz", "I'm running late."),
            "text kenz I’ll be home at 7": ("kenz", "I'll be home at 7"),
            "Hey Jarvis, tell Gio that dinner's at 8": ("Gio", "dinner's at 8"),
            "tell Gio that's fine": ("Gio", "that's fine"),
            "let Kenz know I'm on my way": ("Kenz", "I'm on my way"),
            "send a message to Mackenzie saying that I'm on my way": ("Mackenzie", "I'm on my way"),
            "send Kenz a quick text that I'm on my way": ("Kenz", "I'm on my way"),
            "I need you to tell Gio I'm stuck in traffic": ("Gio", "I'm stuck in traffic"),
            "can you tell Kenz dinner's ready?": ("Kenz", "dinner's ready"),
            "text Kenz are you home?": ("Kenz", "are you home?"),
            "ask Kenz to add milk to the shopping list": ("Kenz", "to add milk to the shopping list"),
            "tell my wife I'm late": ("my wife", "I'm late"),
            "Text Kenz.": ("Kenz", ""), "send Kenz a message": ("Kenz", ""), "tell Kenz": ("Kenz", ""),
        }.items():
            self.assertEqual(r._message_request(text), want, text)
            self.assertEqual(r.keyword_label(text), "message", text)

    def test_other_requests(self):
        r = get_router()
        for text in ("did you tell Kenz about dinner", "remind me to text Kenz", "let Kenz sleep", "don't tell Kenz",
                     "text Kenz's aunt I'm late", "I told Kenz I'm late", "add text Kenz to my to-do list",
                     "text Kenz that", "send it to Kenz", "text me that", "tell me about Kenz", "tell Andy the filter is new"):
            self.assertIsNone(r._message_request(text), text)
            self.assertNotEqual(r.keyword_label(text), "message", text)


class PassingItOn(unittest.TestCase):
    def setUp(self):
        self.r = get_router()
        self.sent, self.prompts, self.dispatched = [], [], []
        self.arrives, self.wording, self.later = True, None, False
        self.shopping = {"response_text": "🛒 *Shopping List*\n• Milk"}
        self.r._pending_own.clear()
        self.r._pending_owner.clear()

        def create(**k):
            self.prompts.append(k["messages"][0]["content"])
            if "pass a message on" in self.prompts[-1]:
                if isinstance(self.wording, Exception):
                    raise self.wording
                return fake_message(json.dumps({"message": self.wording, "later": self.later}))
            return fake_message(json.dumps({"agent": "jarvis", "intent": "x", "direct_response": "FROM CLAUDE"}))

        def dispatch(agent_id, intent, params, speaker, **k):
            self.dispatched.append(agent_id)
            return self.shopping
        for target, name, value in (
                (self.r.service, "text_person", lambda who, text: self.sent.append((who, text)) or self.arrives),
                (self.r, "client", types.SimpleNamespace(messages=types.SimpleNamespace(create=create))),
                (self.r, "dispatch", dispatch), (self.r, "_handle_timer", lambda text: "TIMER")):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def voice(self, text, **k):
        return self.r.route(text, None, **k)["response_text"]

    def telegram(self, text, speaker="gio", **k):
        return self.r.route(text, speaker, voice_mode=False, channel="telegram", chat_id=11, **k)["response_text"]

    def test_sent_as_it_was_said(self):
        self.assertEqual(self.voice("Text Kenz I'm late"), "Sent to Kenz: I'm late")
        self.assertEqual(self.sent, [("kenz", "💬 *Message from home:* I'm late")], "who is talking isn't known, or guessed")
        self.assertEqual(self.telegram("tell Kenz that dinner's at 8"), "Sent to Kenz: Dinner's at 8")
        self.assertEqual(self.sent[1], ("kenz", "💬 *Message from Gio:* Dinner's at 8"))
        self.assertEqual(self.prompts, [], "no Claude call")

    def test_worded_for_whoever_reads_it(self):
        self.wording = "Are you home?"
        self.assertEqual(self.voice("ask Kenz if she's home"), "Sent to Kenz: Are you home?")
        self.assertIn('They said: "ask Kenz if she\'s home"', self.prompts[0])
        self.wording = "I miss you"
        self.assertEqual(self.telegram("tell Kenz I miss her"), "Sent to Kenz: I miss you")
        self.wording = RuntimeError("API down")
        self.assertEqual(self.voice("tell Kenz to call me"), "Sent to Kenz: Call me", "without Claude, as it was said")

    def test_what_isnt_a_message_is_an_ordinary_request(self):
        self.assertEqual(self.voice("tell Kenz a joke"), "FROM CLAUDE")
        self.assertEqual(self.sent, [])
        self.assertIn("never say in it that you sent", self.prompts[-1])

    def test_nothing_goes_out_at_another_time(self):
        self.wording, self.later = "I'm leaving", True
        for text in ("text Kenz at 5 that I'm leaving", "let Kenz know when I land"):
            self.assertEqual(self.voice(text), "I can only text Kenz right away, not later, so I haven't sent anything.")
        self.assertEqual(self.sent, [])

    def test_the_message_is_asked_for_when_its_missing(self):
        self.assertEqual(self.voice("Text Kenz."), "What should I tell Kenz?")
        self.assertEqual(self.voice("That I'm on my way."), "Sent to Kenz: I'm on my way.")
        self.assertEqual(self.voice("that I'm on my way"), "FROM CLAUDE", "asked once, answered once")
        self.voice("text Kenz")
        self.assertEqual(self.voice("never mind"), "Okay, nothing sent.")
        self.voice("text Kenz")
        self.assertEqual(self.voice("set a timer for 5 minutes"), "TIMER")
        self.voice("text Kenz")
        with mock.patch.object(self.r.time, "time", lambda now=time.time(): now + 60):
            self.assertEqual(self.voice("I'm on my way"), "FROM CLAUDE", "a minute later it's about something else")
        self.assertEqual(len(self.sent), 1)

    def test_a_question_waits_in_its_own_chat(self):
        self.telegram("text Kenz")
        self.assertEqual(self.voice("I'm on my way"), "FROM CLAUDE")
        self.assertEqual(self.telegram("I'm on my way"), "Sent to Kenz: I'm on my way")

    def test_says_so_when_it_cant_be_sent(self):
        self.arrives = False
        self.assertEqual(self.voice("Text Kenz I'm late"), "Sorry, I couldn't send that to Kenz.")

    def test_my_wife(self):
        self.assertEqual(self.telegram("tell my wife I'm late"), "Sent to Kenz: I'm late")
        self.assertEqual(self.telegram("tell my husband I'm late", speaker="kenz"), "Sent to Gio: I'm late")
        self.assertEqual(self.voice("tell my wife I'm late"), "Say the name, and I'll send it.")
        self.assertEqual(len(self.sent), 2)

    def test_isnt_mistaken_for_the_answer_to_gio_or_kenz(self):
        self.r._ask_owner("what's on my list", "voice")
        self.assertEqual(self.voice("text Kenz I'm late"), "Sent to Kenz: I'm late")

    def test_only_a_confirmed_voice_when_voice_id_is_on(self):
        for status in ("unauthorized", "uncertain"):
            self.assertIn("gate", self.r.route("text Kenz I'm late", None, voice_status=status))
        self.assertEqual(self.sent, [])
        self.r.route("text Kenz I'm late", "gio", voice_status="confirmed")
        self.assertEqual(self.sent[0][1], "💬 *Message from Gio:* I'm late")

    def test_the_shopping_list_for_someone_else(self):
        self.assertEqual(self.voice("text Kenz the shopping list, please"), "I've sent Kenz the shopping list.")
        self.assertEqual(self.telegram("can you send our grocery list to Kenz?"), "I've sent Kenz our grocery list.")
        self.assertEqual(self.sent, [("kenz", f"💬 *Message from {who}:*\n🛒 *Shopping List*\n• Milk")
                                     for who in ("home", "Gio")])

    def test_a_list_that_cant_be_read_isnt_sent(self):
        self.shopping = {"response_text": "I couldn't reach Shawn Ping.", "status": "error"}
        self.assertEqual(self.telegram("text Kenz the shopping list"), "I couldn't reach Shawn Ping.")
        self.assertEqual(self.sent, [])

    def test_the_last_answer_for_someone_else(self):
        """On Telegram "send it to Kenz" came back to whoever asked."""
        for text in ("send it to Kenz", "Great, text Kenz that!", "can you send that to Kenz too please"):
            self.assertEqual(self.telegram(text, last_full="the list"), "Sent to Kenz.", text)
            self.assertEqual(self.sent.pop(), ("kenz", "💬 *Message from Gio:* the list"), text)
        self.assertEqual(self.telegram("send it to me", last_full="the list"), "the list")
        self.assertEqual(self.telegram("send it to Gio", last_full="the list"), "the list")
        self.assertEqual(self.telegram("text me that so I can forward it to Kenz", last_full="the list"), "the list")
        self.assertEqual(self.sent, [])

    def test_only_a_request_sends_anything(self):
        for text in ("did you send it to Kenz?", "don't send it to Kenz", "should I text Kenz that?", "remind me to send it to Kenz",
                     "I'll send it to Kenz", "did you text Kenz the shopping list?", "don't text Kenz the shopping list",
                     "remind me to text Kenz the shopping list"):
            for channel, who in (("telegram", "gio"), ("voice", None)):
                out = self.r.route(text, who, last_full="the list", channel=channel, voice_mode=channel == "voice")
                self.assertEqual((self.sent, out["force_text"]), ([], False), f"{channel}: {text}")
        for text in ("did you text me that?", "don't text me the shopping list"):
            self.assertFalse(self.r.route(text, "gio", last_full="the list")["force_text"], text)


class TheWayOut(unittest.TestCase):
    def test_through_the_central_service(self):
        from jarvis_core import service
        asked = []

        def post(url, json=None, headers=None, timeout=None):
            asked.append((url, json, headers))
            return types.SimpleNamespace(status_code=self.status)

        def down(*a, **k):
            raise service.requests.exceptions.ConnectionError("refused")
        errors = service.requests.exceptions
        with mock.patch.dict("os.environ", JARVIS_SECRET="s"), \
                mock.patch.object(service, "requests", types.SimpleNamespace(post=post, exceptions=errors)):
            self.status = 200
            self.assertTrue(service.text_person("kenz", "hi"))
            self.assertEqual(asked, [("http://127.0.0.1:5006/send-text", {"speaker": "kenz", "text": "hi"},
                                      {"X-Jarvis-Secret": "s"})])
            self.status = 502
            self.assertFalse(service.text_person("kenz", "hi"))
            service.requests.post = down
            self.assertFalse(service.text_person("kenz", "hi"))


if __name__ == "__main__":
    unittest.main()
