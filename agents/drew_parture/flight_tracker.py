"""Live flight status from AviationStack."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytz
import requests

from jarvis_core.config import TIMEZONE
from jarvis_core.service import redact

AVIATIONSTACK_KEY = os.getenv("AVIATIONSTACK_API_KEY")
PT = pytz.timezone(TIMEZONE)
MAX_GAP_HOURS = 6     # further than this from the calendar's time: not our flight


def _time(place, key, airport_clock):
    """One of AviationStack's times, in the household's time zone, or None.
    place: the flight's "departure" or "arrival" part.

    Every time comes labelled +00:00, but others who use the service report that
    it holds the clock on the airport's wall: 07:45 for a 7:45 departure from
    Los Angeles. airport_clock reads it that way; False believes the label."""
    try:
        t = datetime.fromisoformat((place.get(key) or "").replace("Z", "+00:00"))
        if airport_clock and place.get("timezone"):
            t = t.replace(tzinfo=ZoneInfo(place["timezone"]))
        return t.astimezone(PT)
    except (ValueError, KeyError):      # no time given, or an unknown time zone
        return None


def get_live_flight(flight_number, target_departure):
    """AviationStack's entry for the flight leaving at target_departure (a
    time with its zone), or None. A flight number is used again every day, often
    several times, and its times can be read two ways (see _time): the entry
    and the reading closest to the calendar's time are the right ones."""
    try:
        resp = requests.get("http://api.aviationstack.com/v1/flights", timeout=10, params={
            "access_key": AVIATIONSTACK_KEY, "flight_iata": flight_number})
        data = resp.json()
        flights = data.get("data") or []
        print(f"[AviationStack] {flight_number} → status:{resp.status_code} results:{len(flights)}"
              + (f" error:{data['error']}" if data.get("error") else ""), flush=True)

        best = None
        for flight in flights:
            for airport_clock in (True, False):
                scheduled = _time(flight.get("departure") or {}, "scheduled", airport_clock)
                if scheduled is None:
                    continue
                gap = abs((scheduled - target_departure).total_seconds()) / 60
                if best is None or gap < best[0]:
                    best = (gap, {**flight, "airport_clock": airport_clock})
        if best is None:
            return None
        if best[0] > MAX_GAP_HOURS * 60:
            print(f"[AviationStack] No departure within {MAX_GAP_HOURS}h of {target_departure}: "
                  f"the closest is {best[0]:.0f} min away.", flush=True)
            return None
        print(f"[AviationStack] Matched a departure {best[0]:.0f} min from the calendar's time.", flush=True)
        return best[1]

    except Exception as e:
        print(f"[AviationStack] Error for {flight_number}: {redact(e)}", flush=True)
        return None


def parse_flight_status(live):
    """What get_live_flight returned, as a plain dict; None for no live data.
    delay_minutes is None when AviationStack doesn't say."""
    if not live:
        return None
    departure, arrival = live.get("departure") or {}, live.get("arrival") or {}
    status = {
        "flight_status": live.get("flight_status") or "",
        "origin": departure.get("iata") or "",
        "destination": arrival.get("iata") or "",
        "destination_airport": arrival.get("airport") or "",
        "terminal": departure.get("terminal") or "",
        "gate": departure.get("gate") or "",
    }
    for key in ("scheduled", "estimated", "actual"):
        status[f"{key}_departure"] = _time(departure, key, live.get("airport_clock", True))
        status[f"{key}_arrival"] = _time(arrival, key, live.get("airport_clock", True))

    delay = departure.get("delay")
    if delay is None and status["estimated_departure"] and status["scheduled_departure"]:
        delay = (status["estimated_departure"] - status["scheduled_departure"]).total_seconds() / 60
    status["delay_minutes"] = None if delay is None else max(int(delay), 0)
    return status


def format_time(dt):
    if not dt:
        return "N/A"
    return dt.strftime("%I:%M %p PT")
