import os
from jarvis_core.config import TIMEZONE
import json
import threading
import time
import traceback
import requests
from datetime import datetime
import pytz
from flask import Flask, request, jsonify
from speaker import get_chat_id, identify_speaker
from agent import jarvis_respond
from jarvis_core import household, llm, memory, service, state
from jarvis_core.registry import agent as registry_agent
from jarvis_core.service import redact

app = Flask(__name__)

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

# speaker -> today's brief: {"text", "audio_text" (the short spoken version),
# "date"}. In memory only: it's rebuilt every day at 7am.
daily_summary = {}


def pt_today():
    return datetime.now(pytz.timezone(TIMEZONE)).date()


def send_message(chat_id, text):
    return service.send_telegram(TELEGRAM_TOKEN, chat_id, text)


# systemd loads ~/.jarvis_env only when the service starts, so editing it has
# no effect until a restart — the auth alert says so when that's the case.
ENV_FILE = os.path.expanduser("~/.jarvis_env")
STARTED_AT = time.time()

GOOGLE_SIGN_IN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "andy_mann", "get_token.py")


def _explain_google_error(status, err, desc):
    """Which setting to fix for a token-endpoint error, followed by Google's
    own words. invalid_client covers two different faults (a client ID Google
    doesn't know, or the wrong secret); only the description tells them apart."""
    sign_in = f"sign in again, on the Pi: `python3 {GOOGLE_SIGN_IN}`"
    if err == "invalid_grant":
        hint = f"the refresh token is expired or revoked — {sign_in}"
    elif err == "invalid_client" and "not found" in desc.lower():
        hint = ("Google doesn't recognise `GOOGLE_CLIENT_ID` — the OAuth client was deleted, "
                "is mistyped, or belongs to another Google Cloud project")
    elif err == "invalid_client" and "unauthorized" in desc.lower():
        hint = "`GOOGLE_CLIENT_SECRET` doesn't match `GOOGLE_CLIENT_ID`"
    elif err == "invalid_client":
        hint = "Google rejected the client — check `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`"
    elif err == "unauthorized_client":
        hint = f"the refresh token was issued to a different OAuth client — {sign_in}"
    elif err == "invalid_request":
        hint = "malformed request — usually a blank/garbled env var, NOT a real expiry"
    elif status >= 500:
        return f"Google server error {status} — transient, not our credentials"
    else:
        hint = "unexpected answer from Google"
    said = f'`{err}` "{desc}"' if desc else f"`{err}`"
    return f"{hint} (Google said: {said})"


def _env_reload_note():
    """Extra line for the alert when ~/.jarvis_env changed after this service
    started: the fix may already be in the file, just not loaded yet."""
    try:
        edited = os.path.getmtime(ENV_FILE)
    except OSError:
        return ""
    if edited <= STARTED_AT:
        return ""

    def when(ts):
        return datetime.fromtimestamp(ts, pytz.timezone(TIMEZONE)).strftime("%b %d %H:%M")
    return (f"\n\nNote: `~/.jarvis_env` was edited ({when(edited)}) after this service started "
            f"({when(STARTED_AT)}), so it is still using the old values. Restart it first: "
            "`systemctl --user restart jarvis 'jarvis-*'`")


def _alert_auth_failure(reason):
    reason += _env_reload_note()
    gio_chat_id = os.environ.get("GIO_CHAT_ID")
    if gio_chat_id:
        send_message(gio_chat_id, f"⚠️ Google auth check failed: {reason}")
    return False, reason


def check_google_auth():
    """
    Validate the Google OAuth refresh token and alert ONLY on a genuine
    credential failure. Distinguishes root causes so the alert (and logs)
    tell you what actually broke instead of a generic 'expired' message.
    A network problem or a Google outage is only logged: nothing to fix.
    Returns (ok, reason) for /auth-check.
    """
    print("[Auth Check] Running Google auth health check...", flush=True)

    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    refresh_token = os.environ.get("GOOGLE_REFRESH_TOKEN", "")

    # ── Pre-flight: are the credentials even present on THIS service? ──
    missing = []
    if not client_id:
        missing.append("GOOGLE_CLIENT_ID")
    if not client_secret:
        missing.append("GOOGLE_CLIENT_SECRET")
    if not refresh_token:
        missing.append("GOOGLE_REFRESH_TOKEN")
    if missing:
        reason = (f"config error — these env vars are missing on the Jarvis service: {', '.join(missing)}. "
                  "This is a setup issue, not an expired token.")
        print(f"[Auth Check] {reason}", flush=True)
        return _alert_auth_failure(reason)

    # ── Live check with retries, classifying each failure ──
    last_reason, ours_to_fix = "unknown", False
    for attempt in range(3):
        try:
            resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token"
                },
                timeout=10
            )
            if resp.status_code == 200:
                print("[Auth Check] Token is valid.", flush=True)
                return True, "token is valid"

            # Classify the 4xx/5xx so logs explain themselves
            try:
                body = resp.json()
                err = body.get("error") or ""
                desc = body.get("error_description") or ""
            except Exception:
                err, desc = "unparseable", resp.text[:150]
            last_reason = _explain_google_error(resp.status_code, err, desc)
            ours_to_fix = resp.status_code < 500 and resp.status_code != 429

            print(f"[Auth Check] Attempt {attempt+1} failed [{resp.status_code}]: {last_reason}", flush=True)

        except Exception as e:
            last_reason, ours_to_fix = f"network error contacting Google: {e}", False
            print(f"[Auth Check] Attempt {attempt+1} {last_reason}", flush=True)

        if attempt < 2:
            time.sleep(3)

    # ── All 3 attempts failed — alert with the specific reason ──
    return _alert_auth_failure(last_reason) if ours_to_fix else (False, last_reason)


def process_message(chat_id: int, text: str, speaker: str):
    """Runs in background thread."""
    try:
        # Persistent state — survives redeploys
        history = state.get_history(chat_id)
        last_full = state.get_last_full(chat_id)
        task_sources = state.get_task_sources(speaker)

        print(f"[Jarvis] {speaker} said: {text[:100]}", flush=True)

        result = jarvis_respond(
            user_input=text,
            speaker=speaker,
            chat_id=chat_id,
            history=history,
            last_full_response=last_full,
            task_sources=task_sources
        )

        response_text = result.get("response_text", "")
        full_response = result.get("full_response", response_text)

        print(f"[Jarvis] Response: {response_text[:100]}", flush=True)

        if not response_text:
            return

        # Persist updated state. Read again first: another message in this chat
        # may have been answered in the meantime
        history = state.get_history(chat_id)
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": response_text})
        state.set_history(chat_id, history)
        state.set_last_full(chat_id, full_response)
        memory.record_exchange(text, response_text, "telegram", speaker)

        send_message(chat_id, response_text)

    except Exception:
        print(f"[process_message] Error: {redact(traceback.format_exc())}", flush=True)
        send_message(chat_id, "Something went wrong. Please try again.")


def handle_telegram_update(update):
    """Process one Telegram update. Called by the Telegram long-poller."""
    message = update.get("message", {})
    chat_id = message.get("chat", {}).get("id")

    if not chat_id:
        return

    speaker = identify_speaker(str(chat_id))
    if not speaker:
        return

    text = (message.get("text") or "").strip()
    if text:
        threading.Thread(
            target=process_message,
            args=(chat_id, text, speaker)
        ).start()
    elif message.get("voice"):
        send_message(chat_id, "I can only read typed messages here. The microphone on your phone's "
                              "keyboard types what you say.")


@app.route("/morning-briefing", methods=["POST", "GET"])
def morning_briefing():
    """
    Manual trigger: rebuild and resend the morning brief (it also runs daily at
    7:00 from pi_run.py's scheduler).
    """
    threading.Thread(target=run_morning_briefing).start()
    return jsonify({"status": "briefing started"})


def learned_note(speaker):
    """What the household memory learned overnight, so wrong guesses get fixed."""
    try:
        facts = memory.learned_since(speakers=(speaker,))
    except Exception as e:
        print(f"[Briefing] Memory read error: {e}", flush=True)
        return ""
    if not facts:
        return ""
    return ("\n\n🧠 *New things I learned:*\n" + "\n".join(f"• {f['fact']}" for f in facts)
            + "\nReply \"forget …\" if any of these are wrong.")


def refresh_sheet_caches():
    """The agents keep their sheets in memory: start the day from fresh copies,
    with any row edited by hand."""
    for agent_id in ("will_due", "shawn_ping", "andy_mann"):
        entry = registry_agent(agent_id)
        if not entry:
            continue  # not installed
        try:
            requests.post(entry["endpoint"].rsplit("/", 1)[0] + "/refresh-cache", timeout=30,
                          headers={"X-Jarvis-Secret": os.environ.get("JARVIS_SECRET", "")}).raise_for_status()
            print(f"[Briefing] Cache refreshed: {agent_id}", flush=True)
        except Exception as e:
            print(f"[Briefing] Cache refresh failed for {agent_id}: {e}", flush=True)


def run_morning_briefing():
    from agent import get_morning_data
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    print("[Briefing] Starting morning briefing...", flush=True)
    refresh_sheet_caches()
    data = get_morning_data()

    # Which list each task is on: "I cleaned the gutters" then goes to the right one
    for speaker in ("gio", "kenz"):
        state.set_task_sources(speaker, {agent_id: "\n".join(t["task"] for t in data[speaker]["tasks"]
                                                              if t["list"] == agent_id)
                                         for agent_id in ("will_due", "andy_mann")})
    print("[Briefing] Task sources persisted for same-day lookup", flush=True)

    for speaker in ("gio", "kenz"):
        try:
            send_brief(speaker, data, client)
        except Exception:
            # One person's brief failing must not cost the other theirs
            print(f"[Briefing] Failed for {speaker}: {redact(traceback.format_exc())}", flush=True)
            send_message(get_chat_id(speaker), "⚠️ I couldn't put your morning brief together today. "
                                               "Ask me what you have today and I'll try again.")
    print("[Briefing] Morning briefing complete.", flush=True)


def send_brief(speaker, data, client):
    """Write one person's brief, text it to them and keep it for the speaker."""
    from agent import BRIEF_SCHEMA, brief_prompt, render_brief
    name, chat_id, today = household.display_name(speaker), get_chat_id(speaker), pt_today()

    try:
        resp = client.messages.create(
            model=llm.MODEL,
            max_tokens=900,
            extra_body=llm.fast({"output_config": {"format": {"type": "json_schema", "schema": BRIEF_SCHEMA}}}),
            messages=[{"role": "user", "content": brief_prompt(name, data[speaker])}]
        )
        text_summary, items = render_brief(json.loads(llm.text(resp)), name, data[speaker])
    except Exception as e:
        print(f"[Briefing] Claude couldn't write {name}'s brief, sending the plain one: {redact(e)}", flush=True)
        text_summary, items = render_brief({}, name, data[speaker])
    # Tasks are numbered in code so a reply of "1 is done" can find them: the
    # numbered list is kept for today
    state.set_brief_items(speaker, {"date": today.isoformat(), "items": items})

    if chat_id:
        message_text = text_summary
        # Model upgrade/deprecation advisory (Telegram only, Gio only, only
        # on days the check found something) — kept out of the spoken brief
        if speaker == "gio":
            from model_watch import todays_advisory
            advisory = todays_advisory()
            if advisory:
                message_text += "\n\n🔧 *Model check:*\n" + advisory
        message_text += memory.reminder_note(speaker)
        message_text += learned_note(speaker)
        sent = send_message(chat_id, message_text)
        print(f"[Briefing] Text summary for {name}: {'sent' if sent else 'NOT sent'}", flush=True)
        # Persist the brief into conversation history
        history = state.get_history(chat_id)
        history.append({
            "role": "assistant",
            "content": f"[Morning brief]: {text_summary}"
        })
        state.set_history(chat_id, history)

    # The Pi fetches this and makes the audio itself (/get-brief-text)
    daily_summary[speaker] = {
        "text": text_summary,
        "audio_text": spoken_brief(speaker, text_summary, client),
        "date": today,
    }
    print(f"[Briefing] Spoken version stored for {name}", flush=True)


def spoken_brief(speaker, text_summary, client):
    """The 40-word version the speaker reads out; the written one if that fails."""
    try:
        reminders = memory.reminders_for(speaker) if memory.ENABLED else []
        audio_prompt = (
            "Rewrite this morning briefing as a very short spoken summary for " + household.display_name(speaker) + ". "
            "Maximum 40 words. Natural speech, no markdown. "
            "Just the most important thing or two — flights first if any, then top task.\n\n"
            + ("Start with these reminders, briefly (no emoji): " + " ".join(reminders) + "\n\n"
               if reminders else "")
            + text_summary
        )
        resp = client.messages.create(
            model=llm.MODEL,
            max_tokens=140,
            extra_body=llm.fast(),
            messages=[{"role": "user", "content": audio_prompt}]
        )
        return llm.text(resp)
    except Exception as e:
        print(f"[Briefing] No spoken version for {speaker}, the written one will be read out: {e}", flush=True)
        return text_summary


@app.route("/get-brief-text", methods=["POST"])
def get_brief_text():
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401

    speaker = (request.get_json() or {}).get("speaker", "gio")
    summary = daily_summary.get(speaker, {})

    if not summary.get("text"):
        return jsonify({"brief_text": None, "brief_audio_text": None, "date": None})

    # "date" lets the Pi reject a stale brief (e.g. yesterday's, if it asks
    # before today's 7am briefing has finished generating)
    return jsonify({
        "brief_text": summary["text"],
        "brief_audio_text": summary["audio_text"],
        "date": summary["date"].isoformat()
    })


@app.route("/send-text", methods=["POST"])
def send_text():
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json() or {}
    if send_message(get_chat_id(data.get("speaker", "gio")), data.get("text", "")):
        return jsonify({"status": "sent"})
    return jsonify({"status": "failed"}), 502     # the Pi then says it couldn't be sent


@app.route("/model-check", methods=["POST"])
def model_check():
    """Run the model check now and send the result to Gio (for testing)."""
    if not service.authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    from model_watch import run_model_watch
    advisory = run_model_watch()
    gio_chat_id = os.environ.get("GIO_CHAT_ID")
    if gio_chat_id:
        send_message(gio_chat_id, "🔧 *Model check:*\n" + (advisory or "No model changes recommended right now."))
    return jsonify({"advisory": advisory})


@app.route("/health")
def health():
    return "ok"


@app.route("/auth-check", methods=["POST", "GET"])
def auth_check():
    """Run the Google auth check now: 200 if the token works, else 503 with
    the reason (also sent to Gio on Telegram)."""
    ok, reason = check_google_auth()
    if ok:
        return jsonify({"status": "ok"})
    return jsonify({"status": "failed", "reason": reason}), 503


@app.route("/")
def root():
    return "ok"
