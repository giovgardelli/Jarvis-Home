"""Which path each phrase takes through the router's keyword rules."""
import unittest
from unittest import mock

from router_under_test import get_router

OFFERED_MORE = "There are a few more — want to hear them?"


def classify(r, text, last_full=OFFERED_MORE):
    """Mirror of the order route() checks things in (before Haiku)."""
    if r._message_request(text):
        return "message"
    if r._is_text_me(text, last_full):
        return "text_me"
    if r._is_hear_more(text, last_full):
        return "hear_more"
    if r.memory.is_command(text):
        return "memory"
    if r._is_timer_request(text):
        return "timer"
    if r._is_music_request(text):
        return "music:" + r._music_intent(text)[0]
    if r._is_multi_agent(text):
        return "multi"
    if r._is_web_search(text):
        return "web"
    return r._local_route(text) or "haiku"


CASES = {
    # P0: generic questions must not be hijacked by web search
    "what's my brief": "haiku",
    "when is the furnace filter due": "haiku",
    "who's our plumber": "haiku",
    "what are my tasks": "haiku",
    "how many tasks do I have": "haiku",
    "what is the capital of France": "haiku",
    "look up my tasks": "haiku",
    # shopping fast path; to-do requests must not land on the shopping list
    "add more milk to the list": "shawn_ping",
    "add eggs to the list": "shawn_ping",
    "what's on the shopping list": "shawn_ping",
    "what’s on the shopping list": "shawn_ping",
    "add call the plumber to my to do list": "haiku",
    "we need to call the electrician": "haiku",
    # flights: whole words only
    "when do I land": "drew_parture",
    "when does Kenz land": "drew_parture",
    "book a trip to the island": "haiku",
    "what time does Costco close": "haiku",
    # timers need a timer/alarm noun to cancel
    "cancel the dentist appointment": "haiku",
    "cancel the pizza timer": "timer",
    "stop all alarms": "timer",
    "set a timer for 10 minutes": "timer",
    # questions about running timers (2026-11-28: "how much time is left" went
    # to Claude, which can't see timers, and said none was running)
    "how much time is left on the timer": "timer",
    "how long on the pizza timer": "timer",
    "is the timer still running": "timer",
    "when does my alarm go off": "timer",
    "what alarms do I have": "timer",
    "a 10 minute pasta timer": "timer",
    # house alarms are not Jarvis's alarms
    "when did I last test the smoke alarm": "haiku",
    "turn off the smoke alarm": "haiku",
    "the alarm company is coming at 3": "haiku",
    "is the security alarm on": "haiku",
    "add an egg timer to the shopping list": "shawn_ping",
    "what time is it": "timer",
    # music: keyword rules, voice only
    "play some jazz": "music:play",
    "Play KEXP.": "music:play",
    "hey jarvis play the radio": "music:play",
    "put on some music": "music:play",
    "turn on the radio": "music:play",
    "listen to some jazz": "music:play",
    "can you play groove salad": "music:play",
    "stop": "music:stop",
    "Stop.": "music:stop",
    "pause the music": "music:stop",
    "turn off the radio": "music:stop",
    "stop the alarm": "timer",
    "resume": "music:resume",
    "resume the music": "music:resume",
    "turn it up": "music:up",
    "louder": "music:up",
    "turn the volume down": "music:down",
    "Hey Jarvis, lower the volume.": "music:down",
    "reduce the volume": "music:down",
    "decrease the volume a bit": "music:down",
    "lower it": "music:down",
    "it's too loud": "music:down",
    "turn down the speaker": "music:down",
    "raise the volume": "music:up",
    "increase the volume": "music:up",
    "boost the music": "music:up",
    "make it louder": "music:up",
    "lower the price alert": "haiku",
    "increase my savings": "haiku",
    "what song is this": "music:now",
    "what's playing": "music:now",
    "turn on the lights": "haiku",
    "start a timer for 5 minutes": "timer",
    "play my brief": "haiku",
    "what's playing at the movies": "haiku",
    "I love this song": "music:now",
    # multi-agent read questions, never for writes
    "what's my priority for today": "multi",
    "update my address today": "haiku",
    # hear more / text me
    "more": "hear_more",
    "tell me more": "hear_more",
    "continue": "hear_more",
    "text me that": "text_me",
    # explicit search phrasing goes straight to Gemini
    "search for the best pizza in LA": "web",
    "who won the Lakers game": "web",
    # household memory: explicit commands only; reminders and "forget it" are not
    "remember that our team is the Mariners": "memory",
    "Jarvis, please remember that Kenz's aunt visits on Friday": "memory",
    "remember to call the plumber": "haiku",
    "Jarvis remember Kenz's birthday is September 14th": "memory",
    "remember: the wifi router is in the hall closet": "memory",
    "can you remember that Gio hates olives": "memory",
    "remember when we went to Lisbon": "haiku",
    "remember this": "haiku",
    "Jarvis, tell me everything you know about my family": "memory",
    "tell me what you remember": "memory",
    "do you remember the plumber's name": "haiku",
    "what do you remember about us": "memory",
    "Jarvis, what have you learned": "memory",
    "what do you remember about the plumber": "haiku",
    "what do you know about black holes": "web",
    "forget that our team is the Mariners": "memory",
    "forget it": "haiku",
    "never mind, forget about it": "haiku",
    # thermostat (Ray Mote): control and indoor questions only
    "set upstairs to 70": "ray_mote",
    "set the heat to 72": "ray_mote",
    "set both to 69": "ray_mote",
    "make it 70": "ray_mote",
    "keep it at 71 degrees": "ray_mote",
    "make it warmer": "ray_mote",
    "make it a bit warmer downstairs": "ray_mote",
    "cool it down upstairs": "ray_mote",
    "lower the temperature downstairs": "ray_mote",
    "I'm cold": "ray_mote",
    "it's too hot in here": "ray_mote",
    "turn on the heat": "ray_mote",
    "turn the heat on": "ray_mote",
    "turn off the AC": "ray_mote",
    "switch to cooling": "ray_mote",
    "heat and cool mode": "ray_mote",
    "put the house in eco mode": "ray_mote",
    "what's the thermostat set to": "ray_mote",
    "what's the temperature upstairs": "ray_mote",
    "what's the temperature in the house": "ray_mote",
    "how warm is it upstairs": "ray_mote",
    "is the heat on": "ray_mote",
    "turn it down to 68": "ray_mote",
    # ...but not maintenance, weather, cooking or the music
    "when is the HVAC service due": "haiku",
    "remind me to change the furnace filter": "haiku",
    "service the HVAC": "haiku",
    "the thermostat is broken": "haiku",
    "add thermostat batteries to the list": "shawn_ping",
    "what's the temperature in Paris": "web",
    "is it going to be cold tomorrow": "haiku",
    "set the oven to 350 degrees": "haiku",
    "turn it down": "music:down",
    "play some hot jazz upstairs": "music:play",
    # "today" and "this week" alone don't make a question about the to-do list
    "what do I have this week": "multi",
    "what's due today": "multi",
    "what should I do today": "multi",
    "what do we need to get done this week": "multi",
    "what's going on today": "multi",
    "anything going on this week": "multi",
    "what does my week look like": "multi",
    "what's the weather today": "haiku",
    "is it going to rain this week": "haiku",
    "who won today": "web",
    "did the Mariners win today": "haiku",
    "what's in the news today": "haiku",
    "summary of the news": "haiku",
    "what should I wear today": "haiku",
    "what's today's date": "haiku",
    "is the bank open today": "haiku",
    "what's happening in Seattle today": "haiku",
    "fun things to do in Portland": "haiku",
    "what are my tasks this week": "haiku",
    "any delays today": "haiku",
    "any flights this week": "drew_parture",
    "what flights do I have this week": "drew_parture",
    # prices are Miles Ahead's job: Claude decides, not the flight rule
    "check my Southwest prices": "haiku",
    "is there a cheaper flight to Denver": "haiku",
    "I rebooked my flight to Denver at $120": "haiku",
    "how much did I pay for my flight on Friday": "haiku",
    # the time here, and nothing else
    "what time is it right now, Jarvis?": "timer",
    "what time is it in Tokyo": "haiku",
    "what's the time of my flight": "drew_parture",
    # hear more / text me
    "yes please": "hear_more",
    # ...but not when they name something else
    "tell me more about black holes": "haiku",
    "text me the shopping list": "shawn_ping",
    "text me my to do list": "multi",
    # a question is answered, never carried out
    "did you stop the music": "music:now",
    "why did the music stop": "music:now",
    "did you turn up the volume": "haiku",
    "is it possible to turn down the music": "music:down",
    "why don't you stop the music": "music:stop",
    "turn it up so I know what he's saying": "music:up",
    # the fan of the heating and cooling is Ray Mote's, also when "timer" is in it
    "turn on the fan": "ray_mote",
    "run both fans until 9 pm": "ray_mote",
    "can you turn the upstairs fan on for an hour?": "ray_mote",
    "Jarvis, stop the fan": "ray_mote",
    "fan off": "ray_mote",
    "turn off the fan in 30 minutes": "ray_mote",
    "turn off the heat and run the fan": "ray_mote",
    "how much longer will the fan run": "ray_mote",
    "are the fans running": "ray_mote",
    "set the fan timer for 30 minutes": "ray_mote",
    "set a 20 minute timer for the upstairs fan": "ray_mote",
    "cancel the fan timer": "ray_mote",
    "how much time is left on the fan": "ray_mote",
    # ...but a timer that rings isn't, nor are other fans, or a reminder
    "set a timer for 30 minutes to turn off the fan": "timer",
    "remind me in 30 minutes to turn off the fan": "timer",
    "remind me to turn off the fan": "haiku",
    "remind me to turn off the heat": "haiku",
    "add turn off the heat to my to-do list": "haiku",
    "turn on the ceiling fan": "haiku",
    "run the bathroom fan for 10 minutes": "haiku",
    "the fan is making a noise": "haiku",
    "I'm a big fan of the Lakers": "haiku",
    "are the fans happy with the trade": "haiku",
    "play some fan favorites": "music:play",
    "add a fan to the shopping list": "shawn_ping",
    "tell Kenz the fan is on": "message",
}


class RoutingRules(unittest.TestCase):
    def test_phrase_table(self):
        r = get_router()
        failures = []
        for text, want in CASES.items():
            got = classify(r, text)
            if got != want:
                failures.append(f"{text!r}: got {got}, want {want}")
        self.assertEqual(failures, [], "\n" + "\n".join(failures))

    def test_every_advertised_example_reaches_its_agent(self):
        """The phrases in registry.json are what the docs promise: a keyword
        rule may decide them only in favour of their owner."""
        from jarvis_core.registry import AGENTS
        r = get_router()
        wrong = [f"{phrase!r} ({owner['id']}) goes to {got}"
                 for owner in AGENTS for phrase in owner.get("example_phrases", [])
                 for got in [r.keyword_label(phrase)] if got not in (None, owner["id"])]
        self.assertEqual(wrong, [], "\n" + "\n".join(wrong))

    def test_without_ray_mote_a_fan_timer_is_a_timer(self):
        r = get_router()
        with mock.patch.object(r, "registry_agent", lambda agent_id: None):
            self.assertEqual(classify(r, "set the fan timer for 30 minutes"), "timer")
            self.assertEqual(classify(r, "turn on the fan"), "haiku")

    def test_bare_yes_needs_an_offer(self):
        r = get_router()
        self.assertTrue(r._is_hear_more("yes", "the full list", OFFERED_MORE), "the offer was only spoken")
        self.assertTrue(r._is_text_me("Yes, please.", "the full list", "Want me to text it to you?"))
        self.assertFalse(r._is_text_me("Yes, please.", "the full list", "Added milk."))
        self.assertTrue(r._is_hear_more("yes", OFFERED_MORE))
        self.assertFalse(r._is_hear_more("yes", "Added milk."))
        self.assertTrue(r._is_text_me("sure", "Want me to text it to you?"))
        self.assertFalse(r._is_text_me("sure", "Added milk."))


if __name__ == "__main__":
    unittest.main()
