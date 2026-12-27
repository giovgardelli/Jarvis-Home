"""Andy Mann: which maintenance is due, what is said when the sheet can't be
read, and weather alerts (current alert names, one message per event)."""
import contextlib
import io
import os
import types
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from helpers import AGENTS, fake_message, install_stubs, isolated_modules, load_file

ANDY = os.path.join(AGENTS, "andy_mann")


def task(name, every, unit, last, due):
    return {"Task": name, "System": "Other", "Frequency Value": every, "Frequency Unit": unit,
            "Last Completed": last, "Next Due": due}


LIBRARY = [
    task("Service AC", 1, "years", "6/1/2026", "6/1/2027"),
    task("Change filter", 3, "months", "9/24/2026", "12/24/2026"),
    task("Water plants", 2, "weeks", "12/1/2026", "12/15/2026"),
    task("Test alarms", 6, "months", "7/10/2026", "1/10/2027"),
    task("Flush heater", 1, "years", "12/22/2025", ""),
    task("Never done", 1, "years", "", "12/30/1900"),
    task("Never planned", "", "", "", ""),
]


class WhatIsDue(unittest.TestCase):
    def setUp(self):
        install_stubs()
        os.environ.setdefault("ANTHROPIC_API_KEY", "test")
        self.rows = {"task_library": LIBRARY, "contractors": [], "warranties": [], "property_profile": []}
        sheets = types.SimpleNamespace(get_rows=lambda tab: self.rows[tab],
                                       update_last_completed=lambda name: name == "Water plants")
        with isolated_modules(fakes={"sheets": sheets}, path=ANDY, drop=("agent",)):
            self.agent = load_file(os.path.join(ANDY, "agent.py"), "andy_agent_due_test")
        for module in (self.agent, self.agent.task_list):
            patch = mock.patch.object(module, "today", lambda: date(2026, 12, 22))
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, text, reply="Here you go."):
        self.asked = []
        self.agent.client = types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **k: self.asked.append(k["messages"][-1]["content"]) or fake_message(reply)))
        return self.agent.chat(text)

    def due(self, text):
        out = self.agent.list_tasks(text)
        self.assertEqual(out["status"], "list")
        self.assertTrue(all(t["home"] for t in out["tasks"]))
        return [(t["task"], t["due"]) for t in out["tasks"]]

    def test_a_list_holds_only_what_is_due_by_then(self):
        overdue = [("Water plants", "2026-12-15")]
        now = overdue + [("Flush heater", "2026-12-22")]
        week = now + [("Change filter", "2026-12-24")]
        self.assertEqual(self.due("what's overdue"), overdue)
        self.assertEqual(self.due("what’s due this week"), week, "an iPhone's apostrophe")
        self.assertEqual(self.due("what do I have today"), now)
        self.assertEqual(self.due("what do I have this week"), week)
        self.assertEqual(self.due("what do I have to do"), week)
        self.assertEqual(self.due("what's due this month"), week + [("Test alarms", "2027-01-10")])
        self.assertEqual(self.agent.list_tasks("anything overdue?")["response_text"],
                         "📋 *Overdue*\n• 🏠 Water plants — since Tue Dec 15")

    def test_next_due_is_worked_out_when_blank_or_stale(self):
        for every, unit, last, due, expected in (
                (10, "days", "12/20/2026", "", date(2026, 12, 30)),
                (2, "weeks", "12/20/2026", "12/15/2026", date(2027, 1, 3)),     # done since: stale
                (3, "months", "11/30/2026", "", date(2027, 2, 28)),             # no February 30th
                (1, "years", "2/29/2028", "", date(2029, 2, 28)),
                (1, "month", "Dec 1, 2026", "2026-12-20", date(2026, 12, 20)),  # the sheet's own date wins
                ("", "", "12/1/2026", "", None), (1, "years", "", "#VALUE!", None)):
            self.assertEqual(self.agent._next_due(task("x", every, unit, last, due)), expected)
        self.ask("when is the heater due")
        self.assertIn("Task:Flush heater | System:Other | Frequency:1 years | Last Completed:12/22/2025 | "
                      "Next Due:12/22/2026", self.asked[0])

    def test_an_unreadable_sheet_is_an_error_not_an_empty_list(self):
        self.rows["contractors"] = None
        self.ask("who's our plumber")
        self.assertIn("=== CONTRACTORS ===\n(couldn't be read just now)", self.asked[0])
        self.rows["task_library"] = None
        for ask in (self.ask, self.agent.list_tasks):
            with self.assertRaises(RuntimeError):     # the service then answers status "error"
                ask("what do I have this week")

    def test_one_of_two_completions_failing_is_told_as_it_is(self):
        out = self.ask("I watered everything", "Marked both.\nCOMPLETE_TASK|Water plants\nCOMPLETE_TASK|Water lawn")
        self.assertEqual((out["status"], out["response_text"]),
                         ("not_found", "Marked Water plants as completed today. "
                                       "I couldn't find Water lawn in the task library."))
        out = self.ask("I watered the plants", "COMPLETE_TASK|Water plants\nGreat, marked both! It's next due in two weeks.")
        self.assertEqual((out["status"], out["response_text"]),
                         ("completed", "Marked Water plants as completed today. It's next due in two weeks."))
        out = self.ask("I watered the plants and the moon", "COMPLETE_TASK|Water plants\nTASK_NOT_FOUND|moon\nMarked both.")
        self.assertEqual((out["status"], out["response_text"]),
                         ("not_found", "Marked Water plants as completed today. I couldn't find moon in the task library."))

    def test_a_command_without_a_sentence_is_still_answered(self):
        for reply, said in (("COMPLETE_TASK|Water plants", "Marked Water plants as completed today."),
                            ("TASK_NOT_FOUND|moon", "I couldn't find that in the task library."),
                            ("OUT_OF_SCOPE|dinner", "That's not something I track."),
                            ("", self.agent.commands.NOTHING_CHANGED_TEXT)):
            self.assertEqual(self.ask("x", reply)["response_text"], said)

    def test_the_prompt_doesnt_let_claude_claim_an_addition(self):
        self.assertIn("Never say it was added", self.agent.SYSTEM_PROMPT)


class Sheet:
    """A worksheet of rows, and the workbook that holds it."""

    def __init__(self, rows):
        self.rows, self.cells = rows, []

    def worksheet(self, name):
        return self if name in ("Task_Library", "Property_Profile") else Sheet([])

    def get_all_records(self):
        return self.rows

    def update_cell(self, *cell):
        self.cells.append(cell)


class MarkingDone(unittest.TestCase):
    def test_a_stray_space_in_the_sheet_doesnt_hide_a_task(self):
        install_stubs()
        with isolated_modules(path=ANDY, drop=("sheets",)):
            import sheets
        book = Sheet([task("Service AC", 1, "years", "", ""), task("Water plants ", 2, "weeks", "", "")])
        sheets.get_sheet = lambda: book
        sheets.today = lambda: date(2026, 12, 5)
        self.assertTrue(sheets.update_last_completed("water plants"))
        self.assertEqual(book.cells, [(3, 5, "12/5/2026")])
        self.assertFalse(sheets.update_last_completed("Paint the moon"))


class WeatherAlerts(unittest.TestCase):
    def setUp(self):
        install_stubs()
        self.weather = {}
        self.rows = {"property_profile": [{"Field": "Zip Code", "Value": 501}, {"Field": "HVAC filter", "Value": "16x20"}],
                     "task_library": [{**task("Change filter", 3, "months", "", ""), "System": "HVAC"}]}
        self.zips, self.clock = [], 0
        fakes = {"sheets": types.SimpleNamespace(get_rows=self.rows.get, get_sheet=lambda: None),
                 "weather": types.SimpleNamespace(
                     get_weather_conditions=lambda zip_code: self.zips.append(zip_code) or self.weather)}
        with isolated_modules(fakes=fakes, path=ANDY, drop=("scheduler", "weather_triggers")):
            import scheduler
        self.scheduler = scheduler
        self.preferences = {}
        scheduler.get_weather_preferences = lambda sheet: self.preferences

    def check(self, *alerts, temps=(), aqi=None, quakes=(), readable=True, hours_later=12):
        """The first line of each message a check would send. temps: the
        temperature in the coming hours, from 7 PM on."""
        self.clock += hours_later * 3600
        self.scheduler.time = types.SimpleNamespace(time=lambda: self.clock)
        self.weather = {"alerts": [{"event": a} for a in alerts] if readable else None,
                        "forecast": [(t, f"{7 + n} PM") for n, t in enumerate(temps)],
                        "air_quality": {"aqi": aqi, "category": "Unhealthy"} if aqi else None, "earthquakes": quakes}
        self.messages = self.scheduler.build_weather_messages()
        return [m.split("\n")[0].split(": ", 1)[1] for m in self.messages]

    def test_todays_heat_and_cold_alert_names(self):
        for name in ("Heat Advisory", "Extreme Heat Watch", "Extreme Heat Warning", "Freeze Warning",
                     "Cold Weather Advisory", "Extreme Cold Watch", "Extreme Cold Warning"):
            self.assertEqual(self.check(name), [name])
            self.assertEqual(self.check(name), [], "sent once")
            self.check()

    def test_a_new_reading_isnt_a_new_alert(self):
        self.assertEqual(self.check(aqi=120), ["AQI 120 - Unhealthy"])
        self.assertEqual(self.check(aqi=131), [])
        self.assertEqual(self.check(aqi=160), ["AQI 160 - Unhealthy"], "a worse phase is news")
        self.assertEqual(self.check(), [])
        self.assertEqual(self.check(aqi=120), ["AQI 120 - Unhealthy"], "over, and back")

    def test_freezing_later_tonight_is_told_the_evening_before(self):
        self.assertEqual(self.check(temps=(48, 41, 33, 29, 29, 34)), ["Down to 29°F around 10 PM - freezing"])
        self.assertIn("HEADS UP", self.messages[0])
        self.assertIn("`cold_phase1`", self.messages[0])
        self.assertEqual(self.check(temps=(30, 45)), [], "it is still freezing in the morning")
        self.scheduler.sent_alerts.clear()
        self.assertEqual(self.check(temps=(31, 0)), ["Down to 0°F around 8 PM - freezing"])
        self.assertIn("ACTIVE ALERT", self.messages[0])
        self.assertEqual(self.check(temps=(90, 32)), [], "neither beyond the limit")

    def test_one_message_for_a_hot_spell(self):
        hot, mild = (75, 95), (80, 70)
        self.assertEqual(self.check(temps=hot), ["Up to 95°F around 8 PM"])
        self.assertEqual([self.check(temps=t) for t in (mild, (91, 97), mild, hot, mild)], [[]] * 5, "cool nights in between")
        self.assertEqual([self.check(temps=t) for t in (mild, mild, mild, hot)][-1], ["Up to 95°F around 8 PM"], "a new one")
        self.assertEqual(self.check("Heat Advisory", temps=hot), ["Heat Advisory"], "an alert says it all")

    def test_one_alert_is_one_message_whatever_it_is_about(self):
        roof = {**task("Check the roof", 1, "years", "", ""), "Weather Triggers": "Winds, hail"}
        lamp = {**task("Bring in the lanterns", 1, "years", "", ""), "Weather Triggers": "santa_ana"}
        self.rows["task_library"] += [roof, lamp]
        self.assertEqual(self.check("Red Flag Warning"), ["Red Flag Warning"])
        self.assertIn("• Change filter (filter size: 16x20)\n• Bring in the lanterns\n", self.messages[0])
        self.assertIn("add `fire_phase1` = `false` and `santa_ana_phase1` = `false` to", self.messages[0])
        self.assertEqual(self.check("Red Flag Warning", "High Wind Warning"), ["High Wind Warning"])
        for name in ("Change filter", "Check the roof", "Bring in the lanterns"):
            self.assertEqual(self.messages[0].count(name), 1)
        self.assertEqual(self.check("Red Flag Warning", aqi=170), ["Active fire conditions + AQI 170"])
        self.preferences = {"santa_ana_phase1": "false"}
        self.check()
        self.check("Red Flag Warning")
        self.assertNotIn("lanterns", self.messages[0])
        self.assertIn("add `fire_phase1` = `false` to", self.messages[0])

    def test_a_check_that_failed_doesnt_make_old_alerts_new(self):
        self.assertEqual(self.check("Wind Advisory"), ["Wind Advisory"])
        self.assertEqual(self.check(readable=False), [])
        self.assertEqual(self.check("Wind Advisory"), [])
        self.check()
        self.assertEqual(self.check("Wind Advisory"), ["Wind Advisory"])

    def test_each_earthquake_is_told_once(self):
        quakes = [{"id": "a", "magnitude": 4.2, "place": "X", "time": "03:00 AM"},
                  {"id": "b", "magnitude": 4.0, "place": "Y", "time": "03:20 AM"}]
        self.assertEqual(len(self.check(quakes=quakes)), 2)
        self.assertEqual(self.check(quakes=quakes), [])
        third = {"id": "c", "magnitude": 4.1, "place": "Z", "time": "07:00 PM"}
        self.assertEqual(self.check(quakes=quakes + [third]), ["M4.1 - Z at 07:00 PM"])

    def test_a_zip_code_keeps_its_leading_zeros(self):
        self.check()
        self.assertEqual(self.zips, ["00501"], "Google Sheets makes a number of it")

    def test_the_message_says_how_to_switch_it_off(self):
        self.check("Fire Weather Watch")
        self.assertIn("• Change filter (filter size: 16x20)", self.messages[0])
        self.assertIn("add `fire_phase1` = `false` to the sheet's `Weather_Preferences` tab", self.messages[0])
        self.preferences = {"fire_phase1": "FALSE", "disabled_triggers": "rain, hail"}
        self.check()
        self.assertEqual(self.check("Fire Weather Watch", "Flood Watch", "Wind Advisory"), ["Wind Advisory"])


class HoursAhead(unittest.TestCase):
    def test_the_temperature_until_the_next_check(self):
        install_stubs()
        with isolated_modules(path=ANDY, drop=("weather",)):
            import weather
        hour = datetime.now(timezone(timedelta(hours=-8))).replace(minute=0, second=0, microsecond=0)
        periods = [{"startTime": (hour + timedelta(hours=n)).isoformat(), "temperature": 60 - n} for n in range(-2, 30)]
        answers = iter([{"properties": {"forecastHourly": "url"}}, {"properties": {"periods": periods}}])
        weather.requests = types.SimpleNamespace(get=lambda *a, **k: types.SimpleNamespace(json=lambda: next(answers)))
        hours = weather.get_nws_forecast(1, 2)
        self.assertEqual(hours[0], (60, hour.strftime("%-I %p")), "the current hour: the forecast can begin in the past")
        self.assertIn(len(hours), (12, 13))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(weather.get_nws_forecast(1, 2), [], "no answer")
            self.assertIsNone(weather.get_nws_alerts(1, 2))


if __name__ == "__main__":
    unittest.main()
