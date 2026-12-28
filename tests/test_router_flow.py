"""route() end to end with a fake Haiku, fake agents and fake web search."""
import json
import time
import types
import unittest
from datetime import timedelta
from unittest import mock

from helpers import fake_message, install_stubs
from router_under_test import get_router

install_stubs()
from jarvis_core.config import today  # noqa: E402

LONG = " ".join(["word"] * 60)


def day(n):
    """The date n days from now, as agents send it."""
    return (today() + timedelta(days=n)).isoformat()


def tasks(*items):
    """An agent's answer to an overview question."""
    return {"response_text": "the same in writing", "status": "list", "tasks": list(items)}


class FakeClaude:
    """Answers routing / shortening prompts; records which were made."""

    def __init__(self, route=None, fail=False):
        self.route = route or {"agent": "will_due", "intent": "x", "params": {}, "direct_response": None}
        self.fail = fail
        self.timer = None
        self.calls = []
        self.requests = []

    def create(self, **kwargs):
        if self.fail:
            raise RuntimeError("API down")
        self.requests.append(kwargs)
        prompt = kwargs["messages"][0]["content"]
        if "Rewrite the following" in prompt:
            self.calls.append("shorten")
            return fake_message("SHORTENED")
        if "timer/alarm request" in prompt:
            self.calls.append("timer")
            return fake_message(json.dumps(self.timer or {"action": "list", "name": None, "seconds": None, "alarm_time": None}))
        self.calls.append("route")
        return fake_message(json.dumps(self.route))


class RouteFlowBase(unittest.TestCase):
    """Fake Haiku, fake agents (self.agent_replies), fake web search."""

    def setUp(self):
        self.r = get_router()
        self._saved = (self.r.client, self.r.dispatch, self.r._web_search)
        self.dispatched = []
        self.dispatch_speakers = []
        self.dispatch_intents = []
        self.r._pending_owner.clear()
        self.agent_replies = {}

        def dispatch(agent_id, intent, params, speaker, voice_mode=True, chat_id=0):
            self.dispatched.append(agent_id)
            self.dispatch_speakers.append(speaker)
            self.dispatch_intents.append(params.get("original_message"))
            self.dispatch_kwargs = {"voice_mode": voice_mode, "chat_id": chat_id}
            time.sleep(0.2)
            return self.agent_replies.get(agent_id, {"response_text": f"{agent_id} says " + LONG, "voice_text": None})
        self.r.dispatch = dispatch
        self.r._web_search = lambda q, s, *a: f"WEB:{q}"

    def tearDown(self):
        self.r.client, self.r.dispatch, self.r._web_search = self._saved

    def use(self, fake):
        self.r.client = types.SimpleNamespace(messages=fake)
        return fake


class RouteFlow(RouteFlowBase):
    def test_small_talk_gets_haikus_reply(self):
        self.use(FakeClaude(route={"agent": "jarvis", "intent": "greet", "params": {}, "direct_response": "Good evening, Gio."}))
        self.assertEqual(self.r.route("hey how are you doing", "gio")["response_text"], "Good evening, Gio.")

    def test_its_own_answers_never_say_it_was_done(self):
        def answer(text, direct):
            self.use(FakeClaude(route={"agent": "jarvis", "intent": "x", "direct_response": direct}))
            return self.r.route(text, "gio")["response_text"]
        nothing = self.r.commands.NOTHING_CHANGED_TEXT
        for text, direct in (("remove the bread too", "I've taken the bread off as well."),
                             ("and also add jam", "Right away, sir."), ("get rid of both", "Both are off the list.")):
            self.assertEqual(answer(text, direct), nothing, direct)
        self.assertEqual(answer("those as well", None), self.r.llm.NO_ANSWER_TEXT, "nor \"Understood.\"")
        for text, direct in (("I'm home", "Great, welcome back."), ("add a second oven", "I can't do that, I'm afraid."),
                             ("did you remove the bread?", "The bread is off the list.")):
            self.assertEqual(answer(text, direct), direct)

    def test_an_agent_that_says_nothing_didnt_say_it_worked(self):
        self.r.dispatch = self._saved[1]
        reply = types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"response_text": "", "status": "completed"})
        with mock.patch.object(self.r.requests, "post", lambda *a, **k: reply):
            self.assertEqual(self.r.dispatch("will_due", "x", {}, "gio")["response_text"],
                             "Will Due gave no answer, so I can't tell whether that worked.")

    def test_overheard_speech_gets_no_reply(self):
        # a false wake catches a piece of the room's conversation: no reply
        fake = self.use(FakeClaude(route={"agent": "ignore", "intent": "overheard", "direct_response": None}))
        out = self.r.route("So then she said the blue one was cheaper", "gio")
        self.assertEqual((out["response_text"], out.get("ignored")), ("", True))
        self.assertEqual(self.dispatched, [], "no agent is asked")
        prompt = fake.requests[0]["messages"][0]["content"]
        self.assertIn("Route to 'ignore'", prompt)
        self.assertIn("When unsure, don't ignore", prompt)

    def test_haiku_can_pick_web_search(self):
        self.use(FakeClaude(route={"agent": "gemini_search", "intent": "q", "params": {}, "direct_response": None}))
        self.assertEqual(self.r.route("what is the capital of France", "gio")["response_text"],
                         "WEB:what is the capital of France")

    def test_agent_request_with_history(self):
        fake = self.use(FakeClaude())
        self.agent_replies["will_due"] = {"response_text": "Added it.", "voice_text": None}
        out = self.r.route("remind me to call the dentist", "gio", history=[{"role": "user", "content": "hi"}])
        self.assertEqual(out["response_text"], "Added it.")
        self.assertEqual(self.dispatched, ["will_due"])
        self.assertEqual(fake.calls, ["route"])

    def test_haiku_outage_is_not_a_fake_success(self):
        self.use(FakeClaude(fail=True))
        out = self.r.route("remind me to call the dentist", "gio")
        self.assertNotEqual(out["response_text"], "Understood.")
        self.assertIn("didn't manage", out["response_text"])
        self.assertEqual(self.dispatched, [])

    def test_agent_voice_text_skips_shortening(self):
        fake = self.use(FakeClaude())
        self.agent_replies["will_due"] = {"response_text": "Full list " + LONG, "voice_text": "Your top task is the dentist."}
        out = self.r.route("remind me to call the dentist", "gio")
        self.assertEqual(out["response_text"], "Your top task is the dentist.")
        self.assertTrue(out["full_response"].startswith("Full list"))
        self.assertEqual(fake.calls, ["route"])

    def test_long_reply_without_voice_text_is_shortened(self):
        fake = self.use(FakeClaude())
        out = self.r.route("remind me to call the dentist", "gio")
        self.assertEqual(out["response_text"], "SHORTENED")
        self.assertEqual(fake.calls, ["route", "shorten"])

    def test_an_overview_asks_in_parallel_and_needs_no_ai(self):
        fake = self.use(FakeClaude())
        self.agent_replies.update(will_due=tasks({"task": "Call dentist", "owner": "Gio", "due": day(-2)},
                                                 {"task": "Sort photos", "owner": "Gio", "due": None}),
                                  andy_mann=tasks({"task": "Change filter", "home": True, "due": day(1)}))
        start = time.time()
        out = self.r.route("what are my priorities", "gio")
        self.assertLess(time.time() - start, 0.35, "agents should be asked in parallel")
        self.assertEqual(sorted(self.dispatched), ["andy_mann", "will_due"])
        self.assertEqual(out["response_text"], "You have 3 things on the list. Overdue: Call dentist. "
                                               "Tomorrow: Change filter. No rush: Sort photos.")
        self.assertIn("*Next 7 days*\n• 🏠 Change filter — tomorrow\n", out["full_response"], "what \"text me that\" sends")
        self.assertEqual(fake.calls, [])

    def test_text_me_and_hear_more(self):
        self.use(FakeClaude())
        out = self.r.route("text me that", "gio", last_full="the full list")
        self.assertEqual((out["response_text"], out["force_text"]), ("the full list", True))
        out = self.r.route("tell me more", "gio", last_full="short")
        self.assertEqual(out["response_text"], "short")

    def test_shopping_fast_path_skips_haiku(self):
        fake = self.use(FakeClaude())
        self.agent_replies["shawn_ping"] = {"response_text": "Added eggs.", "voice_text": None}
        self.assertEqual(self.r.route("add eggs to the list", "gio")["response_text"], "Added eggs.")
        self.assertEqual(fake.calls, [])


class StructuredOutputs(unittest.TestCase):
    def setUp(self):
        self.r = get_router()
        self._saved = (self.r.client, self.r.timer_manager)

    def tearDown(self):
        self.r.client, self.r.timer_manager = self._saved

    def test_routing_schema_allows_only_registry_agents(self):
        from jarvis_core.registry import agent_ids
        fake = FakeClaude(route={"agent": "jarvis", "intent": "greet", "direct_response": "Hello."})
        self.r.client = types.SimpleNamespace(messages=fake)
        self.r.route("hello there jarvis", "gio")
        fmt = fake.requests[0]["extra_body"]["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        # by voice, overheard speech can also be ignored; a Telegram message never is
        self.assertEqual(fmt["schema"]["properties"]["agent"]["enum"],
                         agent_ids() + ["gemini_search", "jarvis", "ignore"])
        self.r.route("hello there jarvis", "gio", voice_mode=False, channel="telegram")
        fmt = fake.requests[1]["extra_body"]["output_config"]["format"]
        self.assertEqual(fmt["schema"]["properties"]["agent"]["enum"], agent_ids() + ["gemini_search", "jarvis"])
        self.assertNotIn("shared room", fake.requests[1]["messages"][0]["content"])

    def test_alarm_time_resolves_to_next_occurrence(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        pt = ZoneInfo("America/Los_Angeles")
        set_calls = []
        self.r.timer_manager = types.SimpleNamespace(set_alarm=lambda name, ts, change: set_calls.append((name, ts)) or "ok")
        fake = FakeClaude()
        fake.timer = {"action": "set_alarm", "name": None, "seconds": None, "alarm_time": "07:30"}
        self.r.client = types.SimpleNamespace(messages=fake)
        self.r.route("set an alarm for 7:30", "gio")
        name, ts = set_calls[0]
        target = datetime.fromtimestamp(ts, pt)
        now = datetime.now(pt)
        self.assertEqual((name, target.hour, target.minute), ("", 7, 30))
        self.assertGreater(target, now)
        self.assertLess((target - now).total_seconds(), 24 * 3600 + 1)
        self.assertIn("output_config", fake.requests[0]["extra_body"])


class TelegramAndTaskHints(RouteFlowBase):
    """Features from the old Telegram router, now shared."""

    def test_telegram_gets_full_text_and_no_timers(self):
        fake = self.use(FakeClaude())
        out = self.r.route("remind me to call the dentist", "gio", voice_mode=False, channel="telegram", chat_id=42)
        self.assertTrue(out["response_text"].startswith("will_due says"), "Telegram gets the full reply")
        self.assertEqual(fake.calls, ["route"], "no shortening on Telegram")
        self.assertEqual(self.dispatch_kwargs, {"voice_mode": False, "chat_id": 42})
        out = self.r.route("set a timer for 10 minutes", "gio", voice_mode=False, channel="telegram")
        self.assertIn("speaker", out["response_text"])

    def test_completed_task_hint_and_retry_on_the_other_list(self):
        fake = self.use(FakeClaude(route={"agent": "will_due", "intent": "mark gutter done", "direct_response": None}))
        self.agent_replies["will_due"] = {"response_text": "I don't see that one.", "status": "not_found", "voice_text": None}
        self.agent_replies["andy_mann"] = {"response_text": "Marked gutter cleaning done.", "status": "completed",
                                           "voice_text": "Done, gutters are marked as cleaned."}
        sources = {"will_due": "Call dentist", "andy_mann": "Clean the gutters before winter"}
        out = self.r.route("I cleaned the gutters", "gio", task_sources=sources)
        self.assertEqual(self.dispatched, ["will_due", "andy_mann"])
        self.assertEqual(out["response_text"], "Done, gutters are marked as cleaned.")
        self.assertIn("STRONG HINT", fake.requests[0]["messages"][0]["content"])
        self.assertIn("andy_mann", fake.requests[0]["messages"][0]["content"])

    def test_the_combined_list_names_the_other_persons_tasks(self):
        self.use(FakeClaude())
        self.agent_replies.update(
            will_due=tasks({"task": "Call dentist", "owner": "Gio", "due": day(0)},
                           {"task": "Book flights", "owner": "Kenz", "due": None}, {"task": "Plan trip", "owner": "Shared"}),
            andy_mann=tasks({"task": "Water plants", "owner": "Home", "home": True, "due": day(0)}))
        out = self.r.route("what are our priorities", "gio", voice_mode=False, channel="telegram")
        self.assertEqual(out["response_text"], "📋 *Today*\n• Call dentist\n• 🏠 Water plants\n\n"
                                               "*No date*\n• Book flights (Kenz)\n• Plan trip (shared)")

    def test_an_empty_list_is_only_empty_for_the_time_asked_about(self):
        self.use(FakeClaude())
        self.agent_replies.update(will_due=tasks(), andy_mann=tasks())
        for question, answer in (("what do I have today", "Nothing due today! 🎉"),
                                 ("what do I have this week", "Nothing due this week! 🎉"),
                                 ("what are my priorities", "Nothing on the list — you're all caught up! 🎉")):
            out = self.r.route(question, "gio", voice_mode=False, channel="telegram")
            self.assertEqual(out["response_text"], answer)

    def test_an_agent_that_fails_is_mentioned(self):
        """A list without its part would look complete."""
        fake = self.use(FakeClaude())
        self.agent_replies.update(will_due=tasks(*[{"task": f"Task {n}", "due": day(n)} for n in range(2, 7)]),
                                  andy_mann={"response_text": "I couldn't reach Andy Mann.", "status": "error"})
        out = self.r.route("what are my priorities", "gio")
        self.assertTrue(out["response_text"].startswith("I couldn't get an answer from Andy Mann, so this may be "
                                                        "incomplete. You have 5 things on the list."))
        self.assertTrue(out["response_text"].endswith("There are a few more — want to hear them?"), "still a question")
        self.assertIn("Andy Mann", out["full_response"])
        out = self.r.route("what are my priorities", "gio", voice_mode=False, channel="telegram")
        self.assertTrue(out["response_text"].startswith("📋 *Next 7 days*\n• Task 2"))
        self.assertTrue(out["response_text"].endswith("so this may be incomplete."))
        self.agent_replies["will_due"] = {"response_text": "I couldn't reach Will Due.", "status": "error"}
        out = self.r.route("what are my priorities", "gio")
        self.assertEqual(out["response_text"],
                         "I couldn't get an answer from Will Due or Andy Mann. Please try again in a moment.")
        self.assertEqual(fake.calls, [])


class LastAnswer(RouteFlowBase):
    """ "Yes", "tell me more" and "text me that" after an answer that was only
    partly read out."""

    FULL = "• task 1\n• task 2\n• task 3\n• task 4\n• task 5"
    SPOKEN = "Task one, two and three. There are a few more — want to hear them?"

    def after(self, spoken):
        return [{"role": "user", "content": "what are my tasks"}, {"role": "assistant", "content": spoken}]

    def test_yes_continues_with_what_was_not_said(self):
        fake = self.use(FakeClaude())
        for reply in ("yes", "Yes, please.", "hear more"):
            out = self.r.route(reply, "gio", history=self.after(self.SPOKEN), last_full=self.FULL)
            self.assertEqual(out["response_text"], "SHORTENED", reply)
            self.assertEqual(out["full_response"], self.FULL, '"text me that" still sends the list')
            prompt = fake.requests[-1]["messages"][0]["content"]
            self.assertIn("already heard", prompt)
            self.assertIn(self.SPOKEN, prompt)

    def test_yes_to_the_offer_to_text(self):
        self.use(FakeClaude())
        out = self.r.route("yes", "gio", history=self.after("Six items. Want me to text it to you?"), last_full=self.FULL)
        self.assertEqual((out["response_text"], out["force_text"]), (self.FULL, True))

    def test_yes_to_nothing_goes_to_claude(self):
        fake = self.use(FakeClaude(route={"agent": "jarvis", "intent": "ok", "direct_response": "Very good."}))
        out = self.r.route("yes", "gio", history=self.after("Added milk."), last_full="Added milk.")
        self.assertEqual((out["response_text"], fake.calls), ("Very good.", ["route"]))

    def test_tell_me_more_after_a_complete_answer_is_a_new_question(self):
        fake = self.use(FakeClaude(route={"agent": "gemini_search", "intent": "More about the Lakers' win",
                                          "direct_response": None}))
        out = self.r.route("tell me more", "gio", history=self.after("The Lakers won."), last_full="The Lakers won.")
        self.assertEqual(fake.calls, ["route"])
        self.assertIn("More about the Lakers' win", out["response_text"], "not the same sentence again")

    def test_follow_up_web_questions_carry_their_meaning(self):
        self.use(FakeClaude(route={"agent": "gemini_search", "intent": "Tomorrow's weather in Seattle",
                                   "direct_response": None}))
        out = self.r.route("what about tomorrow", "gio", history=self.after("It's sunny in Seattle."))
        self.assertEqual(out["response_text"], "WEB:what about tomorrow\n(They mean: Tomorrow's weather in Seattle)")

    def test_a_direct_answer_can_be_texted(self):
        self.use(FakeClaude(route={"agent": "jarvis", "intent": "x", "direct_response": "Kenz's aunt comes Friday."}))
        self.assertEqual(self.r.route("when is Kenz's aunt coming", "gio")["full_response"], "Kenz's aunt comes Friday.")

    def test_text_me_a_named_list_looks_it_up(self):
        self.use(FakeClaude())
        self.agent_replies["shawn_ping"] = {"response_text": "🛒 Milk, eggs", "voice_text": None}
        out = self.r.route("text me the shopping list", "gio", last_full="It will be sunny.")
        self.assertEqual((out["response_text"], out["force_text"]), ("🛒 Milk, eggs", True))
        self.assertEqual(self.dispatch_kwargs["voice_mode"], False, "the written version")

    def test_text_me_a_named_list_when_the_speaker_is_unknown(self):
        self.use(FakeClaude())
        self.agent_replies.update(will_due=tasks({"task": "Book flights", "owner": "Kenz", "due": day(0)}), andy_mann=tasks())
        out = self.r.route("text me my to do list", None)
        self.assertEqual((out["response_text"], out["force_text"]), ("Is that for Gio or Kenz?", False))
        out = self.r.route("Kenz", None)
        self.assertEqual((out["response_text"], out["force_text"], out["speaker"]),
                         ("📋 *Today*\n• Book flights", True, "kenz"))

    def test_send_it_to_someone(self):
        self.use(FakeClaude())
        for text in ("send it to Kenz", "text Kenz that"):
            out = self.r.route(text, "gio", last_full="the list")
            self.assertEqual((out["speaker"], out["force_text"]), ("kenz", True), text)
        self.assertIsNone(self.r.route("text me that", "gio", last_full="the list")["speaker"])


class SeparateChats(RouteFlowBase):
    def test_a_question_is_answered_in_the_chat_it_was_asked_in(self):
        self.r._pending_agent.clear()
        self.use(FakeClaude(route={"agent": "jarvis", "intent": "x", "direct_response": "Hello."}))
        self.agent_replies["ray_mote"] = {"response_text": "Upstairs or downstairs?", "voice_text": None,
                                          "status": "question", "answers": ["upstairs", "downstairs"]}
        gio = dict(speaker="gio", voice_mode=False, channel="telegram", chat_id=1)
        kenz = dict(speaker="kenz", voice_mode=False, channel="telegram", chat_id=2)
        self.r.route("turn on the heat", **gio)
        self.r.route("the vacuum is upstairs", **kenz)
        self.assertEqual(self.dispatched, ["ray_mote"], "Kenz's message doesn't answer Gio's question")
        self.agent_replies.clear()
        self.r.route("upstairs", **gio)
        self.assertEqual(self.dispatched, ["ray_mote", "ray_mote"])


class TheTime(RouteFlowBase):
    def test_needs_no_claude_and_works_on_telegram(self):
        self.use(FakeClaude(fail=True))
        for channel in ("voice", "telegram"):
            out = self.r.route("what time is it?", "gio", voice_mode=channel == "voice", channel=channel)
            self.assertRegex(out["response_text"], r"^It's \d+:\d\d [AP]M\.$")


class OwnerQuestions(RouteFlowBase):
    """Voice ID off (speaker=None): only the to-do list needs to know who's asking."""

    TODO = {"agent": "will_due", "intent": "add task", "direct_response": None}

    def test_name_in_request_is_used(self):
        self.use(FakeClaude(route=self.TODO))
        self.r.route("add call the plumber to Kenz's to do list", None)
        self.assertEqual((self.dispatched, self.dispatch_speakers), (["will_due"], ["kenz"]))

    def test_shared_words_need_no_question(self):
        self.use(FakeClaude(route=self.TODO))
        self.r.route("add plan the trip to our to do list", None)
        self.assertEqual(self.dispatched, ["will_due"])

    def test_asks_then_runs_original_for_the_answer(self):
        self.use(FakeClaude(route=self.TODO))
        out = self.r.route("add call the plumber to my to do list", None)
        self.assertEqual(out["response_text"], "Is that for Gio or Kenz?")
        self.assertEqual(self.dispatched, [], "nothing runs before the answer")
        self.r.route("it's for Kenz", None)
        self.assertEqual(self.dispatch_speakers, ["kenz"])
        self.assertEqual(self.dispatch_intents, ["add call the plumber to my to do list"])

    def test_answer_both_makes_it_shared(self):
        self.use(FakeClaude(route=self.TODO))
        self.r.route("add call the plumber to the to do list", None)
        self.r.route("both of us", None)
        self.assertEqual(self.dispatched, ["will_due"])
        self.assertIn("shared", self.dispatch_intents[0])

    def test_priorities_ask_too(self):
        self.use(FakeClaude())
        self.assertEqual(self.r.route("what are my priorities", None)["response_text"], "Is that for Gio or Kenz?")
        self.r.route("Gio", None)
        self.assertEqual(sorted(self.dispatched), ["andy_mann", "will_due"])
        self.assertEqual(self.dispatch_speakers, ["gio", "gio"])

    def test_a_new_long_request_is_not_an_answer(self):
        self.use(FakeClaude(route=self.TODO))
        self.r.route("add call the plumber to my to do list", None)
        self.agent_replies["shawn_ping"] = {"response_text": "Added milk.", "voice_text": None}
        self.r.route("add milk to the list for Kenz please right now", None)
        self.assertEqual(self.dispatched, ["shawn_ping"], "the old to-do request must not re-run")

    def test_other_agents_never_ask(self):
        self.use(FakeClaude(route={"agent": "andy_mann", "intent": "x", "direct_response": None}))
        self.r.route("when is the furnace filter due", None)
        self.assertEqual((self.dispatched, self.dispatch_speakers), (["andy_mann"], ["gio"]))

    def test_known_speaker_never_asks(self):
        self.use(FakeClaude(route=self.TODO))
        self.r.route("add call the plumber to my to do list", "kenz", voice_mode=False, channel="telegram")
        self.assertEqual(self.dispatch_speakers, ["kenz"])


class SensitivityTiers(RouteFlowBase):
    """Voice requests are gated by the destination's tier (registry "access")."""

    def route_to(self, agent, status, text="do the thing"):
        self.use(FakeClaude(route={"agent": agent, "intent": "x", "direct_response": "Hi."}))
        self.dispatched.clear()
        return self.r.route(text, None, voice_status=status)

    def test_tier_matrix(self):
        cases = [
            # (destination, voice status, allowed?)
            ("gemini_search", "unauthorized", True),     # public
            ("jarvis", "unauthorized", True),
            ("shawn_ping", "uncertain", True),           # household: "probably household" is enough
            ("shawn_ping", "unauthorized", False),
            ("will_due", "uncertain", False),            # personal: confirmed only
            ("will_due", "unauthorized", False),
            ("drew_parture", "confirmed", True),
            ("will_due", "disabled", True),              # voice ID off: no gating
        ]
        for agent, status, allowed in cases:
            with self.subTest(agent=agent, status=status):
                out = self.route_to(agent, status, text="add milk to Kenz's list please" if agent == "will_due" else "do the thing")
                self.assertEqual("gate" not in out, allowed, out)
                if not allowed:
                    self.assertEqual(self.dispatched, [], "a blocked request never reaches the agent")

    def test_blocked_reply_kind(self):
        self.assertEqual(self.route_to("will_due", "unauthorized")["gate"], "unauthorized")
        self.assertEqual(self.route_to("will_due", "uncertain")["gate"], "repeat")
        self.assertEqual(self.route_to("will_due", "error")["gate"], "repeat")

    def test_replaying_last_answer_is_personal(self):
        self.use(FakeClaude())
        out = self.r.route("text me that", None, last_full="your private list", voice_status="unauthorized")
        self.assertEqual(out["gate"], "unauthorized")
        out = self.r.route("tell me more", None, last_full="your private list", voice_status="uncertain")
        self.assertEqual(out["gate"], "repeat")

    def test_public_timer_and_search_for_guests(self):
        self.use(FakeClaude())
        out = self.r.route("search for the best pizza in LA", None, voice_status="unauthorized")
        self.assertTrue(out["response_text"].startswith("WEB:"))

    def test_priorities_take_the_strictest_tier(self):
        self.use(FakeClaude())
        out = self.r.route("what are my priorities for Gio", None, voice_status="uncertain")
        self.assertEqual(out.get("gate"), "repeat", "includes the personal to-do list")

    def test_telegram_is_never_gated(self):
        self.use(FakeClaude(route={"agent": "will_due", "intent": "x", "direct_response": None}))
        out = self.r.route("what's on my to do list", "kenz", voice_mode=False, channel="telegram")
        self.assertNotIn("gate", out)


class PartialInstalls(RouteFlowBase):
    def test_fan_out_skips_agents_not_installed(self):
        from jarvis_core import registry
        saved = list(registry.AGENTS)
        registry.AGENTS[:] = [a for a in saved if a["id"] != "andy_mann"]
        try:
            self.use(FakeClaude())
            self.agent_replies["will_due"] = tasks({"task": "Call dentist", "due": day(0)})
            out = self.r.route("what are my priorities", "gio")
            self.assertEqual(self.dispatched, ["will_due"])
            self.assertEqual(out["response_text"], "You have 1 thing on the list. Today: Call dentist.")
        finally:
            registry.AGENTS[:] = saved


class DispatchErrors(unittest.TestCase):
    def test_error_messages(self):
        r = get_router()
        import requests
        saved = r.requests.post
        try:
            def raise_401(*a, **k):
                resp = types.SimpleNamespace(status_code=401, ok=False, __bool__=lambda self: False)
                raise requests.exceptions.HTTPError("401", response=resp)
            r.requests.post = raise_401
            self.assertIn("check JARVIS_SECRET", r.dispatch("will_due", "x", {}, "gio")["response_text"])

            def timeout(*a, **k):
                raise requests.exceptions.Timeout()
            r.requests.post = timeout
            self.assertIn("taking too long", r.dispatch("will_due", "x", {}, "gio")["response_text"])
        finally:
            r.requests.post = saved


class CentralServiceWrapper(unittest.TestCase):
    def test_jarvis_respond_uses_shared_router_as_telegram(self):
        import os
        from helpers import AGENTS, isolated_modules, load_file
        r = get_router()
        with isolated_modules(path=os.path.join(AGENTS, "jarvis")):
            agent = load_file(os.path.join(AGENTS, "jarvis", "agent.py"), "central_agent_under_test")
        seen = {}
        saved = r.route
        r.route = lambda *a, **k: seen.update(args=a, kwargs=k) or {"response_text": "ok"}
        try:
            agent.jarvis_respond("hello", "kenz", 7, history=[], last_full_response=None, task_sources={})
        finally:
            r.route = saved
        self.assertEqual(seen["args"], ("hello", "kenz"))
        self.assertEqual(seen["kwargs"]["channel"], "telegram")
        self.assertEqual(seen["kwargs"]["chat_id"], 7)


if __name__ == "__main__":
    unittest.main()
