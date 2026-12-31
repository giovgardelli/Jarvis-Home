"""Google auth check (agents/jarvis/main.py): the 6:30am alert names the
setting to fix in Google's own words, says when ~/.jarvis_env was edited but
not yet loaded, and /auth-check reports pass or fail."""
import os
import re
import tempfile
import time
import types
import unittest
from unittest import mock

from helpers import AGENTS, install_stubs, isolated_modules, load_file

SECRET = "GOCSPX-do-not-leak"


def load_jarvis_main():
    install_stubs()
    env = {"TELEGRAM_BOT_TOKEN": "test", "JARVIS_STATE_DB": os.path.join(tempfile.mkdtemp(), "state.db")}
    fakes = {"agent": types.SimpleNamespace(jarvis_respond=None)}
    with mock.patch.dict(os.environ, env), \
            isolated_modules(fakes, path=os.path.join(AGENTS, "jarvis"), drop=("speaker",)):
        return load_file(os.path.join(AGENTS, "jarvis", "main.py"), "jarvis_main_auth_under_test")


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body
        self.text = str(body)

    def json(self):
        if not isinstance(self.body, dict):
            raise ValueError("not JSON")
        return self.body


class GoogleAuthCheck(unittest.TestCase):
    def setUp(self):
        self.m = load_jarvis_main()
        self.sent = []
        self.m.send_message = lambda chat_id, text: self.sent.append(text)
        self.m.ENV_FILE = os.path.join(tempfile.mkdtemp(), ".jarvis_env")   # absent unless a test writes it
        self.calls = 0
        self.response = FakeResponse(200, {"access_token": "ya29.x", "expires_in": 3599})

        def post(url, data, timeout):
            self.calls += 1
            return self.response
        for p in (mock.patch.object(self.m, "requests", types.SimpleNamespace(post=post)),
                  mock.patch.object(self.m.time, "sleep", lambda s: None),
                  mock.patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "123.apps.googleusercontent.com",
                                               "GOOGLE_CLIENT_SECRET": SECRET,
                                               "GOOGLE_REFRESH_TOKEN": "1//0g-refresh",
                                               "GIO_CHAT_ID": "42"})):
            p.start()
            self.addCleanup(p.stop)

    def google_says(self, status_code, error, description=None):
        body = {"error": error}
        if description is not None:
            body["error_description"] = description
        self.response = FakeResponse(status_code, body)

    def check(self):
        ok, reason = self.m.check_google_auth()
        self.assertFalse(ok)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0], f"⚠️ Google auth check failed: {reason}")
        self.assertNotIn(SECRET, reason)
        return reason

    def test_valid_token_sends_nothing(self):
        self.assertEqual(self.m.check_google_auth(), (True, "token is valid"))
        self.assertEqual(self.sent, [])

    def test_client_not_found_points_at_the_client_id(self):
        self.google_says(401, "invalid_client", "The OAuth client was not found.")
        reason = self.check()
        self.assertTrue(reason.startswith("Google doesn't recognise `GOOGLE_CLIENT_ID`"), reason)
        self.assertIn('Google said: `invalid_client` "The OAuth client was not found."', reason)
        self.assertNotIn("SECRET", reason)

    def test_wrong_secret_points_at_the_secret(self):
        self.google_says(401, "invalid_client", "Unauthorized")
        reason = self.check()
        self.assertTrue(reason.startswith("`GOOGLE_CLIENT_SECRET` doesn't match `GOOGLE_CLIENT_ID`"), reason)

    def test_other_invalid_client_names_both(self):
        self.google_says(401, "invalid_client")
        reason = self.check()
        self.assertIn("`GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`", reason)
        self.assertTrue(reason.endswith("(Google said: `invalid_client`)"), reason)

    def test_token_from_another_client(self):
        self.google_says(400, "unauthorized_client", "Unauthorized")
        reason = self.check()
        self.assertIn("issued to a different OAuth client", reason)
        self.assertIn("sign in again, on the Pi: `python3 /", reason)

    def test_expired_token(self):
        self.google_says(400, "invalid_grant", "Token has been expired or revoked.")
        reason = self.check()
        script = re.search(r"sign in again, on the Pi: `python3 (/\S+)`", reason)[1]
        self.assertTrue(os.path.exists(script), "a command to paste, from any folder")
        self.assertIn("Token has been expired or revoked.", reason)

    def test_null_description_is_not_a_network_error(self):
        self.google_says(401, "invalid_client", None)
        self.response.body["error_description"] = None
        self.assertNotIn("network error", self.check())

    def test_google_outage_is_not_blamed_on_credentials(self):
        self.response = FakeResponse(503, "<html>Service Unavailable</html>")
        self.assertEqual(self.m.check_google_auth(),
                         (False, "Google server error 503 — transient, not our credentials"))
        self.assertEqual(self.calls, 3, "retries first")
        self.assertEqual(self.sent, [], "nothing to fix, so no message")

    def test_missing_env_var_skips_google(self):
        del os.environ["GOOGLE_CLIENT_SECRET"]
        reason = self.check()
        self.assertIn("missing on the Jarvis service: GOOGLE_CLIENT_SECRET", reason)
        self.assertEqual(self.calls, 0)

    def test_env_file_edited_after_start_says_restart(self):
        with open(self.m.ENV_FILE, "w") as f:
            f.write("GOOGLE_CLIENT_ID=new\n")
        self.m.STARTED_AT = time.time() - 3600
        self.google_says(401, "invalid_client", "The OAuth client was not found.")
        reason = self.check()
        self.assertIn("was edited", reason)
        self.assertIn("still using the old values", reason)
        self.assertIn("systemctl --user restart jarvis 'jarvis-*'", reason)

    def test_env_file_older_than_service_adds_no_note(self):
        with open(self.m.ENV_FILE, "w") as f:
            f.write("GOOGLE_CLIENT_ID=old\n")
        os.utime(self.m.ENV_FILE, (self.m.STARTED_AT - 3600, self.m.STARTED_AT - 3600))
        self.google_says(401, "invalid_client", "The OAuth client was not found.")
        self.assertNotIn("restart", self.check())

    def call_endpoint(self):
        with self.m.app.app_context():
            out = self.m.auth_check()
        body, status = out if isinstance(out, tuple) else (out, 200)
        if hasattr(body, "get_json"):   # real Flask on the Pi; the test stub returns the dict
            body = body.get_json()
        return status, body

    def test_endpoint_reports_ok(self):
        self.assertEqual(self.call_endpoint(), (200, {"status": "ok"}))

    def test_endpoint_reports_failure_and_reason(self):
        self.google_says(401, "invalid_client", "The OAuth client was not found.")
        status, body = self.call_endpoint()
        self.assertEqual(status, 503)
        self.assertEqual(body["status"], "failed")
        self.assertIn("GOOGLE_CLIENT_ID", body["reason"])


if __name__ == "__main__":
    unittest.main()
