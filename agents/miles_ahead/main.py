import os
import re

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import Flask, request

from jarvis_core import service
from jarvis_core.config import TIMEZONE
from jarvis_core.questions import is_question

load_dotenv()

from checker import run_daily_check
from flight_words import CHECK, FLIGHTS, PAUSE, RESUME, SHOW, meant, read
from rebooked import NOT_FOUND_TEXT, note_price
from sheets import get_flights, is_current, set_flight_status

app = Flask(__name__)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
RECIPIENT_CHAT_ID = os.getenv("RECIPIENT_CHAT_ID")
ALLOWED_CHAT_IDS = [x.strip() for x in os.getenv("ALLOWED_CHAT_IDS", RECIPIENT_CHAT_ID or "").split(",")]

HELP_TEXT = (
    "✈️ *Miles Ahead Commands:*\n\n"
    "• *list* — show all tracked flights\n"
    "• *check* — run a price check now\n"
    "• *rebooked Denver Feb 3 at $120* — tell me the new price, so I only write if it drops again\n"
    "• *pause WN1234* — stop scanning a flight\n"
    "• *resume WN1234* — resume scanning a flight"
)
CHECKING_TEXT = "🔍 Running price check now..."


def send_telegram(chat_id, message):
    return service.send_telegram(TELEGRAM_TOKEN, chat_id, message)

def send_to_recipient(message):
    return send_telegram(RECIPIENT_CHAT_ID, message)


# ── The price check ───────────────────────────────────────────────────────────

def heartbeat_message(summary):
    """Short 'still working' ping for a clean run — flights were checked and
    none were cheaper. Returns None when nothing was actually checked."""
    n = summary.get("checked", 0)
    if n <= 0:
        return None
    return f"✅ Price check ran — {n} flight{'s' if n != 1 else ''} checked, no cheaper fares found."

def price_check(everything=False):
    """Run the check → the messages about it. The heartbeat on a clean run
    makes a silent day read as "working", not "broken"."""
    messages, summary = run_daily_check(everything)
    ping = heartbeat_message(summary) if summary["deals"] == 0 else None
    return messages + ([ping] if ping else [])

def daily_check():
    print("Running Miles Ahead daily check...", flush=True)
    try:
        messages = price_check()
    except Exception as e:
        print(f"Daily check failed: {service.redact(e)}", flush=True)
        messages = ["⚠️ Today's price check didn't run: something went wrong reading the calendar "
                    "or the sheet. I'll try again tomorrow."]
    for message in messages:
        send_to_recipient(message)


# ── Requests ──────────────────────────────────────────────────────────────────

def format_flight_list(flights):
    if not flights:
        return "No flights currently being tracked."
    lines = ["✈️ *Tracked Flights:*"]
    for f in flights:
        status = f.get("Status") or "Pending"
        emoji = "⏸️" if status == "Paused" else "🟢"
        lines.append(
            f"{emoji} *{f['Flight']}* · {f['Route']} · {f['Date']}\n"
            f"   💰 Paid: ${str(f.get('Paid Price') or '?').lstrip('$')} | {emoji} {status}"
        )
    return "\n\n".join(lines)

def set_status(text, status):
    """Pause or resume the flights the text names."""
    flights = [f for f in get_flights() if is_current(f)]
    text, *spared = re.split(r"\b(?:except|but not|apart from|other than)\b", text, maxsplit=1)
    for flight in meant(read(spared[0], flights), flights) if spared else []:
        flights.remove(flight)
    words, named = read(text, flights), []
    if words.names_flight:
        named = meant(words, flights)
    elif re.search(r"\b(all|everything)\b", text) or (len(flights) == 1 and not re.search(r"\d", text)):
        named = flights
    if not named:
        return NOT_FOUND_TEXT
    lines = []
    for f in named:
        if set_flight_status(str(f["Flight"]), str(f["Date"]), status):
            lines.append(f"{'⏸️ Paused' if status == 'Paused' else '▶️ Resumed'} scanning for *{f['Flight']}* on {f['Date']}.")
        else:
            lines.append(f"I couldn't change *{f['Flight']}* on {f['Date']}: it's no longer in the sheet.")
    return "\n".join(lines)

def handle_command(text, said=None):
    """The replies to a request, one at a time: a price check says so before it
    starts, since it takes a while. said: the person's own words, when text is
    Jarvis's reading of them ("pause that one" → "Pause WN1234")."""
    text = text.lower().strip()
    asking = is_question(said or text)      # "did you pause WN1234?" doesn't pause it
    if RESUME.search(text) and not asking:
        yield set_status(text, "Pending")
    elif PAUSE.search(text) and not asking:
        yield set_status(text, "Paused")
    elif CHECK.search(text) and not SHOW.search(text):
        yield CHECKING_TEXT
        yield from price_check(everything=True) or ["There's nothing to check: no flight with a price to compare."]
    elif SHOW.search(text) or FLIGHTS.search(text) or asking:
        yield format_flight_list([f for f in get_flights() if is_current(f)])
    else:
        yield HELP_TEXT


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def home():
    return "Miles Ahead is running! ✈️💰", 200

def handle_telegram_update(update):
    """Process one Telegram update. Called by the Telegram long-poller."""
    message = update.get("message", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    text = (message.get("text") or "").strip()

    if not text:
        return

    if chat_id not in ALLOWED_CHAT_IDS:
        print(f"Rejected message from: {chat_id}", flush=True)
        return

    try:
        noted = note_price(text, chat_id, alert=(message.get("reply_to_message") or {}).get("text") or "")
        for reply in [noted["response_text"]] if noted else handle_command(text):
            send_telegram(chat_id, reply)
    except Exception as e:
        print(f"ERROR: {service.redact(e)}", flush=True)
        send_telegram(chat_id, "Sorry, something went wrong. Try again!")


@app.route("/jarvis", methods=["POST"])
def jarvis_handler():
    if not service.authorized(request):
        return {"error": "unauthorized"}, 401

    data = request.get_json() or {}
    intent = data.get("intent", "")
    said = data.get("params", {}).get("original_message")
    print(f"[Miles Ahead] Received: {intent[:80]}", flush=True)
    try:
        noted = note_price(intent, f"jarvis {data.get('requester_chat_id')}", said)
        if noted:
            print(f"[Miles Ahead] Response: {noted['response_text'][:80]}", flush=True)
            return noted
        # Everything arrives at once here, so "Running…" would be old news
        response_text = "\n\n".join(r for r in handle_command(intent, said) if r != CHECKING_TEXT)
    except Exception as e:
        import traceback
        print(f"[Miles Ahead] Error: {service.redact(e)}", flush=True)
        print(service.redact(traceback.format_exc()), flush=True)
        return {"response_text": "Something went wrong with the fare tracker.", "status": "error"}
    print(f"[Miles Ahead] Response: {response_text[:80]}", flush=True)
    return {"response_text": response_text}


@app.route("/test")
def test():
    daily_check()
    return "Price check done.", 200


scheduler = BackgroundScheduler(timezone=TIMEZONE)
scheduler.add_job(daily_check, "cron", hour=6, minute=0)
scheduler.start()
