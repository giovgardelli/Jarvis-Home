"""
jarvis_core/router.py — the one routing brain for Jarvis.

Used by both the voice loop (jarvis-pi.py, channel="voice") and the central
Telegram service (agents/jarvis, channel="telegram"). Order of checks:

  1. "text Kenz I'm late"          — a message to someone in the household
     "text me that" / "hear more"  — send, or carry on with, the last answer
     "1 is done"                   — tick off a task numbered in today's brief
     "remember that…" / "forget…"  — household memory (memory.py)
  2. timers and alarms             — voice only (Telegram can't ring)
     music (radio, volume, stop)   — voice only, keyword rules (music_player.py)
  3. multi-agent questions         — ask Will Due + Andy Mann in parallel, merge
  4. explicit web searches         — Gemini with Google Search
  5. unambiguous shortcuts         — shopping list, flights, thermostat
  6. Haiku (structured output)     — picks an agent, Gemini, or answers directly;
                                     a completed task found in today's brief is
                                     hinted to the right list, with a retry on
                                     that list if the first agent can't find it

An agent that asks something ("Upstairs or downstairs?") returns status
"question" and the words that answer it; a short reply with one of them goes
straight back to that agent. Jarvis's own questions ("What should I tell
Kenz?") are kept in _pending_own.
"""
import csv
import os
import re
import json
import time
import requests
import anthropic
from datetime import datetime, timedelta
from functools import lru_cache
import pytz
from concurrent.futures import ThreadPoolExecutor

from jarvis_core import commands, household, llm, memory, service, state, task_list
from jarvis_core.config import TIMEZONE, home_path
from jarvis_core.intent_classifier import AutoRetraining, training_examples
from jarvis_core.questions import is_question
from jarvis_core.registry import AGENTS as REGISTRY_AGENTS
from jarvis_core.registry import access, agent as registry_agent, agent_ids, needs_speaker, routing_lines
from jarvis_core.voice import NO_COURTESY_QUESTION

JARVIS_SECRET  = os.environ["JARVIS_SECRET"]
ANTHROPIC_KEY  = os.environ["ANTHROPIC_API_KEY"]
AGENT_TIMEOUT  = 70
ROUTER_MODEL   = llm.MODEL   # CLAUDE_MODEL in ~/.jarvis_env (jarvis_core/llm.py)
PT             = pytz.timezone(TIMEZONE)

client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)

# Imported on first use: only the voice loop handles timers
timer_manager = None


def _timers():
    global timer_manager
    if timer_manager is None:
        import timer_manager as tm
        timer_manager = tm
    return timer_manager


# Imported on first use too: the radio plays on the Pi speaker
music_player = None


def _music():
    global music_player
    if music_player is None:
        import music_player as mp
        music_player = mp
    return music_player


def _address(speaker):
    return household.display_name(speaker)


# ── Sensitivity tiers ─────────────────────────────────────────────────────────
# The speaker can be reached by anyone in the room, so voice requests are
# gated by how sensitive the destination is (registry.json "access"):
#   public     timers, web questions, small talk        → anyone
#   household  shopping list, home maintenance          → a recognized voice,
#                                                         or "probably household"
#   personal   to-do list, calendar/flights, texting,   → a confirmed voice only
#              replaying the last answer
# voice_status comes from voice ID: confirmed / uncertain / unauthorized /
# error, or disabled / no_profiles (voice ID off or not set up: no gating),
# or None (identity known another way, e.g. Telegram account).
# Voice ID is a deterrent for casual access, not a security boundary.

TIER_RANK = {"public": 0, "household": 1, "personal": 2}
UNGATED_STATUSES = (None, "confirmed", "disabled", "no_profiles")
UNAUTHORIZED_TEXT = ("I'm afraid I'm only authorized to assist the residents of this household. "
                     "I'm not able to help with personal matters for anyone outside the family.")
REPEAT_TEXT = "I'm sorry, I didn't quite catch who's speaking. Could you try again?"


def _gate(tier, voice_status):
    """None if the request may go ahead, else the blocked reply. The reply's
    "gate" key ("unauthorized"/"repeat") lets the voice loop play its
    pre-recorded clip."""
    if voice_status in UNGATED_STATUSES or tier == "public":
        return None
    if tier == "household" and voice_status == "uncertain":
        return None
    print(f"[Router] Blocked {tier} request (voice: {voice_status})", flush=True)
    if voice_status in ("uncertain", "error"):
        return {"response_text": REPEAT_TEXT, "full_response": None, "force_text": False, "gate": "repeat"}
    return {"response_text": UNAUTHORIZED_TEXT, "full_response": None, "force_text": False, "gate": "unauthorized"}


def _strictest(tiers):
    return max(tiers, key=lambda t: TIER_RANK.get(t, 2))


# ── Who is asking? ────────────────────────────────────────────────────────────
# With voice ID off the voice loop passes speaker=None. Most agents don't care
# (they get DEFAULT_SPEAKER). Agents marked needs_speaker in registry.json
# (the to-do list) take a name said in the request, treat "our/us/both" as
# shared, and otherwise Jarvis asks "Is that for Gio or Kenz?" first.

DEFAULT_SPEAKER = household.DEFAULT_SPEAKER
SPEAKER_NAMES = household.spoken_names()          # from household.json
SHARED_WORDS = ["shared", "both", "both of us", "our", "ours", "us", "we", "everyone"]
OWNER_QUESTION = household.names_question()       # "Is that for Gio or Kenz?"
OWNER_ANSWER_MAX_WORDS = 5     # longer replies are new requests, not answers
OWNER_ANSWER_TIMEOUT = 120     # seconds a pending question stays open

_pending_owner = {}            # chat -> {"text": original request, "expires": time}


def _chat_key(channel, chat_id=0):
    """One conversation: the speaker, or one person's Telegram chat. A question
    asked in one chat must not be answered by someone writing in another."""
    return f"{channel}:{chat_id}" if chat_id else channel


def _speaker_from_text(text):
    """'gio' or 'kenz' if the request names one of them (first mention wins)."""
    t = _normalize(text)
    found = []
    for speaker, names in SPEAKER_NAMES.items():
        for name in names:
            m = re.search(r"\b" + re.escape(name) + r"\b", t)
            if m:
                found.append((m.start(), speaker))
    return min(found)[1] if found else None


def _mentions_shared(text):
    return _contains(text, SHARED_WORDS)


def _ask_owner(text, chat):
    _pending_owner[chat] = {"text": text, "expires": time.time() + OWNER_ANSWER_TIMEOUT}
    print("[Router] Owner unknown for to-do request — asking", flush=True)
    return {"response_text": OWNER_QUESTION, "full_response": None, "force_text": False}


def _owner_answer(text, chat):
    """If this is the reply to "Gio or Kenz?", return (original request, speaker)."""
    pending = _pending_owner.pop(chat, None)
    if not pending or pending["expires"] < time.time():
        return None
    if len(_normalize(text).split()) > OWNER_ANSWER_MAX_WORDS:
        return None
    name = _speaker_from_text(text)
    if name and not _message_request(text):      # "text Kenz I'm late" isn't the answer "Kenz"
        return pending["text"], name
    if _mentions_shared(text):
        return pending["text"] + f" (shared, for {household.everyone()})", DEFAULT_SPEAKER
    return None


# ── An agent's question ───────────────────────────────────────────────────────
# "Upstairs or downstairs?" (Ray Mote): the agent returns status "question"
# and the words that answer it ("<number>" for any number). A short reply
# containing one goes straight back to that agent; anything else is a new request.
# Without a question they're what would be about it: "The upstairs fan is on" →
# "turn it off".

_pending_agent = {}            # chat -> {"agent", "answers", "expires"}


def _remember_question(result, agent_id, chat):
    if result.get("answers"):
        _pending_agent[chat] = {"agent": agent_id, "answers": result["answers"],
                                "expires": time.time() + OWNER_ANSWER_TIMEOUT}


def _agent_answer(text, chat):
    """The agent this reply answers, or None."""
    pending = _pending_agent.pop(chat, None)
    if not pending or pending["expires"] < time.time():
        return None
    answers = pending["answers"]
    if len(_normalize(text).split()) > OWNER_ANSWER_MAX_WORDS or not (
            _contains(text, answers) or "<number>" in answers and re.search(r"\d", text)):
        return None
    return pending["agent"]


# ── Jarvis's own questions ────────────────────────────────────────────────────
# "What should I tell Kenz?", "Are you sure?": what is said next is the answer.

_pending_own = {}              # chat -> what it was about, e.g. {"message_to": "Kenz"}, and "expires"
NEVER_MIND_RE = re.compile(r"(?:no|nope|nah|nothing|never ?mind|cancel|stop|don't|forget (?:about )?it)"
                           r"(?: (?:no|nothing|never ?mind|forget (?:about )?it|it|that|thanks|thank you|jarvis))*")
# "Are you sure?" about erasing the memory. Only a clear yes does it; "okay", "hm,
# wait" and "yeah, no" keep it, and so does anything else, which is a new request
_YES = (r"(?:yes|yeah|yep|yup|sure|i'm sure|i am(?: sure)?|absolutely|definitely|of course|go ahead|do (?:it|that)|please do"
        r"|(?:erase|delete|wipe|clear|forget) (?:it all|all of it|everything)"
        r"|(?:erase|delete|wipe|clear) (?:it|your (?:whole |entire )?memory))")
ERASE_YES_RE = re.compile(rf"(?:(?:ok|okay|please|jarvis|well) )*{_YES}(?: (?:{_YES}|please|now|i do|thanks|thank you|jarvis))*")
ERASE_NO_RE = re.compile(r"(?:(?:yes|yeah|no|nope|nah|never ?mind|cancel|stop|don't|do|not|sure|really|now|yet|wait"
                         r"|hold on|hang on|ok|okay|h+m+|maybe|actually|forget|about|keep|it|that|them|all|everything"
                         r"|please|thanks|thank you|jarvis)(?: |$))+")


def _say(text):
    return {"response_text": text, "full_response": text, "force_text": False}


def _ask(question, chat, **about):
    """By voice the microphone opens for the answer right away, so whatever is
    said later is about something else. In a chat the question stays in sight."""
    seconds = 30 if chat == "voice" else 10 * 60
    _pending_own[chat] = {**about, "expires": time.time() + seconds}
    return {**_say(question), "full_response": None}


def _own_question(chat):
    """What this chat was just asked, once; {} when nothing."""
    asked = _pending_own.pop(chat, None)
    return asked if asked and asked["expires"] > time.time() else {}


def _structured(schema):
    """Structured outputs: Claude's reply is guaranteed to be JSON matching
    `schema`. Sent via extra_body so it works on older anthropic SDKs that
    don't know the output_config parameter yet."""
    return {"output_config": {"format": {"type": "json_schema", "schema": schema}}}


def _nullable(json_type):
    return {"anyOf": [{"type": json_type}, {"type": "null"}]}


def _routing_schema(allow_ignore=False):
    """allow_ignore: by voice, "ignore" is also a destination — overheard
    speech that isn't meant for Jarvis gets no reply at all."""
    return {
        "type": "object",
        "properties": {
            # Only real destinations can come back — no "agent not found"
            "agent": {"type": "string", "enum": agent_ids() + ["gemini_search", "jarvis"]
                      + (["ignore"] if allow_ignore else [])},
            "intent": {"type": "string"},
            "direct_response": _nullable("string"),
        },
        "required": ["agent", "intent", "direct_response"],
        "additionalProperties": False,
    }


TIMER_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["set_timer", "set_alarm", "cancel", "cancel_all", "list", "time_query"]},
        "name": _nullable("string"),
        "seconds": _nullable("integer"),
        "alarm_time": _nullable("string"),   # 24h "HH:MM"; the date is worked out in code
    },
    "required": ["action", "name", "seconds", "alarm_time"],
    "additionalProperties": False,
}

# ── A message to someone in the household ─────────────────────────────────────
# "Text Kenz I'm late", "let Gio know dinner's ready", "ask Kenz if she's home".
# Only when the request starts that way: "did you tell Kenz?" is something else.

NAMES = "|".join(re.escape(name) for names in SPEAKER_NAMES.values() for name in names)
# What may come before it. After anything else ("did you…", "don't…", "should I…",
# "remind me to…") nothing is sent to anyone
ASKING = (r"(?:(?:hey|hi|ok|okay|yes|yeah|great|perfect|good|thanks|thank you|jarvis|please|and|also|then|now|just"
          r"|go ahead and|(?P<polite>(?:can|could|would|will) you)|i(?:'d like| want| need) you to)\b[,.! ]*)*")
MESSAGE_RE = re.compile(
    rf"{ASKING}(?P<verb>text|message|tell|ask|let|(?:send|write|shoot)(?: an?(?: quick)? (?:text|message|note) to)?) "
    rf"(?P<who>{NAMES}|my (?:wife|husband|partner|girlfriend|boyfriend|spouse))\b(?!')"
    r"(?P<know> know\b)?(?: an?(?: quick)? (?:text|message|note)\b)?[,:]?\s*"
    r"(?:(?:saying that|saying|that)[,:]? (?=\S))?"
    r"(?P<words>.*)", re.I | re.S)
# These words can go out as they are. The rest Claude turns into what the other
# person should read: "ask Kenz if she's home" → "Are you home?"
READY_RE = re.compile(r"(?!.*\b(?:he|she|they|him|her|them|his|hers|their|theirs)\b)"
                      r"(?:(?:i|im|we|it|there|you)\b|(?:dinner|lunch|food)(?:'s| is)\b)", re.I | re.S)
MESSAGE_SCHEMA = {
    "type": "object",
    "properties": {"message": _nullable("string"), "later": {"type": "boolean"}},
    "required": ["message", "later"],
    "additionalProperties": False,
}


def _message_request(text):
    """(who, words) for "text Kenz I'm late", else None. who as it was said;
    words is "" when the message itself is missing."""
    m = MESSAGE_RE.fullmatch(text.replace("\u2019", "'").strip())
    if not m or (m["verb"].lower() == "let") != bool(m["know"]):
        return None
    if _send_to(text)[0] or _bare(m["words"]) in ("that", "it", "this"):      # the last answer, or a list
        return None
    words = m["words"].strip() if _bare(m["words"]) else ""
    # "Can you tell Kenz dinner's ready?": the question is for Jarvis
    return m["who"], words.rstrip("?") if m["polite"] else words


def _wording(who, words, request):
    """(the message as the other person should read it, whether it's for
    later). No message when it isn't one ("tell Kenz a joke")."""
    as_said = re.sub(r"^to ", "", words)
    as_said = as_said[0].upper() + as_said[1:]
    if READY_RE.match(words):
        return as_said, False
    try:
        resp = client.messages.create(
            model=ROUTER_MODEL,
            max_tokens=500,
            messages=[{"role": "user", "content": (
                f"Someone asked a home assistant to pass a message on to {who}. They said: \"{request}\"\n\n"
                f"Write the message as {who} should read it: the sender's own words, spoken to {who}. "
                f"\"tell {who} I miss her\" → \"I miss you\", \"ask {who} if she's home\" → \"Are you home?\", "
                f"\"tell {who} to call me\" → \"Call me\". Add nothing and leave nothing out.\n"
                "message is null when they didn't say what to write: only a topic "
                f"(\"text {who} about dinner\"), or something to look up or make up first "
                f"(\"tell {who} a joke\", \"send {who} my flight times\").\n"
                "later is true only when they want it sent at another time than right now "
                f"(\"let {who} know when I land\", \"text {who} at 5 that I'm leaving\")."
            )}],
            extra_body=llm.fast(_structured(MESSAGE_SCHEMA)),
        )
        answer = json.loads(llm.text(resp))
        return (answer["message"] or "").strip(), answer["later"]
    except Exception as e:
        print(f"[Router] Sending the words as they were said: {e}", flush=True)
        return as_said, False


def _text_for(asker, member, text):
    """Text someone in the household for whoever is asking. By voice that isn't
    known, and isn't guessed. True once Telegram has it."""
    sender = household.display_name(asker) if asker else "home"
    gap = "\n" if "\n" in text else " "
    return service.text_person(member, f"💬 *Message from {sender}:*{gap}{text}")


def _pass_on(who, words, request, asker, chat):
    """Send a message on, and say what was sent. None when it isn't one."""
    member = _speaker_from_text(who)
    if not member:              # "my wife": the other one, when it's known who is asking
        others = [m for m in household.member_ids() if m != asker]
        member = others[0] if asker and len(others) == 1 else None
    if not member:
        return _say("Say the name, and I'll send it.")
    name = household.display_name(member)
    if not words:
        return _ask(f"What should I tell {name}?", chat, message_to=name)
    message, later = _wording(name, words, request)
    if later:
        return _say(f"I can only text {name} right away, not later, so I haven't sent anything.")
    if not message:
        return None
    if _text_for(asker, member, message):
        return _say(f"Sent to {name}: {message}")
    return _say(f"Sorry, I couldn't send that to {name}.")


# ── Trigger lists ─────────────────────────────────────────────────────────────

# An overview ("what's due?", "catch me up") asks the to-do list and home
# maintenance together. These phrases mean one on their own…
MULTI_AGENT_TRIGGERS = [
    "priorities", "priority", "to do", "todo", "to-do",
    "what's on my list", "what do i have", "what do we have",
    "what's due", "whats due", "what is due", "anything due", "due today", "due this week",
    "what should i focus", "what should i work on", "what should i tackle",
    "what should i prioritize", "what should i do first", "what should i do next",
    "catch me up", "overview", "summary", "rundown"
]
# …and these only with "today" or "this week". The day alone is no reason to
# read out the to-do list: "what's the weather today", "who won today".
OVERVIEW_DAYS = ["today", "this week"]
OVERVIEW_WITH_DAY = [
    "do i have", "do we have", "have i got", "have we got", "should i do", "should we do",
    "get done", "needs doing", "my plate", "our plate", "agenda", "my schedule", "our schedule",
    "the plan", "my plan", "my plans", "our plan", "our plans"
]
# "what's on today", "anything going on this week", "what does my day look like"
OVERVIEW_DAY_RE = re.compile(
    r"\bwhat(?:'?s| is) (?:on|up|planned|happening|going on|scheduled|coming up)(?: for)? (?:today|this week)$"
    r"|^(?:(?:hey )?jarvis,? |so |and |is there )*anything (?:else )?"
    r"(?:on |up |planned |happening |going on |scheduled |coming up )?(?:for )?(?:today|this week)$"
    r"|\b(?:how|what)(?:'?s| is| does) (?:my day|our day|my week|our week|today|this week) look(?:ing)?\b")
# Questions that name another subject are never an overview
NOT_OVERVIEW = [
    "flight", "flights", "delay", "delays", "delayed", "fare", "fares",
    "shopping", "grocery", "groceries", "to buy",
    "weather", "rain", "raining", "forecast", "news", "headlines", "score", "game", "games",
    "tv", "movie", "movies", "breakfast", "lunch", "dinner", "to eat", "wear"
]
# "things to do in Portland", "a summary of that book"
NOT_OVERVIEW_RE = re.compile(
    r"\bto do (?:in|near|around|at|with|about|when|if)\b"
    r"|\b(?:summary|overview|rundown) (?:of|on|about) "
    r"(?!(?:my|our|today|this week|the day|the week|the house|what|everything|all)\b)")

# Phrases that mean "hear more" anywhere in the utterance
HEAR_MORE_TRIGGERS = [
    "hear more", "keep going", "tell me more", "show more", "and the rest"
]
# Bare words that only mean "hear more" when they are the whole utterance —
# "more" inside "add more milk" must not trigger it.
HEAR_MORE_EXACT = [
    "more", "more please", "continue", "go on", "what else", "the rest"
]

TEXT_ME_TRIGGERS = [
    "text me", "send it", "text it", "message me", "send that",
    "send as text", "write it out", "send me the list", "send it to me"
]
# "text me the shopping list" says what to send, so it's a new request rather
# than "text me that" (the last answer)
TEXT_ME_SUBJECTS = [
    "shopping list", "grocery list", "to do list", "to-do list", "todo list", "task list",
    "my tasks", "my to do", "my to-dos", "my todos", "my priorities", "maintenance list",
    "my flight", "my flights", "my next flight"
]
TEXT_ME_RE = re.compile(r"\b(?:text|send|message) me (.+)$")
# For someone else, "send it to Kenz" or "text Kenz the shopping list": the last
# answer, or the list everyone shares
_WHAT = r"that|it|this|(?:the |our )?(?:shopping|grocery) list"
SEND_TO_RE = re.compile(rf"{ASKING}(?:text|send|message|forward) (?:(?P<who>{NAMES}) (?P<what>{_WHAT})"
                        rf"|(?P<what2>{_WHAT}) to (?P<who2>{NAMES})(?: and me)?)"
                        r"(?: (?:please|too|as well|now|instead|thanks|thank you|jarvis))*")
# Nothing to send now, not even to whoever asks (and "did you send it?")
NOT_SENDING_RE = re.compile(r"(?:(?:no|ok|okay|hey|jarvis|please|actually) )*(?:don't|do not|never|remind me|add|should|i'll)\b")

# A bare yes answers whatever Jarvis just offered. The offer is often only in
# the spoken version of a reply ("…want to hear them?"), not in the full one.
YES_RE = re.compile(r"(?:yes|yeah|yep|yup|sure|ok|okay|please|please do|go ahead|of course|absolutely)"
                    r"(?: (?:please|sure|thanks|thank you|jarvis|do|go ahead|i do|i would))*")
MORE_OFFERS = ["want to hear", "hear more", "few more", "more items"]
TEXT_OFFERS = ["text it to you", "want me to text", "send it to you"]

# The time here and nothing else: "what time is it in Tokyo" and "what's the
# time of my flight" are other questions
TIME_QUERY_RE = re.compile(
    r"\b(?:what time is it|what(?:'?s| is) the (?:current )?time|current time|tell me the time)"
    r"(?:[, ]+(?:right now|now|please|again|here|today|exactly|currently|jarvis|thanks|thank you))*[.?!, ]*$")

TIMER_SET_TRIGGERS = [
    "set a timer", "timer for", "start a timer", "start timer",
    "set timer", "countdown for", "remind me in"
]
 
ALARM_SET_TRIGGERS = [
    "set an alarm", "alarm for", "alarm at", "wake me at",
    "wake me up at", "remind me at", "set alarm"
]
 
# A cancel request needs a cancel verb AND a timer/alarm noun, so
# "cancel the dentist appointment" is not treated as a timer command.
TIMER_CANCEL_VERBS = ["cancel", "stop", "delete", "clear", "turn off"]
TIMER_NOUNS = ["timer", "timers", "alarm", "alarms"]
# Alarms that are part of the house, not Jarvis's: never timer requests
# ("when did I last test the smoke alarm" is home maintenance)
HOUSE_ALARMS = [
    "smoke alarm", "smoke alarms", "fire alarm", "fire alarms", "carbon monoxide",
    "co alarm", "security alarm", "house alarm", "burglar alarm", "car alarm",
    "alarm system", "alarm company", "alarm panel", "alarm code", "alarm battery",
    "alarm batteries"
]
 
# "Change my alarm to 7:30", "make the timer 10 minutes": about the one there is
TIMER_CHANGE_WORDS = ["change", "move", "instead", "switch", "push", "reschedule",
                      "make it", "make my", "make the", "make that"]
# While an alarm rings these stop it, said on their own: "stop the music" and
# "turn off the heat" are requests like any other
ALARM_STOP = (r"stop|off|quiet|silence|enough|cancel|dismiss|shut up|okay|ok|alright|all right|thanks|thank you|"
              r"got it|good morning|(?:i'm|im|i am|we're|we are) (?:up|awake)")
ALARM_STOP_RE = re.compile(rf"(?:(?:{ALARM_STOP}|hey|jarvis|please|now|yes|yeah|turn|shut|switch|be|it|that's|that|"
                           r"this|the|my|alarm|ringing)\b[ ,.!]*)+")

TIMER_LIST_TRIGGERS = [
    "what timers", "active timers", "list timers",
    "do i have any timers", "timers running"
]
# A question about a running timer/alarm ("how long on the pizza timer?",
# "is the timer still running?", "when does my alarm go off?") is answered
# from timer_manager in code. Needs a timer/alarm noun and one of these, and
# no number (a number means it's being set: "a 10 minute timer").
TIMER_STATUS_CUES = [
    "how long", "how much", "left", "remaining", "still", "running", "going",
    "when", "what", "which", "any", "is there", "are there", "is it", "do i have",
    "check", "status"
]
# The same questions without "timer" ("how much time is left?") — only while
# a timer or alarm is running, so they don't hijack "how much time is left in
# the game?" otherwise
TIMER_STATUS_PHRASES = [
    "how much time is left", "how much time left", "how much time remaining",
    "how much time do we have", "how much time do i have", "how long is left",
    "how long left", "how much longer", "time left", "time remaining", "how long to go"
]

# Music — keyword rules only, so "stop" or "louder" is instant (no Claude call)
MUSIC_NOUNS = ["music", "radio", "station", "song", "songs", "tunes", "playlist"]
# The whole utterance: "stop" alone means the music (timers need "timer")
MUSIC_STOP_EXACT = ["stop", "pause", "stop it", "pause it", "stop playing", "be quiet", "silence"]
MUSIC_STOP_VERBS = ["stop", "pause", "turn off", "shut off", "kill"]
MUSIC_RESUME_EXACT = ["resume", "unpause", "play", "keep playing", "resume playing"]
MUSIC_UP_TRIGGERS = [
    "louder", "turn it up", "turn up the music", "turn the music up", "turn up the radio",
    "turn the radio up", "volume up", "turn up the volume", "turn the volume up", "crank it up"
]
MUSIC_DOWN_TRIGGERS = [
    "quieter", "softer", "turn it down", "turn down the music", "turn the music down",
    "turn down the radio", "turn the radio down", "volume down", "turn down the volume",
    "turn the volume down", "lower the volume", "lower the music"
]
# ...or a volume verb with a volume noun: "reduce the volume", "raise the music"
VOLUME_NOUNS = ["volume", "music", "radio", "sound", "speaker"]
VOLUME_UP_VERBS = ["raise", "increase", "boost", "turn up", "pump up", "bump up"]
VOLUME_DOWN_VERBS = ["reduce", "decrease", "lower", "turn down", "drop"]
VOLUME_UP_EXACT = ["raise it", "increase it", "a bit louder", "too quiet", "it's too quiet", "i can't hear it"]
VOLUME_DOWN_EXACT = ["lower it", "reduce it", "decrease it", "too loud", "it's too loud", "not so loud"]
MUSIC_NOW_EXACT = ["what's playing", "whats playing", "what is playing", "what's on", "what is this"]
MUSIC_NOW_TRIGGERS = [
    "this song", "song is this", "song is playing", "who sings this", "this station",
    "station is this", "what are we listening to"
]
# "play ..." at the start; other verbs only with a music noun ("turn on the radio",
# not "turn on the lights"). "play my brief" is handled before routing.
MUSIC_PLAY_RE = re.compile(r"^(?:(?:hey )?jarvis,? |please |can you |could you |would you |will you )*"
                           r"(play|put on|listen to|turn on|start)\b(.*)$")
MUSIC_NOT_PLAY = ["brief", "briefing", "game", "voicemail", "message", "timer", "alarm"]

# "the list" on its own means the shopping list (house convention);
# to-do and maintenance lists are always named explicitly.
SHOPPING_WRITE_TRIGGERS = [
    "to the list", "on the list", "off the list", "from the list",
    "to the shopping", "to my shopping", "from the shopping",
    "to the grocery", "to my grocery", "from the grocery",
    "need to buy", "pick up some", "get some"
]
SHOPPING_READ_TRIGGERS = [
    "shopping list", "grocery list", "what's on the list",
    "whats on the list", "what do we need", "what do i need to buy"
]
TASK_WRITE_TRIGGERS = [
    "add to my to do", "add to my todo", "add to my task",
    "add to the to do", "add to the task list",
    "new task", "create a task", "remind me to",
    "mark as done", "mark complete", "complete the task",
    "i finished", "i completed", "i did ", "i bought",
    "i got ", "i fixed", "i installed", "remove from my to do",
    "delete the task", "remove the task"
]
TASK_READ_TRIGGERS = [
    "my tasks", "my to do", "my todo", "what's on my to do",
    "whats on my to do", "what do i have to do", "my priorities",
    "what should i work on", "pending tasks", "overdue tasks"
]
FLIGHT_TRIGGERS = [
    "my flight", "my next flight", "any flights", "do i have a flight",
    "when is my flight", "flight to", "flight on", "flights this week",
    "flights today", "flights do i have", "flights do we have", "departure",
    "land", "lands", "landing", "landed", "southwest", "confirmation number"
]
# Prices are Miles Ahead's job, not Drew's: "check my Southwest prices", "I
# rebooked my flight to Denver at $120"
FARE_WORDS = ["price", "prices", "pricing", "fare", "fares", "cheap", "cheaper", "cheapest", "deal", "deals",
              "rebook", "rebooked", "pay", "paid", "cost"]
MAINTENANCE_TRIGGERS = [
    "hvac", "filter", "plumber", "contractor", "warranty",
    "appliance", "roof", "gutter", "furnace", "water heater",
    "electrical", "home maintenance", "maintenance task",
    "maintenance list", "home repair", "fix the", "repair the",
    "when did i last", "when was the last time", "property"
]
# Thermostat (Ray Mote): a climate word with something to do or somewhere
# inside — "set the heat to 70", "what's the temperature upstairs" — while
# "temperature in Paris" stays a web search and "service the HVAC" or "when is
# the furnace filter due" stays maintenance (Andy Mann, via Haiku).
CLIMATE_NOUNS = [
    "thermostat", "thermostats", "heat", "heater", "heating", "ac", "a/c", "air conditioning",
    "air conditioner", "air con", "cooling", "temperature", "temp", "degrees", "eco mode", "hvac", "furnace"
]
CLIMATE_VERBS = [
    "set", "turn", "switch", "raise", "lower", "increase", "decrease", "bump", "crank", "drop",
    "put", "change", "adjust", "make", "keep", "shut"
]
CLIMATE_PLACES = ["upstairs", "downstairs", "inside", "indoors", "in here", "in the house"]
COMFORT_WORDS = ["warm", "warmer", "cool", "cooler", "cold", "colder", "hot", "hotter", "chilly"]
COMFORT_PHRASES = [
    "make it warmer", "make it cooler", "make it colder", "warm it up", "cool it down",
    "heat it up", "a bit warmer", "a bit cooler", "a little warmer", "a little cooler",
    "i'm cold", "i'm freezing", "i'm hot", "it's cold in here", "it's hot in here",
    "it's freezing in here", "too cold in here", "too hot in here", "too warm in here"
]
NOT_CLIMATE = [
    "filter", "service", "serviced", "servicing", "maintenance", "warranty", "repair", "fix",
    "contractor", "technician", "plumber", "due", "last time", "when did", "replace", "replaced",
    "clean", "inspect", "broken", "leak", "leaking", "noise", "battery", "batteries", "buy", "order",
    "install", "outside", "weather", "forecast", "tomorrow", "this week", "next week", "weekend",
    "oven", "grill", "cook", "cooking", "bake", "baking", "fridge", "freezer", "water heater",
    "pool", "hot tub", "shower", "fever",
    # "remind me to turn off the heat" is for the to-do list
    "remind", "reminder", "to-do", "to do list", "todo", "task", "tasks"
]
SET_TO_NUMBER = re.compile(r"\b(?:set|put|turn|change|keep|make) (?:it|that|things|everything|"
                           r"upstairs|downstairs|both)(?: up| down)? (?:to |at )?([4-9]\d)\b(?! ?(?:%|percent))")

# The heating and cooling system's own fan: "the fan", "both fans", "the upstairs
# fan". Any other is left to Claude ("the ceiling fan", "a fan of the Lakers")
FAN = r"(?:^|\b(?:the|both|all|my|our|hvac|ac|a/c|furnace|system|nest|upstairs|downstairs|on|off|run|start|stop|and) )fans?\b(?! of\b)"
# ...when it's to be run or stopped, or asked about
FAN_RE = re.compile(rf"\b(?:run|start|stop|turn|switch|put|keep|leave|shut|kill|cancel|set|left on)\w*\b.*{FAN}"
                    rf"|{FAN}.*\b(?:on|off|run|running|runs|start|stop|stops|timer|left|for)\b")
FAN_TIMER_RE = re.compile(rf"\bfans?(?:'s)? timers?\b|\btimers? (?:for [\w ]+ (?:minutes?|hours?) )?(?:for|on) "
                          rf"(?:(?:the|both|all|my|our) )*{FAN}")


def _is_fan(text):
    """About the fan Ray Mote runs: "run the fan for 30 minutes", "set the fan
    timer", "how much time is left on the fan?"."""
    t = _normalize(text)
    if _contains(t, TIMER_NOUNS) and not FAN_TIMER_RE.search(t):    # "set a timer to turn off the fan"
        return False
    return bool(registry_agent("ray_mote") and FAN_RE.search(t) and not _contains(t, NOT_CLIMATE))


def _is_climate(text):
    """A request for the thermostats (Ray Mote)."""
    t = _normalize(text)
    if _contains(t, NOT_CLIMATE):
        return False
    if _contains(t, COMFORT_PHRASES) or SET_TO_NUMBER.search(t) or _is_fan(t):
        return True
    if _contains(t, ["thermostat", "thermostats", "eco mode", "heat and cool"]):
        return True
    if _contains(t, CLIMATE_NOUNS) and (_contains(t, CLIMATE_VERBS) or _contains(t, CLIMATE_PLACES)):
        return True
    if re.search(r"\bis the (?:heat|heating|ac|a/c|air conditioning|air|furnace) (?:on|off|running)\b", t):
        return True
    return _contains(t, ["upstairs", "downstairs"]) and _contains(t, COMFORT_WORDS)


# Only explicit search phrasing goes straight to Gemini (this path skips voice
# ID). Generic questions ("what's...", "when is...") go through the Haiku
# router, which can still pick gemini_search — so "what's on my to-do list"
# or "when is the furnace filter due" reach the right agent.
WEB_SEARCH_TRIGGERS = [
    "search for", "search the web", "look up", "google", "find out",
    "what do you know about", "news about", "latest news", "latest on",
    "score of", "score for", "did they win", "who won",
    "recipe for", "how to make",
    "weather in", "temperature in", "forecast for",
    "is it open", "hours for"
]

BRIEF_TRIGGERS = ["brief", "briefing"]

def _is_web_search(text: str) -> bool:
    t = text.lower().strip()
    # Don't catch things already handled by other agents
    if _is_timer_request(text):
        return False
    if _contains(t, FLIGHT_TRIGGERS):
        return False
    if _contains(t, SHOPPING_WRITE_TRIGGERS) or _contains(t, SHOPPING_READ_TRIGGERS):
        return False
    if _contains(t, TASK_WRITE_TRIGGERS) or _contains(t, TASK_READ_TRIGGERS):
        return False
    if _contains(t, MAINTENANCE_TRIGGERS):
        return False
    if _contains(t, BRIEF_TRIGGERS):
        return False
    if _is_climate(t):
        return False
    return _contains(t, WEB_SEARCH_TRIGGERS)

# ── Detection helpers ─────────────────────────────────────────────────────────

def _normalize(text):
    # Lowercase and unify curly apostrophes so "what’s" matches "what's"
    return text.lower().replace("\u2019", "'").strip()

@lru_cache(maxsize=256)
def _pattern(triggers):
    """One compiled pattern for a whole phrase list. Each request is checked
    against hundreds of phrases; one search per phrase was slow on a Pi."""
    return re.compile(r"\b(?:" + "|".join(re.escape(t.strip()) for t in triggers) + r")\b")

def _contains(text, triggers):
    """Whole-word/phrase match: "land" matches "when do I land" but not
    "island"; "add" does not match "address"."""
    return bool(triggers) and _pattern(tuple(triggers)).search(_normalize(text)) is not None

def _bare(text):
    """The words only: "Yes, please." → "yes please"."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w' ]+", " ", _normalize(text))).strip()

def _is_multi_agent(text):
    """An overview of what's due, for the to-do list and home maintenance together."""
    # Never trigger multi-agent for write operations
    write_words = ["add", "create", "remove", "delete", "mark", "complete", "update", "set", "cancel", "reschedule"]
    if _contains(text, write_words) or _is_climate(text):
        return False
    t = _bare(text)
    if _contains(t, NOT_OVERVIEW) or NOT_OVERVIEW_RE.search(t):
        return False
    return (_contains(text, MULTI_AGENT_TRIGGERS)
            or (_contains(t, OVERVIEW_DAYS) and _contains(t, OVERVIEW_WITH_DAY))
            or OVERVIEW_DAY_RE.search(t) is not None)

def _offered(offers, *replies):
    return any(o in (r or "").lower() for r in replies for o in offers)

def _is_hear_more(text, last_full=None, last_said=None):
    """last_said: Jarvis's last reply as it was spoken or sent."""
    t = _bare(text)
    if YES_RE.fullmatch(t):      # only if the last reply offered more
        return _offered(MORE_OFFERS, last_full, last_said)
    if t in HEAR_MORE_EXACT:
        return True
    # "tell me more about black holes" is a new question
    if re.search(r"\bmore (?:about|on) (?!(?:that|it|this|them|those|these)\b)", t):
        return False
    return _contains(t, HEAR_MORE_TRIGGERS)

def _text_me_subject(text):
    """"the shopping list" for "text me the shopping list", else None."""
    m = TEXT_ME_RE.search(_bare(text))
    return m.group(1) if m and _contains(m.group(1), TEXT_ME_SUBJECTS) and not _not_sending(text) else None

def _send_to(text):
    """('kenz', "it") for "send it to Kenz" or "text Kenz the shopping list" →
    ('kenz', "the shopping list"); (None, None) for anything else."""
    m = SEND_TO_RE.fullmatch(_bare(text))
    return (_speaker_from_text(m["who"] or m["who2"]), m["what"] or m["what2"]) if m else (None, None)

def _not_sending(text):
    return is_question(text) or NOT_SENDING_RE.match(_bare(text)) is not None

def _is_text_me(text, last_full=None, last_said=None):
    t = _bare(text)
    if YES_RE.fullmatch(t):      # only if the last reply offered to text
        return _offered(TEXT_OFFERS, last_full, last_said)
    to, what = _send_to(text)
    if to:
        return not what.endswith("list")
    if _speaker_from_text(text) and not re.search(r"\bme\b", t):      # "maybe send it to Kenz tomorrow"
        return False
    return _contains(text, TEXT_ME_TRIGGERS) and _text_me_subject(text) is None and not _not_sending(text)

def _is_time_query(text):
    return TIME_QUERY_RE.search(_normalize(text)) is not None


def _asks_only_the_time(text):
    """"What time is it?" and not also "…and set a timer for 5 minutes"."""
    return _is_time_query(text) and not (_is_timer_set(text) or _is_alarm_set(text) or _contains(text, TIMER_NOUNS))

def _is_timer_set(text):
    return _contains(text, TIMER_SET_TRIGGERS)
 
def _is_alarm_set(text):
    return _contains(text, ALARM_SET_TRIGGERS)
 
def _is_house_alarm(text):
    return _contains(text, HOUSE_ALARMS) or _contains(text, MAINTENANCE_TRIGGERS)


def _is_timer_cancel(text):
    return (_contains(text, TIMER_CANCEL_VERBS) and _contains(text, TIMER_NOUNS)
            and not _is_house_alarm(text))
 
def _stops_alarm(text):
    """Would this stop an alarm, if one is ringing?"""
    t = _normalize(text).strip()
    return ALARM_STOP_RE.fullmatch(t) is not None and re.search(rf"\b(?:{ALARM_STOP})\b", t) is not None


def _is_timer_list(text):
    return _contains(text, TIMER_LIST_TRIGGERS)


def _timers_running():
    """Is any timer or alarm set? (Only the voice loop holds timers.)"""
    try:
        return bool(_timers()._timers)
    except Exception:
        return False


def _mentions_timer(text):
    """Names a timer or alarm, and isn't a shopping or to-do item ("add an
    egg timer to the list", "remind me to fix the alarm")."""
    return (_contains(text, TIMER_NOUNS)
            and not _is_house_alarm(text)
            and not _contains(text, SHOPPING_WRITE_TRIGGERS)
            and not _contains(text, TASK_WRITE_TRIGGERS))


def _is_timer_status(text):
    """A question about timers already running, answered without Claude."""
    t = _normalize(text)
    if _mentions_timer(t) and is_question(t):    # "did you set a timer for 10 minutes?"
        return True
    if _is_timer_set(t) or _is_alarm_set(t) or _is_timer_cancel(t) or re.search(r"\d", t):
        return False
    if _mentions_timer(t):
        return _is_timer_list(t) or _contains(t, TIMER_STATUS_CUES)
    return _contains(t, TIMER_STATUS_PHRASES) and _timers_running()
 
def _music_intent(text):
    """(action, query) for a music command, else None. Actions: play, resume,
    stop, up, down, now. query is what to play ("" = the last station)."""
    intent = _music_command(text)
    if intent and intent[0] in ("stop", "resume", "up", "down") and is_question(_bare(text)):
        # "Did you stop the music?" is answered with what's playing; one about
        # the volume is for Claude
        return ("now", "") if intent[0] in ("stop", "resume") else None
    return intent


def _music_command(text):
    t = re.sub(r"[.!?,]+$", "", _normalize(text)).strip()
    t = re.sub(r"^(?:(?:hey )?jarvis,? |please )+", "", t)
    if SET_TO_NUMBER.search(t) and _is_climate(t):   # "turn it down to 68" is the thermostat
        return None
    if t in MUSIC_STOP_EXACT or (_contains(t, MUSIC_STOP_VERBS) and _contains(t, MUSIC_NOUNS)):
        return ("stop", "")
    if t in MUSIC_RESUME_EXACT or (_contains(t, ["resume", "unpause"]) and _contains(t, MUSIC_NOUNS)):
        return ("resume", "")
    if (_contains(t, MUSIC_UP_TRIGGERS) or t in VOLUME_UP_EXACT
            or (_contains(t, VOLUME_UP_VERBS) and _contains(t, VOLUME_NOUNS))):
        return ("up", "")
    if (_contains(t, MUSIC_DOWN_TRIGGERS) or t in VOLUME_DOWN_EXACT
            or (_contains(t, VOLUME_DOWN_VERBS) and _contains(t, VOLUME_NOUNS))):
        return ("down", "")
    if t in MUSIC_NOW_EXACT or _contains(t, MUSIC_NOW_TRIGGERS):
        return ("now", "")
    m = MUSIC_PLAY_RE.match(t)
    if m and not _contains(t, MUSIC_NOT_PLAY):
        verb, rest = m.group(1), m.group(2).strip()
        if verb == "play" or _contains(t, MUSIC_NOUNS) or rest.startswith("some "):
            return ("play", rest)
    return None


def _is_music_request(text):
    return _music_intent(text) is not None


def _is_timer_request(text):
    return not _is_fan(text) and any([
        _is_time_query(text),
        _is_timer_set(text),
        _is_alarm_set(text),
        _is_timer_cancel(text),
        _is_timer_list(text),
        _is_timer_status(text),
        _mentions_timer(text),     # e.g. "a 10 minute pasta timer": the parser decides
    ])


# ── Task completions: which list was it on? ───────────────────────────────────
# "I fixed the gutter" could be Will Due or Andy Mann. The morning brief stores
# each agent's list (task_sources); a word match there hints the right agent.

COMPLETION_HINTS = [
    "mark", "done", "complete", "completed", "finished", "i did",
    "i bought", "i got", "i fixed", "i installed", "i cleaned",
    "i repaired", "i paid", "i picked up", "took care of"
]


def _is_completion_request(text):
    return _contains(text, COMPLETION_HINTS)


def _extract_task_phrase(text):
    t = _normalize(text)
    for word in ["mark", "as done", "as complete", "completed", "complete",
                 "i did", "i bought", "i got", "i fixed", "i installed",
                 "i cleaned", "i repaired", "i paid", "i picked up",
                 "took care of", "finished", "done"]:
        t = t.replace(word, "")
    return t.strip()


def _find_task_source(text, task_sources):
    """Agent whose list (from today's brief) best matches the task words, or None."""
    if not task_sources:
        return None
    words = [w for w in _extract_task_phrase(text).split() if len(w) > 3]
    if not words:
        return None
    scores = {}
    for agent_id in ["will_due", "andy_mann"]:
        listing = (task_sources.get(agent_id) or "").lower()
        matches = sum(1 for w in words if w in listing)
        if matches:
            scores[agent_id] = matches
    return max(scores, key=scores.get) if scores else None


def _agent_not_found(result):
    """Did the agent say it couldn't find the task? Structured status first,
    phrase matching for agents that only return prose."""
    status = result.get("status", "unknown")
    if status != "unknown":
        return status == "not_found"
    text = (result.get("response_text") or "").lower()
    return any(p in text for p in ["don't see", "not in your task", "not in your list", "couldn't find that task"])


# ── "1 is done": tasks numbered in this morning's brief ───────────────────────
# The written brief numbers this week's tasks (agents/jarvis/agent.py) and keeps
# which list each came from (state.get_brief_items), so "mark 2 and 3 done" or
# just "1" is ticked off on the right list. Only today's brief counts.


def _todays_brief(speaker):
    brief = state.get_brief_items(speaker)
    return brief.get("items", []) if brief.get("date") == datetime.now(PT).date().isoformat() else []


def _complete_from_brief(numbers, items, speaker, chat_id):
    """Mark brief items done on the list each came from. Returns the reply."""
    by_number = {i["n"]: i for i in items}
    already = [by_number[n] for n in numbers if by_number[n].get("done")]
    todo = {}
    for n in numbers:
        if not by_number[n].get("done"):
            todo.setdefault(by_number[n]["list"], []).append(by_number[n])

    done, failed = [], []
    for agent_id, group in todo.items():
        names = [i["task"] for i in group]
        message = (f"Mark {names[0]} as done" if len(names) == 1
                   else "Mark these as done: " + "; ".join(names))
        # complete_tasks: the exact names, which the agents mark without a
        # model call (one of your own that doesn't can read the message)
        result = dispatch(agent_id, message, {"original_message": message, "complete_tasks": names},
                          speaker, voice_mode=False, chat_id=chat_id)
        if result.get("status") == "completed":
            done += group
        else:
            failed.append((group, result.get("response_text") or ""))

    for i in done:
        i["done"] = True
    if done:
        state.set_brief_items(speaker, {"date": datetime.now(PT).date().isoformat(), "items": items})

    def label(group):
        return ", ".join(f"#{i['n']} {i['task']}" for i in group)
    parts = []
    if done:
        parts.append(f"✅ Done: {label(sorted(done, key=lambda i: i['n']))}.")
    if already:
        parts.append(f"{label(already)} {'was' if len(already) == 1 else 'were'} already ticked off.")
    for group, reply in failed:
        parts.append(f"I couldn't tick off {label(group)}: {reply}".strip())
    return " ".join(parts)


# ── Agent dispatch ────────────────────────────────────────────────────────────

def dispatch(agent_id, intent, params, speaker, voice_mode=True, chat_id=0):
    """POST to an agent's /jarvis endpoint. Returns
    {response_text, voice_text (spoken version or None), status, tasks}."""
    agent = registry_agent(agent_id)
    if not agent:
        return {"response_text": f"Agent {agent_id} not found.", "voice_text": None, "status": "error", "tasks": []}
    name = agent["display_name"]

    def error(text):
        return {"response_text": text, "voice_text": None, "status": "error", "tasks": []}

    try:
        resp = requests.post(
            agent["endpoint"],
            json={"intent": intent, "params": params, "speaker": speaker,
                  "voice_mode": voice_mode, "requester_chat_id": chat_id},
            headers={"X-Jarvis-Secret": JARVIS_SECRET},
            timeout=AGENT_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "response_text": (data.get("response_text") or data.get("voice_text")
                              or f"{name} gave no answer, so I can't tell whether that worked."),
            # spoken version written by the agent in the same call (voice mode)
            "voice_text": data.get("voice_text"),
            "status": data.get("status", "unknown"),
            "tasks": data.get("tasks", []),
            "answers": data.get("answers", []),   # words that bring the next reply back to it
        }
    except requests.exceptions.Timeout:
        return error(f"{name} is taking too long — please try again in a moment.")
    except requests.exceptions.ConnectionError:
        return error(f"I couldn't reach {name}.")
    except requests.exceptions.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        if code == 401:
            return error(f"{name} rejected the request — check JARVIS_SECRET.")
        return error(f"{name} returned an error ({code}). Please try again.")
    except Exception as e:
        print(f"[Router] Dispatch error for {agent_id}: {e}", flush=True)
        return error(f"Something went wrong contacting {name}.")


# ── Voice rendering ───────────────────────────────────────────────────────────

def _voice_result(result, speaker):
    """Spoken + full text for a dispatch result: use the agent's own spoken
    version when it sent one, otherwise fall back to the shortening call."""
    full = result["response_text"]
    voice = result.get("voice_text")
    if voice:
        return {"response_text": voice, "full_response": full, "force_text": False}
    return {"response_text": _truncate_for_voice(full, speaker), "full_response": full, "force_text": False}


def _render(result, speaker, voice_mode):
    if voice_mode:
        return _voice_result(result, speaker)
    return {"response_text": result["response_text"], "full_response": result["response_text"], "force_text": False,
            "failed": result.get("status") == "error"}


def _truncate_for_voice(text, speaker, already_said=()):
    """A short spoken version of a written answer. already_said: what Jarvis
    has read out of it so far ("hear more" goes on from there)."""
    address = _address(speaker)
    word_count = len(text.split())

    # Only skip truncation for very short non-flight responses
    if (not already_said and word_count <= 40
            and "WN" not in text and "LAX" not in text and "SFO" not in text):
        return text

    prompt = (
        "You are Jarvis. Rewrite the following for a voice response to " + address + ".\n"
        + ("They asked to hear more. They have already heard:\n"
           + "\n".join(f'"{said}"' for said in already_said) + "\n"
           "Say only what they haven't heard yet: never repeat an item from above. If nothing "
           "is left, say only that that was everything.\n" if already_said else "")
        + "Rules:\n"
        "- Maximum 3 items — pick the most urgent or soonest due\n"
        "- Under 60 words total\n"
        "- Natural spoken sentences, no markdown, no bullets\n"
        "- For flights: say airline name and destination city only. No flight numbers or airport codes.\n"
        "  For the date: calculate how many days away the flight is from today.\n"
        f"  Today is {datetime.now(pytz.timezone(TIMEZONE)).strftime('%A %B %d %Y')}.\n"
        "  If the flight is 7 days or fewer away: say the day of week (e.g. 'this Monday').\n"
        "  If the flight is more than 7 days away: say the full date (e.g. 'June 3rd') — NEVER say just the day of week.\n"
        "  Always include the departure time (e.g. 'at 7:45 AM') and the destination city.\n"
        "- ONLY add 'There are a few more — want to hear them?' if you cut items out\n"
        "- If all items fit, do NOT add that offer\n\n"
        "Full response:\n" + text
    )
    resp = client.messages.create(
        model=ROUTER_MODEL,
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
        extra_body=llm.fast(),
    )
    return llm.text(resp) or text


# ── Routing prompt ────────────────────────────────────────────────────────────

# By voice the microphone is in a shared room, and a false wake word or the
# window after a question can catch other people talking. Those must get no
# reply: answering overheard chatter is what makes Jarvis seem confused.
IGNORE_RULE = (
    "This was heard by a microphone in a shared room. Route to 'ignore' (direct_response null) "
    "ONLY when the text is clearly not meant for Jarvis: gibberish, a fragment that asks for "
    "nothing, or part of a conversation between other people that was overheard (e.g. "
    "\"so then she said the blue one was cheaper\", \"put it next to the other box\"). Never ignore "
    "anything that could be a request or a question for Jarvis, and never ignore a short reply "
    "that continues the conversation above (\"and then?\", \"yes\", \"the second one\"). "
    "When unsure, don't ignore.\n"
)


def _build_routing_prompt(text, speaker, history, voice_mode=False, task_hint=None, facts=None,
                          allow_ignore=False):
    agents_list = routing_lines() + (
        "\n- gemini_search: general knowledge, current events, news, sports, recipes, how-to, "
        "or any factual question not handled by the agents above")
    address = _address(speaker)

    history_text = ""
    if history:
        lines = [("User" if h["role"] == "user" else "Jarvis") + ": " + h["content"][:200] for h in history[-6:]]
        history_text = "Recent conversation:\n" + "\n".join(lines) + "\n\n"

    hint = (f"STRONG HINT: this task was found in today's {task_hint} list. Route there unless clearly wrong.\n\n"
            if task_hint else "")

    return (
        "You are Jarvis, an intelligent home orchestrator.\n"
        "You are calm, composed, and precise with a subtle British character.\n"
        f"Today is {datetime.now(PT).strftime('%A %B %d, %Y')}.\n\n"
        + history_text
        + memory.prompt_block(facts or []) +
        "The speaker is: " + address + " (" + speaker + ")\n\n"
        "Available agents:\n" + agents_list + "\n\n"
        + hint +
        'The user said: "' + text + '"\n\n'
        "Reply with JSON: agent (an agent id, gemini_search, or jarvis), intent (what the user "
        "wants, in a short sentence that makes sense without the conversation), direct_response "
        "(your reply if agent is jarvis, else null).\n\n"
        "Route to 'jarvis' only for greetings, small talk, questions about Jarvis himself, or "
        "questions about the household answered by the facts above.\n"
        "Route to 'gemini_search' for general knowledge or current events questions.\n"
        "For everything else pick the most specific agent.\n"
        + (IGNORE_RULE if allow_ignore else "")
        + ("If agent is 'jarvis', write direct_response as one or two natural spoken sentences — no markdown. "
           + NO_COURTESY_QUESTION + "\n"
           if voice_mode else "") +
        "direct_response is only words: never say in it that you sent, booked, set, added, removed, changed, erased, "
        "marked done or switched on something. If no agent can do what they ask, say that you can't. You can text "
        + household.everyone() + ", but only right away, and only when the request starts with it: \"text\", the "
        "name, the message.\n"
        "IMPORTANT: will_due is for ALL personal tasks and to-dos. andy_mann is ONLY for home maintenance tasks.\n"
        "If someone says 'add X to my to-do list' or 'add X to my task list' — always route to will_due.\n"
        "If someone says 'add X to my maintenance list' or X is clearly home-related — route to andy_mann.\n"
        "When marking tasks done, check the conversation history: a task mentioned under home/maintenance "
        "goes to andy_mann, one mentioned under personal tasks goes to will_due. If it sounds like home "
        "maintenance (water, plants, HVAC, repairs, irrigation) route to andy_mann; if unclear, will_due.\n"
    )


def _parse_timer_intent(text: str) -> dict:
    """Use Claude Haiku (structured output) to parse a timer/alarm request."""
    now_pt = datetime.now(pytz.timezone(TIMEZONE))
    prompt = (
        "Parse this timer/alarm request.\n"
        f"Current time: {now_pt.strftime('%I:%M %p on %A %B %d %Y')}\n\n"
        "Rules:\n"
        "- set_timer: for duration-based ('in 20 minutes', 'for 1 hour'); seconds = total seconds\n"
        "- set_alarm: for a specific clock time ('at 7pm', 'at 7:30'); alarm_time = 24-hour HH:MM\n"
        "- name: extract from request ('pizza timer' → 'pizza', 'pasta timer for 10 min' → 'pasta'), "
        "null when it has no name of its own ('the timer', 'my alarm')\n"
        "- cancel: when the request tells it apart by its length or time, give that: 'the 5 minute timer' → "
        "seconds 300, 'the second 5 minute timer' → name 'second 5 minute', 'my 7:30 alarm' → alarm_time 07:30\n"
        "- list: asking which timers or alarms are set, or how much time is left on one\n"
        "- 'half an hour' = 1800, 'quarter hour' = 900\n\n"
        f"Request: \"{text}\""
    )
    resp = client.messages.create(
        model=ROUTER_MODEL,
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
        extra_body=llm.fast(_structured(TIMER_SCHEMA)),
    )
    return json.loads(llm.text(resp))


def _next_occurrence(hhmm: str) -> float:
    """Unix time of the next HH:MM in Pacific time (tomorrow if already past)."""
    pt = pytz.timezone(TIMEZONE)
    now = datetime.now(pt)
    hour, minute = (int(x) for x in hhmm.strip().split(":")[:2])
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


def _timer_name(name):
    """"pasta" for "the pasta timer"; "" when it has no name of its own."""
    name = re.sub(r"^(?:the|my|our|a|an)\s+", "", (name or "").lower().strip())
    return re.sub(r"\s*\b(?:timer|alarm)s?$", "", name).strip()


def _new_timer_name(name):
    """The same for one that's being set, where "5 minute" or "7:30 am" isn't a
    name either: that is how the ones without a name are told apart."""
    name = _timer_name(name)
    return name if re.sub(r"\b(?:\d+|an?|and|half|quarter|hours?|minutes?|mins?|seconds?|secs?|[ap]m|o'clock|"
                          r"fifteen|twenty|thirty|forty|fifty|sixty|ninety|"
                          rf"{'|'.join(task_list.NUMBER_WORDS)})\b|[^\w']", "", name) else ""


def _timer_kind(text):
    """"timer" or "alarm" when the request names one kind, else None."""
    timer, alarm = _contains(text, ["timer", "timers"]), _contains(text, ["alarm", "alarms"])
    return None if timer == alarm else "timer" if timer else "alarm"


def _handle_timer(text: str) -> str:
    """Handle all timer/alarm/time requests (voice only, except the time).
    Returns spoken response."""
    try:
        timer_manager = _timers()
        if _asks_only_the_time(text):     # no Claude call to read a clock
            return f"It's {timer_manager.get_current_time()}."
        # "How much time is left?" — straight from the running timers
        if _is_timer_status(text):
            return timer_manager.list_timers()
        intent = _parse_timer_intent(text)
        action = intent.get("action")
 
        if action == "time_query":
            return f"It's {timer_manager.get_current_time()}."
 
        elif action == "set_timer":
            seconds = intent.get("seconds")
            if not seconds:
                return "I didn't catch how long to set the timer for. Could you try again?"
            return timer_manager.set_timer(_new_timer_name(intent.get("name")), int(seconds),
                                           change=_contains(text, TIMER_CHANGE_WORDS))
 
        elif action == "set_alarm":
            alarm_time = intent.get("alarm_time")
            if not alarm_time:
                return "I didn't catch what time to set the alarm for. Could you try again?"
            return timer_manager.set_alarm(_new_timer_name(intent.get("name")), _next_occurrence(alarm_time),
                                           change=_contains(text, TIMER_CHANGE_WORDS))
 
        elif action == "cancel":
            return timer_manager.cancel_timer(_timer_name(intent.get("name")), _timer_kind(text) or "timer",
                                              intent.get("seconds"), intent.get("alarm_time"))
 
        elif action == "cancel_all":
            # "cancel all my timers" leaves tomorrow's alarm alone
            return timer_manager.cancel_all(_timer_kind(text))
 
        elif action == "list":
            return timer_manager.list_timers()
 
        else:
            return "I didn't understand that timer request. Could you try again?"
 
    except Exception as e:
        print(f"[Router] Timer error: {e}", flush=True)
        return "Something went wrong with the timer. Please try again."
 
def _handle_music(text: str) -> str:
    """Handle radio commands (voice only). Returns the spoken response; "" says nothing."""
    try:
        mp = _music()
        action, query = _music_intent(text)
        if action == "play":
            return mp.play(query)
        if action == "resume":
            return mp.play("")
        if action == "stop":
            return mp.stop()
        if action in ("up", "down"):
            return mp.change_volume(action)
        return mp.now_playing()
    except Exception as e:
        print(f"[Router] Music error: {e}", flush=True)
        return "Something went wrong with the music. Please try again."


# ── Web search ────────────────────────────────────────────────────────────────
_gemini_client = None


def _web_search(query, speaker, voice_mode=True, facts=None):
    """Answer with Gemini + Google Search grounding. `facts`: household memory
    marked web_ok, used only to make a vague question specific."""
    global _gemini_client
    try:
        from google import genai
        from google.genai import types

        if _gemini_client is None:
            _gemini_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        style = ("2-3 short spoken sentences. No markdown, no bullets, just natural speech, "
                 "and don't end with a question"
                 if voice_mode else "2-3 short sentences. No markdown, no bullets, just natural conversational text")
        context = ""
        if facts:
            context = ("\n\nAbout the household (use only to make a vague question specific — "
                       "e.g. which team, which city, which store — and don't mention it otherwise):\n"
                       + "\n".join(f"- {f['fact']}" for f in facts))
        response = _gemini_client.models.generate_content(
            model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            contents=f"Answer this question for {_address(speaker)} in {style}: {query}{context}",
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())]
            )
        )
        return response.text.strip()
    except Exception as e:
        print(f"[WebSearch] Error: {e}", flush=True)
        return "I wasn't able to find an answer to that right now."


def _search(text, speaker, voice_mode, people=(), meaning=None):
    """meaning: the request in one full sentence, as Claude understood it from
    the conversation. A follow-up ("what about tomorrow?") means nothing to
    Gemini on its own, and it isn't sent the conversation itself."""
    facts = memory.relevant(text, people, web_only=True)
    if facts:
        print(f"[Memory] Web context: {[f['fact'] for f in facts]}", flush=True)
    query = f"{text}\n(They mean: {meaning})" if meaning else text
    return _web_search(query, speaker, voice_mode, facts)


# ── Overview: the to-do list and home maintenance together ────────────────────

def _overview(text, speaker, voice_mode, chat_id):
    """ "What do I have today?" Each agent sends its tasks as data, so the
    answer needs no AI call and nothing in it can be invented."""
    agents = _fan_out_agents()
    params = {"original_message": text, "list_tasks": True}
    with ThreadPoolExecutor(max_workers=len(agents)) as pool:
        results = list(pool.map(
            lambda a: dispatch(a, text, params, speaker, voice_mode=voice_mode, chat_id=chat_id), agents))

    # When an agent couldn't answer, say so: a list without its part looks complete
    missing = [registry_agent(a)["display_name"] for a, r in zip(agents, results) if r.get("status") != "list"]
    note = f"I couldn't get an answer from {' or '.join(missing)}"
    if missing:
        print(f"[Router] No tasks from {', '.join(missing)}: {[r.get('status') for r in results]}", flush=True)
    if len(missing) == len(agents):
        return {"response_text": note + ". Please try again in a moment.", "full_response": None, "force_text": False}

    tasks = [t for r in results if r.get("status") == "list" for t in r.get("tasks") or []]
    name, days = _address(speaker), task_list.days_asked(text)
    full = task_list.render(tasks, name) or task_list.nothing_due(days)
    said = task_list.spoken(tasks, name, days)
    if missing:
        note += ", so this may be incomplete."
        # Spoken first: the list may end with a question Jarvis waits to hear answered
        full, said = f"{full}\n\n⚠️ {note}", f"{note} {said}"
    return {"response_text": said if voice_mode else full, "full_response": full, "force_text": False}


# ── Main route function ───────────────────────────────────────────────────────

LOG_MAX_BYTES = 5 * 1024 * 1024  # rotate to <name>.csv.1 beyond this


def _loggable(text):
    """Routing and shadow logs keep request text (it's what the classifier
    learns from) — but never one that looks like a password or a code."""
    return not memory.is_secret(text)


def _append_csv(path, header, text, *values):
    """Add one timestamped row about a request. Never raises."""
    if not _loggable(text):
        return
    try:
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
            os.replace(path, path + ".1")  # keep one previous file
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["timestamp", "text", *header])
            w.writerow([datetime.now(PT).isoformat(), text, *values])
    except Exception as e:
        print(f"[Router] Log error ({os.path.basename(path)}): {e}", flush=True)


def _log_routing_decision(text: str, agent: str, method: str):
    _append_csv(ROUTING_LOG_PATH, ["agent", "method"], text, agent, method)


def _local_route(text: str) -> str | None:
    t = text.lower().strip()

    # Shopping — unambiguous, always Shawn Ping
    if _contains(t, SHOPPING_WRITE_TRIGGERS) or _contains(t, SHOPPING_READ_TRIGGERS):
        return "shawn_ping"

    # Flights — always Drew Parture, unless it's about the price or tracking it
    # (Miles Ahead's job): Claude decides those
    if _contains(t, FLIGHT_TRIGGERS) and not _contains(t, FARE_WORDS):
        return "drew_parture"

    # Thermostat — Ray Mote, when installed
    if registry_agent("ray_mote") and _is_climate(t):
        return "ray_mote"

    # Tasks and maintenance — too ambiguous, let Haiku decide
    # "my tasks" could be Will Due or Andy Mann
    # "I fixed X" completion depends on what X is

    return None  # Fall through to Haiku


# ── Local routing classifier ──────────────────────────────────────────────────
# A small model trained on your own routing_log.csv (jarvis_core/intent_classifier.py).
#   ROUTER_CLASSIFIER=shadow (default): it guesses, Claude still decides, and
#       both are logged to router_shadow.csv for `python3 -m jarvis_core.shadow_report`
#   ROUTER_CLASSIFIER=on: confident guesses skip the Claude routing call
#       (faster, same privacy); everything else still goes to Claude
#   ROUTER_CLASSIFIER=off
CLASSIFIER_MODE = os.environ.get("ROUTER_CLASSIFIER", "shadow").strip().lower()
CLASSIFIER_MIN_CONFIDENCE = float(os.environ.get("ROUTER_CLASSIFIER_MIN_CONFIDENCE", "0.9"))
CLASSIFIER_MIN_SIMILARITY = float(os.environ.get("ROUTER_CLASSIFIER_MIN_SIMILARITY", "0.5"))
ROUTING_LOG_PATH = home_path("routing_log.csv")
ROUTER_SHADOW_PATH = home_path("router_shadow.csv")


def keyword_label(text):
    """What today's keyword rules make of a request: an agent, gemini_search, or
    something handled here ("message", "brief_done", "memory", "timer",
    "music", "multi"); None when they leave it to Claude. Same order as
    route(). Only agents and gemini_search are learned by the classifier."""
    if _message_request(text):
        return "message"
    if task_list.done_numbers(text):
        return "brief_done"
    if memory.ENABLED and memory.is_command(text):
        return "memory"
    if _is_timer_request(text):
        return "timer"
    if _is_music_request(text):
        return "music"
    if _fan_out_agents() and _is_multi_agent(text):
        return "multi"
    if _is_web_search(text):
        return "gemini_search"
    return _local_route(text)


def _fan_out_agents():
    """Agents asked together for overview questions — those installed."""
    return [a for a in ("will_due", "andy_mann") if registry_agent(a)]


def _classifier_labels():
    return agent_ids() + ["gemini_search", "jarvis"]


classifier = AutoRetraining(
    lambda: ROUTING_LOG_PATH,
    lambda: training_examples(ROUTING_LOG_PATH, REGISTRY_AGENTS, set(_classifier_labels()), keyword_label),
)


def _classifier_trusted(prediction):
    label, confidence, similarity = prediction
    # "jarvis" (small talk) needs Claude to write the reply, so never skip it
    return (label not in (None, "jarvis")
            and confidence >= CLASSIFIER_MIN_CONFIDENCE
            and similarity >= CLASSIFIER_MIN_SIMILARITY)


def _predict(text):
    """The classifier's guess (label, confidence, similarity), or None when it
    is off or fails. A few milliseconds, on the Pi."""
    if CLASSIFIER_MODE not in ("shadow", "on"):
        return None
    try:
        return classifier.predict(text)
    except Exception as e:
        print(f"[Router] Classifier error: {e}", flush=True)
        return None


def warm_up():
    """Train the classifier at start-up, so the first request doesn't wait for it."""
    _predict("hello")


def _log_router_shadow(text, prediction, claude_agent):
    label, confidence, similarity = prediction
    _append_csv(ROUTER_SHADOW_PATH, ["predicted", "confidence", "similarity", "claude_agent"],
                text, label or "", f"{confidence:.3f}", f"{similarity:.3f}", claude_agent)


def offline_decision(text):
    """Where a request would go without any cloud call: keyword rules, then the
    classifier's best guess. Used to compare transcripts (speech-to-text shadow)."""
    return keyword_label(text) or classifier.predict(text)[0] or "unknown"


def _route_with_haiku(text, speaker, history, voice_mode, task_hint=None, facts=None, allow_ignore=False):
    """Returns (agent_id, intent, direct_response, method)."""
    local_agent = _local_route(text)
    if local_agent:
        print(f"[Router] Local route → {local_agent}", flush=True)
        _log_routing_decision(text, local_agent, "local")
        return local_agent, text, None, "local"

    prediction = _predict(text)
    if (CLASSIFIER_MODE == "on" and prediction and not task_hint
            and _classifier_trusted(prediction)):
        label, confidence, _ = prediction
        print(f"[Router] Classifier route → {label} (confidence {confidence:.2f})", flush=True)
        _log_routing_decision(text, label, "classifier")   # not used for training
        return label, text, None, "classifier"

    print("[Router] Local route miss → calling Haiku", flush=True)
    t_haiku = time.time()
    try:
        resp = client.messages.create(
            model=ROUTER_MODEL,
            max_tokens=300,
            messages=[{"role": "user", "content": _build_routing_prompt(
                text, speaker, history=history, voice_mode=voice_mode, task_hint=task_hint,
                facts=facts, allow_ignore=allow_ignore)}],
            extra_body=llm.fast(_structured(_routing_schema(allow_ignore))),
        )
        routing = json.loads(llm.text(resp))
        agent_name = routing.get("agent") or "jarvis"
        intent = routing.get("intent") or text
        print(f"[Router] Haiku route → {agent_name} ({(time.time()-t_haiku)*1000:.0f}ms)", flush=True)
        _log_routing_decision(text, agent_name, "haiku")
        # Overheard speech isn't a routing decision the classifier is measured on
        if prediction is not None and agent_name != "ignore":
            _log_router_shadow(text, prediction, agent_name)
        return agent_name, intent, routing.get("direct_response"), "haiku"
    except Exception as e:
        print(f"[Router] Haiku routing error: {e}", flush=True)
        _log_routing_decision(text, "error", "error")
        return "error", text, None, "error"


def route(text, speaker, history=None, last_full=None, voice_mode=True,
          channel="voice", task_sources=None, chat_id=0, voice_status=None):
    """
    Main entry point for both the voice loop and Telegram. Returns:
      {"response_text": str, "full_response": str|None, "force_text": bool}
    plus "ignored": True when, by voice, the text wasn't meant for Jarvis
    (overheard conversation): say nothing;
    and "speaker" when the request itself said who the reply is for (the
    answer to "Gio or Kenz?", "send it to Kenz").
    voice_mode: reply should be spoken (short, no markdown).
    channel:    "voice" (the Pi speaker) or "telegram".
    task_sources: today's per-agent lists from the morning brief; loaded from
                  shared state when not passed.
    speaker:    "gio" / "kenz", or None when unknown (voice ID off) — see
                "Who is asking?" above.
    voice_status: voice ID result for this request (see "Sensitivity tiers");
                None when identity is known otherwise (Telegram).
    """
    history = history or []
    chat = _chat_key(channel, chat_id)
    asker = speaker       # who is talking, if known (never a guess from the text)
    print(f"[Router] Input: {text[:80]} speaker={speaker} channel={channel}", flush=True)

    # Speaker unknown (voice ID off): is this the answer to "Gio or Kenz?"
    if speaker is None:
        answer = _owner_answer(text, chat)
        if answer:
            original, who = answer
            print(f"[Router] Owner answer → {who}: re-running {original[:60]!r}", flush=True)
            out = route(original, who, history, last_full, voice_mode, channel, task_sources, chat_id,
                        voice_status)
            name = _speaker_from_text(text)          # None for "both of us"
            return {**out, "speaker": name} if name else out

    # The answer to an agent's question ("Upstairs or downstairs?"), or Jarvis's
    answering = _agent_answer(text, chat)
    asked = _own_question(chat)

    # Who the request is for: the known speaker, else a name said in it
    named = _speaker_from_text(text) if speaker is None else None
    owner_known = speaker is not None or named is not None or _mentions_shared(text)
    # Whose personal memories may be used: who's asking (if known) and who's named
    people = tuple({speaker, named, _speaker_from_text(text)} - {None})
    speaker = speaker or named or DEFAULT_SPEAKER

    try:
        # An alarm is ringing: "stop", "okay, I'm up"
        if channel == "voice" and _stops_alarm(text):
            off = _timers().stop_ringing()
            if off:
                return {"response_text": off, "full_response": off, "force_text": False}

        if answering:
            blocked = _gate(access(answering), voice_status)
            if blocked:
                return blocked
            print(f"[Router] Answer to {answering}'s question", flush=True)
            result = dispatch(answering, text, {"original_message": text}, speaker,
                              voice_mode=voice_mode, chat_id=chat_id)
            _remember_question(result, answering, chat)
            return _render(result, speaker, voice_mode)

        # "Are you sure?", after "forget everything"
        if asked.get("erase_memory"):
            blocked = _gate("household", voice_status)
            if blocked:
                return blocked
            if ERASE_YES_RE.fullmatch(_bare(text)):
                return _say(memory.forget_all())
            if ERASE_NO_RE.fullmatch(_bare(text)):
                return _say("Okay, I'll keep everything.")

        # "Text Kenz the shopping list": look that up, then send it
        to, what = _send_to(text)
        if to and what.endswith("list"):
            blocked = _gate("personal", voice_status)
            if blocked:
                return blocked
            out = route(what, asker, None, None, False, channel, task_sources, chat_id, voice_status)
            if out.get("failed") or not out["full_response"]:
                return out
            name = household.display_name(to)
            return _say(f"I've sent {name} {what}." if _text_for(asker, to, out["full_response"])
                        else f"Sorry, I couldn't send that to {name}.")

        # "Text Kenz I'm late", or what to tell Kenz when that was asked
        request = text
        if asked.get("message_to"):
            if NEVER_MIND_RE.fullmatch(_bare(text)):
                return _say("Okay, nothing sent.")
            if re.match(r"(?:that|to)\b", _bare(text)) or keyword_label(text) is None:
                request = f"tell {asked['message_to']} {text}"
        message = _message_request(request)
        if message:
            blocked = _gate("personal", voice_status)
            if blocked:
                return blocked
            out = _pass_on(*message, request, asker, chat)
            if out:
                return out

        # "Text me the shopping list": look that up, then send it
        subject = _text_me_subject(text)
        if subject:
            blocked = _gate("personal", voice_status)
            if blocked:
                return blocked
            out = route(subject, asker, history, last_full, False, channel, task_sources, chat_id, voice_status)
            if chat in _pending_owner:              # "Gio or Kenz?" — ask first, then send
                _pending_owner[chat]["text"] = text
                return out
            return {**out, "force_text": bool(out.get("full_response"))}

        # Text me that
        said = [h["content"] for h in history if h["role"] == "assistant"]
        last_said = said[-1] if said else None
        if last_full and _is_text_me(text, last_full, last_said):
            blocked = _gate("personal", voice_status)
            if blocked:
                return blocked
            if channel != "voice" and to and to != asker:      # by voice, whoever asks may be the one named
                sent = _text_for(asker, to, last_full)
                name = household.display_name(to)
                return {"response_text": f"Sent to {name}." if sent else f"Sorry, I couldn't send that to {name}.",
                        "full_response": last_full, "force_text": False}
            return {"response_text": last_full, "full_response": last_full, "force_text": True, "speaker": to}

        # Hear more: go on with the last answer (which may have been personal).
        # If all of it was already said, it's a question for Claude, who sees
        # the conversation ("tell me more" after a short web answer)
        if last_full and last_full != last_said and _is_hear_more(text, last_full, last_said):
            blocked = _gate("personal", voice_status)
            if blocked:
                return blocked
            more = _truncate_for_voice(last_full, speaker, said[-3:]) if voice_mode else last_full
            return {"response_text": more, "full_response": last_full, "force_text": False}

        # "1 is done" — a task numbered in today's brief. Typed, "3" is enough;
        # by voice it must say done ("3 is done"), never a bare "three"
        numbers = task_list.done_numbers(text)
        if numbers and channel == "voice" and not task_list.says_done(text):
            print(f"[Router] {numbers} without 'done' by voice — not ticking off", flush=True)
            numbers = None
        if numbers:
            items = _todays_brief(speaker)
            if items and all(1 <= n <= len(items) for n in numbers):
                lists = sorted({i["list"] for i in items if i["n"] in numbers})
                blocked = _gate(_strictest([access(a) for a in lists]), voice_status)
                if blocked:
                    return blocked
                if not owner_known and any(needs_speaker(a) for a in lists):
                    return _ask_owner(text, chat)
                print(f"[Router] Brief items {numbers} done", flush=True)
                _log_routing_decision(text, "brief_done", "local")
                response_text = _complete_from_brief(numbers, items, speaker, chat_id)
                return {"response_text": response_text, "full_response": response_text, "force_text": False}

        # Household memory: "remember that…", "forget…", "what do you remember?"
        if memory.ENABLED and memory.is_command(text):
            blocked = _gate("household", voice_status)
            if blocked:
                return blocked
            response_text = memory.handle_command(text, asker, people, voice_mode)
            if memory.command(text)[0] == "forget_all":
                return _ask(response_text, chat, erase_memory=True)
            # "What do you know?" by voice reads the latest few; "text me that"
            # then sends the whole list
            full = (memory.describe(people) if voice_mode and memory.command(text)[0] == "list"
                    else response_text)
            return {"response_text": response_text, "full_response": full, "force_text": False}

        # Timers and alarms ring on the Pi speaker only (the time is fine anywhere)
        if _is_timer_request(text):
            if channel != "voice" and not _asks_only_the_time(text):
                return {"response_text": "Timers and alarms live on the speaker — just ask me out loud.",
                        "full_response": None, "force_text": False}
            response_text = _handle_timer(text)
            return {"response_text": response_text, "full_response": response_text, "force_text": False}

        # Music plays on the Pi speaker only
        if _is_music_request(text):
            if channel != "voice":
                return {"response_text": "Music plays on the speaker — just ask me out loud.",
                        "full_response": None, "force_text": False}
            print("[Router] Music command", flush=True)
            _log_routing_decision(text, "music", "local")
            response_text = _handle_music(text)
            return {"response_text": response_text, "full_response": None, "force_text": False}

        # An overview — both agents asked at the same time (only those in
        # registry.json: some installs skip one)
        fan_out = _fan_out_agents()
        if fan_out and _is_multi_agent(text):
            blocked = _gate(_strictest([access(a) for a in fan_out]), voice_status)
            if blocked:
                return blocked
            if not owner_known and any(needs_speaker(a) for a in fan_out):
                return _ask_owner(text, chat)
            return _overview(text, speaker, voice_mode, chat_id)

        # Explicit web search
        if _is_web_search(text):
            print("[Router] Web search → Gemini", flush=True)
            _log_routing_decision(text, "gemini_search", "local")
            response_text = _search(text, speaker, voice_mode, people)
            return {"response_text": response_text, "full_response": response_text, "force_text": False}

        # Completed task? Hint the list it was on in today's brief
        task_hint = None
        if _is_completion_request(text):
            sources = task_sources if task_sources is not None else state.get_task_sources(speaker)
            task_hint = _find_task_source(text, sources)
            if task_hint:
                print(f"[Router] Task found in today's {task_hint} list", flush=True)

        facts = memory.relevant(text, people)
        agent_id, intent, direct, method = _route_with_haiku(text, speaker, history, voice_mode, task_hint,
                                                             facts, allow_ignore=(channel == "voice"))
        params = {"original_message": text}

        # Never pretend a failed request succeeded
        if agent_id == "error":
            return {"response_text": "Sorry, I didn't manage to process that. Please try again.",
                    "full_response": None, "force_text": False}

        # Not meant for Jarvis (overheard by the speaker's microphone): no reply
        if agent_id == "ignore":
            print(f"[Router] Not directed at Jarvis — no reply: {text[:80]!r}", flush=True)
            return {"response_text": "", "full_response": None, "force_text": False, "ignored": True}

        if agent_id == "gemini_search":
            meaning = intent if history and intent != text else None
            response_text = _search(text, speaker, voice_mode, people, meaning)
            return {"response_text": response_text, "full_response": response_text, "force_text": False}

        if agent_id in ("none", "null", "", None, "jarvis"):
            # Only words: nothing was done, so they mustn't say that it was
            if not direct or commands.pretends(direct, text):
                print(f"[Router] No agent was asked, yet the answer is {direct!r}: not said", flush=True)
                return {"response_text": commands.NOTHING_CHANGED_TEXT if direct else llm.NO_ANSWER_TEXT,
                        "full_response": None, "force_text": False}
            return {"response_text": direct, "full_response": direct, "force_text": False}

        blocked = _gate(access(agent_id), voice_status)
        if blocked:
            return blocked
        if not owner_known and needs_speaker(agent_id):
            return _ask_owner(text, chat)

        result = dispatch(agent_id, intent, params, speaker, voice_mode=voice_mode, chat_id=chat_id)

        # Agent couldn't find the task, but today's brief says it's on the other list
        if task_hint and agent_id != task_hint and _agent_not_found(result):
            blocked = _gate(access(task_hint), voice_status)
            if blocked:
                return blocked
            if not owner_known and needs_speaker(task_hint):
                return _ask_owner(text, chat)
            print(f"[Router] {agent_id} couldn't find it → retrying on {task_hint}", flush=True)
            agent_id = task_hint
            result = dispatch(task_hint, intent, params, speaker, voice_mode=voice_mode, chat_id=chat_id)

        _remember_question(result, agent_id, chat)
        return _render(result, speaker, voice_mode)

    except Exception as e:
        import traceback
        print(f"[Router] Error: {e}", flush=True)
        print(traceback.format_exc(), flush=True)
        return {"response_text": "Something went wrong. Please try again.", "full_response": None, "force_text": False}
