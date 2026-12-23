import calendar
import os
from datetime import timedelta
import gspread
from jarvis_core.config import today
from jarvis_core.sheet_cache import SheetCache
from jarvis_core.task_list import parse_date

# ── Auth ──────────────────────────────────────────────────────────────────────
_tasks_ws = None

def _tasks():
    """The 'Tasks' tab, opened once per process and reused (same approach as
    Miles Ahead). Re-opening it on every call added several Google round-trips
    per request and tripped the per-minute read quota."""
    global _tasks_ws
    if _tasks_ws is None:
        from jarvis_core.google_auth import get_credentials
        client = gspread.authorize(get_credentials())
        _tasks_ws = client.open_by_key(os.getenv("GOOGLE_SHEET_ID")).worksheet("Tasks")
    return _tasks_ws

def _int(value, default=0):
    """A number from the sheet. Rows typed in by hand can leave it blank."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

# ── Reads ─────────────────────────────────────────────────────────────────────
def _rows():
    """The sheet, its column names, and its tasks as (row number, {column: text})."""
    sheet = _tasks()
    header, *rows = sheet.get_all_values()
    if "Due Date" not in header:        # a sheet from before December 2026
        header.append("Due Date")
        if sheet.col_count < len(header):
            sheet.add_cols(1)
        sheet.update_cell(1, len(header), "Due Date")
    tasks = [(n, dict(zip(header, row + [""]))) for n, row in enumerate(rows, start=2)]
    return sheet, header, [(n, task) for n, task in tasks if task["Task"].strip()]

def _read():
    """Every task. One typed into the sheet without an ID, or with another
    task's, gets the next free one: it's how a task is ticked off."""
    sheet, header, rows = _rows()
    last, taken = max((_int(task["ID"]) for _, task in rows), default=0), {0}
    for n, task in rows:
        if _int(task["ID"]) in taken:
            last += 1
            task["ID"] = last
            sheet.update_cell(n, header.index("ID") + 1, last)
        taken.add(_int(task["ID"]))
    return [task for _, task in rows]

cache = SheetCache("Will Due", _read)
get_tasks = cache.get

def due_date(task):
    """When it's due, or None. A row from before the Due Date column only says
    how soon it was wanted on the day it was added."""
    added = parse_date(task["Date Added"]) or today()
    old = {1: added, 2: added + timedelta(days=7), 3: added + timedelta(days=14),
           4: added.replace(day=calendar.monthrange(added.year, added.month)[1])}
    return parse_date(task["Due Date"]) or old.get(_int(task.get("Priority Score")))

# ── Writes (then the sheet is read again) ─────────────────────────────────────
def _due_cells(due):
    """The date, and the two Priority columns that went before it: they say how
    soon that was on the day it was set, and still sort the sheet."""
    days = (due - today()).days if due else None
    label, score = (("No rush", 5) if days is None else ("Today", 1) if days <= 0 else ("This week", 2) if days <= 7
                    else ("Next few weeks", 3) if days <= 21 else ("Later", 4))
    return {"Due Date": due.strftime("%m/%d/%Y") if due else "", "Priority": label, "Priority Score": score}

def add(task, owner, due, added_by):
    """due: a date, or None."""
    # Numbered from the sheet itself: the cache doesn't know rows added by hand
    sheet, header, rows = _rows()
    cells = {"ID": max((_int(t["ID"]) for _, t in rows), default=0) + 1, "Task": task, "Owner": owner,
             "Added By": added_by, "Date Added": today().strftime("%m/%d/%Y"), "Status": "Pending", **_due_cells(due)}
    sheet.append_row([cells.get(column, "") for column in header])
    cache.load()

def _update(ids, cells):
    """Change these cells of the tasks with these IDs. The names of those it found."""
    sheet, header, rows = _rows()
    found = [(n, task["Task"]) for n, task in rows if _int(task["ID"]) in ids]
    for n, _ in found:
        for column, value in cells.items():
            if column in header:
                sheet.update_cell(n, header.index(column) + 1, value)
    cache.load()
    return [name for _, name in found]

def complete(ids):
    return _update(ids, {"Status": "Done"})

def reopen(ids):
    return _update(ids, {"Status": "Pending"})

def set_due(ids, due):
    return _update(ids, _due_cells(due))

def delete(ids):
    """The names of the tasks it removed."""
    sheet, _, rows = _rows()
    found = [(n, task["Task"]) for n, task in rows if _int(task["ID"]) in ids]
    for n, _ in reversed(found):        # from the bottom, so the rows above keep their number
        sheet.delete_rows(n)
    cache.load()
    return [name for _, name in found]
