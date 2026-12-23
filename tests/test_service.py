"""jarvis_core/service.py: what all seven agents use to send Telegram messages,
check the shared secret and keep keys out of the logs."""
import contextlib
import io
import os
import types
import unittest
from unittest import mock

from helpers import install_stubs

install_stubs()

from jarvis_core import service  # noqa: E402

TOKEN = "123456:AAabc-DEF_ghi"


class Telegram:
    """Stands in for `requests` and answers like Telegram's sendMessage."""

    class exceptions:
        class RequestException(Exception):
            pass

    def __init__(self, bad_markdown=False, down=False, blocked=False):
        self.sent, self.bad_markdown, self.down, self.blocked = [], bad_markdown, down, blocked

    def post(self, url, json, timeout):
        if self.down:
            raise self.exceptions.RequestException(f"HTTPSConnectionPool: Max retries exceeded with url: {url}")
        if self.blocked:
            return types.SimpleNamespace(status_code=403, text="Forbidden: bot was blocked by the user")
        too_long = len(json["text"].encode("utf-16-le")) // 2 > 4096
        if too_long or (self.bad_markdown and "parse_mode" in json):
            return types.SimpleNamespace(status_code=400, text="Bad Request")
        self.sent.append(json)
        return types.SimpleNamespace(status_code=200, text="ok")


def send(telegram, text, chat="1", token=TOKEN):
    """(result, what was logged)"""
    log = io.StringIO()
    with mock.patch.object(service, "requests", telegram), contextlib.redirect_stdout(log):
        return service.send_telegram(token, chat, text), log.getvalue()


class SendTelegram(unittest.TestCase):
    def test_a_message_goes_out_formatted(self):
        t = Telegram()
        self.assertEqual(send(t, "*Hi*"), (True, ""))
        self.assertEqual(t.sent, [{"chat_id": "1", "text": "*Hi*", "parse_mode": "Markdown"}])

    def test_formatting_telegram_cant_read_goes_out_plain(self):
        t = Telegram(bad_markdown=True)
        self.assertEqual(send(t, "gate_change for WN100"), (True, ""))
        self.assertEqual(t.sent, [{"chat_id": "1", "text": "gate_change for WN100"}])

    def test_a_long_message_goes_out_in_pieces(self):
        t = Telegram()
        lines = [f"• item number {n}" for n in range(400)]
        self.assertTrue(send(t, "\n".join(lines))[0])
        self.assertGreater(len(t.sent), 1)
        self.assertEqual("\n".join(m["text"] for m in t.sent).split("\n"), lines, "nothing lost, cut between lines")
        t = Telegram()
        self.assertTrue(send(t, "x" * 9000)[0], "no line breaks to cut at")
        self.assertEqual("".join(m["text"] for m in t.sent), "x" * 9000)

    def test_a_message_that_didnt_arrive_is_reported(self):
        for t in (Telegram(down=True), Telegram(blocked=True)):
            self.assertIs(send(t, "Your flight is delayed")[0], False)
        for args in ({"token": ""}, {"chat": None}):
            self.assertIs(send(Telegram(), "hi", **args)[0], False)
        self.assertIs(send(Telegram(), " \n")[0], False)

    def test_the_bot_token_stays_out_of_the_log(self):
        _, log = send(Telegram(down=True), "hi")
        self.assertIn("Max retries exceeded", log, "the reason is still there")
        self.assertNotIn("AAabc", log)


class Redact(unittest.TestCase):
    def test_keys_in_addresses_are_masked(self):
        out = service.redact("url: /v1/flights?access_key=abc123&flight_iata=WN100&api_key=zzz (caused by x)")
        self.assertEqual(out, "url: /v1/flights?access_key=***&flight_iata=WN100&api_key=*** (caused by x)")

    def test_ordinary_text_is_left_alone(self):
        for text in ("KeyError: 'Status'", "monkey=1 is fine", "robot 12: hello"):
            self.assertEqual(service.redact(text), text)
        self.assertEqual(service.redact(ValueError("plain error")), "plain error")


class SharedSecret(unittest.TestCase):
    def allowed(self, configured, given):
        request = types.SimpleNamespace(headers={} if given is None else {"X-Jarvis-Secret": given})
        with mock.patch.dict(os.environ, {"JARVIS_SECRET": configured}):
            return service.authorized(request)

    def test_only_the_right_secret_gets_in(self):
        self.assertTrue(self.allowed("s3cret", "s3cret"))
        for given in ("wrong", "", None, "sécret"):
            self.assertFalse(self.allowed("s3cret", given))

    def test_no_secret_set_lets_nobody_in(self):
        for given in ("", None):
            self.assertFalse(self.allowed("", given))


if __name__ == "__main__":
    unittest.main()
