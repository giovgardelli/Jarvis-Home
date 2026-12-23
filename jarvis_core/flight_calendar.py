"""
Reading the household's Google Calendar for flights, and the names of airports
and cities: what the two flight agents (Drew Parture and Miles Ahead) share.
"""
from datetime import datetime

import pytz
from googleapiclient.discovery import build

from jarvis_core.config import TIMEZONE

PT = pytz.timezone(TIMEZONE)

# Airport codes recognized in an event's title or description
KNOWN_AIRPORTS = {
    "ABQ", "ANC", "ATL", "AUS", "BNA", "BOI", "BOS", "BUR", "BWI", "BZN", "CLT", "CMH",
    "DAL", "DCA", "DEN", "DFW", "DTW", "ELP", "EUG", "EWR", "FAI", "FAT", "FLL", "GEG",
    "HNL", "HOU", "IAD", "IAH", "IND", "ITO", "JFK", "JNU", "KOA", "LAS", "LAX", "LGA",
    "LGB", "LIH", "MCI", "MCO", "MDW", "MFR", "MIA", "MKE", "MRY", "MSP", "MSY", "OAK",
    "OGG", "ONT", "ORD", "PDX", "PHL", "PHX", "PIT", "PSP", "RDU", "RNO", "SAN", "SAT",
    "SBA", "SBP", "SEA", "SFO", "SJC", "SJU", "SLC", "SMF", "SNA", "STL", "STS", "TPA",
    "TUS",
}

# Common city names in airline event titles → airport code (Southwest-heavy;
# ambiguous metro areas like New York or Chicago are left out on purpose)
CITY_CODES = {
    "san francisco": "SFO", "los angeles": "LAX", "oakland": "OAK", "san jose": "SJC",
    "san diego": "SAN", "burbank": "BUR", "long beach": "LGB", "orange county": "SNA",
    "ontario": "ONT", "palm springs": "PSP", "sacramento": "SMF", "las vegas": "LAS",
    "phoenix": "PHX", "denver": "DEN", "seattle": "SEA", "portland": "PDX",
    "salt lake": "SLC", "honolulu": "HNL", "boston": "BOS", "atlanta": "ATL",
    "miami": "MIA", "dallas": "DAL", "austin": "AUS", "nashville": "BNA",
    "orlando": "MCO", "tampa": "TPA", "new orleans": "MSY", "san antonio": "SAT",
    "minneapolis": "MSP", "detroit": "DTW", "charlotte": "CLT", "philadelphia": "PHL",
    "st. louis": "STL", "saint louis": "STL", "kansas city": "MCI", "raleigh": "RDU",
    "pittsburgh": "PIT", "boise": "BOI", "spokane": "GEG", "anchorage": "ANC",
    "maui": "OGG", "kona": "KOA", "kauai": "LIH", "fort lauderdale": "FLL",
    "baltimore": "BWI", "reno": "RNO", "tucson": "TUS", "albuquerque": "ABQ",
    "el paso": "ELP", "fresno": "FAT", "santa barbara": "SBA", "eugene": "EUG",
    "medford": "MFR", "bozeman": "BZN", "juneau": "JNU", "fairbanks": "FAI",
    "milwaukee": "MKE", "indianapolis": "IND", "columbus": "CMH", "san juan": "SJU",
}

# Airport code → city, for speaking (voice replies never read out codes)
AIRPORT_CITIES = {code: city.title() for city, code in CITY_CODES.items() if city != "saint louis"}
AIRPORT_CITIES.update({
    "JFK": "New York", "LGA": "New York", "EWR": "Newark", "ORD": "Chicago", "MDW": "Chicago",
    "DFW": "Dallas", "IAD": "Washington", "DCA": "Washington", "HOU": "Houston", "IAH": "Houston",
    "SBP": "San Luis Obispo", "ITO": "Hilo", "STL": "St. Louis",
})


def spoken_city(code):
    """'Seattle' for 'SEA'; the code itself if unknown; '' for ''."""
    return AIRPORT_CITIES.get(code, code) if code else ""


# What people call a place (lowercase) → the airports they may mean: the codes,
# the cities above and a few short names
PLACES = {}
for _name, _codes in [*((c.lower(), c) for c in KNOWN_AIRPORTS), *CITY_CODES.items(),
                      *((city.lower(), code) for code, city in AIRPORT_CITIES.items()),
                      ("sf", "SFO"), ("san fran", "SFO"), ("la", "LAX"), ("vegas", "LAS"), ("st louis", "STL"),
                      ("nyc", "JFK LGA"), ("dc", "DCA IAD")]:
    PLACES.setdefault(_name, set()).update(_codes.split())
del PLACES["sat"]       # Saturday, more often than San Antonio


def _service():
    from jarvis_core.google_auth import get_credentials
    return build("calendar", "v3", credentials=get_credentials())


def events_between(start, end):
    """Every calendar event that isn't over by `start` and begins before `end`,
    in order. Google sends them in pages, and a repeating event counts once for
    every day it falls on, so a flight two months out can be on a later page."""
    service, events, page = _service(), [], None
    while True:
        result = service.events().list(
            calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
            singleEvents=True, orderBy="startTime", maxResults=2500, pageToken=page,
        ).execute()
        events += result.get("items", [])
        page = result.get("nextPageToken")
        if not page:
            return events


def full_event(event):
    """The event with its description (the route and confirmation are in there),
    asked for separately when the list came without one."""
    if event.get("description") or not event.get("id"):
        return event
    try:
        return _service().events().get(calendarId="primary", eventId=event["id"]).execute() or event
    except Exception as e:
        print(f"[Calendar] Couldn't read event {event['id']}: {e}", flush=True)
        return event


def time_of(flight, key="departure_time"):
    """When a flight leaves (key="arrival_time": lands), in the household's
    time zone. None for an all-day event, which has no time."""
    raw = flight.get(key) or ""
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(PT) if "T" in raw else None
