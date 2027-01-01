"""The two sign-in scripts, against a made-up Google on this computer: for the
sheets and the calendar (agents/andy_mann/get_token.py) and for Nest
(agents/ray_mote/get_token.py). What they ask for, what happens to the old key,
and what they say when a sign-in can't be used."""
import contextlib
import io
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import parse_qsl, urlencode, urlsplit

from helpers import AGENTS, load_file

CLIENT = ("123.apps.googleusercontent.com", "GOCSPX-made-up")
NEST = ("456.apps.googleusercontent.com", "GOCSPX-nest")
SHEETS_BOX, CALENDAR_BOX = ("https://www.googleapis.com/auth/spreadsheets",
                            "https://www.googleapis.com/auth/calendar.readonly")
OLD, OLD_NEST = "1//0old-key", "1//0old-nest-link"


def thermostat(name, room):
    return {"type": "sdm.devices.types.THERMOSTAT", "traits": {"sdm.devices.traits.Info": {"customName": name}},
            "parentRelations": [{"displayName": room}]}


class Google:
    """Google's side: the apps it knows, the keys that work, who can open what."""

    def __init__(self):
        self.apps = dict([CLIENT, NEST])
        self.keys = {OLD: "ann@example.com", OLD_NEST: "ann@example.com"}
        self.switches_off = {OLD}               # what goes when any key of the app goes
        self.sheets = {"sheet-1": "ann@example.com"}
        self.homes = {"home-1": [thermostat("Upstairs", "Hallway"), {"type": "sdm.devices.types.DOORBELL"}]}
        self.codes, self.calls, self.down = {}, [], ()

    def answer(self, path, form, key):
        """(status, body), in the shape the real one uses."""
        self.calls.append(path)
        kind, _, name = path.strip("/").partition("/")
        if path in self.down:
            return 503, None
        if kind == "revoke":
            if form["token"] not in self.keys:
                return 400, {"error": "invalid_token"}
            for gone in self.switches_off:
                self.keys.pop(gone, None)
            self.codes.clear()                  # at worst, sign-ins that aren't finished go too
            return 200, {}
        if kind == "token":
            if self.apps.get(form["client_id"]) != form["client_secret"]:
                return 401, {"error": "invalid_client", "error_description": "The provided client secret is invalid."}
            if form["grant_type"] == "refresh_token":
                if form["refresh_token"] not in self.keys:
                    return 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
                return 200, {"access_token": "ya29.x"}
            who, boxes = self.codes.pop(form["code"], (None, None))
            if who is None:
                return 400, {"error": "invalid_grant", "error_description": "Malformed auth code."}
            new = f"1//0new-key-{len(self.calls)}"
            self.keys[new] = who
            return 200, {"access_token": who, "refresh_token": new, "scope": " ".join(boxes)}
        if kind == "calendar":
            return 200, {"summary": key}
        if kind == "nest" and name.removesuffix("/devices") in self.homes:
            return 200, {"devices": self.homes[name.removesuffix("/devices")]}
        if kind == "sheet" and self.sheets.get(name) == key:
            return 200, {"spreadsheetId": name}
        return 403, {"error": {"code": 403, "message": "The caller does not have permission"}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        form = dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
        key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        status, body = self.server.google.answer(urlsplit(self.path).path, form, key)
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b"<html>Service Unavailable</html>" if body is None else json.dumps(body).encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


class AtTheKeyboard(unittest.TestCase):
    """A made-up Google, a made-up home folder, and someone who types and pastes."""
    agent = here = None

    def setUp(self):
        self.google = Google()
        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.google = self.google
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.here = f"http://127.0.0.1:{server.server_port}"

        self.home = tempfile.mkdtemp()
        self.write(".jarvis_env", "# Ann's shared keys\nexport ANTHROPIC_API_KEY=sk-made-up   # it's for replies\n"
                   f"export GOOGLE_CLIENT_ID={CLIENT[0]}\nexport GOOGLE_CLIENT_SECRET='{CLIENT[1]}'\n"
                   f"export GOOGLE_REFRESH_TOKEN={OLD}\nexport JARVIS_SECRET=\"a b\"\n")
        for agent in ("andy_mann", "shawn_ping"):
            self.write(f"agents/{agent}/.env", "GOOGLE_SHEET_ID=sheet-1\n")
        self.write("agents/ray_mote/.env", f"NEST_PROJECT_ID=home-1\nNEST_CLIENT_ID={NEST[0]}\n"
                   f"NEST_CLIENT_SECRET={NEST[1]}\n# from get_token.py\nNEST_REFRESH_TOKEN={OLD_NEST}\n"
                   "NEST_ZONES=upstairs=Hallway, downstairs=Living Room\n")
        self.m = load_file(os.path.join(AGENTS, self.agent, "get_token.py"), f"{self.agent}_sign_in_under_test")

    def put(self, **names):
        for name, value in names.items():
            p = mock.patch.object(self.m, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, name, text):
        path = os.path.join(self.home, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def read(self, name):
        with open(os.path.join(self.home, name)) as f:
            return f.read()

    def mode(self, name):
        return oct(os.stat(os.path.join(self.home, name)).st_mode & 0o777)

    def link(self):
        """What the last link on the screen asks Google for."""
        return dict(parse_qsl(urlsplit(re.findall(r"^https://\S+$", self.screen.getvalue(), re.M)[-1]).query))

    def signs_in(self, who="ann@example.com", boxes=(SHEETS_BOX, CALENDAR_BOX)):
        """Someone opens the link, signs in, ticks these boxes and copies the last page's address."""
        def paste():
            asked = self.link()
            code = f"4/0made-up-{len(self.google.codes)}"
            self.google.codes[code] = (who, boxes)
            state = {"state": asked["state"]} if "state" in asked else {}
            return asked["redirect_uri"] + "/?" + urlencode({**state, "code": code, "scope": " ".join(boxes)})
        return paste

    def new_key(self):
        return next(k for k in self.google.keys if "new" in k)

    def run_it(self, *person):
        """Runs the script for someone who types these. What it said, and how it ended (None: well)."""
        typed = iter(person)
        self.screen = io.StringIO()

        def type_next(prompt=""):
            print(prompt)
            nxt = next(typed)
            if isinstance(nxt, type):
                raise nxt
            return nxt() if callable(nxt) else nxt
        with contextlib.redirect_stdout(self.screen), mock.patch("builtins.input", type_next), \
                mock.patch("getpass.getpass", lambda prompt: type_next(prompt + "(typed hidden)")):
            try:
                self.m.main()
                ended = None
            except (SystemExit, KeyboardInterrupt) as e:
                ended = str(e) or type(e).__name__
        self.assertEqual(list(typed), [], "typed more than it asked for")
        return self.screen.getvalue(), ended


class SheetsAndCalendar(AtTheKeyboard):
    agent = "andy_mann"

    def setUp(self):
        super().setUp()
        self.put(TOKEN=f"{self.here}/token", REVOKE=f"{self.here}/revoke", SHEET=f"{self.here}/sheet/",
                 CALENDAR=f"{self.here}/calendar?maxResults=1", ENV_FILE=os.path.join(self.home, ".jarvis_env"),
                 AGENTS=os.path.join(self.home, "agents"))

    def test_it_asks_for_sheets_and_reading_the_calendar_and_nothing_else(self):
        self.run_it("", self.signs_in())
        asked = self.link()
        self.assertEqual(set(asked["scope"].split()), {SHEETS_BOX, CALENDAR_BOX})
        self.assertEqual((asked["client_id"], asked["response_type"], asked["access_type"], asked["prompt"]),
                         (CLIENT[0], "code", "offline", "consent"))

    def test_the_new_key_takes_the_place_of_the_old_one(self):
        before = self.read(".jarvis_env")
        said, ended = self.run_it("", self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("signed in as ann@example.com", said)
        self.assertNotIn(OLD, self.google.keys, "the old key still works at Google")
        self.assertEqual(self.read(".jarvis_env"), before.replace(OLD, self.new_key()), "only that line may change")
        self.assertEqual(self.mode(".jarvis_env"), "0o600")
        self.assertEqual(sorted(os.listdir(self.home)), [".jarvis_env", "agents"], "no copy of the keys left behind")
        self.assertNotIn(self.new_key(), said)
        self.assertNotIn(CLIENT[1], said)
        self.assertNotIn("Nest", said)
        self.assertNotIn("Careful", said)

    def test_the_first_time(self):
        self.write(".jarvis_env", f"export GOOGLE_CLIENT_ID={CLIENT[0]}\nexport GOOGLE_CLIENT_SECRET={CLIENT[1]}\n")
        said, ended = self.run_it(self.signs_in())
        self.assertIsNone(ended)
        self.assertRegex(self.read(".jarvis_env"), r"\nexport GOOGLE_REFRESH_TOKEN=1//0new-key-\d+\n$")
        self.assertNotIn("/revoke", self.google.calls)
        self.assertNotIn("old key", said)
        self.assertNotIn("don't sign in yet", said)

    def test_the_example_file_filled_in(self):
        """An empty line, as in deploy/jarvis_env.example, is filled in and not doubled."""
        self.write(".jarvis_env", f"export GOOGLE_CLIENT_ID={CLIENT[0]}\nexport GOOGLE_CLIENT_SECRET={CLIENT[1]}\n"
                   "export GOOGLE_REFRESH_TOKEN=\nexport DEEPGRAM_API_KEY=\n")
        self.run_it(self.signs_in())
        self.assertEqual(self.read(".jarvis_env").count("GOOGLE_REFRESH_TOKEN"), 1)
        self.assertTrue(self.read(".jarvis_env").endswith("export DEEPGRAM_API_KEY=\n"))

    def test_a_key_that_stopped_working_is_simply_replaced(self):
        del self.google.keys[OLD]
        _, ended = self.run_it(self.signs_in())              # no Enter: there's nothing to lose
        self.assertIsNone(ended)
        self.assertNotIn(OLD, self.read(".jarvis_env"))

    def test_the_old_key_stays_until_the_link_has_shown_that_it_works(self):
        """Google refuses the sign-in when the client ID is of another type, and only the browser shows it."""
        before = self.read(".jarvis_env")
        said, ended = self.run_it(KeyboardInterrupt)
        self.assertEqual(ended, "KeyboardInterrupt")
        self.assertEqual(self.link()["client_id"], CLIENT[0])
        self.assertIn('Google says "Access blocked"? Stop with Ctrl+C', said)
        self.assertEqual(self.read(".jarvis_env"), before)
        self.assertIn(OLD, self.google.keys)

    def signs_in_too_early(self):
        """Someone who went on to the last page before pressing Enter."""
        self.early = self.signs_in()()
        return ""

    def test_someone_who_signs_in_before_the_old_key_is_off(self):
        """It happened the first time on a real Pi: the link was open, so why wait?"""
        said, ended = self.run_it(self.signs_in_too_early, self.signs_in())
        self.assertIsNone(ended)
        before, after = said.split("The old key is off")
        self.assertIn("but don't sign in yet", before)
        self.assertIn("Signed in already? Press Enter, and sign in again with the same link.", before)
        self.assertNotIn("Once more", after)
        self.assertIn(self.new_key(), self.read(".jarvis_env"))

    def test_the_address_of_a_sign_in_that_came_too_early(self):
        said, ended = self.run_it(self.signs_in_too_early, lambda: self.early, self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("Malformed auth code.\nOnce more, please:", said)
        self.assertIn(self.new_key(), self.read(".jarvis_env"))

    def test_the_error_page_at_the_end_is_announced(self):
        said, _ = self.run_it("", self.signs_in())
        self.assertLess(said.index("This site can't be reached"), said.index("Paste it here"))
        self.assertIn("nothing\n   is broken", said)

    def test_wrong_settings_stop_it_before_the_old_key_goes(self):
        self.write(".jarvis_env", self.read(".jarvis_env").replace(CLIENT[1], "GOCSPX-typo"))
        _, ended = self.run_it()
        self.assertIn("Nothing has changed", ended)
        self.assertIn("The provided client secret is invalid.", ended)
        self.assertIn(OLD, self.google.keys)

    def test_google_in_trouble_stops_it_before_the_sign_in(self):
        self.google.down = ("/revoke",)
        before = self.read(".jarvis_env")
        _, ended = self.run_it("")
        self.assertIn("Nothing has changed", ended)
        self.assertIn("503", ended)
        self.assertEqual(self.read(".jarvis_env"), before)

    def test_no_settings_yet(self):
        os.remove(os.path.join(self.home, ".jarvis_env"))
        _, ended = self.run_it()
        self.assertIn("First put GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET", ended)

    def test_a_box_left_out(self):
        said, ended = self.run_it("", self.signs_in(boxes=(SHEETS_BOX,)), self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("A box wasn't ticked. Jarvis also has to read your calendar.", said)
        self.assertEqual(said.count("Done"), 1)

    def test_a_key_that_opens_more_than_asked_for(self):
        """The reason for the new sign-in, so it looks at what Google really gave."""
        drive = "https://www.googleapis.com/auth/drive"
        said, ended = self.run_it("", self.signs_in(boxes=(SHEETS_BOX, CALENDAR_BOX, drive)))
        self.assertIsNone(ended)
        self.assertIn(f"Careful: this key opens more than Jarvis asked for: {drive}\n", said)

    def test_the_wrong_account(self):
        said, ended = self.run_it("", self.signs_in(who="bob@example.com"), self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("This account can't open Jarvis's spreadsheet. "
                      "Google says: The caller does not have permission", said)
        self.assertIn("signed in as ann@example.com", said)

    def test_one_dead_sheet_doesnt_hold_up_the_rest(self):
        self.write("agents/miles_ahead/.env", "GOOGLE_SHEET_ID=sheet-deleted\n")
        said, ended = self.run_it("", self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("the sheet of miles_ahead doesn't open", said)
        self.assertNotIn("andy_mann", said)

    def test_a_wrong_paste_is_asked_for_again(self):
        an_earlier_one = "http://localhost/?state=earlier&code=4/0x"
        said, ended = self.run_it("", "sheets.google.com", "", an_earlier_one, self.signs_in())
        self.assertIsNone(ended)
        self.assertEqual(said.count("That isn't the address of this sign-in."), 3)

    def test_saying_no_at_google(self):
        def cancel():
            return "http://localhost/?" + urlencode({"error": "access_denied", "state": self.link()["state"]})
        said, ended = self.run_it("", cancel, self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("Google says: access_denied.", said)

    def test_nest_goes_off_with_the_old_key(self):
        self.google.switches_off = {OLD, OLD_NEST}
        said, ended = self.run_it("", self.signs_in())
        self.assertIsNone(ended)
        self.assertIn("The link to your Nest thermostats is off too.", said)
        self.assertIn(f"python3 {self.home}/agents/ray_mote/get_token.py\n", said)


class Nest(AtTheKeyboard):
    agent = "ray_mote"

    def setUp(self):
        super().setUp()
        self.put(TOKEN=f"{self.here}/token", NEST=f"{self.here}/nest/",
                 ENV_FILE=os.path.join(self.home, "agents/ray_mote/.env"))

    def test_a_new_link_needs_only_the_sign_in(self):
        before = self.read("agents/ray_mote/.env")
        said, ended = self.run_it("www.google.com", self.signs_in(boxes=(self.m.SCOPE,)))
        self.assertIsNone(ended)
        self.assertEqual(said.count("That isn't the address of this sign-in."), 1)
        self.assertEqual(self.link()["scope"], "https://www.googleapis.com/auth/sdm.service")
        self.assertIn("  - Upstairs   room: Hallway\n", said)
        self.assertNotIn("(no name)", said, "a doorbell isn't a thermostat")
        self.assertEqual(self.read("agents/ray_mote/.env"), before.replace(OLD_NEST, self.new_key()))
        self.assertNotIn(self.new_key(), said)
        self.assertNotIn(NEST[1], said)

    def test_the_first_time_it_asks_for_the_ids_and_makes_the_file(self):
        os.remove(os.path.join(self.home, "agents/ray_mote/.env"))
        said, ended = self.run_it("home-1", NEST[0], NEST[1], self.signs_in(boxes=(self.m.SCOPE,)))
        self.assertIsNone(ended)
        self.assertRegex(said, r"client secret.*\(typed hidden\)")
        self.assertEqual(self.read("agents/ray_mote/.env"),
                         f"NEST_PROJECT_ID=home-1\nNEST_CLIENT_ID={NEST[0]}\nNEST_CLIENT_SECRET={NEST[1]}\n"
                         f"NEST_REFRESH_TOKEN={self.new_key()}\n", "systemd reads this file: no export")
        self.assertEqual(self.mode("agents/ray_mote/.env"), "0o600")
        self.assertNotIn(NEST[1], said)

    def test_nothing_is_saved_when_it_doesnt_work(self):
        before = self.read("agents/ray_mote/.env")
        _, ended = self.run_it("https://www.google.com/?code=4/0used")
        self.assertIn("nothing was saved. Google says: Malformed auth code.", ended)
        self.google.homes = {}
        _, ended = self.run_it(self.signs_in(boxes=(self.m.SCOPE,)))
        self.assertIn("nothing was saved. Google says: The caller does not have permission", ended)
        self.assertEqual(self.read("agents/ray_mote/.env"), before)


class SettingsFiles(unittest.TestCase):
    def test_read_as_the_shell_reads_them(self):
        from jarvis_core.sign_in import settings
        path = os.path.join(tempfile.mkdtemp(), ".jarvis_env")
        with open(path, "w") as f:
            f.write("# it's a comment with A=1\nexport B=two   # it's fine\nC='3 4'\n  export D=\"5\"\nE=6#7\nF=\n"
                    "G='never closed\nnot a setting\n")
        self.assertEqual(settings(path), {"B": "two", "C": "3 4", "D": "5", "E": "6#7", "F": ""})
        self.assertEqual(settings(path + "-missing"), {})


if __name__ == "__main__":
    unittest.main()
