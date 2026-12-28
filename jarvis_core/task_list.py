"""
Task lists the way people see and hear them: sorted by due date, worded the
same everywhere, and numbered where a number can be sent back ("2 done").

A task here is a dict: "task", "due" ("YYYY-MM-DD", or None for no date),
"owner", and "home": True for home maintenance.
"""
import re
from datetime import date, datetime

from jarvis_core.config import today

DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%b %d, %Y", "%B %d, %Y")


def parse_date(value):
    """A date from a sheet; None if it's blank, not a date, or a formula run on
    an empty cell (Google Sheets then shows a day in 1899 or 1900)."""
    for fmt in DATE_FORMATS:
        try:
            found = datetime.strptime(str(value).strip(), fmt).date()
            return found if found.year > 2000 else None
        except ValueError:
            pass
    return None


# ── Which tasks a question is about ───────────────────────────────────────────

PERIODS = [     # what they say, how many days ahead that is, how to say it back
    (r"overdue", -1, "overdue"),
    (r"today|tonight|my day|our day", 0, "due today"),
    (r"tomorrow", 1, "due by tomorrow"),
    (r"next week", 14, "due by the end of next week"),
    (r"next month", 62, "due by the end of next month"),
    (r"week|weekend", 7, "due this week"),
    (r"month", 31, "due this month"),
]


def days_asked(text):
    """How many days ahead a question looks, or None when it doesn't say."""
    return next((days for words, days, _ in PERIODS if re.search(rf"\b(?:{words})\b", text.lower())), None)


def days_left(task):
    """Days until it's due: below zero when overdue, None without a date."""
    return (date.fromisoformat(task["due"]) - today()).days if task.get("due") else None


def due_within(tasks, days):
    """The tasks due by then, overdue ones included. None: all of them."""
    return [t for t in tasks if days is None or (t.get("due") and days_left(t) <= days)]


def by_date(tasks):
    """Soonest first, those without a date last."""
    return sorted(tasks, key=lambda t: t.get("due") or "9999")


# ── The list in writing ───────────────────────────────────────────────────────

HOW_TO_TICK_OFF = "_Reply \"1 done\" (or \"mark 2 and 3 done\") to tick them off._"


def when(task):
    """"overdue since Mon Dec 14", "today", "tomorrow", "Thu Dec 24", or ""."""
    days = days_left(task)
    if days is None:
        return ""
    if days in (0, 1):
        return ("today", "tomorrow")[days]
    day = date.fromisoformat(task["due"]).strftime("%a %b %-d" if abs(days) < 300 else "%b %-d, %Y")
    return f"overdue since {day}" if days < 0 else day


def day_in_words(day):
    """The same in a sentence, also a spoken one: "today", "Friday December 25"."""
    days = (day - today()).days
    if days in (0, 1):
        return ("today", "tomorrow")[days]
    return day.strftime("%A %B %-d" if abs(days) < 300 else "%A %B %-d, %Y")


def _heading(task):
    days = days_left(task)
    return ("No date" if days is None else "Overdue" if days < 0 else "Today" if days == 0
            else "Next 7 days" if days <= 7 else "Later")


def _whose(task, reader):
    """"Kenz" or "shared"; "" for the reader's own and the home's."""
    owner = str(task.get("owner") or "").strip()
    return "" if owner.lower() in (reader.lower(), "home") else "shared" if owner.lower() == "shared" else owner


def render(tasks, reader, numbered=False):
    """The list for a chat, under headings. reader: the name of whoever gets it."""
    lines, heading = [], None
    for n, t in enumerate(by_date(tasks), start=1):
        if _heading(t) != heading:
            heading = _heading(t)
            lines += ["", f"*{heading}*"] if lines else [f"📋 *{heading}*"]
        day, owner = when(t).replace("overdue ", ""), _whose(t, reader)
        lines.append((f"#{n} " if numbered else "• ") + ("🏠 " if t.get("home") else "") + t["task"]
                     + (f" — {day}" if heading not in ("Today", "No date") else "")
                     + (f" ({owner})" if owner else ""))
    if numbered and lines:
        lines += ["", HOW_TO_TICK_OFF]
    return "\n".join(lines)


def nothing_due(days):
    words = next((words for _, d, words in PERIODS if d == days), None)
    return f"Nothing {words}! 🎉" if words else "Nothing on the list — you're all caught up! 🎉"


# ── The list out loud ─────────────────────────────────────────────────────────

SPOKEN = 3      # about as many as anyone remembers; then "want to hear them?"


def _spoken_day(task):
    days = days_left(task)
    if days is None:
        return "No rush"
    if days <= 1:
        return "Overdue" if days < 0 else ("Today", "Tomorrow")[days]
    return date.fromisoformat(task["due"]).strftime("%A" if days < 7 else "%B %-d")


def spoken(tasks, reader, days):
    """How many there are, then the ones that come first."""
    if not tasks:
        return nothing_due(days).replace(" 🎉", "")
    said = {}
    for t in by_date(tasks)[:SPOKEN if len(tasks) > SPOKEN + 1 else None]:
        owner = _whose(t, reader)
        said.setdefault(_spoken_day(t), []).append(t["task"] + (f", for {owner}" if owner not in ("", "shared") else ""))
    words = next((words for _, d, words in PERIODS if d == days), "on the list")
    return " ".join([f"You have {len(tasks)} thing{'s' if len(tasks) > 1 else ''} {words}."]
                    + [f"{day}: {'; '.join(names)}." for day, names in said.items()]
                    + (["There are a few more — want to hear them?"] if len(tasks) > SPOKEN + 1 else []))


# ── Numbers sent back ─────────────────────────────────────────────────────────

DONE_RE = re.compile(
    r"(?:mark |tick off |check off |cross off |i (?:did|finished|completed|have done) |"
    r"finished |completed |done:? )?"
    r"((?:number |no\.? )?\d{1,2}(?:(?:\s*,\s*|\s+)(?:and\s+|&\s*)?(?:number |no\.? )?\d{1,2})*)"
    r"(?: (?:is|are|as|was|were|has been|have been))?(?: (?:done|complete|completed|finished|off))?")

NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"], start=1)}


def done_numbers(text):
    """[1, 3] for "mark 1 and 3 done" (or a bare "1 3"), else None. Spoken
    numbers count too: "one is done"."""
    t = re.sub(r"[.!?]+$", "", text.lower().replace("’", "'").replace("#", "").strip()).strip()
    t = re.sub(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", lambda m: NUMBER_WORDS[m.group(1)], t)
    t = re.sub(r"^(?:(?:hey )?jarvis,? |please |ok,? |okay,? )+", "", t)
    t = re.sub(r",? (?:please|thanks|thank you)$", "", t)
    m = DONE_RE.fullmatch(t)
    return sorted({int(n) for n in re.findall(r"\d+", m.group(1))}) if m else None


def says_done(text):
    """Do the words say it's done? By voice a number on its own is what an
    overheard conversation sounds like ("…and then three")."""
    return re.search(r"\b(?:done|completed?|finished|(?:tick|check|cross) off)\b", text.lower()) is not None
