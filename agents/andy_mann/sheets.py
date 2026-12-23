import os
import gspread
from datetime import datetime
from jarvis_core.config import today
from jarvis_core.sheet_cache import SheetCache

TABS = {"property_profile": "Property_Profile", "task_library": "Task_Library",
        "contractors": "Contractors", "warranties": "Warranties"}

_spreadsheet = None

def get_sheet():
    """The spreadsheet, opened once per process and reused (same approach as
    Miles Ahead). Re-authorizing and re-opening on every call added several
    Google round-trips per request and tripped the per-minute read quota."""
    global _spreadsheet
    if _spreadsheet is None:
        from jarvis_core.google_auth import get_credentials
        client = gspread.authorize(get_credentials())
        _spreadsheet = client.open_by_key(os.getenv("GOOGLE_SHEET_ID"))
    return _spreadsheet

_worksheets = {}

def _tab(name):
    """One of its tabs, opened once too."""
    if name not in _worksheets:
        _worksheets[name] = get_sheet().worksheet(TABS[name])
    return _worksheets[name]

# ─── Reads ───────────────────────────────────────────────────────────────────

_cache = {name: SheetCache(f"Andy Mann, {title}", lambda name=name: _tab(name).get_all_records())
          for name, title in TABS.items()}

def _rows_or_none(name, read):
    try:
        return read()
    except Exception as e:
        print(f"[Cache] Andy Mann: couldn't read {TABS[name]}: {e}", flush=True)
        return None

def get_rows(name):
    """A tab's rows, or None if the sheet couldn't be read."""
    return _rows_or_none(name, _cache[name].get)

def refresh():
    """Read every tab afresh. One that is missing doesn't cost the others."""
    for name in TABS:
        _rows_or_none(name, _cache[name].refresh)

# ─── Writes ──────────────────────────────────────────────────────────────────

def format_date_for_sheet(date_str):
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d")
        return f"{d.month}/{d.day}/{d.year}"
    except ValueError:
        return date_str

def update_last_completed(task_name, completed_date=None):
    sheet = _tab("task_library")
    completed_date = format_date_for_sheet(completed_date or today().isoformat())
    for i, row in enumerate(sheet.get_all_records()):
        if str(row["Task"]).strip().lower() == task_name.strip().lower():
            sheet.update_cell(i + 2, list(row).index("Last Completed") + 1, completed_date)
            _cache["task_library"].load()
            return True
    return False
