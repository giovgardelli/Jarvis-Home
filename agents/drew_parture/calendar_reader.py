"""Finding flights in the household's Google Calendar."""
import re
import time
from datetime import datetime, timedelta

import pytz

from jarvis_core.config import TIMEZONE
from jarvis_core.flight_calendar import CITY_CODES, KNOWN_AIRPORTS, events_between, full_event, time_of

PT = pytz.timezone(TIMEZONE)

UPCOMING_DAYS = 90
CACHE_SECONDS = 2 * 60 * 60

_upcoming = None        # the flights of the next UPCOMING_DAYS
_upcoming_at = 0


def invalidate_cache():
    """Read the calendar afresh on the next question."""
    global _upcoming
    _upcoming = None
    print("[Cache] Flight cache cleared", flush=True)


AIRLINE_CODES = {
    "delta": "DL", "united": "UA", "american": "AA",
    "southwest": "WN", "jetblue": "B6", "alaska": "AS",
    "spirit": "NK", "frontier": "F9", "hawaiian": "HA",
    "sun country": "SY", "breeze": "MX", "avelo": "XP"
}

# Spoken airline names by IATA code (events often say "AS 1234", not "Alaska")
AIRLINE_NAMES = {
    "DL": "Delta", "UA": "United", "AA": "American Airlines", "WN": "Southwest",
    "B6": "JetBlue", "AS": "Alaska Airlines", "NK": "Spirit", "F9": "Frontier",
    "HA": "Hawaiian Airlines", "SY": "Sun Country", "MX": "Breeze", "XP": "Avelo",
}

def _destination_from_title(title):
    """Airport code for the destination named in an event title, or ''."""
    codes = [c for c in re.findall(r"\b([A-Z]{3})\b", title) if c in KNOWN_AIRPORTS]
    if codes:
        return codes[-1]
    lower = title.lower()
    hits = [(lower.find(city), code) for city, code in CITY_CODES.items() if city in lower]
    return max(hits)[1] if hits else ""


def parse_southwest_flight(event):
    """Parse a Southwest flight event."""
    title = event.get("summary", "")
    description = event.get("description", "")
    full_text = f"{title} {description}"

    if "southwest" not in full_text.lower() and "WN" not in title:
        return None

    flight = dict()
    flight["title"] = title
    flight["airline_name"] = "Southwest"
    flight["airline_code"] = "WN"

    # Extract flight number
    match = re.search(r'WN\s*(\d{1,4})', title)
    if match:
        flight["flight_number"] = f"WN{match.group(1)}"
    else:
        return None

    # Try description for airports first
    origin = None
    destination = None
    if description:
        route_match = re.search(
            r'\b([A-Z]{3})\b\s+\d{2}:\d{2}.*?-.*?\b([A-Z]{3})\b\s+\d{2}:\d{2}',
            description
        )
        if route_match:
            origin = route_match.group(1)
            destination = route_match.group(2)
        else:
            codes = re.findall(r'\b([A-Z]{3})\b', description)
            filtered = [c for c in codes if c in KNOWN_AIRPORTS]
            if len(filtered) >= 2:
                origin = filtered[0]
                destination = filtered[-1]

    # Fallback to the title: destination from an airport code or city name
    # ("Flight to San Francisco"). The origin is left blank if not stated.
    if not origin or not destination:
        origin = ""
        destination = _destination_from_title(title)

    flight["origin"] = origin or ""
    flight["destination"] = destination or ""

    flight.update(_details(event))
    return flight


def _details(event):
    """Confirmation code and times, from any airline's event."""
    text = f"{event.get('summary', '')} {event.get('description', '')}"
    confirmation = re.search(r'confirmation[^:]*:\s*([A-Z0-9]{5,8})', text, re.IGNORECASE)
    start, end = event.get("start", {}), event.get("end", {})
    departure = start.get("dateTime", start.get("date", ""))
    return {
        "confirmation": confirmation.group(1) if confirmation else "",
        "departure_time": departure,
        "arrival_time": end.get("dateTime", end.get("date", "")),
        "date": departure[:10],
    }


# What makes an event a flight, besides a flight number: these words in its
# title, or "Delta to Atlanta". An airline's name alone doesn't ("Dinner with
# the Alaska cousins", "Pay United credit card").
FLIGHT_TITLE = re.compile(
    r"\b(?:flight|airlines?|air lines|airways)\b"
    rf"|\b(?:{'|'.join(AIRLINE_CODES)}) to\b", re.IGNORECASE)
KNOWN_CODES = "|".join(AIRLINE_NAMES)
ANY_CODE = "[A-Z]{2}|[A-Z][0-9]"


def _number(codes, text):
    """'AS1234' for "AS 1234" when AS is one of the codes, or ''."""
    match = re.search(rf"\b({codes})\s*(\d{{1,4}})\b", text)
    return match.group(1) + match.group(2) if match else ""


def _airline_in(text):
    """IATA code of the first airline named in the text ("Alaska" → AS), or None."""
    found = re.search(rf"\b({'|'.join(AIRLINE_CODES)})\b", text, re.IGNORECASE)
    return AIRLINE_CODES[found.group(1).lower()] if found else None


def parse_flight_from_event(event):
    """Flight details from any airline's calendar event; None if it isn't a flight."""
    title = event.get("summary", "")
    description = event.get("description", "")
    text = f"{title} {description}"

    # The airline named in the text wins ("Alaska Airlines AS 1234", or just
    # "Alaska Airlines flight 1234"), then any flight number in the title
    named = _airline_in(text)
    number = _number(named, text) if named else ""
    if named and not number:
        bare = re.search(r"\bflight\s*#?\s*(\d{1,4})\b", text, re.IGNORECASE)
        number = named + bare.group(1) if bare else ""
    number = number or _number(KNOWN_CODES, title)
    if not number and not FLIGHT_TITLE.search(title):
        return None
    number = number or _number(KNOWN_CODES, text) or _number(ANY_CODE, text)

    # Airports: "LAX → SEA" gives both; otherwise the destination comes from a
    # code or city name ("Flight to Seattle"), and the origin stays blank
    airports = [c for c in re.findall(r"\b[A-Z]{3}\b", text) if c in KNOWN_AIRPORTS]
    if len(airports) >= 2:
        origin, destination = airports[0], airports[-1]
    else:
        origin, destination = "", _destination_from_title(title) or _destination_from_title(description)

    code = named or number[:2]
    return {
        "title": title,
        "flight_number": number,
        "airline_code": number[:2] or named or "",
        "airline_name": AIRLINE_NAMES.get(code, code),   # as spoken: "Alaska Airlines"
        "origin": origin,
        "destination": destination,
        **_details(event),
    }


def _flight_in(event):
    title = event.get("summary", "")
    if "WN" in title or "southwest" in title.lower():
        event = full_event(event)
        return parse_southwest_flight(event) or parse_flight_from_event(event)
    return parse_flight_from_event(event)


def _flights_between(start, end):
    flights = [f for f in map(_flight_in, events_between(start, end)) if f]
    print(f"[Calendar] {len(flights)} flights between {start:%b %-d} and {end:%b %-d}", flush=True)
    return flights


def get_flights_to_track():
    """Flights for live alerts: departed in the last 12h (so a red-eye still
    gets its landing alert after midnight) through the next 36h. Rolling
    window, independent of the 9AM morning heads-up window."""
    now = datetime.now(PT)
    return _flights_between(now - timedelta(hours=12), now + timedelta(hours=36))


def get_todays_flights():
    """Flights from the start of today through 9 AM tomorrow."""
    midnight = datetime.now(PT).replace(hour=0, minute=0, second=0, microsecond=0)
    return _flights_between(midnight, midnight + timedelta(days=1, hours=9))


def get_upcoming_flights(days_ahead=UPCOMING_DAYS):
    """Flights in the next days_ahead days, one in the air now included. The
    calendar is read at most every 2 hours."""
    global _upcoming, _upcoming_at
    now = datetime.now(PT)
    if _upcoming is None or time.time() - _upcoming_at > CACHE_SECONDS:
        _upcoming = _flights_between(now, now + timedelta(days=UPCOMING_DAYS))
        _upcoming_at = time.time()
    horizon = now + timedelta(days=days_ahead)
    # Landed since the calendar was read, or beyond the days asked for: left out.
    # An all-day event has no times and stays.
    return [f for f in _upcoming
            if (time_of(f, "arrival_time") or now) >= now and (time_of(f) or now) <= horizon]
