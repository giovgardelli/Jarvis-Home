"""Ray Mote's fan: what's sent to Nest and said for "run the fan upstairs for 30
minutes" and "turn off the fan", and what happens when Nest won't."""
import json
import os
import time
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

from helpers import fake_message, install_stubs, isolated_modules, load_file
from router_under_test import get_router
from test_ray_mote import PATH, FakeNest, load_agent

MINUTE, HOUR = 60, 3600


class Fan(unittest.TestCase):
    def setUp(self):
        self.nest = FakeNest()
        self.agent = load_agent(self.nest)
        self.up, self.down = self.nest.devices
        self.to_claude = []
        self.agent.claude_parse = lambda text, devices: (
            self.to_claude.append(text), self.agent._command("unsupported"))[1]

    def running(self, up=None, down=None):
        """The minutes that are left on each floor's fan."""
        for d, minutes in ((self.up, up), (self.down, down)):
            d.update(fan="ON" if minutes else "OFF", fan_until=time.time() + minutes * MINUTE if minutes else None)

    def refuse(self, error, *devices):
        """Nest turns down any change to these floors' fans."""
        accept = FakeNest.set_fan

        def set_fan(device, seconds):
            if device in devices:
                raise error
            accept(self.nest, device, seconds)
        self.nest.set_fan = set_fan

    def say(self, *said):
        """→ what was sent to Nest for the last one, [(floor, seconds)], and the reply."""
        for text in said:
            self.nest.calls.clear()
            self.out = self.agent.process_message(text, "gio")
        return [(call[1], call[2]) if call[0] == "fan" else call for call in self.nest.calls], self.out["response_text"]

    def check(self, table):
        for text, want in table.items():
            self.running()
            self.agent._pending.clear()
            self.assertEqual(self.say(text), want, text)
        self.assertEqual(self.to_claude, [], "common requests are understood in code")

    def test_run_it_for_a_while(self):
        upstairs_30 = [("Upstairs", 30 * MINUTE)], "The upstairs fan is on for 30 minutes."
        self.check({
            "run the fan upstairs for 30 minutes": upstairs_30,
            "Turn on the upstairs fan for half an hour, please.": upstairs_30,
            "can you turn the fan on upstairs for thirty minutes?": upstairs_30,
            "why don't you run the fan upstairs for 30 minutes": upstairs_30,
            "set the fan timer to 30 minutes upstairs": upstairs_30,
            "run the fan upstairs for 30 minutes and then turn it off": upstairs_30,
            "turn on the fan upstairs and turn it off in 30 minutes": upstairs_30,
            "start the HVAC fan downstairs for an hour and a half":
                ([("Downstairs", 90 * MINUTE)], "The downstairs fan is on for 1 hour and 30 minutes."),
            "fan on downstairs for 90 seconds":
                ([("Downstairs", 90)], "The downstairs fan is on for 1 minute and 30 seconds."),
        })

    def test_both_floors(self):
        both = [("Upstairs", HOUR), ("Downstairs", HOUR)], "The upstairs and downstairs fans are on for 1 hour."
        an_hour_and_half_an_hour = ([("Upstairs", HOUR), ("Downstairs", 30 * MINUTE)],
                                    "The upstairs fan is on for 1 hour. The downstairs fan is on for 30 minutes.")
        self.check({
            "run the fans for an hour": both,
            "run both fans for an hour": both,
            "run the fan on both floors for 1 hour": both,
            "turn on the fan upstairs and downstairs for an hour": both,
            "turn on the fan upstairs and the fan downstairs for an hour": both,
            "run the fan upstairs for an hour and downstairs for 30 minutes": an_hour_and_half_an_hour,
            "run the fan upstairs for an hour and 30 minutes downstairs": an_hour_and_half_an_hour,
            "run the fan for an hour upstairs, half an hour downstairs": an_hour_and_half_an_hour,
            "run the upstairs fan for an hour and the downstairs one for 30 minutes": an_hour_and_half_an_hour,
            "run the fan upstairs and downstairs for an hour and 30 minutes":
                ([("Upstairs", 90 * MINUTE), ("Downstairs", 90 * MINUTE)],
                 "The upstairs and downstairs fans are on for 1 hour and 30 minutes."),
        })

    def test_no_length(self):
        self.check({"turn on the fan upstairs": ([("Upstairs", 15 * MINUTE)], "The upstairs fan is on for 15 minutes.")})
        self.running(up=40)
        self.assertEqual(self.say("turn on the fan upstairs"),
                         ([], "The upstairs fan is already on, with 40 minutes left."))

    def test_a_new_length_replaces_the_old_and_another_adds_to_it(self):
        for text, minutes, said in (("run the fan upstairs for 10 minutes", 10, "10 minutes"),
                                    ("run the fan upstairs for another 10 minutes", 50, "50 minutes"),
                                    ("run the fan upstairs for 20 more minutes", 60, "1 hour")):
            self.running(up=40)
            self.assertEqual(self.say(text), ([("Upstairs", minutes * MINUTE)], f"The upstairs fan is on for {said}."))
        self.running()
        self.assertEqual(self.say("run the fan upstairs for another hour")[0], [("Upstairs", HOUR)])

    def test_keep_it_running_is_about_the_one_that_is(self):
        for text, sent in (("keep the fan running for another 20 minutes", [("Downstairs", 30 * MINUTE)]),
                           ("run the fan for 20 more minutes", [("Downstairs", 30 * MINUTE)]),
                           ("keep the fan on for an hour", [("Downstairs", HOUR)]), ("leave the fan on", [])):
            self.running(down=10)
            self.assertEqual(self.say(text)[0], sent, text)
        self.assertEqual(self.out["response_text"], "The downstairs fan is already on, with 10 minutes left.")
        self.running()
        self.assertEqual(self.say("keep the fan on for an hour"), ([], "Upstairs or downstairs?"))

    def test_twelve_hours_at_most(self):
        most = "The upstairs fan is on for 12 hours, the longest Nest allows."
        self.assertEqual(self.say("run the fan upstairs for 24 hours"), ([("Upstairs", 12 * HOUR)], most))
        self.running(up=11 * 60)
        self.assertEqual(self.say("run the fan upstairs for another 2 hours"), ([("Upstairs", 12 * HOUR)], most))

    def test_until(self):
        evening = types.SimpleNamespace(now=lambda tz=None: datetime(2026, 1, 5, 19, 30))
        with mock.patch.object(self.agent, "datetime", evening):
            self.check({
                "run the fan upstairs until 9 pm": ([("Upstairs", 90 * MINUTE)],
                                                    "The upstairs fan is on for 1 hour and 30 minutes."),
                "run the fan until 9 upstairs and until 8 downstairs":
                    ([("Upstairs", 90 * MINUTE), ("Downstairs", 30 * MINUTE)],
                     "The upstairs fan is on for 1 hour and 30 minutes. The downstairs fan is on for 30 minutes."),
                "run the fan upstairs until 9 in the morning":
                    ([("Upstairs", 12 * HOUR)], "The upstairs fan is on for 12 hours, the longest Nest allows."),
            })

    def test_no_floor_asks_once(self):
        for answer, floors in (("downstairs", ["Downstairs"]), ("the upstairs one", ["Upstairs"]),
                               ("both", ["Upstairs", "Downstairs"])):
            self.assertEqual(self.say("run the fan for an hour"), ([], "Upstairs or downstairs?"))
            self.assertEqual(self.out["status"], "question")
            self.assertIn("downstairs", self.out["answers"])
            self.assertEqual(self.say(answer)[0], [(floor, HOUR) for floor in floors], answer)
        self.say("run the fan for an hour")
        self.assertEqual(self.say("upstairs for 20 minutes")[0], [("Upstairs", 20 * MINUTE)])

    def test_turn_it_off(self):
        self.running(up=20)
        self.assertEqual(self.say("turn off the fan"), ([("Upstairs", 0)], "The upstairs fan is off."))
        for text in ("turn the fan off", "stop the fan", "stop the fans", "shut down the fan", "cancel the fan timer",
                     "can you turn off the fan?", "turn off the fan upstairs and downstairs"):
            self.running(up=20, down=5)
            self.assertEqual(self.say(text), ([("Upstairs", 0), ("Downstairs", 0)],
                                              "The upstairs and downstairs fans are off."), text)
        self.running(up=20, down=5)
        self.assertEqual(self.say("turn off the downstairs fan"), ([("Downstairs", 0)], "The downstairs fan is off."))
        self.running(down=5)
        self.assertEqual(self.say("run the fan upstairs for an hour and turn it off downstairs"),
                         ([("Upstairs", HOUR), ("Downstairs", 0)],
                          "The upstairs fan is on for 1 hour. The downstairs fan is off."))

    def test_off_is_sent_even_when_nest_shows_no_timer(self):
        """Nest has been seen reporting OFF for a fan that was running."""
        self.assertEqual(self.say("turn off the fan"), ([("Upstairs", 0), ("Downstairs", 0)],
                                                        "The upstairs and downstairs fans are off."))

    def test_turn_it_off_in_a_while(self):
        for text in ("turn off the fan in 30 minutes", "in half an hour, turn the fan off", "stop the fan after 30 minutes",
                     "turn the fan off 30 minutes from now"):
            self.running(up=50)
            self.assertEqual(self.say(text),
                             ([("Upstairs", 30 * MINUTE)], "The upstairs fan will stop in 30 minutes."), text)
        self.running()
        self.assertEqual(self.say("turn off the fan in 30 minutes"), ([], "No fan timer is running."),
                         "it mustn't start a fan that's off")
        self.assertEqual(self.say("turn off the fan upstairs in 30 minutes"), ([], "The upstairs fan isn't on a timer."))

    def test_the_fan_that_runs_with_the_heat(self):
        self.up["hvac"] = "HEATING"
        self.running(up=20)
        self.assertEqual(self.say("turn off the fan")[1],
                         "The upstairs fan is off. Upstairs is heating, so you may still hear the fan.")
        self.assertEqual(self.say("is the fan on")[1],
                         "No fan timer is running. Upstairs is heating, so you may still hear the fan.")

    def test_a_question_changes_nothing(self):
        for text in ("is the fan on", "how long will the fan run", "how much time is left on the fan",
                     "did you turn off the fan", "when does the fan stop", "who turned on the fan", "should I run the fan"):
            self.running(up=12)
            self.assertEqual(self.say(text), ([], "The upstairs fan is on, with 12 minutes left. "
                                                  "The downstairs fan isn't on a timer."), text)
        self.assertEqual(self.say("is the fan on upstairs?"), ([], "The upstairs fan is on, with 12 minutes left."))
        self.assertEqual(self.out["status"], "status")
        self.assertEqual(self.say("is the fan on, and what's the temperature upstairs"),
                         ([], "Upstairs is 67 degrees, set to 69. The upstairs fan is on, with 12 minutes left."))
        self.running()
        self.assertEqual(self.say("is the fan on"), ([], "No fan timer is running."))
        self.assertEqual(self.to_claude, [])

    def test_not_now(self):
        """Nest can't start it later: that's said, never done right away."""
        for text in ("turn on the fan in 10 minutes", "in 10 minutes, turn on the fan", "run the fan at 9 pm upstairs",
                     "turn off the fan and turn it on in 20 minutes", "run the fan tonight",
                     "run the fan every morning", "run the fan for 10 minutes every hour", "remind me to turn off the fan"):
            self.running(up=20)
            self.assertEqual(self.say(text), ([], self.agent.FAN_TEXT), text)
            self.assertEqual(self.out["status"], "unsupported")
        for text in ("don't turn off the fan", "please don't run the fan upstairs"):
            self.assertEqual(self.say(text), ([], "Okay, I'll leave it as it is."), text)
        self.assertEqual(self.to_claude, [])

    def test_anything_unclear_is_for_claude(self):
        """Ray acts by himself only when he knows every word."""
        for text in ("turn on the ceiling fan", "turn on the bathroom fan for 10 minutes", "turn off the fan over the stove",
                     "the upstairs fan keeps turning on", "run the fan until bedtime upstairs", "run the fan on high upstairs",
                     "turn the fan up upstairs", "set the fan to 50 percent", "turn off the fan for 30 minutes",
                     "run the fan for 20 to 30 minutes upstairs", "run the fan upstairs for 30",
                     "run the fan upstairs for 10 minutes and 20 minutes", "run the fan upstairs for an hour until 9 pm",
                     "turn on the fan but not the heat upstairs", "don't let the fan run upstairs"):
            self.running(up=20)
            self.to_claude.clear()
            self.assertEqual(self.say(text), ([], self.agent.FAN_TEXT), text)
            self.assertEqual(self.to_claude, [text])

    def test_with_the_heat(self):
        an_hour, upstairs_fan = 60 * MINUTE, "The upstairs fan is on for 1 hour."
        self.check({
            # Nest may refuse the fan once the system is off, so the fan goes first
            "turn off the heat and run the fan upstairs for an hour":
                ([("Upstairs", an_hour), ("mode", "Upstairs", "OFF")], f"{upstairs_fan} Upstairs is switched off."),
            "turn on the heat and run the fan upstairs for an hour":
                ([("mode", "Upstairs", "HEAT"), ("Upstairs", an_hour)], f"Upstairs is on heat. {upstairs_fan}"),
            "set upstairs to 70 and run the fan for an hour":
                ([("heat", "Upstairs", 70), ("Upstairs", an_hour)], f"Upstairs is set to 70. {upstairs_fan}"),
            "turn on the AC fan upstairs for an hour": ([("Upstairs", an_hour)], upstairs_fan),
        })
        self.running(up=20)
        self.assertEqual(self.say("turn off the heat and the fan upstairs")[0],
                         [("Upstairs", 0), ("mode", "Upstairs", "OFF")])

    def test_one_question_for_both_the_heat_and_the_fan(self):
        self.assertEqual(self.say("set it to 70 and run the fan for an hour"), ([], "Upstairs or downstairs?"))
        self.assertEqual(self.say("downstairs")[0], [("heat", "Downstairs", 70), ("Downstairs", HOUR)])

    def test_nest_refuses(self):
        wrong_mode = FakeNest.WrongMode("Nest doesn't allow that in the thermostat's current mode.")
        self.refuse(wrong_mode, self.up)
        self.assertEqual(self.say("run the fan upstairs"), ([], str(wrong_mode)))
        self.up["mode"] = "OFF"
        self.assertEqual(self.say("run the fan upstairs"), (
            [], "Nest won't run the fan while upstairs is switched off. Turn on the heat or the AC first."))
        self.assertEqual(self.out["status"], "error")
        self.assertEqual(self.say("run the fans"), (
            [("Downstairs", 15 * MINUTE)],
            "Nest won't run the fan while upstairs is switched off. Turn on the heat or the AC first. "
            "The downstairs fan is on for 15 minutes."))
        self.up.update(mode="HEAT", eco=True)
        self.assertEqual(self.say("run the fan upstairs")[1],
                         "Nest won't run the fan while upstairs is in eco mode. Turn off eco mode first.")

    def test_a_refusal_is_explained_by_how_it_is_now(self):
        """The answer "upstairs" can come with a reading that's half a minute old."""
        self.say("run the fan")
        now = {**self.up, "mode": "OFF"}
        self.nest.thermostats = lambda fresh=False: [now if fresh else self.up, self.down]
        self.refuse(FakeNest.WrongMode("Nest doesn't allow that in the thermostat's current mode."), self.up)
        self.assertEqual(self.say("upstairs")[1],
                         "Nest won't run the fan while upstairs is switched off. Turn on the heat or the AC first.")

    def test_another_error_names_the_floor(self):
        self.refuse(FakeNest.NestError("Nest didn't accept that change."), self.down)
        self.assertEqual(self.say("run the fans for an hour")[1],
                         "The upstairs fan is on for 1 hour. Downstairs: Nest didn't accept that change.")
        self.assertEqual(self.say("run the fan downstairs for an hour"), ([], "Nest didn't accept that change."))
        self.assertEqual(self.out["status"], "error")

    def test_no_fan_or_offline(self):
        self.down["fan"] = None
        self.assertEqual(self.say("run the fan for an hour")[0], [("Upstairs", HOUR)], "the only one there is")
        self.assertEqual(self.say("run the fan downstairs"), ([], "Nest shows no fan I can run for downstairs."))
        self.assertEqual(self.out["status"], "error")
        self.up["fan"] = None
        for text in ("run the fan", "turn off the fan", "is the fan on"):
            self.assertEqual(self.say(text), ([], "Nest shows no fan I can run for upstairs and downstairs."), text)
        self.up["online"] = False
        self.assertEqual(self.say("run the fan upstairs"), ([], "Upstairs is offline, so I couldn't change the fan."))

    def test_turn_it_off_after_turning_it_on(self):
        for said, sent in ((("run the fan upstairs", "turn it off"), [("Upstairs", 0)]),
                           (("run the fan for an hour", "downstairs", "please turn it off"), [("Downstairs", 0)]),
                           (("run the fans", "turn them off"), [("Upstairs", 0), ("Downstairs", 0)]),
                           (("run the fan upstairs and downstairs", "turn it off downstairs"), [("Downstairs", 0)]),
                           (("run the fan upstairs", "turn it off in 10 minutes"), [("Upstairs", 10 * MINUTE)]),
                           (("run the fan upstairs", "don't turn it off"), [])):
            self.running()
            self.assertEqual(self.say(*said)[0], sent, said)
            self.agent._pending.clear()
        self.running(down=30)
        self.assertEqual(self.say("run the fan upstairs", "turn it off")[0], [("Upstairs", 0)], "not the one from before")

    def test_turn_it_off_later_on(self):
        """In Ray's own chat: the fan that's running, rather than the heat."""
        self.running(down=30)
        self.assertEqual(self.say("turn it off")[0], [("Downstairs", 0)])
        self.running()
        self.say("turn it off")
        self.assertEqual(self.to_claude, ["turn it off"])

    def test_claude_reads_the_rest(self):
        def claude(**answer):
            data = {"action": "fan", "zone": None, "target_f": None, "delta_f": None, "mode": None, "eco": None,
                    "fan_on": None, "fan_minutes": None, **answer}
            agent = load_agent(self.nest)
            create = mock.Mock(return_value=fake_message(json.dumps(data)))
            agent.client = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
            self.nest.calls.clear()
            out = agent.process_message("get some air moving with the fan", "gio")
            self.assertIn("fan_minutes", create.call_args.kwargs["messages"][0]["content"])
            return [c[1:] for c in self.nest.calls], out["response_text"]
        self.assertEqual(claude(zone="upstairs", fan_on=True, fan_minutes=40)[0], [("Upstairs", 40 * MINUTE)])
        self.running()
        self.assertEqual(claude(zone="all", fan_on=True)[0], [("Upstairs", 15 * MINUTE), ("Downstairs", 15 * MINUTE)])
        self.assertEqual(claude(zone="upstairs", fan_on=False)[0], [("Upstairs", 0)])
        self.assertEqual(claude(fan_on=True, fan_minutes=5), ([], "Upstairs or downstairs?"))
        self.assertEqual(claude(zone="upstairs"), ([], self.agent.FAN_TEXT), "on or off? Nothing is changed")
        self.running()
        self.assertEqual(claude(action="fan_status"), ([], "No fan timer is running."))


class OtherHomes(unittest.TestCase):
    """Thermostats go by their names in the Nest app: rooms, several of them, or only one."""

    def say(self, names, text):
        nest = FakeNest()
        nest.devices = [nest.device(name) for name in names]
        agent = load_agent(nest)
        agent.claude_parse = lambda text, devices: self.fail(f"Claude called for {text!r}")
        out = agent.process_message(text, "gio")
        return [call[1:] for call in nest.calls], out["response_text"]

    def test_rooms(self):
        rooms = ["Hallway", "Living Room", "Office"]
        hallway_and_living_room = [("Hallway", HOUR), ("Living Room", 30 * MINUTE)]
        for text, sent in {
            "run the fan in the living room for 30 minutes": [("Living Room", 30 * MINUTE)],
            "run the living room fan for 30 minutes": [("Living Room", 30 * MINUTE)],
            "run the fan in the hallway and the office for an hour": [("Hallway", HOUR), ("Office", HOUR)],
            "run the fan in the hallway for an hour and in the living room for 30 minutes": hallway_and_living_room,
            "run the fan in the hallway for an hour and 30 minutes in the living room": hallway_and_living_room,
            "run the fan for an hour in the hallway and 30 minutes in the living room": hallway_and_living_room,
            "run the fan in the hallway for an hour and 30 minutes": [("Hallway", 90 * MINUTE)],
            "run the fan in the hallway for an hour, the living room for 30 minutes and the office for 10 minutes":
                [*hallway_and_living_room, ("Office", 10 * MINUTE)],
            "run all the fans for an hour": [("Hallway", HOUR), ("Living Room", HOUR), ("Office", HOUR)],
        }.items():
            self.assertEqual(self.say(rooms, text)[0], sent, text)
        self.assertEqual(self.say(rooms, "run the fan"), ([], "Hallway, living room or office?"))

    def test_a_name_within_another(self):
        rooms = ["Bedroom", "Main Bedroom"]
        for text, sent in {
            "run the fan in the main bedroom": ["Main Bedroom"], "run the fan in the bedroom": ["Bedroom"],
            "run the fan in the bedroom and the main bedroom": ["Bedroom", "Main Bedroom"],
            "set the main bedroom to 70": ["Main Bedroom"], "turn off the heat in the bedroom": ["Bedroom"],
        }.items():
            self.assertEqual([call[0] for call in self.say(rooms, text)[0]], sent, text)

    def test_only_one(self):
        self.assertEqual(self.say(["Home"], "run the fan for 30 minutes"),
                         ([("Home", 30 * MINUTE)], "The home fan is on for 30 minutes."))


class NestFan(unittest.TestCase):
    """What nest.py sends, and how it reads the fan's state."""

    def setUp(self):
        install_stubs()
        self.nest = load_file(os.path.join(PATH, "nest.py"), "ray_mote_nest_fan_test")
        self.nest._token = lambda: "t"
        self.device = {"name": "enterprises/p/devices/a", "traits": {}}
        self.sent = []

    def fan(self, **trait):
        self.device["traits"] = {"sdm.devices.traits.Fan": trait} if trait else {}
        d = self.nest._parse(self.device)
        return d["fan"], d["fan_until"]

    def test_the_command(self):
        with mock.patch.object(self.nest, "_call", lambda method, path, body: self.sent.append((method, path, body))):
            self.nest.set_fan(self.device, 1800)
            self.nest.set_fan(self.device, 0)
        path, command = "enterprises/p/devices/a:executeCommand", "sdm.devices.commands.Fan.SetTimer"
        self.assertEqual(self.sent, [
            ("POST", path, {"command": command, "params": {"timerMode": "ON", "duration": "1800s"}}),
            ("POST", path, {"command": command, "params": {"timerMode": "OFF"}})])

    def test_the_state(self):
        at = datetime.fromisoformat("2026-12-23T03:22:54+00:00").timestamp()
        self.assertEqual(self.fan(timerMode="ON", timerTimeout="2026-12-23T03:22:54Z"), ("ON", at))
        self.assertEqual(self.fan(timerMode="ON", timerTimeout="2026-12-23T03:22:54.123456789Z"), ("ON", at))
        self.assertEqual(self.fan(timerMode="ON"), ("ON", None))
        self.assertEqual(self.fan(timerMode="ON", timerTimeout="soon"), ("ON", None))
        self.assertEqual(self.fan(timerMode="OFF"), ("OFF", None))
        self.assertEqual(self.fan(), (None, None), "no fan")

    def test_just_after_a_change_its_what_nest_was_told(self):
        with mock.patch.object(self.nest, "_call"):
            self.nest.set_fan(self.device, 1800)
            fan, until = self.fan(timerMode="OFF")
            self.assertEqual(fan, "ON")
            self.assertAlmostEqual(until, time.time() + 1800, delta=5)
            self.nest.set_fan(self.device, 0)
            self.assertEqual(self.fan(timerMode="ON", timerTimeout="2099-01-01T00:00:00Z"), ("OFF", None))
        with mock.patch.object(self.nest.time, "time", return_value=time.time() + 60):
            self.assertEqual(self.fan(timerMode="ON"), ("ON", None), "a minute later it's what Nest reports")

    def test_refused_in_this_mode(self):
        reply = types.SimpleNamespace(status_code=400, text='{"error": {"code": 400, "status": "FAILED_PRECONDITION", '
                                      '"message": "Command not allowed in current thermostat mode."}}')
        with mock.patch.object(self.nest.requests, "request", return_value=reply, create=True):
            with self.assertRaises(self.nest.WrongMode):
                self.nest.set_fan(self.device, 60)
            reply.text = "Bad request"
            with self.assertRaises(self.nest.NestError) as e:
                self.nest.set_fan(self.device, 60)
        self.assertNotIsInstance(e.exception, self.nest.WrongMode)
        self.assertEqual(self.fan(timerMode="OFF"), ("OFF", None), "a change that was refused isn't reported")


class Google:
    """The Device Access API with one thermostat upstairs, as far as the fan goes."""

    def __init__(self):
        self.mode, self.until, self.received = "HEAT", None, []

    def request(self, method, url, json=None, headers=None, timeout=None):
        def reply(status, **body):
            return types.SimpleNamespace(status_code=status, text="{...}" if status == 200 else str(body), json=lambda: body)
        if method == "GET":
            on = self.until and self.until > time.time()
            fan = {"timerMode": "ON", "timerTimeout": datetime.fromtimestamp(self.until, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")} if on else {"timerMode": "OFF"}
            traits = {"Info": {"customName": "Upstairs"}, "Connectivity": {"status": "ONLINE"}, "Fan": fan,
                      "ThermostatMode": {"mode": self.mode, "availableModes": ["HEAT", "COOL", "OFF"]},
                      "ThermostatEco": {"mode": "OFF"}, "ThermostatHvac": {"status": "OFF"},
                      "Temperature": {"ambientTemperatureCelsius": 20.0},
                      "ThermostatTemperatureSetpoint": {"heatCelsius": 21.0}}
            return reply(200, devices=[{"name": "enterprises/p/devices/a", "type": "sdm.devices.types.THERMOSTAT",
                                        "traits": {f"sdm.devices.traits.{k}": v for k, v in traits.items()}}])
        self.received.append((url.rpartition("/v1/")[2], json["command"], json["params"]))
        if self.mode == "OFF":
            return reply(400, error="Command not allowed in current thermostat mode.")
        params = json["params"]
        self.until = time.time() + int(params["duration"][:-1]) if params["timerMode"] == "ON" else None
        return reply(200)


class FromWordsToGoogle(unittest.TestCase):
    def test_on_asked_about_and_off(self):
        install_stubs()
        google = Google()
        nest = load_file(os.path.join(PATH, "nest.py"), "ray_mote_nest_google_test")
        nest._token = lambda: "t"
        with mock.patch.object(nest.requests, "request", google.request, create=True), \
                mock.patch.dict(os.environ, NEST_PROJECT_ID="p"):
            agent = load_agent(nest)

            def say(text):
                google.received.clear()
                return agent.process_message(text, "gio")["response_text"]

            def later(seconds):
                """Past the moment in which Ray goes by what he told Nest."""
                nest._fan_told.clear()
                google.until -= seconds
            timer = "enterprises/p/devices/a:executeCommand", "sdm.devices.commands.Fan.SetTimer"
            self.assertEqual(say("run the fan for half an hour"), "The upstairs fan is on for 30 minutes.")
            self.assertEqual(google.received, [(*timer, {"timerMode": "ON", "duration": "1800s"})])
            later(10 * MINUTE)
            self.assertEqual(say("how long will the fan run?"), "The upstairs fan is on, with 20 minutes left.")
            self.assertEqual(say("keep the fan running for another 10 minutes"), "The upstairs fan is on for 30 minutes.")
            self.assertEqual(say("turn off the fan"), "The upstairs fan is off.")
            self.assertEqual(google.received, [(*timer, {"timerMode": "OFF"})])
            nest._fan_told.clear()
            self.assertEqual(say("is the fan on?"), "No fan timer is running.")
            google.mode = "OFF"
            self.assertEqual(say("run the fan"), "Nest won't run the fan while upstairs is switched off. "
                                                 "Turn on the heat or the AC first.")
            self.assertEqual(say("is the fan on?"), "No fan timer is running.")


class FromJarvis(unittest.TestCase):
    """What reaches Ray through the router, and which words he goes by."""

    def setUp(self):
        self.nest = FakeNest()
        install_stubs()
        os.environ.setdefault("ANTHROPIC_API_KEY", "test")
        with isolated_modules({"nest": self.nest}, path=PATH, drop=("agent",)):
            self.main = load_file(os.path.join(PATH, "main.py"), "ray_mote_main_fan_test")
        self.main.jsonify = lambda data: data
        self.main.service = types.SimpleNamespace(authorized=lambda request: True)

    def ask(self, message, intent):
        self.nest.calls.clear()
        self.main.request = types.SimpleNamespace(
            get_json=lambda: {"intent": intent, "params": {"original_message": message}, "speaker": "gio"})
        return self.main.jarvis_handler()

    def test_the_intent_says_what_it_is(self):
        """Some requests make sense only with the conversation, which Claude saw and Ray didn't."""
        for message, intent, sent in (
                ("make it 30 minutes", "Run the upstairs fan for 30 minutes", [("fan", "Upstairs", 1800)]),
                ("downstairs too", "Run the fan downstairs for 1 hour", [("fan", "Downstairs", 3600)]),
                ("yes please", "Turn on the heat upstairs", [("mode", "Upstairs", "HEAT")]),
                (None, "Turn on the heat upstairs", [("mode", "Upstairs", "HEAT")]),
                # his own words, when they say it
                ("turn on the heat downstairs", "Turn on the heat upstairs", [("mode", "Downstairs", "HEAT")]),
                ("run the fan downstairs for an hour", "Turn on the heat", [("fan", "Downstairs", 3600)])):
            self.ask(message, intent)
            self.assertEqual(self.nest.calls, sent, message)

    def test_turn_it_off_after_the_fan_reaches_ray(self):
        r = get_router()

        def dispatch(agent_id, intent, params, speaker, voice_mode=True, chat_id=0):
            self.assertEqual(agent_id, "ray_mote")
            return {**self.ask(params["original_message"], intent), "tasks": []}
        create = mock.Mock()
        claude = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
        with mock.patch.multiple(r, dispatch=dispatch, client=claude):
            r.route("run the fan upstairs for an hour", None)
            out = r.route("turn it off", None)
            self.assertEqual(out["response_text"], "The upstairs fan is off.")
            # Only right after: in between, "it" has become something else
            r.route("run the fan upstairs for an hour", None)
            r.route("set upstairs to 70", None)
            self.assertIsNone(r._agent_answer("turn it off", "voice"))
        create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
