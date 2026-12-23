import re
from datetime import datetime, timedelta

from calendar_reader import get_tracked_flights, tracked_airline
from jarvis_core.config import today
from scraper import get_google_flights, same_flight
from sheets import (add_flight, find_flight, flight_date, get_flights, is_current, route, set_flight_status,
                    should_check_today, update_flight)

DAYS_AHEAD = 60

# Southwest fares bottom out around $49; anything bought below this can't
# meaningfully drop, so skip the price check to save SerpApi calls.
MIN_TRACK_PRICE = 55

# Don't alert on price drops of $5 or less — not worth cancel/rebook hassle.
MIN_SAVINGS_TO_ALERT = 5

deals = {}      # (flight number, date) -> the cheaper fare you were told about


def _parse_dep_time(s):
    """Minutes-since-midnight for a departure string in any known format, or
    None if unparseable. Handles ISO ('2026-08-11T07:45:00-07:00'), SerpApi
    ('2026-08-11 13:20'), '7:45 AM', and '13:20'."""
    s = (s or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        return dt.hour * 60 + dt.minute
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%I:%M %p", "%H:%M"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.hour * 60 + dt.minute
        except ValueError:
            continue
    return None


def within_one_hour(flight_departs, original_departs):
    """True if the candidate departs within 60 min of the original."""
    a = _parse_dep_time(flight_departs)
    b = _parse_dep_time(original_departs)
    if a is None or b is None:
        return True  # can't parse one side — don't exclude
    diff = abs(a - b)
    return min(diff, 1440 - diff) <= 60  # handle wrap across midnight


def dollars(value):
    """'$128.40' or 128.4 → 128.4; None for a blank or unreadable cell."""
    try:
        return float(re.sub(r"[^\d.]", "", str(value)))
    except ValueError:
        return None


def usd(amount):
    return f"${amount:.0f}" if amount == int(amount) else f"${amount:.2f}"


def short_name(flight):
    """'DEN Feb 3': enough to pick one flight out of several."""
    day = flight_date(flight)
    return f"{route(flight)[1]} {day:%b} {day.day}" if day else str(flight.get("Flight"))


def mark_cancelled(rows, calendar_flights):
    """Mark flights as Done if they're no longer in the calendar. Only within
    the days that were read: a flight further out isn't missing."""
    in_calendar = {(f["flight_number"], f["date"]) for f in calendar_flights}
    for row in rows:
        number, day = str(row.get("Flight", "")).strip(), flight_date(row)
        if (not is_current(row) or row.get("Status") == "Paused" or not day
                or day > today() + timedelta(days=DAYS_AHEAD) or (number, day.isoformat()) in in_calendar):
            continue
        print(f"Flight {number} on {day} no longer in calendar — marking Done", flush=True)
        set_flight_status(number, day.isoformat(), "Done")
        row["Status"] = "Done"


def add_new_flights(rows, calendar_flights):
    """Put flights that aren't in the sheet yet in it, at today's fare. → messages"""
    messages = []
    for flight in calendar_flights:
        number, date_str = flight["flight_number"], flight["date"]
        origin, destination = flight["origin"], flight["destination"]
        if find_flight(rows, number, date_str):
            continue
        fares = get_google_flights(origin, destination, date_str)
        if fares is None:
            print(f"No answer about {number}'s fare — trying again tomorrow", flush=True)
            continue
        price = next((f["price"] for f in fares if same_flight(f.get("flight", ""), number)), None)
        add_flight(number, date_str, f"{origin}-{destination}", flight.get("departure_time", ""),
                   flight.get("confirmation", ""), price)
        head = f"{number} · {origin}→{destination}\n📅 {date_str}\n"
        if price:
            messages.append(f"✅ *New flight tracked!*\n{head}💰 Price saved: *{usd(price)}*")
        else:
            name = short_name({"Date": date_str, "Route": f"{origin}-{destination}"})
            messages.append(f"✈️ *New flight found, but not its fare*\n{head}"
                            f"Tell me what you paid and I'll watch it: \"paid $150 for {name}\"")
    return messages


def check_fare(flight):
    """Compare one flight's fare with what was paid → (result, message or None).
    result: "skipped", "failed", "checked" or "deal"."""
    number, date_str = str(flight.get("Flight", "")).strip(), flight_date(flight)
    paid = dollars(flight.get("Paid Price", ""))
    origin, destination = route(flight)

    if paid is None or date_str is None or not origin:
        print(f"Skipping {number} — its paid price, date or route is missing", flush=True)
        return "skipped", None
    # At/below the fare floor there's nothing to save — skip the API call
    if paid < MIN_TRACK_PRICE:
        print(f"Skipping {number} — paid {usd(paid)} is below the ${MIN_TRACK_PRICE} floor", flush=True)
        return "skipped", None

    date_str = date_str.isoformat()
    print(f"Checking prices for {number} on {date_str} — paid {usd(paid)}", flush=True)
    fares = get_google_flights(origin, destination, date_str)
    if fares is None:
        return "failed", ("⚠️ *Price check failed*\n"
                          f"{number} · {origin}→{destination} · {date_str}\n"
                          "SerpApi didn't respond after retries — will retry tomorrow.")
    checked_on = {"Last Checked": today().strftime("%m/%d/%Y")}
    if not fares:
        update_flight(number, date_str, checked_on)
        print(f"No prices returned for {number}", flush=True)
        return "skipped", None

    # Same airline only (a cheaper fare on another airline can't be rebooked for
    # credit), within 1 hour of the original departure. Its own entry gives that
    # time: fares show the airport's clock, the calendar shows home's.
    airline, rebook_site = tracked_airline(number) or ("Southwest", "southwest.com")
    own_time = next((f.get("departs") for f in fares if same_flight(f.get("flight", ""), number)), None)
    departure = own_time or flight.get("Departure", "")
    cheaper = [f for f in fares
               if airline.lower() in f.get("airline", "").lower()
               and within_one_hour(f.get("departs", ""), departure) and f["price"] < paid]
    update_flight(number, date_str, {**checked_on, "Cheaper Found": "Yes" if cheaper else "No"})

    best = min(cheaper, key=lambda f: f["price"], default=None)
    deals.pop((number, date_str), None)
    if not best or paid - best["price"] <= MIN_SAVINGS_TO_ALERT:
        print(f"No {airline} fare for {number} worth rebooking", flush=True)
        return "checked", None
    msg = "✈️ *Miles Ahead Found a Deal!*\n\n"
    msg += f"*{number}* · {origin}→{destination}\n"
    msg += f"📅 {date_str}\n"
    msg += f"💰 You paid: *{usd(paid)}*\n"
    msg += f"✅ Same route now: *{usd(best['price'])}* (save *{usd(paid - best['price'])}*)\n"
    if best.get("departs"):
        msg += f"🕐 Departs: {best['departs']}\n"
    msg += f"\n👉 Rebook on {rebook_site}, then tell me: \"rebooked {short_name(flight)} at {usd(best['price'])}\""
    deals[number, date_str] = best["price"]
    return "deal", msg


def run_daily_check(everything=False):
    """Main daily check — find flights, compare prices, return alerts.
    everything: check every flight now, not only those due today.

    Returns (alerts, summary) where summary = {"checked": n, "deals": d}:
    `checked` counts flights that got a full price comparison this run,
    `deals` counts cheaper fares found. Callers use these to send a heartbeat
    ping on a clean run (checked > 0, deals == 0) so a silent day still
    confirms the checker is alive.
    """
    print("=== MILES AHEAD DAILY CHECK ===", flush=True)
    calendar_flights = get_tracked_flights(days_ahead=DAYS_AHEAD)
    rows = get_flights()
    mark_cancelled(rows, calendar_flights)
    alerts = add_new_flights(rows, calendar_flights)

    results = []
    for flight in rows:
        if not is_current(flight) or flight.get("Status") == "Paused":
            continue
        if not everything and not should_check_today(flight):
            print(f"Skipping {flight.get('Flight')} — not due for check yet", flush=True)
            continue
        result, message = check_fare(flight)
        results.append(result)
        if message:
            alerts.append(message)

    deals = results.count("deal")
    return alerts, {"checked": results.count("checked") + deals, "deals": deals}
