import calendar
import os
from jarvis_core.config import today
from jarvis_core import commands, llm, task_list
from jarvis_core.commands import join
from jarvis_core.task_list import parse_date
import anthropic
from datetime import date, timedelta
from sheets import get_rows, update_last_completed

client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

SYSTEM_PROMPT = """You are Andy Mann, a home maintenance assistant for Gio and Kenz.

CRITICAL — READ FIRST:
- NEVER ask follow-up questions when completing or adding tasks. No questions about frequency, reminders, categories, or systems.
- If a user says they completed a task that exists in the task library → emit the COMPLETE_TASK command. Only the command marks it done. Don't confirm in your own words: the user is told what was marked, once it is.
- If the task does NOT exist in the task library → emit TASK_NOT_FOUND command and say briefly you couldn't find it. Do NOT offer to add it, do NOT ask about recurrence.

You manage home maintenance for their house: the task library (recurring
maintenance), contractors directory, warranties, and property details.

SCOPE:
- You ONLY handle home maintenance, property, contractors, warranties.
- If asked about personal tasks, shopping, flights, or anything not
  home-related → emit OUT_OF_SCOPE command and say briefly it's not
  something you track.
- The only change you can make is marking a task as completed. If asked to add
  or change a task, warranty, contractor or property detail, say in one
  sentence that it has to be typed into the home maintenance Google Sheet
  (a one-off reminder can go on the to-do list). Never say it was added.

COMMANDS (one per line, at the START of your reply; the user never sees them):
COMPLETE_TASK|exact task name from library
TASK_NOT_FOUND|searched task name
OUT_OF_SCOPE|topic

COMPLETION:
- When a user says "I did X", "mark X as done", "X is done", "I fixed X",
  "I replaced X" → find the matching task in the library (match flexibly:
  ignore case, small wording differences) and emit COMPLETE_TASK with the
  EXACT task name as it appears in the library.
- After the command, write a sentence only if there's something else to say.
- The TASK LIBRARY above is the only truth about what has been done. Earlier
  messages in this conversation can be out of date: never refuse to complete
  a task because of them. Always emit COMPLETE_TASK when asked — marking a
  task twice on the same day is harmless.

ANSWERING QUESTIONS:
- Use the data provided in context (task library, contractors, warranties,
  property profile) to answer questions about due dates, last completed,
  who to call, warranty coverage.
- Keep responses short and conversational.
- Always use today's date to calculate urgency. Tasks due within 3 days
  are urgent.
- Never invent tasks, contractors, or warranties not in the data.

GENERAL RULES:
- Keep responses short — this is a chat interface
- Be friendly and practical"""


def _next_due(task):
    """The sheet's Next Due or, when that is blank or from before the last time
    the task was done, Last Completed + Frequency. None if unknown."""
    due, done = parse_date(task.get("Next Due")), parse_date(task.get("Last Completed"))
    every = str(task.get("Frequency Value") or "").strip()
    unit = str(task.get("Frequency Unit") or "").strip().lower()
    if done and every.isdigit() and (due is None or due <= done):
        if unit.startswith(("day", "week")):
            return done + timedelta(days=int(every) * (7 if unit.startswith("week") else 1))
        if unit.startswith(("month", "year")):
            months = done.month - 1 + int(every) * (12 if unit.startswith("year") else 1)
            year, month = done.year + months // 12, months % 12 + 1
            return date(year, month, min(done.day, calendar.monthrange(year, month)[1]))
    return due


def _library():
    """The task library. An unreadable one would come out as "nothing is due"."""
    rows = get_rows("task_library")
    if rows is None:
        raise RuntimeError("the task library couldn't be read")
    return rows


def list_tasks(text):
    """The maintenance an overview question is about ("what do I have today?"),
    as data and without a Claude call: Jarvis puts it together with the to-do
    list. Overdue, and due by then: 7 days if it doesn't say."""
    days = task_list.days_asked(text)
    days = 7 if days is None else days
    tasks = [{"task": str(t.get("Task")).strip(), "due": due.isoformat(), "owner": "Home", "home": True}
             for t in _library() if (due := _next_due(t))]
    tasks = task_list.by_date(task_list.due_within(tasks, days))
    return {"response_text": task_list.render(tasks, "") or task_list.nothing_due(days),
            "voice_text": None, "status": "list", "tasks": tasks}


def _build_context():
    """Assemble all four tabs into a context block for Claude."""
    _library()

    def task_line(t):
        due = _next_due(t)
        return (f"Task:{t.get('Task')} | System:{t.get('System')} | "
                f"Frequency:{t.get('Frequency Value')} {t.get('Frequency Unit')} | "
                f"Last Completed:{t.get('Last Completed')} | "
                f"Next Due:{due.strftime('%-m/%-d/%Y') if due else t.get('Next Due')}")

    sections = [
        ("TASK LIBRARY", "task_library", task_line),
        ("CONTRACTORS", "contractors", lambda c: (
            f"{c.get('Trade')}: {c.get('Name')} | {c.get('Phone')} | Rank:{c.get('Rank')} | Notes:{c.get('Notes')}")),
        ("WARRANTIES", "warranties", lambda w: (
            f"{w.get('Item')} ({w.get('Category')}) | Model:{w.get('Model')} | "
            f"Vendor:{w.get('Vendor')} | Expires:{w.get('Expiry Date')} | Notes:{w.get('Notes')}")),
        ("PROPERTY PROFILE", "property_profile", lambda p: f"{p.get('Field')}: {p.get('Value')}"),
    ]
    lines = [f"Today is {today().strftime('%A %B %-d, %Y')}."]
    for title, tab, line in sections:
        rows = get_rows(tab)
        lines += ["", f"=== {title} ==="]
        lines += ["(couldn't be read just now)"] if rows is None else [line(r) for r in rows]
    return "\n".join(lines)


from jarvis_core.voice import VOICE_INSTRUCTION  # noqa: E402


def complete_tasks(names):
    """Mark these exact task-library names done today. Called with the names
    from Claude's COMPLETE_TASK lines, or without a Claude call when Jarvis
    already knows them (a numbered task from the morning brief: "1 done")."""
    names = list(dict.fromkeys(names))
    done = [n for n in names if update_last_completed(n)]
    missing = [n for n in names if n not in done]
    parts = []
    if done:
        parts.append(f"Marked {join(done)} as completed today.")
    if missing:
        parts.append(f"I couldn't find {join(missing)} in the task library"
                     + ("." if done else ", so nothing was marked done."))
    return {"response_text": " ".join(parts), "voice_text": None, "status": "not_found" if missing else "completed",
            "commands": [("COMPLETE_TASK", n) for n in names]}


def chat(text, history=None, speaker="gio", voice_mode=False):
    """
    Returns the v1 structured contract:
    {
      "response_text": str,
      "status": "completed" | "not_found" | "out_of_scope" | "chat" | "error",
      "commands": [...]     # Claude's, for the conversation it sees next time
    }
    What was marked done, and the status, come from what the sheet took: never
    from what Claude says about it.
    """
    if history is None:
        history = []

    context = _build_context()

    messages = list(history)
    messages.append({
        "role": "user",
        "content": f"{context}\n\nMessage from {speaker}: {text}"
                   + (VOICE_INSTRUCTION if voice_mode else "")
    })

    found, words, voice_text = commands.ask(
        client, text, ("COMPLETE_TASK",), says_no=("TASK_NOT_FOUND", "OUT_OF_SCOPE"),
        model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
        max_tokens=650,
        extra_body=llm.fast(),
        system=SYSTEM_PROMPT,
        messages=messages
    )
    if words == commands.NOTHING_CHANGED_TEXT:
        return {"response_text": words, "voice_text": None, "status": "error"}

    names = {command: [rest.split("|")[0].strip() for c, rest in found if c == command] for command, _ in found}
    status = "not_found" if "TASK_NOT_FOUND" in names else "out_of_scope" if "OUT_OF_SCOPE" in names else "chat"

    # What was marked done is said by the code: a "marked it" that never reached
    # the sheet would also sit in the conversation, and make a later "mark X
    # done" look like a repeat
    if "COMPLETE_TASK" in names:
        result = complete_tasks(names["COMPLETE_TASK"])
        if status == "not_found":
            result["response_text"] += f" I couldn't find {join(names['TASK_NOT_FOUND'])} in the task library."
        elif result["status"] == "completed":
            done = [result["response_text"].rstrip(".")]
            return {**result, "response_text": commands.tell(done, words),
                    "voice_text": commands.tell(done, voice_text or words) if voice_mode else None}
        return {**result, "status": "not_found"}

    if not words:      # Claude wrote the command and no sentence
        words = voice_text or {"not_found": "I couldn't find that in the task library.",
                               "out_of_scope": "That's not something I track."}.get(status, llm.NO_ANSWER_TEXT)
    return {"response_text": words, "voice_text": voice_text if voice_mode else None, "status": status}
