"""Drew Parture: finding flights in the calendar, the 7am heads-up, live alerts,
and "when's my flight"."""
import contextlib
import io
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from helpers import AGENTS, fake_message, install_stubs, isolated_modules, load_file

PT = ZoneInfo("America/Los_Angeles")
DAY = datetime(2025, 5, 19, tzinfo=PT)


def load_drew(flights, live, sent):
    install_stubs()
    cal = types.ModuleType("calendar_reader")
    cal.get_todays_flights = lambda: flights
    cal.get_upcoming_flights = lambda **k: []
    cal.get_flights_to_track = lambda: flights
    cal.invalidate_cache = lambda: None
    ft = types.ModuleType("flight_tracker")
    ft.get_live_flight = lambda n, d: live.get(n)
    ft.parse_flight_status = lambda x: x
    ft.format_time = lambda d: d.strftime("%H:%M") if d else "N/A"
    fakes = {"calendar_reader": cal, "flight_tracker": ft,
             "agent": types.SimpleNamespace(chat=None, split_voice=lambda t: (t, None))}
    with isolated_modules(fakes, path=os.path.join(AGENTS, "drew_parture")):
        m = load_file(os.path.join(AGENTS, "drew_parture", "main.py"), "drew_main_under_test")
    m.spoken_city = lambda code: code
    m.ALERT_STATE_FILE = tempfile.mktemp(suffix=".json")
    m.send_to_recipient = lambda msg: sent.append(msg.split("\n")[0]) or True
    # flight_check is a Flask route (it returns jsonify(...)); with the real
    # Flask that needs an app context, which the HTTP request provides in prod
    route = m.flight_check

    def flight_check():
        with m.app.app_context():
            return route()
    m.flight_check = flight_check
    return m


def at(m, when):
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return when
    m.datetime = FakeDT


def status(dep, arr, **extra):
    s = {"flight_status": "scheduled", "delay_minutes": 0, "scheduled_departure": dep,
         "scheduled_arrival": arr, "origin": "LAX", "destination": "SFO", "destination_airport": "SFO Intl"}
    s.update(extra)
    return s


class FlightAlerts(unittest.TestCase):
    def test_morning_flight_skipped_by_heads_up_but_tracked_live(self):
        sent, live = [], {}
        dep = DAY.replace(hour=8)
        flights = [{"flight_number": "WN100", "departure_time": dep.isoformat(), "destination": "SFO"}]
        live["WN100"] = status(dep, dep + timedelta(hours=1, minutes=30))
        m = load_drew(flights, live, sent)

        at(m, DAY.replace(hour=7)); m.morning_flight_check()
        self.assertEqual(sent, [], "7-9am flights are skipped by the 7am heads-up (by design)")

        at(m, DAY.replace(hour=6, minute=30)); m.flight_check()
        self.assertEqual(sent, ["✅ *WN100 is on time*"])

        live["WN100"].update(actual_departure=dep + timedelta(minutes=5), flight_status="active")
        at(m, DAY.replace(hour=8, minute=30)); sent.clear(); m.flight_check()
        self.assertEqual(sent, ["🛫 *Gio's flight has departed!*"])

        live["WN100"].update(actual_arrival=DAY.replace(hour=9, minute=25), flight_status="landed")
        at(m, DAY.replace(hour=9, minute=30)); sent.clear(); m.flight_check()
        self.assertEqual(sent, ["🛬 *Gio has landed!*"])

        calls = []
        m.get_live_flight = lambda n, d: calls.append(n) or live.get(n)
        at(m, DAY.replace(hour=10)); sent.clear(); m.flight_check()
        self.assertEqual((sent, calls), ([], []), "landed flights stop polling AviationStack")

    def test_heads_up_announces_pre_7am_flight_tomorrow(self):
        sent = []
        dep = DAY.replace(hour=6) + timedelta(days=1)
        m = load_drew([{"flight_number": "WN300", "departure_time": dep.isoformat(), "destination": "DEN"}], {}, sent)
        at(m, DAY.replace(hour=7)); m.morning_flight_check()
        self.assertEqual(len(sent), 1)
        self.assertIn("tomorrow", sent[0])

    def test_red_eye_landing_after_midnight_and_daily_prune(self):
        sent, live = [], {}
        dep = DAY.replace(hour=23)
        flights = [{"flight_number": "WN200", "departure_time": dep.isoformat()}]
        live["WN200"] = status(dep, dep + timedelta(hours=7, minutes=30))
        m = load_drew(flights, live, sent)

        at(m, DAY.replace(hour=21, minute=30)); m.flight_check()
        live["WN200"].update(actual_departure=dep + timedelta(minutes=10), flight_status="active")
        at(m, DAY.replace(hour=23, minute=30)); m.flight_check()
        nxt = DAY + timedelta(days=1)
        at(m, nxt.replace(hour=7)); m.prune_alert_state(); m.flight_check()
        self.assertEqual(sent, ["✅ *WN200 is on time*", "🛫 *Gio's flight has departed!*"],
                         "the 7am prune must not re-send alerts for a flight still in the air")
        live["WN200"].update(actual_arrival=nxt.replace(hour=7, minute=20), flight_status="landed")
        at(m, nxt.replace(hour=7, minute=30)); sent.clear(); m.flight_check()
        self.assertEqual(sent, ["🛬 *Gio has landed!*"])

    # One flight at 8:00, checked every 30 minutes from 6:30
    def checks(self, *lives, first=(6, 30), send=None):
        sent, dep = [], DAY.replace(hour=8)
        flights = [{"flight_number": "AS100", "departure_time": dep.isoformat(),
                    "arrival_time": (dep + timedelta(hours=2)).isoformat()}]
        m = load_drew(flights, {}, sent)
        self.asked = 0
        if send:
            m.send_to_recipient = send
        else:
            m.send_to_recipient = lambda msg: sent.append(msg) or True
        for i, extra in enumerate(lives):
            def live(number, when, extra=extra):
                self.asked += 1
                return None if extra is None else status(dep, dep + timedelta(hours=2), **extra)
            m.get_live_flight = live
            at(m, DAY.replace(hour=first[0], minute=first[1]) + timedelta(minutes=30 * i))
            m.flight_check()
        return sent

    def test_a_cancelled_flight_is_not_on_time(self):
        sent = self.checks({"flight_status": "cancelled"}, {"flight_status": "cancelled"})
        self.assertEqual([m.split("\n")[0] for m in sent], ["❌ *AS100 is cancelled*"])
        self.assertEqual(self.asked, 1, "nothing left to look up")

    def test_no_live_status_is_not_called_on_time(self):
        sent = self.checks(None, None, {})
        self.assertEqual(len(sent), 1)
        self.assertIn("AS100 leaves at 08:00", sent[0])
        self.assertIn("no live status", sent[0])
        self.assertNotIn("on time", sent[0])

    def test_a_delay_is_told_once_and_again_when_it_changes(self):
        lates = [{"delay_minutes": 45}, {"delay_minutes": 45}, {"delay_minutes": 90}, {"delay_minutes": 15}, {"delay_minutes": 0}]
        sent = [m.split("\n")[0] + " " + m.split("\n")[-1] for m in self.checks(*lates)]
        self.assertEqual(sent, ["⏰ *AS100 is delayed* Delay: 45 min",
                                "⏰ *Delay update: AS100* Delay: 90 min",
                                "⏰ *Delay update: AS100* Delay: 15 min",     # shorter: leave earlier after all
                                "⏰ *Delay update: AS100* No delay now"])

    def test_an_alert_that_did_not_arrive_is_sent_again(self):
        tries = []
        self.checks({}, {}, {}, send=lambda msg: tries.append(msg.split("\n")[0]) or len(tries) > 1)
        self.assertEqual(tries, ["✅ *AS100 is on time*"] * 2, "refused once, then accepted")

    def test_landed_says_enough(self):
        gone = {"actual_departure": DAY.replace(hour=8), "actual_arrival": DAY.replace(hour=10), "flight_status": "landed"}
        self.assertEqual([m.split("\n")[0] for m in self.checks(gone, first=(10, 30))], ["🛬 *Gio has landed!*"])

    def flight(self, hours, late=0, landed=True, **live):
        """Fly from 8:00 for this many hours, leaving `late` hours late, with a
        check every 30 minutes. Returns [(alert, when)] and when AviationStack
        was asked, in hours after the planned departure."""
        dep, sent, asked = DAY.replace(hour=8), [], []
        arr = dep + timedelta(hours=hours)
        m = load_drew([{"flight_number": "AS100", "departure_time": dep.isoformat(), "arrival_time": arr.isoformat()}], {}, sent)
        m.send_to_recipient = lambda msg: sent.append((msg, now)) or True

        def look_up(number, when):
            asked.append(now)
            s = status(dep, arr, estimated_arrival=arr, delay_minutes=late * 60, **live)
            if now >= late:
                s.update(actual_departure=dep + timedelta(hours=late), flight_status="active")
            if landed and now >= late + hours:
                s.update(actual_arrival=arr + timedelta(hours=late), flight_status="landed")
            return s
        m.get_live_flight = look_up
        for half_hours in range(-4, 40):
            now = half_hours / 2
            at(m, dep + timedelta(hours=now)); m.flight_check()
        return [(msg.split("\n")[0], when) for msg, when in sent], asked, sent

    def test_no_lookups_while_it_is_in_the_air(self):
        alerts, asked, _ = self.flight(hours=5)
        self.assertEqual(alerts, [("✅ *AS100 is on time*", -2), ("🛫 *Gio's flight has departed!*", 0), ("🛬 *Gio has landed!*", 5)])
        self.assertEqual(asked, [-2, -1.5, -1, -0.5, 0, 4.5, 5])

    def test_a_late_departure_moves_the_landing_too(self):
        """AviationStack's estimated arrival often stays the timetable's."""
        alerts, asked, sent = self.flight(hours=4, late=3)
        self.assertEqual(alerts[-2:], [("🛫 *Gio's flight has departed!*", 3), ("🛬 *Gio has landed!*", 7)])
        self.assertEqual(asked[-3:], [3, 6.5, 7])
        self.assertIn("Departed *11:00* · Expected arrival *15:00*", sent[-2][0])

    def test_a_landing_that_is_never_reported_is_not_asked_about_all_day(self):
        alerts, asked, _ = self.flight(hours=5, landed=False)
        self.assertEqual(alerts[-1][0], "🛫 *Gio's flight has departed!*")
        self.assertEqual(asked[-1], 8.5, "over 3 hours after it was due")

    def test_gives_up_when_there_is_never_any_status(self):
        self.checks(*[None] * 30)     # from 6:30 to 21:00; it was due to land at 10:00
        self.assertEqual(self.asked, 15, "the last question is 13:30, over 3 hours after landing time")

    def test_one_broken_event_does_not_cost_the_others_their_alerts(self):
        sent, dep = [], DAY.replace(hour=8)
        flights = [{"flight_number": "AS1", "departure_time": "2025-05-19Tnonsense"},
                   {"flight_number": "AS2", "departure_time": dep.isoformat()}]
        m = load_drew(flights, {"AS2": status(dep, dep)}, sent)
        at(m, DAY.replace(hour=6, minute=30)); m.flight_check()
        self.assertEqual(sent, ["✅ *AS2 is on time*"])



class LiveFlightMatch(unittest.TestCase):
    """AviationStack labels every time +00:00; what it holds is the airport's own clock."""

    def setUp(self):
        install_stubs()
        path = os.path.join(AGENTS, "drew_parture")
        with isolated_modules(path=path, drop=("flight_tracker",)):
            self.ft = load_file(os.path.join(path, "flight_tracker.py"), "drew_tracker_under_test")

    def entry(self, dep, arr, dep_zone="America/Los_Angeles", arr_zone="America/New_York", **departure):
        return {"flight_status": "scheduled",
                "departure": {"iata": "LAX", "timezone": dep_zone, "scheduled": dep, "estimated": dep,
                              "actual": None, "delay": None, **departure},
                "arrival": {"iata": "JFK", "timezone": arr_zone, "scheduled": arr, "estimated": arr, "actual": None}}

    def find(self, entries, target):
        self.ft.requests = types.SimpleNamespace(get=lambda *a, **k: types.SimpleNamespace(
            status_code=200, json=lambda: {"data": entries}))
        return self.ft.parse_flight_status(self.ft.get_live_flight("WN1234", target))

    def test_airport_clock_and_the_right_one_of_two_departures(self):
        morning = self.entry("2025-05-19T07:45:00+00:00", "2025-05-19T16:05:00+00:00")
        evening = self.entry("2025-05-19T17:10:00+00:00", "2025-05-20T01:30:00+00:00")
        for entries in ([morning, evening], [evening, morning]):
            s = self.find(entries, DAY.replace(hour=7, minute=45))
            self.assertEqual(self.ft.format_time(s["scheduled_departure"]), "07:45 AM PT")
            self.assertEqual(self.ft.format_time(s["scheduled_arrival"]), "01:05 PM PT", "4:05 PM in New York")

    def test_real_utc_times_are_understood_too(self):
        s = self.find([self.entry("2025-05-19T14:45:00+00:00", "2025-05-19T20:05:00+00:00")], DAY.replace(hour=7, minute=45))
        self.assertEqual((s["scheduled_departure"].hour, s["scheduled_arrival"].hour), (7, 13))

    def test_a_flight_far_from_the_calendar_time_is_not_ours(self):
        self.assertIsNone(self.find([self.entry("2025-05-18T07:45:00+00:00", "2025-05-18T16:05:00+00:00")],
                                    DAY.replace(hour=7, minute=45)))
        self.assertIsNone(self.find([], DAY))

    def test_delay_is_worked_out_or_unknown(self):
        day = DAY.replace(hour=7, minute=45)
        late = self.entry("2025-05-19T07:45:00+00:00", "2025-05-19T16:05:00+00:00", estimated="2025-05-19T08:30:00+00:00")
        self.assertEqual(self.find([late], day)["delay_minutes"], 45)
        late["departure"]["estimated"] = None
        self.assertIsNone(self.find([late], day)["delay_minutes"])

    def test_the_key_stays_out_of_the_log(self):
        def down(url, params=None, **k):
            raise RuntimeError(f"failed: {url}?access_key={params['access_key']}&flight_iata=WN1")
        self.ft.AVIATIONSTACK_KEY = "SECRETKEY"
        self.ft.requests = types.SimpleNamespace(get=down)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(self.ft.get_live_flight("WN1", DAY))
        self.assertNotIn("SECRETKEY", out.getvalue())


class ReadingTheCalendar(unittest.TestCase):
    def setUp(self):
        install_stubs()
        path = os.path.join(AGENTS, "drew_parture")
        with isolated_modules(path=path, drop=("calendar_reader",)):
            self.cal = load_file(os.path.join(path, "calendar_reader.py"), "drew_calendar_under_test")
        self.shared = sys.modules["jarvis_core.flight_calendar"]
        self.saved = self.shared._service

    def tearDown(self):
        self.shared._service = self.saved

    def calendar(self, *pages):
        """A Google Calendar that hands out its events in these pages."""
        self.reads = []

        def listing(**k):
            self.reads.append(k)
            i = int(k["pageToken"] or 0)
            more = {"nextPageToken": str(i + 1)} if i + 1 < len(pages) else {}
            return types.SimpleNamespace(execute=lambda: {"items": pages[i], **more})
        service = types.SimpleNamespace(events=lambda: types.SimpleNamespace(list=listing))
        self.shared._service = lambda: service

    @staticmethod
    def flight(title, hours, length=2):
        start = datetime.now(PT) + timedelta(hours=hours)
        return {"id": title, "summary": title, "description": "x", "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": (start + timedelta(hours=length)).isoformat()}}

    def test_flights_on_later_pages_are_found(self):
        self.calendar([self.flight("Standup", 1)], [self.flight("Flight to Denver (UA 55)", 24 * 50)])
        self.assertEqual([f["flight_number"] for f in self.cal.get_upcoming_flights()], ["UA55"])

    def test_a_short_question_does_not_shorten_the_long_list(self):
        self.calendar([self.flight("Flight to Seattle (AS 1)", 24), self.flight("Flight to Denver (UA 55)", 24 * 50)])
        self.assertEqual(len(self.cal.get_upcoming_flights(days_ahead=7)), 1)
        self.assertEqual(len(self.cal.get_upcoming_flights()), 2)
        self.assertEqual(len(self.reads), 1, "one read serves both")

    def test_a_flight_that_landed_since_the_last_read_is_gone(self):
        self.calendar([self.flight("Flight to Seattle (AS 1)", -1)])
        self.assertEqual(len(self.cal.get_upcoming_flights()), 1, "still in the air")
        self.cal._upcoming[0]["arrival_time"] = (datetime.now(PT) - timedelta(minutes=5)).isoformat()
        self.assertEqual(self.cal.get_upcoming_flights(), [])

    def parse(self, title, description=""):
        return self.cal.parse_flight_from_event({"summary": title, "description": description,
                                                 "start": {"dateTime": "2025-05-20T07:45:00-07:00"}, "end": {}})

    def test_an_airline_name_alone_is_not_a_flight(self):
        for title in ("Dinner with the Alaska cousins", "Pay United credit card", "Frontier internet install",
                      "Spirit week at school", "American History exam", "United 2026 planning", "Dentist"):
            self.assertIsNone(self.parse(title), title)

    def test_what_is_a_flight(self):
        for title, description, number in [
                ("Flight to Seattle (AS 1234)", "", "AS1234"), ("AS 1234 LAX to SEA", "", "AS1234"),
                ("Flight home", "Delta DL 88", "DL88"), ("Alaska Airlines flight 24 to Portland", "", "AS24"),
                ("Trip to Seattle", "Alaska Airlines flight 1234", "AS1234"),
                ("Flight to London (BA 282)", "", "BA282"), ("Delta to Atlanta", "", ""), ("Flight to Boise", "", "")]:
            flight = self.parse(title, description)
            self.assertIsNotNone(flight, title)
            self.assertEqual(flight["flight_number"], number, title)

    def test_southwest_without_a_number_in_the_title_still_counts(self):
        self.calendar([self.flight("Southwest flight 88 to Denver", 5), self.flight("Southwest gas bill", 6)])
        self.assertEqual([f["flight_number"] for f in self.cal.get_upcoming_flights()], ["WN88"])


class SouthwestTitleParsing(unittest.TestCase):
    def parse(self, title, description=""):
        install_stubs()
        with isolated_modules(path=os.path.join(AGENTS, "drew_parture"), drop=("calendar_reader",)):
            cal = load_file(os.path.join(AGENTS, "drew_parture", "calendar_reader.py"), "drew_calendar_under_test")
        return cal.parse_southwest_flight({"summary": title, "description": description,
                                           "start": {"dateTime": "2025-05-19T08:00:00-07:00"}, "end": {}})

    def test_destination_from_city_or_code_no_guessed_origin(self):
        f = self.parse("Southwest WN 1234 to San Francisco")
        self.assertEqual((f["origin"], f["destination"]), ("", "SFO"))
        f = self.parse("Southwest WN 88 to DEN")
        self.assertEqual((f["origin"], f["destination"]), ("", "DEN"))
        f = self.parse("Southwest WN 7 to Chicago")
        self.assertEqual(f["destination"], "", "ambiguous metro areas are not guessed")

    def test_route_in_description_still_wins(self):
        f = self.parse("Southwest WN 1234", "LAX 08:00 - SFO 09:30")
        self.assertEqual((f["origin"], f["destination"]), ("LAX", "SFO"))


class NextFlightAnswer(unittest.TestCase):
    """"What's my next flight?" must say airline, destination city and departure time."""

    def load(self):
        install_stubs()
        path = os.path.join(AGENTS, "drew_parture")
        with isolated_modules(path=path, drop=("calendar_reader",)):
            cal = load_file(os.path.join(path, "calendar_reader.py"), "calendar_reader")
            agent = load_file(os.path.join(path, "agent.py"), "drew_agent_under_test")
        return cal, agent

    def parse(self, cal, title, description=""):
        return cal.parse_flight_from_event({"summary": title, "description": description,
                                            "start": {"dateTime": "2025-05-20T07:45:00-07:00"}, "end": {}})

    def test_alaska_event_gives_airline_name_number_and_destination(self):
        cal, _ = self.load()
        f = self.parse(cal, "Flight to Seattle (AS 1234)")
        self.assertEqual((f["airline_name"], f["flight_number"], f["destination"]),
                         ("Alaska Airlines", "AS1234", "SEA"))
        f = self.parse(cal, "Alaska Airlines AS 1234", "LAX to SEA")
        self.assertEqual((f["origin"], f["destination"]), ("LAX", "SEA"))

    def test_google_calendar_flight_event_format(self):
        # The format Google Calendar uses for flights it adds from booking
        # emails (made-up flight)
        cal, _ = self.load()
        f = cal.parse_flight_from_event({
            "summary": "Flight to Portland (AS 517)", "location": "Seattle SEA",
            "description": "Alaska Airlines flight 517\nSeattle SEA 14:10 (local time) - "
                           "Portland PDX 15:05 (local time)\n\nConfirmation number: TESTCF",
            "start": {"dateTime": "2025-03-14T14:10:00-07:00"}, "end": {"dateTime": "2025-03-14T15:05:00-07:00"}})
        self.assertEqual((f["flight_number"], f["airline_name"], f["origin"], f["destination"], f["confirmation"]),
                         ("AS517", "Alaska Airlines", "SEA", "PDX", "TESTCF"))

    def test_spoken_answer_has_time_and_city(self):
        cal, agent = self.load()
        f = self.parse(cal, "Flight to Seattle (AS 1234)")

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2025, 5, 17, 9, 0, tzinfo=PT)
        agent.datetime = FakeDT
        self.assertEqual(agent.format_flight_spoken(f),
                         "Your next flight is Alaska Airlines to Seattle, on Tuesday at 7:45 AM.")
        self.assertEqual(agent.format_flight_spoken(f, speaker="kenz"),
                         "Gio's next flight is Alaska Airlines to Seattle, on Tuesday at 7:45 AM.")


class FlightQuestions(unittest.TestCase):
    """Only the plain "when is my next flight" is answered without Claude."""

    def setUp(self):
        self.cal, self.agent = NextFlightAnswer().load()
        now = datetime.now(PT)

        def flight(city, code, hours, number="AS1234"):
            start = now + timedelta(hours=hours)
            return {"airline_name": "Alaska Airlines", "flight_number": number, "origin": "LAX", "destination": code,
                    "departure_time": start.isoformat(), "arrival_time": (start + timedelta(hours=2)).isoformat(),
                    "date": start.date().isoformat(), "title": city}
        self.flight = flight
        self.flights = [flight("Seattle", "SEA", 72), flight("Denver", "DEN", 240)]
        self.agent.get_upcoming_flights = lambda **k: self.flights
        self.asked = []

        def create(**k):
            self.asked.append(k)
            return fake_message("from Claude")
        self.agent.client = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
        self.agent.get_live_flight = lambda n, d: {"live": n}
        self.agent.parse_flight_status = lambda x: {
            "flight_status": "scheduled", "delay_minutes": 45, "actual_departure": None, "actual_arrival": None,
            "estimated_departure": DAY.replace(hour=8, minute=30), "estimated_arrival": None, "terminal": "6", "gate": ""}

    def test_plain_questions_are_answered_in_code(self):
        for q in ("when is my next flight", "What's my next flight?", "what time is my flight"):
            self.assertIn("Alaska Airlines to Seattle", self.agent.chat(q))
        self.assertEqual(self.agent.chat("do I have a flight tomorrow"), "You have no flight tomorrow.")
        self.assertEqual(self.agent.chat("when is his next flight tomorrow", speaker="kenz"), "Gio has no flight tomorrow.")
        self.flights = []
        self.assertEqual(self.agent.chat("when is Gio's next flight", speaker="kenz"), "Gio has no upcoming flights.")
        self.assertEqual(self.asked, [])

    def test_anything_more_specific_gets_the_whole_list(self):
        for q in ("what time is my flight to Denver", "what time does my flight land", "is my flight on time",
                  "do I have a flight on Friday", "what flights do I have"):
            self.assertEqual(self.agent.chat(q), "from Claude", q)
            self.assertIn("DEN", self.asked[-1]["messages"][-1]["content"])

    def test_an_empty_answer_is_never_passed_on(self):
        self.agent.client.messages.create = lambda **k: fake_message("")
        self.assertEqual(self.agent.chat("what flights do I have"), self.agent.llm.NO_ANSWER_TEXT)

    def test_the_flight_in_the_air_is_not_the_next_one(self):
        self.flights.insert(0, self.flight("Portland", "PDX", -1))
        self.assertIn("to Seattle", self.agent.chat("when is my next flight"))

    def test_live_status_only_when_asked_and_only_for_a_flight_that_is_close(self):
        def prompt(question):
            self.agent.chat(question)
            return self.asked[-1]["messages"][-1]["content"]
        self.assertNotIn("Live status", prompt("is my flight on time"), "three days away: nothing to look up")
        self.flights.insert(0, self.flight("Portland", "PDX", 3, number="AS9"))
        self.assertIn("Live status of AS9: scheduled, delay 45 min, leaves 08:30 AM PT, terminal 6.", prompt("is my flight on time"))
        self.assertNotIn("Live status", prompt("what flights do I have"))
        self.agent.parse_flight_status = lambda x: None
        self.assertIn("Live status of AS9: not available right now.", prompt("any delays today"))
        self.assertIn("never that it is on time", self.asked[-1]["system"])

    def test_each_person_is_spoken_to_as_themselves(self):
        self.agent.chat("what flights are coming up", speaker="kenz")
        self.assertIn("assistant for Kenz", self.asked[-1]["system"])
        self.agent.chat("what flights are coming up")
        self.assertIn("assistant for Gio", self.asked[-1]["system"])


class Service(unittest.TestCase):
    def setUp(self):
        install_stubs()
        os.environ.update(JARVIS_SECRET="s", GIO_CHAT_ID="11", KENZ_CHAT_ID="22", ALLOWED_CHAT_IDS="11,22")
        path = os.path.join(AGENTS, "drew_parture")
        with isolated_modules(path=path, drop=("calendar_reader", "flight_tracker", "agent")):
            self.m = load_file(os.path.join(path, "main.py"), "drew_service_under_test")

    def tearDown(self):
        for name in ("JARVIS_SECRET", "GIO_CHAT_ID", "KENZ_CHAT_ID", "ALLOWED_CHAT_IDS"):
            os.environ.pop(name, None)

    def test_through_jarvis(self):
        def ask(text):
            self.m.request = types.SimpleNamespace(headers={"X-Jarvis-Secret": "s"},
                                                   get_json=lambda: {"intent": text, "voice_mode": True})
            with self.m.app.app_context():
                out = self.m.jarvis_handler()
            return out if isinstance(out, dict) else out.get_json()
        self.m.chat = lambda *a, **k: "Two flights.\nVOICE|You have two flights."
        out = ask("any flights this week")
        self.assertEqual((out["response_text"], out["voice_text"]), ("Two flights.", "You have two flights."))
        self.m.chat = lambda *a, **k: 1 / 0
        self.assertEqual(ask("any flights this week")["status"], "error")

    def test_kenz_in_drews_own_chat_is_not_gio(self):
        said = []
        self.m.chat = lambda text, history, speaker: said.append(speaker) or "ok"
        self.m.send_telegram = lambda chat_id, text: True
        for chat_id in ("11", "22"):
            self.m.handle_telegram_update({"message": {"chat": {"id": chat_id}, "text": "when is the next flight"}})
        self.assertEqual(said, ["gio", "kenz"])


if __name__ == "__main__":
    unittest.main()
