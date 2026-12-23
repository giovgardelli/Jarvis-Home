import os
import re
from datetime import datetime

import gspread

from jarvis_core.config import today

_flights_ws = None


def _flights():
    """The 'Flights' tab, opened once per process and reused. Re-opening on
    every call fired a Sheets metadata read each time and tripped Google's
    per-minute read quota (429) now that all agents share one account."""
    global _flights_ws
    if _flights_ws is None:
        from jarvis_core.google_auth import get_credentials
        client = gspread.authorize(get_credentials())
        _flights_ws = client.open_by_key(os.getenv("GOOGLE_SHEET_ID")).worksheet("Flights")
    return _flights_ws


def _date(text):
    """2025-05-20, or 5/20/2025 as Google Sheets writes a date typed by hand."""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(text).strip(), fmt).date()
        except ValueError:
            pass
    return None


def flight_date(flight):
    return _date(flight.get("Date", ""))


def route(flight):
    """(origin, destination) airport codes; "" for what the Route column doesn't say."""
    codes = re.findall(r"\b[A-Z]{3}\b", str(flight.get("Route", "")).upper())
    return (codes[0], codes[-1]) if len(codes) > 1 else ("", "")


def _is(row, flight_number, date_str):
    return str(row.get("Flight", "")).strip() == flight_number and _date(row.get("Date", "")) == _date(date_str)


def get_flights():
    return _flights().get_all_records()


def find_flight(flights, flight_number, date_str):
    return next((f for f in flights if _is(f, flight_number, date_str)), None)


def add_flight(flight_number, date_str, route, departure, confirmation, paid_price):
    """Add a row. Without a price it's left unchecked until you fill one in."""
    row = {
        "Flight": flight_number, "Date": date_str, "Route": route, "Departure": departure,
        "Confirmation": confirmation, "Paid Price": paid_price or "",
        "Last Checked": today().strftime("%m/%d/%Y") if paid_price else "", "Status": "Pending",
    }
    sheet = _flights()
    sheet.append_row([row.get(column, "") for column in sheet.row_values(1)])


def update_flight(flight_number, date_str, fields):
    """Set some columns ({"Status": "Paused"}) of one flight. True if it was found."""
    sheet = _flights()
    header, *rows = sheet.get_all_values()
    for i, values in enumerate(rows, start=2):
        if _is(dict(zip(header, values)), flight_number, date_str):
            for column, value in fields.items():
                if column in header:
                    sheet.update_cell(i, header.index(column) + 1, value)
                else:
                    print(f"[Sheets] The Flights tab has no '{column}' column, so it wasn't saved.", flush=True)
            return True
    return False


def set_flight_status(flight_number, date_str, status):
    return update_flight(flight_number, date_str, {"Status": status})


def is_current(flight):
    """Still to come: not Done (cancelled) and not departed on an earlier day."""
    return flight.get("Status") != "Done" and (flight_date(flight) or today()) >= today()


def should_check_today(flight):
    """Every 3 days, and every day from the day before departure."""
    departs, last_checked = flight_date(flight), _date(flight.get("Last Checked", ""))
    if not departs or not last_checked or (departs - today()).days <= 1:
        return True
    return (today() - last_checked).days >= 3
