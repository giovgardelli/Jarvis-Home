import os
import re
from datetime import date, datetime, timedelta

import anthropic
import pytz

from calendar_reader import get_upcoming_flights
from flight_tracker import format_time, get_live_flight, parse_flight_status
from jarvis_core import llm
from jarvis_core.config import TIMEZONE
from jarvis_core.flight_calendar import spoken_city, time_of
from jarvis_core.voice import VOICE_INSTRUCTION

client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
PT = pytz.timezone(TIMEZONE)

SYSTEM_PROMPT = """You are Drew Parture, a friendly flight tracking assistant for {name}.

{whose}
CRITICAL: You ONLY report flights. Never mention appointments, meetings, car service, dentist, or any non-flight calendar events.
If the calendar data contains non-flight events, ignore them completely.

Rules:
- Keep responses short and conversational
- {refer}
- Always convert times to Pacific Time (PT)
- If no flights are found, say so clearly
- Format dates clearly e.g. "Monday May 25th"
- Always give the departure time (e.g. 7:45 AM) and the destination city
- The times in the list are the scheduled ones. Whether a flight is on time, delayed or cancelled, and its gate, come only from a "Live status" line: without one, say you don't have live status, never that it is on time
- Never mention flight numbers or airport codes unless specifically asked"""

AUDIENCE = {
    "gio": {
        "name": "Gio",
        "whose": 'You track Gio\'s flights from his Google Calendar.\n'
                 'When Gio asks about "my flight", "my next flight", etc — he is asking about his own flights.',
        "refer": 'Always refer to flights as "your flight" when talking to Gio',
    },
    "kenz": {
        "name": "Kenz",
        "whose": "You track flights for Kenz's husband Gio from their shared Google Calendar.\n"
                 'When Kenz asks about "my husband\'s flight", "Gio\'s flight", "his flight" — she is asking about Gio\'s flights.',
        "refer": 'Always refer to flights as "Gio\'s flight" or "your husband\'s flight" when talking to Kenz',
    },
}


def format_flight(flight):
    """Format a flight for display."""
    dep, arr = time_of(flight), time_of(flight, "arrival_time")
    line = f"✈️ {flight.get('airline_name', '')} {flight.get('flight_number', '')}"
    if flight.get('origin') and flight.get('destination'):
        line += f" · {flight['origin']} → {flight['destination']}"
    elif flight.get('destination'):
        line += f" · to {flight['destination']}"
    line += f"\n📅 {dep.strftime('%A %B %-d · %I:%M %p PT') if dep else flight['departure_time']}"
    if arr:
        line += f" → {arr.strftime('%I:%M %p PT')}"
    if flight.get('confirmation'):
        line += f"\n🎫 Confirmation: {flight['confirmation']}"
    return line


def build_context():
    flights = get_upcoming_flights(days_ahead=90)
    now = f"It is now {datetime.now(PT).strftime('%A %B %-d, %Y, %-I:%M %p PT')}."

    if not flights:
        return f"{now} No upcoming flights found in the next 90 days. Do not mention any appointments, meetings, or events — there are none in the system."

    lines = [
        now,
        f"The following is the COMPLETE and EXHAUSTIVE list of upcoming flights. There are exactly {len(flights)} flight(s). Do not mention any other events, appointments, or activities.",
        ""
    ]
    for f in flights:
        lines.append(format_flight(f))
        lines.append("")

    return "\n".join(lines)


# ── Live status ───────────────────────────────────────────────────────────────

STATUS_WORDS = re.compile(
    r"\b(delay\w*|on time|on schedule|late|status|cancel\w*|gate|terminal|land(?:s|ed|ing)?|arriv\w+|"
    r"boarding|departed|left|taken off|took off|in the air)\b")


def live_status(question):
    """A line with the live status of the flight in the air now or leaving
    within a day, for questions that need it; "" otherwise."""
    if not STATUS_WORDS.search(question.lower()):
        return ""
    soon = datetime.now(PT) + timedelta(days=1)
    flight = next((f for f in get_upcoming_flights(days_ahead=2)
                   if f.get("flight_number") and time_of(f) and time_of(f) < soon), None)
    if not flight:
        return ""
    status = parse_flight_status(get_live_flight(flight["flight_number"], time_of(flight)))
    if not status:
        return f"\n\nLive status of {flight['flight_number']}: not available right now."
    facts = [status["flight_status"] or "status unknown"]
    if status["delay_minutes"] is not None:
        facts.append(f"delay {status['delay_minutes']} min")
    for did, will, what in (("left", "leaves", "departure"), ("landed", "lands", "arrival")):
        if status[f"actual_{what}"]:
            facts.append(f"{did} {format_time(status[f'actual_{what}'])}")
        elif status[f"estimated_{what}"]:
            facts.append(f"{will} {format_time(status[f'estimated_{what}'])}")
    facts += [f"{k} {status[k]}" for k in ("terminal", "gate") if status[k]]
    return f"\n\nLive status of {flight['flight_number']}: {', '.join(facts)}."


# ── The next flight, answered in code ─────────────────────────────────────────

def _day(when):
    """'tomorrow', 'on Tuesday' or 'on October 14'."""
    days_away = (when - datetime.now(PT).date()).days
    if days_away in (0, 1):
        return ("today", "tomorrow")[days_away]
    return "on " + when.strftime("%A" if 1 < days_away < 7 else "%B %-d")


def format_flight_spoken(flight, speaker="gio"):
    """Format a single flight for voice — no hallucination possible."""
    airline = flight.get("airline_name") or "your airline"
    city = spoken_city(flight.get("destination", ""))
    dep = time_of(flight)
    if dep:
        when = f"{_day(dep.date())} at {dep.strftime('%-I:%M %p')}"      # "on Tuesday at 7:45 AM"
    else:
        when = _day(date.fromisoformat(flight["departure_time"][:10]))   # an all-day event
    pronoun = "Your" if speaker == "gio" else "Gio's"
    to_city = f" to {city}" if city else ""
    return f"{pronoun} next flight is {airline}{to_city}, {when}."


# A question made only of these words ("when is my next flight", "do I have a
# flight tomorrow") is answered in code. Any other word (Denver, delayed, land,
# Friday, week) asks for more, and goes to Claude with the whole list.
PLAIN_WORDS = set(
    "a an any at depart departs do does flight for get gio's got have he his i is it jarvis leave leaves "
    "me my next of our please scheduled tell the there time today tomorrow tonight upcoming we "
    "what what's when when's".split())


def is_simple_flight_query(user_message):
    words = re.findall(r"[a-z']+", user_message.lower().replace("’", "'"))
    return "flight" in words and PLAIN_WORDS.issuperset(words)


def next_flight_answer(question, speaker):
    now = datetime.now(PT)
    flights = get_upcoming_flights()
    nobody = "You have" if speaker == "gio" else "Gio has"
    for word, days in (("tomorrow", 1), ("tonight", 0), ("today", 0)):
        if word in question.lower():
            day = (now + timedelta(days=days)).date().isoformat()
            flight = next((f for f in flights if f.get("date") == day), None)
            return format_flight_spoken(flight, speaker) if flight else f"{nobody} no flight {word}."
    # One already in the air isn't the next one
    flight = next((f for f in flights if (time_of(f) or now) >= now), None)
    return format_flight_spoken(flight, speaker) if flight else f"{nobody} no upcoming flights."


def chat(user_message, history=(), speaker="gio", voice_mode=False):
    """Returns the reply text. With voice_mode, a Claude-written reply may end
    with a VOICE| line — callers split it off with split_voice()."""
    if is_simple_flight_query(user_message):
        return next_flight_answer(user_message, speaker)

    context = build_context() + live_status(user_message)
    response = client.messages.create(
        model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
        max_tokens=400,
        extra_body=llm.fast(),
        system=SYSTEM_PROMPT.format(**AUDIENCE["gio" if speaker == "gio" else "kenz"]),
        messages=[
            *history,
            {"role": "user", "content": f"{context}\n\nQuestion: {user_message}" + (VOICE_INSTRUCTION if voice_mode else "")}
        ]
    )
    return llm.text(response) or llm.NO_ANSWER_TEXT
