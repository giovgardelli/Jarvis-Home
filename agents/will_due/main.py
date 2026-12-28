from flask import Flask, request, jsonify
from dotenv import load_dotenv
import os
from datetime import datetime
from jarvis_core import service
from jarvis_core.commands import with_commands
from jarvis_core.config import TIMEZONE

import pytz

load_dotenv()

import sheets
from agent import complete_tasks, list_tasks, process_message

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


def get_sender_name(chat_id):
    if chat_id == GIO_CHAT_ID:
        return "Gio"
    elif chat_id == KENZ_CHAT_ID:
        return "Kenz"
    return "Unknown"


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


@app.route("/")
def home():
    return "Will Due is running! 📋", 200


@app.route("/health")
def health():
    return "ok", 200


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
    sender_name = get_sender_name(chat_id)
    if not speaker:
        return

    history = get_history(speaker)
    print(f"[Will Due] Received in its own chat: {text[:80]}", flush=True)

    try:
        result = process_message(text, sender_name, history, own_chat=True)
        reply = result["response_text"]
        update_history(speaker, text, with_commands(reply, result))
        print(f"[Will Due] status={result['status']} | {reply[:80]}", flush=True)
        send_telegram(chat_id, reply)
    except Exception as e:
        import traceback
        print(f"ERROR: {str(e)}", flush=True)
        print(traceback.format_exc(), flush=True)
        send_telegram(chat_id, "Sorry, something went wrong. Try again!")


@app.route("/jarvis", methods=["POST"])
def jarvis_handler():
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401

    data = request.get_json() or {}
    intent = data.get("intent", "")
    speaker = data.get("speaker", "gio")
    sender_name = "Gio" if speaker == "gio" else "Kenz"
    params = data.get("params", {})
    message = params.get("original_message", intent)
    voice_mode = data.get("voice_mode", False)
    print(f"[Will Due] Received: {message[:80]}", flush=True)

    history = get_history(speaker)

    try:
        # Two things Jarvis asks for that need no Claude call: the tasks for an
        # overview, and ticking off exact names (a numbered brief item)
        if params.get("list_tasks"):
            result = list_tasks(message, sender_name)
        elif params.get("complete_tasks"):
            result = complete_tasks(params["complete_tasks"], sender_name)
        else:
            result = process_message(message, sender_name, history, voice_mode=voice_mode)
        response_text = result["response_text"]
        update_history(speaker, message, with_commands(response_text, result))
        print(f"[Will Due] status={result['status']} | {response_text[:80]}", flush=True)
    except Exception as e:
        import traceback
        print(f"[Will Due] Error: {e}", flush=True)
        print(traceback.format_exc(), flush=True)
        return jsonify({
            "response_text": "Something went wrong with the to-do list.",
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
    sheets.cache.refresh()
    return jsonify({"status": "ok", "message": "Cache refreshed"})


# Read the sheet at start-up, so the first request doesn't wait for it
try:
    sheets.cache.refresh()
except Exception as e:
    print(f"[Startup] Cache pre-warm failed: {e}", flush=True)
