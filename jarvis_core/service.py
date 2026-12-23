"""
What every agent's small web service shares: sending Telegram messages,
checking the shared secret, and keeping keys out of the logs. And, for the
voice loop and the router, texting someone in the household.
"""
import hmac
import os
import re

import requests

TELEGRAM_API = "https://api.telegram.org"
CENTRAL_URL = "http://127.0.0.1:5006"       # agents/jarvis: it holds Jarvis's own bot and everyone's chat id
# Telegram refuses a message over 4,096 characters, and counts most emoji as
# two: stay well under it.
MAX_PIECE = 3500


def redact(text):
    """Text that is safe to log. The error from a failed web call quotes the
    whole address, which is where bot tokens and API keys travel."""
    text = re.sub(r"\bbot\d+:[\w-]+", "bot***", str(text))
    return re.sub(r"(?i)\b(api_?key|access_key|key|token)=[^&\s'\")]+", r"\1=***", text)


def authorized(request):
    """True when a request to a local endpoint carries the shared secret. With
    JARVIS_SECRET unset everything is refused: an empty secret would match a
    caller that sent none."""
    secret = os.environ.get("JARVIS_SECRET", "")
    given = request.headers.get("X-Jarvis-Secret", "")
    return bool(secret) and hmac.compare_digest(given.encode(), secret.encode())


def _pieces(text):
    """A long message as several, split at line breaks."""
    while len(text) > MAX_PIECE:
        cut = text.rfind("\n", 1, MAX_PIECE)
        cut = cut if cut > 0 else MAX_PIECE
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    yield text


def send_telegram(token, chat_id, text):
    """Send a message. True once Telegram has accepted all of it, so an alert
    is only ticked off as sent when it was. A message whose formatting
    Telegram can't read (one stray _ is enough) goes out as plain text instead
    of not at all."""
    if not (token and chat_id and (text or "").strip()):
        print("[Telegram] Not sent: the bot token, chat id or text is missing.", flush=True)
        return False
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    try:
        for piece in _pieces(text):
            body = {"chat_id": chat_id, "text": piece}
            resp = requests.post(url, json={**body, "parse_mode": "Markdown"}, timeout=10)
            if resp.status_code == 400:
                resp = requests.post(url, json=body, timeout=10)
            if resp.status_code != 200:
                print(f"[Telegram] Refused ({resp.status_code}): {resp.text[:200]}", flush=True)
                return False
    except requests.exceptions.RequestException as e:
        print(f"[Telegram] Not sent: {redact(e)}", flush=True)
        return False
    return True


def text_person(member, text):
    """Text someone in the household ("gio", "kenz") from Jarvis's bot. True
    once Telegram has it."""
    try:
        resp = requests.post(f"{CENTRAL_URL}/send-text", json={"speaker": member, "text": text}, timeout=25,
                             headers={"X-Jarvis-Secret": os.environ.get("JARVIS_SECRET", "")})
    except requests.exceptions.RequestException as e:
        print(f"[Text] Couldn't send to {member}: {redact(e)}", flush=True)
        return False
    if resp.status_code != 200:
        print(f"[Text] Couldn't send to {member}: status {resp.status_code}", flush=True)
    return resp.status_code == 200
