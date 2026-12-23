from flask import Flask, request, jsonify
from jarvis_core import service
from jarvis_core.config import TIMEZONE
from jarvis_core.flight_calendar import spoken_city, time_of
from dotenv import load_dotenv
import os
import json
from datetime import datetime, timedelta
import pytz

load_dotenv()

from calendar_reader import get_todays_flights, get_flights_to_track, invalidate_cache
from flight_tracker import get_live_flight, parse_flight_status, format_time
from agent import chat
from jarvis_core.voice import split_voice

app = Flask(__name__)

TELEGRAM_TOKEN    = os.getenv("TELEGRAM_BOT_TOKEN")
RECIPIENT_CHAT_ID = os.getenv("RECIPIENT_CHAT_ID")
ALLOWED_CHAT_IDS  = [x.strip() for x in os.getenv("ALLOWED_CHAT_IDS", "").split(",")]
KENZ_CHAT_ID      = os.getenv("KENZ_CHAT_ID", "")

PT = pytz.timezone(TIMEZONE)

conversation_histories = {}

# ── Alert state (persisted to disk so restarts don't cause duplicates) ──────
# Lives next to the code, not in /tmp, which the Pi wipes on reboot.
ALERT_STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alert_state.json")
ALERT_STATE_MAX_AGE_DAYS = 3

def load_alert_state():
    try:
        with open(ALERT_STATE_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {}

def save_alert_state(state):
    try:
        with open(ALERT_STATE_FILE, "w") as f:
            json.dump(state, f)
    except Exception as e:
        print(f"[State] Failed to save alert state: {e}", flush=True)

def prune_alert_state():
    """Drop alert state for flights that departed more than a few days ago.
    Replaces the old daily wipe, which re-sent departed/landed alerts for a
    red-eye still in the air at 7am. Keys are "<flight>|<YYYY-MM-DD>"; any
    old-format key (flight number only) is dropped."""
    state = load_alert_state()
    cutoff = (datetime.now(PT) - timedelta(days=ALERT_STATE_MAX_AGE_DAYS)).date().isoformat()
    kept = {k: v for k, v in state.items() if "|" in k and k.split("|", 1)[1] >= cutoff}
    save_alert_state(kept)
    print(f"[State] Alert state pruned: {len(state)} → {len(kept)} entries.", flush=True)


# ── Telegram helpers ──────────────────────────────────────────────────────────

def send_telegram(chat_id, message):
    return service.send_telegram(TELEGRAM_TOKEN, chat_id, message)

def send_to_recipient(message):
    """True once Telegram has the message: an alert that didn't arrive is
    tried again at the next check."""
    return send_telegram(RECIPIENT_CHAT_ID, message)


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def home():
    return "Drew Parture is running! ✈️", 200

@app.route("/health")
def health():
    return "ok", 200

def handle_telegram_update(update):
    """Process one Telegram update. Called by the Telegram long-poller."""
    message = update.get("message", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    text    = (message.get("text") or "").strip()

    if chat_id not in ALLOWED_CHAT_IDS:
        print(f"Rejected message from: {chat_id}", flush=True)
        return

    if not text:
        return

    speaker = "kenz" if chat_id == KENZ_CHAT_ID else "gio"
    history = conversation_histories.setdefault(chat_id, [])

    try:
        reply = chat(text, history, speaker=speaker)
        history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
        del history[:-10]
        send_telegram(chat_id, reply)

    except Exception as e:
        print(f"ERROR: {service.redact(e)}", flush=True)
        send_telegram(chat_id, "Sorry, I ran into an error. Please try again.")


@app.route("/jarvis", methods=["POST"])
def jarvis_handler():
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401

    data    = request.get_json() or {}
    intent  = data.get("intent", "")
    speaker = data.get("speaker", "gio")
    voice_mode = data.get("voice_mode", False)
    voice_text = None
    print(f"[Drew Parture] Received: {intent[:80]}", flush=True)

    try:
        if any(w in intent.lower() for w in ["refresh flights", "update flights", "reload flights"]):
            invalidate_cache()
            response_text = "Flight data refreshed, sir."
            voice_text = "Flight data refreshed."
        else:
            response_text, voice_text = split_voice(chat(intent, [], speaker=speaker, voice_mode=voice_mode))
        print(f"[Drew Parture] Response: {response_text[:80]}", flush=True)
    except Exception as e:
        import traceback
        print(f"[Drew Parture] Error: {service.redact(e)}", flush=True)
        print(service.redact(traceback.format_exc()), flush=True)
        return jsonify({"response_text": "Something went wrong checking your flights.", "status": "error"})

    return jsonify({"response_text": response_text, "voice_text": voice_text})


@app.route("/daily-init", methods=["POST", "GET"])
def daily_init():
    print("Daily init triggered — checking for flights...", flush=True)
    try:
        prune_alert_state()
        invalidate_cache()
        return jsonify({"status": "ok", "flights_found": len(morning_flight_check())})
    except Exception as e:
        print(f"Daily init error: {service.redact(e)}", flush=True)
        return jsonify({"status": "error", "message": service.redact(e)}), 500


# ── Live alerts ───────────────────────────────────────────────────────────────

PREDEP_MINUTES  = 120     # the first alert goes out this long before departure
DELAY_MINUTES   = 10      # a shorter delay counts as on time
LANDING_MINUTES = 30      # in the air, the next lookup is this long before it should land
GIVE_UP_HOURS   = 3       # no word of a landing this long after it was due: stop asking


@app.route("/flight-check", methods=["POST", "GET"])
def flight_check():
    """Runs every 30 minutes. Handles pre-departure, delay, cancellation,
    departure, and arrival alerts.

    Uses a rolling window (departed up to 12h ago → next 36h), NOT the 9AM
    window of the morning heads-up: a 7–9AM flight is skipped by the 7AM
    heads-up on purpose, but still gets its live alerts, and a red-eye still
    gets its landing alert after midnight."""
    print("Flight check triggered...", flush=True)
    try:
        flights = get_flights_to_track()
        if not flights:
            print("No flights to track, nothing to check.", flush=True)
            return jsonify({"status": "ok", "message": "No flights to track"})
        state = load_alert_state()
        for flight in flights:
            try:
                check_flight(flight, state)
            except Exception as e:      # the other flights still get their alerts
                print(f"Couldn't check {flight.get('flight_number')}: {service.redact(e)}", flush=True)
        return jsonify({"status": "ok"})

    except Exception as e:
        import traceback
        print(f"Flight check error: {service.redact(e)}", flush=True)
        print(service.redact(traceback.format_exc()), flush=True)
        return jsonify({"status": "error", "message": service.redact(e)}), 500


def landing_time(flight, live):
    """When it should land, if known. On a late flight AviationStack's estimate
    often stays the timetable's time: then it's the actual departure plus the
    planned length. Without live times, it's what the calendar says."""
    planned, estimate, left = (live.get(k) for k in ("scheduled_arrival", "estimated_arrival", "actual_departure"))
    if left and planned and live.get("scheduled_departure") and estimate in (None, planned):
        estimate = left + (planned - live["scheduled_departure"])
    return estimate or planned or time_of(flight, "arrival_time")


def check_flight(flight, state):
    """Look up one flight and send the alert it calls for, if any. What has
    been announced is noted in state only once Telegram has accepted it."""
    flight_num = flight.get("flight_number", "")
    dep_dt     = time_of(flight)
    if not flight_num or not dep_dt:
        print(f"Skipping {flight_num or 'flight with no flight number'}: no number or departure time.", flush=True)
        return

    # Keyed by flight + date: flight numbers repeat on other days
    key  = f"{flight_num}|{dep_dt.date().isoformat()}"
    seen = state.get(key, {})

    def note(**facts):
        state.setdefault(key, {}).update(facts)
        save_alert_state(state)

    def alert(message, **announced):
        if send_to_recipient(message):
            note(**announced)

    # Nothing left to tell: don't spend AviationStack calls on it
    if any(seen.get(end) for end in ("arrived_alerted", "disrupted_alerted", "gave_up")):
        return
    now         = datetime.now(PT)
    if seen.get("next_lookup") and now < datetime.fromisoformat(seen["next_lookup"]):
        return
    time_to_dep = (dep_dt - now).total_seconds() / 60  # minutes until departure
    if time_to_dep > PREDEP_MINUTES and not seen.get("predep_alerted"):
        return

    status        = parse_flight_status(get_live_flight(flight_num, dep_dt))
    live          = status or {}
    flight_status = live.get("flight_status", "")
    delay         = live.get("delay_minutes")
    new_dep       = format_time(live.get("estimated_departure") or live.get("scheduled_departure"))
    new_arr       = format_time(live.get("estimated_arrival") or live.get("scheduled_arrival"))
    landing       = landing_time(flight, live)

    # Departed / landed are keyed off the actual wheels-up / wheels-down
    # timestamps, which AviationStack's free tier populates far earlier and
    # more reliably than the `flight_status` string (that can lag a day or
    # stay "scheduled" even after a real actual_departure appears). Status
    # is kept only as a fallback signal.
    has_landed   = bool(live.get("actual_arrival")) or flight_status == "landed"
    has_departed = bool(live.get("actual_departure")) or flight_status in ("active", "landed")

    if flight_status in ("cancelled", "diverted"):
        what = "❌ *{} is cancelled*" if flight_status == "cancelled" else "⚠️ *{} has been diverted*"
        alert(f"{what.format(flight_num)}\n\n"
              f"It was due to leave at *{format_time(dep_dt)}*. Check with the airline.", disrupted_alerted=True)

    elif has_landed:
        arr_time = format_time(live.get("actual_arrival")) if live.get("actual_arrival") else new_arr
        alert(f"🛬 *Gio has landed!*\n\n"
              f"{flight_num} · Landed *{arr_time}*\n"
              f"{live.get('destination_airport', '')} ({live.get('destination', '')})",
              arrived_alerted=True)

    elif has_departed:
        # Now there's nothing to tell until it's about to land
        next_lookup = (landing - timedelta(minutes=LANDING_MINUTES)).isoformat() if landing else ""
        if seen.get("departed_alerted"):
            note(next_lookup=next_lookup)
        else:
            dep_time = format_time(live.get("actual_departure") or live.get("scheduled_departure"))
            alert(f"🛫 *Gio's flight has departed!*\n\n"
                  f"{flight_num} · {live.get('origin', '')} → {live.get('destination', '')}\n"
                  f"Departed *{dep_time}* · Expected arrival *{format_time(landing)}*",
                  departed_alerted=True, predep_alerted=True, next_lookup=next_lookup)

    # Two hours before (once only)
    elif not seen.get("predep_alerted") and time_to_dep > 0:
        if not status:
            message = (f"✈️ *{flight_num} leaves at {format_time(dep_dt)}*\n\n"
                       "There's no live status for it yet, so check the airline for delays.")
        elif (delay or 0) > DELAY_MINUTES:
            message = (f"⏰ *{flight_num} is delayed*\n\n"
                       f"New departure: *{new_dep}*\nNew arrival: *{new_arr}*\nDelay: {delay} min")
        else:
            message = (f"✅ *{flight_num} is on time*\n\n"
                       f"Departs: *{format_time(live.get('scheduled_departure'))}*\n"
                       f"Arrives: *{format_time(live.get('scheduled_arrival'))}*")
        alert(message, predep_alerted=True, last_delay_alerted=delay or 0)

    # Still on the ground: say so when the delay has changed, shorter included
    # (whoever planned around the long one would miss the flight)
    elif delay is not None:
        last = seen.get("last_delay_alerted", 0)
        if abs(delay - last) >= DELAY_MINUTES and max(delay, last) > DELAY_MINUTES:
            alert(f"⏰ *Delay update: {flight_num}*\n\n"
                  f"New departure: *{new_dep}*\nNew arrival: *{new_arr}*\n"
                  + (f"Delay: {delay} min" if delay > DELAY_MINUTES else "No delay now"),
                  predep_alerted=True, last_delay_alerted=delay)

    elif not status:
        print(f"No live status for {flight_num}.", flush=True)

    if (has_departed or not status) and now > (landing or dep_dt) + timedelta(hours=GIVE_UP_HOURS):
        note(gave_up=True)


@app.route("/test-flight")
def test_flight():
    morning_flight_check()
    return "Flight check triggered!", 200


# ── Morning flight check ──────────────────────────────────────────────────────

def morning_flight_check():
    """Sends a simple heads-up message for each flight today. No status lookup.
    Returns the flights it looked at."""
    print("Running morning flight check...", flush=True)
    flights = get_todays_flights()
    if not flights:
        print("No flights today.", flush=True)

    now          = datetime.now(PT)
    window_start = now.replace(hour=9, minute=0, second=0, microsecond=0)
    window_end   = window_start + timedelta(hours=24)

    for flight in flights:
        flight_num = flight.get("flight_number", "")
        dep_dt     = time_of(flight)
        if not flight_num or not dep_dt:
            print(f"Skipping {flight_num or 'flight with no flight number'}: no number or departure time.", flush=True)
            continue

        # Intentional: flights 7–9AM today are skipped (already on the way at
        # 7AM); anything before 9AM tomorrow, incl. pre-7AM, is announced now
        # since tomorrow's heads-up would come too late.
        if not (window_start <= dep_dt < window_end):
            print(f"Skipping {flight_num} — outside 9AM window.", flush=True)
            continue

        city     = spoken_city(flight.get("destination", ""))
        where    = f" to *{city}*" if city else ""
        day_word = "today" if dep_dt.date() == now.date() else "tomorrow"
        send_to_recipient(f"✈️ Gio has a flight{where} {day_word} at *{dep_dt.strftime('%-I:%M %p')}*")
        print(f"Morning brief sent for {flight_num}.", flush=True)

    return flights
