import os
import re
import gspread
from jarvis_core.config import today
from jarvis_core.sheet_cache import SheetCache

# ── Auth ──────────────────────────────────────────────────────────────────────
_list_ws = None

def _list():
    """The 'Shopping_List' tab, opened once per process and reused (same
    approach as Miles Ahead). Re-opening it on every call added several Google
    round-trips per request and tripped the per-minute read quota."""
    global _list_ws
    if _list_ws is None:
        from jarvis_core.google_auth import get_credentials
        client = gspread.authorize(get_credentials())
        _list_ws = client.open_by_key(os.getenv("GOOGLE_SHEET_ID")).worksheet("Shopping_List")
    return _list_ws

def _name(row):
    return str(row.get("Item", "")).strip()

cache = SheetCache("Shawn Ping", lambda: [row for row in _list().get_all_records() if _name(row)])
get_shopping_list = cache.get

def _runs(numbers):
    """[2, 3, 4, 7] → [(2, 4), (7, 7)]"""
    runs = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], n)
        else:
            runs.append((n, n))
    return runs

# ── Writes (then the sheet is read again) ─────────────────────────────────────
def add_items(items, added_by=""):
    """Add several items in one write."""
    sheet = _list()
    count = len(sheet.get_all_records())
    day = today().strftime("%m/%d/%Y")
    sheet.append_rows([[count + n, item, added_by, day] for n, item in enumerate(items, start=1)])
    cache.load()

def remove_items(names):
    """Remove these items, all in one go. Returns the ones that were there."""
    sheet = _list()
    rows = sheet.get_all_records()
    wanted = {n.strip().lower() for n in names} - {""}
    hits = [i for i, row in enumerate(rows) if _name(row).lower() in wanted]
    # Neighbouring rows go in one call: "clear the list" is one write, not twenty
    for first, last in reversed(_runs(hits)):
        sheet.delete_rows(first + 2, last + 2)
    left = len(rows) - len(hits)
    if hits and left:
        # Renumber in one write. Keyword args: gspread 5.x and 6.x disagree on
        # positional order
        sheet.update(range_name=f"A2:A{left + 1}", values=[[n] for n in range(1, left + 1)])
    cache.load()
    return [_name(rows[i]) for i in hits]

# ── Near-duplicates ───────────────────────────────────────────────────────────
IGNORE = {"the", "a", "an", "of", "for", "and", "or"}

def _words(text):
    """Whole words, singular ("eggs" = "egg"), so "tea" isn't found in "steak"."""
    words = set()
    for w in re.findall(r"\w+", str(text).lower()):
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith(("oes", "ches", "shes", "sses", "xes")):
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.add(w)
    return words - IGNORE

def get_similar_items(new_item, existing_items):
    return [item for item in existing_items if _words(new_item) & _words(item["Item"])]
