from flask import Flask, request, jsonify
from jarvis_core import service
from jarvis_core.commands import with_commands
from jarvis_core.config import TIMEZONE
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
import os
from datetime import datetime

import pytz
 
load_dotenv()
 
import sheets
from agent import chat, complete_tasks, list_tasks
from scheduler import build_weather_messages
 
app = Flask(__name__)
 
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_CHAT_IDS = [x.strip() for x in os.getenv("ALLOWED_CHAT_IDS", "").split(",")]
GIO_CHAT_ID = os.getenv("GIO_CHAT_ID", "")
KENZ_CHAT_ID = os.getenv("KENZ_CHAT_ID", "")
 
PT = pytz.timezone(TIMEZONE)
MAX_HISTORY = 6  # 3 exchanges
 
# Shared conversation history keyed by speaker ("gio" or "kenz")
agent_histories = {"gio": [], "kenz": []}
history_day = {}      # speaker -> the date its history is from
 
 
def get_speaker(chat_id):
    if chat_id == GIO_CHAT_ID:
        return "gio"
    elif chat_id == KENZ_CHAT_ID:
        return "kenz"
    return None
 
 
def get_history(speaker):
    """Today's exchanges only. The history carries no dates, so yesterday's
    "marked X as done" would read as current and can contradict the data."""
    today = datetime.now(PT).date()
    if history_day.get(speaker) != today:
        history_day[speaker] = today
        agent_histories[speaker] = []
    return agent_histories[speaker]


def update_history(speaker, user_message, assistant_reply):
    history = get_history(speaker)
    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": assistant_reply})
    if len(history) > MAX_HISTORY:
        history = history[-MAX_HISTORY:]
    agent_histories[speaker] = history
 
 
def send_telegram(chat_id, message):
    return service.send_telegram(TELEGRAM_TOKEN, chat_id, message)
 
 
def send_to_all(message):
    for chat_id in ALLOWED_CHAT_IDS:
        if chat_id:
            send_telegram(chat_id, message)
 
 
@app.route("/")
def home():
    return "Andy Mann Home Agent is running!", 200
 
 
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

    speaker = get_speaker(chat_id)
    if not speaker:
        # Unknown chat_id — fall back to chat_id keyed history
        speaker = chat_id

    history = get_history(speaker)
    print(f"[Andy Mann] Received in its own chat: {text[:80]}", flush=True)

    try:
        result = chat(text, history, speaker=speaker)
        reply = result["response_text"]
        update_history(speaker, text, with_commands(reply, result))
        print(f"[Andy Mann] status={result['status']} | {reply[:80]}", flush=True)
        send_telegram(chat_id, reply)
    except Exception as e:
        import traceback
        print(f"ERROR in chat: {str(e)}", flush=True)
        print(traceback.format_exc(), flush=True)
        send_telegram(chat_id, "Sorry, I ran into an error. Please try again.")


 
 
@app.route("/jarvis", methods=["POST"])
def jarvis_handler():
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401
 
    data = request.get_json() or {}
    intent = data.get("intent", "")
    speaker = data.get("speaker", "gio")
    params = data.get("params", {})
    message = params.get("original_message", intent)
    voice_mode = data.get("voice_mode", False)
    print(f"[Andy Mann] Received: {message[:80]}", flush=True)
 
    history = get_history(speaker)
 
    try:
        # Two things Jarvis asks for that need no Claude call: the tasks for an
        # overview, and ticking off exact names (a numbered brief item)
        if params.get("list_tasks"):
            result = list_tasks(message)
        elif params.get("complete_tasks"):
            result = complete_tasks(params["complete_tasks"])
        else:
            result = chat(message, history, speaker=speaker, voice_mode=voice_mode)
        response_text = result["response_text"]
        update_history(speaker, message, with_commands(response_text, result))
        print(f"[Andy Mann] status={result['status']} | {response_text[:80]}", flush=True)
    except Exception as e:
        import traceback
        print(f"[Andy Mann] Error: {e}", flush=True)
        print(traceback.format_exc(), flush=True)
        return jsonify({
            "response_text": "Something went wrong with home maintenance.",
            "status": "error",
            "tasks": []
        })
 
    return jsonify({
        "response_text": response_text,
        "voice_text": result.get("voice_text"),
        "status": result["status"],
        "tasks": result.get("tasks", [])
    })
 
 
@app.route("/refresh-cache", methods=["POST"])
def refresh_cache():
    sheets.refresh()
    return jsonify({"status": "ok", "message": "Cache refreshed"})
 
 
def weather_check():
    print("Running weather check...", flush=True)
    messages = build_weather_messages()
    for msg in messages:
        send_to_all(msg)
        print(f"Weather alert sent: {msg[:50]}...", flush=True)
    if not messages:
        print("No weather alerts to send.", flush=True)
 
 
scheduler = BackgroundScheduler(timezone=TIMEZONE)
# Due tasks reach Gio/Kenz through Jarvis's morning brief (it pulls
# andy_mann's tasks), not a separate Andy Mann message.
scheduler.add_job(weather_check, "cron", hour=7, minute=0)
scheduler.add_job(weather_check, "cron", hour=19, minute=0)
scheduler.start()
 
# Read the sheet at start-up, so the first request doesn't wait for it
try:
    sheets.refresh()
except Exception as e:
    print(f"[Startup] Cache pre-warm failed: {e}", flush=True)
 
