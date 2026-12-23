"""Finding the flights whose fares are tracked, in the household's Google Calendar."""
import os
import re
from datetime import datetime, timedelta

import pytz

from jarvis_core.config import TIMEZONE
from jarvis_core.flight_calendar import KNOWN_AIRPORTS, events_between, full_event, spoken_city

# Airlines whose fares are tracked: code -> (name as Google Flights shows it,
# where to rebook). Only airlines that let you rebook at a lower fare and keep
# the difference as credit on the fares you buy. (Alaska was left out on
# purpose: no credit on Saver fares. Drew Parture still tracks its delays.)
TRACKED_AIRLINES = {
    "WN": ("Southwest", "southwest.com"),
}

# Optional, in .env: the route you usually fly (USUAL_ROUTE=BOS-BWI), for an
# event that only says where to ("Flight to Baltimore"). Empty: not tracked,
# rather than priced from a guessed airport.
USUAL_ROUTE = re.findall(r"[A-Z]{3}", os.environ.get("USUAL_ROUTE", "").upper())


def tracked_airline(flight_number):
    """(name, rebook site) for a flight number like 'AS1234', or None."""
    return TRACKED_AIRLINES.get((flight_number or "")[:2].upper())


def _is_tracked_title(title):
    """Cheap pre-filter on the event title, before the event is parsed."""
    lower = title.lower()
    return any(re.search(rf'\b{code}\s*\d', title) or name.lower() in lower
               for code, (name, _) in TRACKED_AIRLINES.items())


def _route(title, description):
    """(origin, destination) airport codes, or None."""
    timed = re.search(r'\b([A-Z]{3})\b\s+\d{2}:\d{2}.*?-.*?\b([A-Z]{3})\b\s+\d{2}:\d{2}', description)
    if timed:
        return timed.groups()
    codes = [c for c in re.findall(r'\b([A-Z]{3})\b', f"{title} {description}") if c in KNOWN_AIRPORTS]
    if len(codes) >= 2:
        return codes[0], codes[-1]
    # Only where to: one end of the usual route, if that's set
    place = title.lower().split(" to ")[-1]
    if len(USUAL_ROUTE) == 2:
        for origin, destination in (USUAL_ROUTE, USUAL_ROUTE[::-1]):
            if re.search(rf"\b({destination}|{re.escape(spoken_city(destination))})\b", place, re.IGNORECASE):
                return origin, destination
    return None


def parse_tracked_flight(event):
    """A tracked airline's flight from a calendar event, or None. The title
    needs the flight number ("WN 1234", "Flight to Denver (WN 1234)"); the
    airline's name alone isn't enough."""
    title = event.get("summary", "")
    description = event.get("description", "")

    number = re.search(rf"\b({'|'.join(TRACKED_AIRLINES)})\s*(\d{{1,4}})\b", title)
    if not number:
        return None
    code, digits = number.groups()
    route = _route(title, description)
    if not route:
        print(f"Could not determine route from title: {title}", flush=True)
        return None

    confirmation = re.search(r'confirmation[^:]*:\s*([A-Z0-9]{5,8})', f"{title} {description}", re.IGNORECASE)
    start = event.get("start", {})
    departure = start.get("dateTime", start.get("date", ""))
    return {
        "flight_number": code + digits,
        "airline": TRACKED_AIRLINES[code][0],
        "origin": route[0],
        "destination": route[1],
        "confirmation": confirmation.group(1) if confirmation else "",
        "departure_time": departure,
        "date": departure[:10],
    }


def get_tracked_flights(days_ahead=60):
    """All tracked-airline flights in the next N days."""
    now = datetime.now(pytz.timezone(TIMEZONE))
    events = [full_event(e) for e in events_between(now, now + timedelta(days=days_ahead))
              if _is_tracked_title(e.get("summary", ""))]
    flights = [f for f in map(parse_tracked_flight, events) if f]
    print(f"Found {len(flights)} tracked flights in calendar", flush=True)
    return flights
