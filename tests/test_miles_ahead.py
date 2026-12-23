"""Miles Ahead: which calendar flights get fare tracking, the daily check and
its alerts, and pausing, resuming and listing flights."""
import os
import types
import unittest
from datetime import timedelta
from unittest import mock

from helpers import AGENTS, FakeSheet, install_stubs, isolated_modules, load_file
from router_under_test import get_router

install_stubs()
from jarvis_core.config import today  # noqa: E402

MILES = os.path.join(AGENTS, "miles_ahead")


def load_calendar():
    install_stubs()
    with isolated_modules(path=MILES, drop=("calendar_reader",)):
        return load_file(os.path.join(MILES, "calendar_reader.py"), "miles_calendar_under_test")


def event(title, description=""):
    return {"summary": title, "description": description,
            "start": {"dateTime": "2025-05-20T07:45:00-07:00"}, "end": {}}


class TrackedFlightParsing(unittest.TestCase):
    def test_southwest_is_tracked(self):
        cal = load_calendar()
        f = cal.parse_tracked_flight(event("Southwest WN 1234", "LAX 08:00 - SFO 09:30"))
        self.assertEqual((f["flight_number"], f["airline"], f["origin"], f["destination"]),
                         ("WN1234", "Southwest", "LAX", "SFO"))
        f = cal.parse_tracked_flight(event("Flight to Denver (WN 88)", "Burbank BUR to Denver DEN"))
        self.assertEqual((f["origin"], f["destination"]), ("BUR", "DEN"))
        f = cal.parse_tracked_flight(event("WN 7 OAK to SAN"))
        self.assertEqual((f["origin"], f["destination"]), ("OAK", "SAN"), "route from title codes")
        f = cal.parse_tracked_flight(event("WN 7 LAX to ABQ"))
        self.assertEqual((f["origin"], f["destination"]), ("LAX", "ABQ"))
        self.assertIsNone(cal.parse_tracked_flight(event("WN 7 LAX to HDN")), "an airport it doesn't know isn't guessed")

    def test_the_usual_route_is_a_setting(self):
        """"Flight to Baltimore" doesn't say where from: no guessing, unless told."""
        for setting, title, route in (
                ("", "Flight to Baltimore (WN 7)", None), ("", "Flight to San Francisco (WN 7)", None),
                ("BOS-BWI", "Flight to Baltimore (WN 7)", ("BOS", "BWI")), ("bos-bwi", "WN 7 to BOS", ("BWI", "BOS")),
                ("BOS-BWI", "Flight to Denver (WN 7)", None), ("BOS", "Flight to Boston (WN 7)", None)):
            with mock.patch.dict(os.environ, {"USUAL_ROUTE": setting}):
                f = load_calendar().parse_tracked_flight(event(title))
            self.assertEqual(f and (f["origin"], f["destination"]), route, (setting, title))

    def test_alaska_and_other_airlines_are_not_price_tracked(self):
        # No credit on Alaska Saver fares, so only Drew Parture tracks them (delays etc.)
        cal = load_calendar()
        self.assertIsNone(cal.parse_tracked_flight(event("Flight to Seattle (AS 1234)", "LAX to SEA")))
        self.assertFalse(cal._is_tracked_title("Flight to Seattle (AS 1234)"))
        self.assertIsNone(cal.parse_tracked_flight(event("Delta DL 400", "LAX 08:00 - JFK 16:30")))
        self.assertIsNone(cal.parse_tracked_flight(event("Flight to Denver (WN 88)")),
                          "no route → can't price it")
        self.assertTrue(cal._is_tracked_title("Flight to Denver (WN 88)"))
        self.assertFalse(cal._is_tracked_title("Dentist"))


MODULES = ("calendar_reader", "scraper", "sheets", "checker", "flight_words", "rebooked")
COLUMNS = ["Flight", "Date", "Route", "Departure", "Confirmation", "Paid Price", "Last Checked", "Status", "Cheaper Found"]


class PriceCheck(unittest.TestCase):
    """The daily check against an in-memory sheet, calendar and Google Flights."""

    def setUp(self):
        install_stubs()
        with isolated_modules(path=MILES, drop=MODULES):
            import checker
            import sheets
            self.main = load_file(os.path.join(MILES, "main.py"), "miles_main_under_test")
        self.checker, self.sheets = checker, sheets
        self.day = today() + timedelta(days=20)
        self.sheet = FakeSheet(COLUMNS, [])
        sheets._flights = lambda: self.sheet
        self.calendar, self.fares, self.searches = [], [], []
        checker.get_tracked_flights = lambda days_ahead=60: self.calendar

        def fares(origin, destination, date_str):
            self.searches.append(f"{origin}-{destination}")
            return self.fares
        checker.get_google_flights = fares
        self.sent = []
        self.main.send_telegram = lambda chat_id, text: self.sent.append(text) or True
        self.main.ALLOWED_CHAT_IDS = ["1"]

    def book(self, number="WN1234", paid=200, last="", status="Pending", route="LAX-SFO", on=None):
        """A flight that is on the calendar and in the sheet."""
        day = (on or self.day).isoformat()
        origin, destination = route.split("-")
        departs = f"{day}T07:45:00-07:00"
        self.calendar.append({"flight_number": number, "date": day, "origin": origin, "destination": destination,
                              "departure_time": departs, "confirmation": ""})
        self.sheet.rows.append([number, day, route, departs, "", paid, last, status, ""])

    def fare(self, number, time, price, airline="Southwest"):
        self.fares.append({"flight": number, "airline": airline, "departs": f"{self.day} {time}", "price": price})

    def cell(self, column, row=0):
        return self.sheet.rows[row][COLUMNS.index(column)]

    def test_only_southwest_fares_count(self):
        self.book()
        self.fare("AS 900", "08:00", 99, "Alaska")
        self.fare("WN 1234", "07:45", 160)
        alerts, summary = self.checker.run_daily_check()
        self.assertEqual(summary, {"checked": 1, "deals": 1})
        self.assertIn("now: *$160* (save *$40*)", alerts[0])
        self.assertIn("Rebook on southwest.com", alerts[0])
        self.assertEqual((self.cell("Cheaper Found"), self.cell("Last Checked")), ("Yes", today().strftime("%m/%d/%Y")))

    def test_departure_times_are_compared_on_the_airports_clock(self):
        # 7:45 Pacific on the calendar is 9:45 in Nashville, where the fare list is
        self.book(route="BNA-LAX")
        self.fare("WN 1234", "09:45", 120)
        self.fare("WN 9", "07:45", 90)      # two hours from the booked flight
        alerts, _ = self.checker.run_daily_check()
        self.assertIn("now: *$120*", alerts[0])

    def test_a_price_typed_by_hand(self):
        for paid, saved in (("$200", "$80"), ("200.40", "$80.40"), ("$1,200", "$1080")):
            self.sheet.rows, self.calendar, self.fares = [], [], []
            self.book(paid=paid)
            self.fare("WN 1234", "07:45", 120)
            alerts, _ = self.checker.run_daily_check()
            self.assertIn(f"(save *{saved}*)", alerts[0], paid)

    def test_a_new_flight_is_added_under_the_right_columns(self):
        self.book()
        self.sheet.rows, self.sheet.headers = [], ["Flight", "Date", "Status", "Paid Price", "Notes"]
        self.fare("WN 1234", "07:45", 143)
        alerts, _ = self.checker.run_daily_check()
        self.assertEqual(self.sheet.rows, [["WN1234", self.day.isoformat(), "Pending", 143, ""]])
        self.assertIn("Price saved: *$143*", alerts[0])

    def test_a_new_flight_whose_fare_is_not_listed_asks_for_the_price(self):
        self.book()
        self.sheet.rows = []
        self.fare("WN 77", "09:00", 120)
        alerts, _ = self.checker.run_daily_check()
        self.assertIn(f'watch it: "paid $150 for SFO {self.day:%b} {self.day.day}"', alerts[0])
        self.assertEqual((self.cell("Paid Price"), self.cell("Last Checked")), ("", ""))
        self.assertEqual(self.checker.run_daily_check()[0], [], "asked once, not every day")

    def test_no_answer_about_a_new_flight_is_tried_again(self):
        self.book()
        self.sheet.rows, self.fares = [], None
        self.assertEqual(self.checker.run_daily_check()[0], [])
        self.assertEqual(self.sheet.rows, [], "still new tomorrow")

    def test_a_missing_column_does_not_stop_the_check(self):
        self.book()
        self.book("WN5")
        self.sheet.headers = COLUMNS[:8]
        self.sheet.rows = [r[:8] for r in self.sheet.rows]
        self.fare("WN 1234", "07:45", 300)
        self.assertEqual(self.checker.run_daily_check()[1], {"checked": 2, "deals": 0})

    def test_flights_gone_from_the_calendar_are_done(self):
        self.book()
        self.book("WN5", status="Paused")
        self.book("WN6", on=today() + timedelta(days=80))
        self.calendar.clear()
        self.checker.run_daily_check()
        self.assertEqual([r[7] for r in self.sheet.rows], ["Done", "Paused", "Pending"],
                         "80 days out is beyond what was read, so it isn't missing")

    def test_the_sheet_is_read_sparingly(self):
        reads = []
        for name in ("get_all_records", "get_all_values"):
            real = getattr(self.sheet, name)
            setattr(self.sheet, name, lambda real=real: reads.append(1) or real())
        for i in range(6):
            self.book(f"WN{i}00")
        self.fare("WN 100", "07:45", 300)
        self.checker.run_daily_check()
        self.assertEqual(len(reads), 7, "once, and once per flight to save the result (Google allows 60 a minute)")

    def test_asking_for_a_check_checks_everything(self):
        yesterday = (today() - timedelta(days=1)).strftime("%m/%d/%Y")
        self.book(last=yesterday)
        self.fare("WN 1234", "07:45", 120)
        self.main.daily_check()
        self.assertEqual((self.sent, self.searches), ([], []), "the daily check looks every 3 days")
        self.main.handle_telegram_update({"message": {"chat": {"id": "1"}, "text": "check"}})
        self.assertEqual(self.searches, ["LAX-SFO"])
        self.assertIn("Found a Deal", self.sent[-1])

    def test_a_check_that_could_not_run_says_so(self):
        self.checker.get_tracked_flights = lambda **k: 1 / 0
        self.main.daily_check()
        self.assertIn("price check didn't run", self.sent[0])


class Requests(unittest.TestCase):
    """What Miles does with a sentence, and what it answers."""

    def setUp(self):
        install_stubs()
        os.environ["JARVIS_SECRET"] = "s"
        with isolated_modules(path=MILES, drop=MODULES):
            import rebooked
            self.main = load_file(os.path.join(MILES, "main.py"), "miles_requests_under_test")
        rebooked.get_flights = lambda: self.flights
        year = today().year + 1
        self.flights = [
            {"Flight": "WN1234", "Date": f"{year}-10-28", "Route": "LAX-SFO", "Status": "Pending", "Paid Price": 200},
            {"Flight": "WN88", "Date": f"{year}-11-14", "Route": "LAX-DEN", "Status": "Paused", "Paid Price": "$150"},
            {"Flight": "WN1234", "Date": f"{year}-11-28", "Route": "LAX-SFO", "Status": "", "Paid Price": ""},
            {"Flight": "WN5", "Date": f"{year}-10-01", "Route": "LAX-OAK", "Status": "Done", "Paid Price": 90},
            {"Flight": "WN6", "Date": "2020-10-01", "Route": "LAX-OAK", "Status": "Pending", "Paid Price": 90}]
        self.set = []
        self.main.get_flights = lambda: self.flights
        self.main.set_flight_status = lambda n, d, s: self.set.append((n, d[5:], s)) or True
        self.main.price_check = lambda everything=False: [f"checked everything={everything}"]

    def tearDown(self):
        os.environ.pop("JARVIS_SECRET", None)

    def say(self, text):
        self.set.clear()
        return list(self.main.handle_command(text))[-1]

    def test_pause_and_resume(self):
        first, second, denver = ("WN1234", "10-28"), ("WN1234", "11-28"), ("WN88", "11-14")
        for text, flights, status in [
                ("pause tracking WN1234", [first, second], "Paused"), ("pause WN 1234 on november 28", [second], "Paused"),
                ("stop tracking my flight on the 14th", [denver], "Paused"), ("pause 10/28", [first], "Paused"),
                ("pause everything", [first, denver, second], "Paused"),
                ("pause everything except Denver", [first, second], "Paused"), ("unpause WN88", [denver], "Pending"),
                ("resume monitoring the 14th", [denver], "Pending"), ("start tracking wn88 again", [denver], "Pending"),
                ("resume the 28th of October", [first], "Pending"), ("pause the Denver flight", [denver], "Paused"),
                ("stop tracking Denver, I rebooked it", [denver], "Paused")]:
            self.say(text)
            self.assertEqual(self.set, [(*f, status) for f in flights], text)

    def test_a_question_changes_nothing(self):
        for text in ("did you pause WN1234?", "why did you stop tracking WN1234", "is WN88 paused"):
            self.assertIn("Tracked Flights", self.say(text), text)
            self.assertEqual(self.set, [], text)

    def test_a_flight_that_is_not_there(self):
        for text in ("pause WN999", "pause the 3rd", "pause october 14", "pause WN5", "pause WN1234 on october 14",
                     "pause the Seattle flight"):
            self.assertIn("couldn't find that flight", self.say(text), text)
            self.assertEqual(self.set, [], text)
        self.main.set_flight_status = lambda *a: False
        self.assertIn("I couldn't change *WN88*", self.say("pause WN88"))

    def test_the_only_flight_needs_no_name(self):
        self.flights = self.flights[1:2]
        self.say("resume tracking my flight")
        self.assertEqual(self.set, [("WN88", "11-14", "Pending")])

    def test_check_list_and_help(self):
        for text in ("check the flights now", "check my Southwest prices", "any price drops on my flights",
                     "is there a cheaper fare to SF"):
            self.assertEqual(self.say(text), "checked everything=True", text)
        for text in ("list my tracked flights", "which flights are you tracking"):
            out = self.say(text)
            self.assertEqual(out.count("Paid:"), 3, "cancelled and past flights are left out")
            self.assertIn("Paid: $150 |", out)
            self.assertIn("Paid: $? | 🟢 Pending", out)
        self.assertIn("Commands", self.say("hello"))

    def test_jarvis_endpoint(self):
        def ask(text, secret="s"):
            self.main.request = types.SimpleNamespace(headers={"X-Jarvis-Secret": secret}, get_json=lambda: {"intent": text})
            return self.main.jarvis_handler()
        self.assertEqual(ask("check my prices"), {"response_text": "checked everything=True"})
        self.assertEqual(ask("list", secret="")[1], 401)
        self.main.get_flights = lambda: 1 / 0
        self.assertEqual(ask("list")["status"], "error")

    def test_the_persons_own_words_decide_whether_it_is_a_question(self):
        """Jarvis passes on Claude's one-sentence reading of the request too."""
        def ask(intent, said):
            self.set.clear()
            self.main.request = types.SimpleNamespace(
                headers={"X-Jarvis-Secret": "s"},
                get_json=lambda: {"intent": intent, "params": {"original_message": said}})
            return self.main.jarvis_handler()["response_text"]
        self.assertIn("Tracked Flights", ask("Pause WN88", "did you pause the Denver one?"))
        self.assertEqual(self.set, [])
        self.assertIn("Paused", ask("Pause flight WN88", "pause that one"))
        self.assertEqual(self.set, [("WN88", "11-14", "Paused")])


class Rebooked(unittest.TestCase):
    """"Rebooked Denver Feb 3 at $120": several deals can be open at once."""

    def setUp(self):
        install_stubs()
        os.environ["JARVIS_SECRET"] = "s"
        with isolated_modules(path=MILES, drop=MODULES):
            import checker
            import rebooked
            import sheets
            self.main = load_file(os.path.join(MILES, "main.py"), "miles_rebooked_under_test")
        self.checker, self.rebooked = checker, rebooked
        year = today().year + 1
        self.sheet = FakeSheet(COLUMNS, [
            ["WN1234", f"{year}-01-11", "LAX-SFO", "", "", 200, "", "", "Yes"],
            ["WN567", f"{year}-01-14", "SFO-LAX", "", "", 180, "", "Pending", "Yes"],
            ["WN88", f"{year}-02-03", "LAX-DEN", "", "", "$150", "", "", "Yes"],
            ["WN1234", f"{year}-01-25", "LAX-SFO", "", "", 210, "", "", "No"],
            ["WN90", f"{year}-02-07", "DEN-LAX", "", "", 140, "", "Paused", "No"]])
        sheets._flights = lambda: self.sheet
        self.deals = {("WN1234", f"{year}-01-11"): 120, ("WN567", f"{year}-01-14"): 99, ("WN88", f"{year}-02-03"): 101.5}
        self.sent = []
        self.main.send_telegram = lambda chat_id, text: self.sent.append(text) or True
        self.main.ALLOWED_CHAT_IDS = ["1", "2"]
        self.fresh()

    def tearDown(self):
        os.environ.pop("JARVIS_SECRET", None)

    def fresh(self, deals=None):
        for row, paid in zip(self.sheet.rows, (200, 180, "$150", 210, 140)):
            row[5] = paid
        self.checker.deals.clear()
        self.checker.deals.update(self.deals if deals is None else deals)
        self.rebooked._pending.clear()

    def say(self, *texts, chat="1", alert=None):
        """What Miles answers to the last of these, and the prices that changed: {"02-03": 120}."""
        before = [row[5] for row in self.sheet.rows]
        for text in texts:
            message = {"chat": {"id": chat}, "text": text, **({"reply_to_message": {"text": alert}} if alert else {})}
            self.main.handle_telegram_update({"message": message})
        return self.sent[-1], {row[1][5:]: row[5] for row, was in zip(self.sheet.rows, before) if row[5] != was}

    def test_finds_the_flight_by_number_date_or_city(self):
        for text, flight, price in [
                ("rebooked Denver at $120", "02-03", 120), ("Rebooked WN88 at 120", "02-03", 120),
                ("rebooked DEN Feb 3 at $101.50", "02-03", 101.5), ("rebooked 2/3 $99", "02-03", 99),
                ("I rebooked the flight on the 3rd for 99 dollars", "02-03", 99),
                ("rebooked my flight to San Francisco on January 25th for $133", "01-25", 133),
                ("rebooked WN 1234 on 1/25 at $130", "01-25", 130), ("rebooked LAX to SFO 11 Jan 110$", "01-11", 110),
                ("rebooked the flight from Denver at $88", "02-07", 88), ("rebooked Denver feb 7 at 88", "02-07", 88),
                ("rebooked 567 at 77", "01-14", 77), ("rebooked LA on the 14th at $1,020", "01-14", 1020)]:
            self.fresh()
            reply, changed = self.say(text)
            self.assertEqual(changed, {flight: price}, f"{text}: {reply}")

    def test_the_reply(self):
        reply, _ = self.say("rebooked Denver at $120")
        self.assertEqual(reply, "✅ *WN88* to Denver on February 3: you paid *$120* (was $150). I'll tell you if it drops again.")
        self.assertEqual(self.sheet.rows[2][8], "No", "Cheaper Found")
        self.assertNotIn(("WN88", self.sheet.rows[2][1]), self.checker.deals)
        self.assertIn("I'll stop checking it", self.say("rebooked SFO at $49")[0])
        self.assertIn("It's still paused", self.say("rebooked WN90 at $99")[0])

    def test_other_ways_to_say_it(self):
        for text in ("I paid $120 for Denver", "paid 120 for WN88", "got the Denver one for 120", "Denver 120",
                     "yes, Denver for $120", "ended up paying 120 for Denver", "switched to the $120 one, Denver",
                     "rebooked Denver from $150 to $120", "rebooked Denver, saved $30, it's $120 now", "done, Denver at 120",
                     "rebooked Denver, one stop, confirmation AB12C3, $120", "can you note that I rebooked Denver at $120?",
                     "set the price of WN88 to $120", "Rebooked Denver at 7:45 am, 120 dollars for 2 people"):
            self.fresh()
            reply, changed = self.say(text)
            self.assertEqual(changed, {"02-03": 120}, f"{text}: {reply}")

    def test_what_changes_nothing(self):
        self.main.price_check = lambda everything=False: ["checked"]
        for text in ("I haven't rebooked Denver yet", "I'll rebook Denver at $99", "rebook Denver at $99", "book Denver at $99",
                     "did I rebook Denver at $99?", "Denver rebooked?", "tell me when Denver drops below $99",
                     "the price of Denver dropped to $99", "any fares under $99 to Denver", "Denver leaves at 1045",
                     "set a price alert for Denver at $99", "I want to get Denver rebooked", "got it 👍", "list", "check",
                     "rebooked Seattle at $99", "rebooked WN999 at $99", "rebooked Denver on March 5 at $99"):
            self.fresh()
            self.assertEqual(self.say(text)[1], {}, f"{text}: {self.sent[-1]}")
        self.assertIn("couldn't find that flight", self.say("rebooked Seattle at $99")[0])
        self.assertIn("I can't book flights myself", self.say("rebook Denver at $99")[0])

    def test_asks_which_when_it_fits_more_than_one(self):
        question = "Which flight: San Francisco on January 11, Los Angeles on January 14 or Denver on February 3?"
        for answer, flight in (("Denver", "02-03"), ("the 14th", "01-14"), ("the second one", "01-14"), ("the 3rd", "02-03"),
                               ("the last one", "02-03"), ("WN1234", "01-11"), ("the one to SF", "01-11")):
            self.fresh()
            self.assertEqual(self.say("rebooked at $90")[0], question)
            self.assertEqual(self.say(answer)[1], {flight: 90}, answer)
        self.fresh({})
        self.assertEqual(self.say("rebooked SFO at $90")[0],
                         "Which flight: San Francisco on January 11 or San Francisco on January 25?")
        self.assertEqual(self.say("rebooked at $90")[0], "Which flight? Tell me its city and date.", "no deal to go by: five")

    def test_the_question_waits_in_its_own_chat_and_not_forever(self):
        self.say("rebooked at $90")
        self.assertEqual(self.say("Denver", chat="2")[1], {})
        self.assertEqual(self.say("list")[1], {}, "a new request")
        self.assertEqual(self.say("Denver")[1], {}, "…which ends the question")
        self.assertIn("left the price as it was", self.say("rebooked at $90", "never mind")[0])
        self.say("rebooked at $90")
        self.rebooked._pending["1"]["expires"] = 0
        self.assertEqual(self.say("Denver")[1], {})

    def test_no_price_means_the_one_in_the_alert(self):
        reply, changed = self.say("rebooked Denver")
        self.assertEqual(changed, {"02-03": 101.5})
        self.assertIn('the fare I found. If you paid something else: "paid $125 for DEN Feb 3"', reply)
        self.assertEqual(self.say("paid $125 for DEN Feb 3")[1], {"02-03": 125})

    def test_asks_for_the_price_when_it_cant_know(self):
        question = "What did you pay for Denver on February 3, in dollars?"
        for deals, text in (({}, "rebooked Denver"), (None, "rebooked Denver for 8,500 points"),
                            (None, "I paid $200 and rebooked Denver at $120")):
            for answer in ("110", "it was $110", "110 dollars"):
                self.fresh(deals)
                self.assertEqual(self.say(text)[0], question)
                self.assertEqual(self.say(answer)[1], {"02-03": 110}, answer)
        self.fresh()
        self.assertIn("One at a time, please. Which flight:", self.say("rebooked Denver at $99 and SFO at $88")[0])
        self.assertEqual(self.say("Denver")[0], question, "$99 or $88?")

    def test_a_telegram_reply_to_the_alert(self):
        year = today().year + 1
        alert = (f"✈️ Miles Ahead Found a Deal!\n\nWN1234 · LAX→SFO\n📅 {year}-01-25\n💰 You paid: $210\n"
                 "✅ Same route now: $131 (save $79)")
        for text, price in (("rebooked", 131), ("Done!", 131), ("$125", 125), ("125", 125), ("got it for 125", 125)):
            self.fresh()
            self.assertEqual(self.say(text, alert=alert)[1], {"01-25": price}, text)
        for text in ("not worth it for $79", "ok", "still $131?"):
            self.fresh()
            self.assertEqual(self.say(text, alert=alert)[1], {}, text)

    def test_a_stranger_changes_nothing(self):
        self.sent.append("")
        self.assertEqual(self.say("rebooked Denver at $1", chat="666"), ("", {}))

    def test_a_flight_that_left_the_sheet(self):
        self.rebooked.update_flight = lambda *a: False
        self.assertIn("no longer in the sheet", self.say("rebooked Denver at $99")[0])

    def ask(self, intent, said, chat=0):
        self.main.request = types.SimpleNamespace(headers={"X-Jarvis-Secret": "s"}, get_json=lambda: {
            "intent": intent, "params": {"original_message": said}, "requester_chat_id": chat})
        return self.main.jarvis_handler()

    def test_through_jarvis(self):
        out = self.ask("Rebooked flight at $90", "I rebooked my flight at $90")
        self.assertEqual((out["status"], out["voice_text"]), ("question", out["response_text"]))
        router = get_router()
        for answer in ("Denver", "the second one", "the 3rd", "February 3rd", "WN88", "SF"):
            self.assertTrue(router._contains(answer, out["answers"]), answer)
        self.assertEqual(self.ask("Denver", "Denver")["voice_text"],
                         "Got it, $90 for Denver on February 3. I'll tell you if it drops again.")
        out = self.ask("Rebooked the Denver flight (WN88) on February 3 at $85", "I got that one for 85")
        self.assertEqual((out["status"], self.sheet.rows[2][5]), ("done", 85), "Claude knows which one 'that' is")
        self.assertEqual(self.ask("Rebook the Denver flight", "rebook the Denver one")["status"], "error")

    def test_after_the_alert_the_same_deal_isnt_repeated(self):
        day = self.sheet.rows[2][1]
        self.checker.get_tracked_flights = lambda days_ahead=60: [
            {"flight_number": row[0], "date": row[1], "origin": "", "destination": ""} for row in self.sheet.rows]
        self.checker.get_google_flights = lambda origin, destination, date: [
            {"flight": "WN 88", "airline": "Southwest", "departs": f"{day} 07:45", "price": 110}] if date == day else []
        alerts, _ = self.checker.run_daily_check(everything=True)
        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].endswith('👉 Rebook on southwest.com, then tell me: "rebooked DEN Feb 3 at $110"'))
        self.assertEqual(self.say("rebooked DEN Feb 3 at $110")[1], {"02-03": 110})
        self.assertEqual(self.checker.run_daily_check(everything=True)[0], [])


class FlightNumberMatch(unittest.TestCase):
    def test_exact_number_not_substring(self):
        install_stubs()
        with isolated_modules(path=MILES, drop=("scraper",)):
            scraper = load_file(os.path.join(MILES, "scraper.py"), "miles_scraper_under_test")
        self.assertTrue(scraper.same_flight("WN 1234", "WN1234"))
        self.assertTrue(scraper.same_flight("1234", "WN1234"))
        self.assertFalse(scraper.same_flight("WN 123", "WN1234"))
        self.assertFalse(scraper.same_flight("AS 1234", "WN1234"))


if __name__ == "__main__":
    unittest.main()
