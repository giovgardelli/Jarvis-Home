import calendar
import os
import re
from datetime import timedelta

import anthropic
import sheets
from jarvis_core import commands, household, llm, task_list
from jarvis_core.commands import join
from jarvis_core.config import today
from jarvis_core.voice import VOICE_INSTRUCTION

client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

SYSTEM_PROMPT = """You are Will Due, a shared to-do list assistant for Gio and Kenz (a couple).

CRITICAL — READ FIRST:
- When adding tasks: ADD IMMEDIATELY. NEVER ask about categories, business/personal/administrative classifications, frequency, reminders, or any other fields. These do not exist.
- The ONLY fields are: task name, owner, due date. Infer all three and add.
- Only a command changes the list. To add, complete, move, delete or reopen a task, write its command. Go by the tasks in the message: earlier replies can be out of date.
- Don't confirm in your own words: the user is told what was added, done, moved, deleted or reopened, once it's done. After the commands, write a sentence only if there's something else to say.

You manage a shared task list. Each task has an owner (Gio, Kenz, or Shared) and, if it matters when it's done, a due date.

CONTEXT AWARENESS:
- You always know who is messaging you (told in every message)
- If the sender says "mine" or "my" → owner is the sender
- If the sender says "his" and sender is Kenz → owner is Gio
- If the sender says "her" or "hers" and sender is Gio → owner is Kenz
- If sender says "ours", "shared", "we", "us" → owner is Shared
- If sender says "[name]'s task" → use that name as owner

DUE DATES (take them from the calendar in the message):
- "asap", "urgent", "right now", "today" → today
- a day ("by Friday", "on the 5th") → the next such day
- a period ("this week", "next week", "this month") → its last day
- "soon" → a week from today; "the next couple of weeks" → two weeks from today
- "whenever", "no rush", "eventually", or nothing said about when → none

COMMANDS (one per line, at the START of your reply; the user never sees them):
ADD_TASK|task name|owner|YYYY-MM-DD or none|added_by
SET_DUE|id|YYYY-MM-DD or none
COMPLETE_TASKS|1,2,3
DELETE_TASK|id
REOPEN_TASK|id
SHOW_TASKS|1,2,3
TASK_NOT_FOUND|searched task name

IMPORTANT — TASK_NOT_FOUND:
- If the user asks to complete/delete/modify a task that does NOT
  appear in the task context provided, emit TASK_NOT_FOUND|<name>.
- Do NOT offer to add it, do NOT ask about frequency. Just say briefly
  that you couldn't find it and emit the command.

SHOWING TASKS:
- When the user asks to see tasks: write one short sentence and emit SHOW_TASKS with the ID of every task that fits. The list itself, sorted and with its dates, is added under your sentence, so don't write the tasks out. (Only a VOICE| line, if one is asked for, names them.)
- "my tasks" / "mine" → the sender's tasks only
- "his tasks" (from Kenz) / "her tasks" (from Gio) → the partner's tasks
- "shared" / "ours" → shared tasks only
- "mine and shared" → the sender's + shared
- "all" / "everything" → everyone's
- "today", "this week" (the next 7 days), "this month" → the ones due by then, overdue ones included. Without a period: also the ones with no date.
- If nothing fits, say so without SHOW_TASKS. A question about one task ("when is the dentist due?") only needs a sentence.

CHANGES:
- When a user says "I bought X", "I got X", "I did X", "I finished X", "I picked up X" → mark matching task done using COMPLETE_TASKS with its ID.
- Match tasks flexibly: ignore case, small wording differences, plural/singular.
- "Move X to Friday", "X can wait until next month" → SET_DUE
- If user asks to undo, reopen, or unmark a task → use REOPEN_TASK with the task ID

NUMBERS:
- The sender never sees the IDs. A number in the message ("move 2 to Friday") means the numbered list they were last shown: the message says which ID each number is. If it doesn't, ask which task they mean.

CONTEXT AND MEMORY:
- Use conversation history to resolve pronouns: "them", "it", "that one", "those"
- ONLY use history from THIS conversation. Ignore anything that seems unrelated to the current topic.
- "Yes" or "that's what I meant" is about your most recent message, not about older tasks. If that proposed something, do it now, with its command.

GENERAL RULES:
- Keep responses short and conversational
- Be friendly and encouraging
- Never ask clarifying questions when adding tasks"""

# The numbered list each person was last shown in this bot's own chat, as task
# IDs in order: "2 done" means the second one they saw, whatever changed since
shown = {}


# ── The tasks ─────────────────────────────────────────────────────────────────

def _is_done(row):
    return row["Status"].strip().lower() == "done"


def _pending():
    """What's still to do, in the shape jarvis_core/task_list.py works with."""
    tasks = []
    for row in sheets.get_tasks():
        due = sheets.due_date(row)
        if not _is_done(row):
            tasks.append({"id": int(row["ID"]), "task": row["Task"].strip(), "due": due.isoformat() if due else None,
                          "owner": row["Owner"].strip() or "Shared"})   # no owner: better shown than lost
    return task_list.by_date(tasks)


def _owned_by(tasks, *people):
    return [t for t in tasks if t["owner"].lower() in [p.lower() for p in people]]


def list_tasks(text, sender_name):
    """The tasks an overview question is about ("what do I have today?"), as
    data and without a Claude call: Jarvis puts them together with home
    maintenance. The asker's own and shared ones, or those of whoever it
    names, or everyone's ("what do we have")."""
    t = text.lower().replace("’", "'")

    def says(*words):
        return re.search(r"\b(" + "|".join(words) + r")\b", t)

    people = [m["name"] for m in household.MEMBERS
              if says(*map(re.escape, household.spoken_names()[m["id"]]))]
    mine = says("i", "my", "mine", "for me")
    tasks, days = _pending(), task_list.days_asked(text)
    if not (says("we", "our", "ours", "us", "both", "everyone", "everybody", "he", "his", "she", "her", "hers")
            or (says("all", "everything") and not people and not mine)):
        tasks = _owned_by(tasks, "Shared", *people, *([sender_name] if mine or not people else []))
    tasks = task_list.due_within(tasks, days)
    return {"response_text": task_list.render(tasks, sender_name) or task_list.nothing_due(days),
            "voice_text": None, "status": "list", "tasks": tasks}


def complete_tasks(names, sender_name):
    """Mark these exact tasks done, without a Claude call: Jarvis knows them
    from the morning brief ("1 done")."""
    ids = []
    for name in names:
        same = [t for t in _pending() if t["task"].lower() == name.strip().lower() and t["id"] not in ids]
        # On both lists? Then the sender's own, not the other's
        ids += [t["id"] for t in _owned_by(same, sender_name, "Shared") + same][:1]
    done = sheets.complete(ids) if ids else []
    return {**_outcome([f"Marked {join(done)} as done"] if done else [], len(done) < len(names), "completed"),
            "commands": [("COMPLETE_TASKS", ",".join(map(str, ids)))] if ids else []}


def _show(tasks, sender_name, own_chat):
    """The list as text, numbered in this bot's own chat. (In Jarvis's chat
    the numbers are the morning brief's.)"""
    if own_chat:
        shown[sender_name] = [t["id"] for t in task_list.by_date(tasks)]
    return task_list.render(tasks, sender_name, numbered=own_chat)


def _tick_off(numbers, sender_name):
    """ "2" or "mark 2 and 3 done", in this bot's own chat."""
    seen = shown.get(sender_name, [])
    if 0 < numbers[0] and numbers[-1] <= len(seen):
        ids = [seen[n - 1] for n in numbers]
        done = sheets.complete(ids)
        return {**_outcome([f"✅ Done: {', '.join(done)}"] if done else [], len(done) < len(numbers), "completed"),
                "commands": [("COMPLETE_TASKS", ",".join(map(str, ids)))]}
    # Never guess which list a number is from
    tasks = _owned_by(_pending(), sender_name, "Shared")
    text = ("Which ones do you mean? Send me the numbers from this list:\n\n" + _show(tasks, sender_name, True)
            if tasks else task_list.nothing_due(None))
    return {"response_text": text, "voice_text": None, "status": "list", "tasks": tasks}


def _outcome(changes, missed, status):
    """What was done, and whether something that was asked for couldn't be."""
    text = (". ".join(changes) + "." + (" I couldn't find the rest on the list." if missed else "") if changes
            else "I couldn't find that on the list, so nothing was changed.")
    return {"response_text": text, "voice_text": None, "status": "not_found" if missed else status, "tasks": []}


# ── Claude ────────────────────────────────────────────────────────────────────

def _calendar():
    """Dates to choose from: counting days is what a language model gets wrong."""
    now = today()
    days = [now + timedelta(days=n) for n in range(15)]
    # On a weekend, "this week" is the one that's about to start
    sunday = next(d for d in days[2:] if d.weekday() == 6)
    month_end = now.replace(day=calendar.monthrange(now.year, now.month)[1])
    return (f"Today is {now.strftime('%A %Y-%m-%d')}. Then: {', '.join(d.strftime('%a %Y-%m-%d') for d in days[1:])}.\n"
            f"Last day of this week: {sunday}, of next week: {sunday + timedelta(days=7)}, of this month: {month_end}.")


def _prompt(text, sender_name, own_chat):
    lines = []
    for t in _pending():
        days = task_list.days_left(t)
        due = (task_list.when(t) or "no date") + (f" (in {days} days)" if days and days > 1 else "")
        lines.append(f"ID:{t['id']} | Task:{t['task']} | Owner:{t['owner']} | Due:{due}")
    lines += [f"ID:{r['ID']} | Task:{r['Task']} | Owner:{r['Owner']} | Done" for r in sheets.get_tasks() if _is_done(r)]
    numbers = shown.get(sender_name) if own_chat else None
    return (f"{_calendar()}\nCurrent sender: {sender_name}\nTasks:\n" + ("\n".join(lines) or "No tasks.")
            + ("\n\nNumbers in the message: " + ", ".join(f"{n} = ID {i}" for n, i in enumerate(numbers, start=1))
               if numbers else "")
            + f"\n\nMessage: {text}")


def _ids(field):
    """The task IDs a command starts with: "1, 2 (call 3 plumbers)" → [1, 2]."""
    return [int(n) for n in re.findall(r"\d+", re.match(r"(?:[\d\s,#]|id:?|and)*", field, re.I).group())]


def _date(field):
    """The date in a command, or None."""
    found = re.search(r"\d{4}-\d\d-\d\d", field)
    return task_list.parse_date(found.group()) if found else None


CHANGES = ("ADD_TASK", "SET_DUE", "COMPLETE_TASKS", "DELETE_TASK", "REOPEN_TASK")


def _added(task, owner, due, sender_name):
    """What was written, so a misheard name or day is noticed right away."""
    whose = {sender_name.lower(): "", "shared": " as a shared task"}.get(owner.lower(), f" for {owner}")
    return f"Added {task}{whose}" + (f", due {task_list.day_in_words(due)}" if due else "")


def _carry_out(found, sender_name):
    """Run Claude's commands. Returns (status, what was done, whether something
    couldn't be, the IDs of the tasks to show, what isn't on the list)."""
    status, done, missed, show, lost = "chat", [], False, [], []
    for command, rest in found:
        ids, due = _ids(rest), _date(rest)
        if command == "ADD_TASK":
            task, owner, _, added_by = ([f.strip() for f in rest.split("|")] + [""] * 4)[:4]
            if task:
                sheets.add(task, owner or sender_name, due, added_by or sender_name)
                status = "added"
                done.append(_added(task, owner or sender_name, due, sender_name))
            missed = missed or not task
        elif command in CHANGES:
            if command == "SET_DUE":
                status, words = "moved", ("{} is now due " + task_list.day_in_words(due) if due
                                          else "{} has no due date now")
                names = sheets.set_due(ids, due) if ids and (due or "none" in rest.lower()) else []
            else:
                status, words, change = {"COMPLETE_TASKS": ("completed", "Marked {} as done", sheets.complete),
                                         "DELETE_TASK": ("deleted", "Removed {}", sheets.delete),
                                         "REOPEN_TASK": ("reopened", "Reopened {}", sheets.reopen)}[command]
                names = change(ids) if ids else []
            done += [words.format(join(names))] if names else []
            missed = missed or len(names) < max(len(set(ids)), 1)
        elif command == "SHOW_TASKS":
            show += ids
        elif command == "TASK_NOT_FOUND":
            status = "not_found"
            lost.append(rest)
    return status, done, missed, show, lost


def process_message(text, sender_name, history=None, voice_mode=False, own_chat=False):
    """
    Returns a structured dict (the v1 contract):
    {
      "response_text": str,
      "voice_text": str|None,    # what is spoken, in voice mode
      "status": "added"|"moved"|"completed"|"reopened"|"deleted"|"list"|"not_found"|"chat"|"error",
      "tasks": [...],            # the ones shown, when status == "list"
      "commands": [...],         # Claude's, for the conversation it sees next time
    }
    What was changed, and the status, come from what the sheet took: never from
    what Claude says about it.
    own_chat: this bot's own Telegram chat, where lists are numbered.
    """
    numbers = task_list.done_numbers(text) if own_chat else None
    if numbers:
        return _tick_off(numbers, sender_name)

    found, words, voice_text = commands.ask(
        client, text, CHANGES, says_no=("TASK_NOT_FOUND",), others=("SHOW_TASKS",),
        model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
        max_tokens=1000,
        extra_body=llm.fast(),
        system=SYSTEM_PROMPT,
        messages=[*(history or []), {"role": "user", "content": _prompt(text, sender_name, own_chat)
                                     + (VOICE_INSTRUCTION if voice_mode else "")}]
    )
    if words == commands.NOTHING_CHANGED_TEXT:
        return {"response_text": words, "voice_text": None, "status": "error", "tasks": []}

    status, changes, missed, show, lost = _carry_out(found, sender_name)
    ran = [c for c in found if c[0] in CHANGES]
    if missed:
        return {**_outcome(changes, missed, status), "commands": ran}

    tasks = [t for t in _pending() if t["id"] in show]       # as they are after any change
    if lost and (changes or not words):
        words, voice_text = f"I couldn't find {join(lost)} on the list.", None
    if changes:         # Claude wrote its words before anything was done
        voice_text = commands.tell(changes, voice_text or words) if voice_text or not tasks else None
        words = commands.tell(changes, words)
    if not words and not tasks:
        words = voice_text or llm.NO_ANSWER_TEXT
    if tasks:
        status = "list" if status == "chat" else status
        words = f"{words}\n\n{_show(tasks, sender_name, own_chat)}".strip()

    return {"response_text": words, "voice_text": voice_text if voice_mode else None, "status": status, "tasks": tasks,
            "commands": ran}
