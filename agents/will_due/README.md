# Will Due — shared to-do list

A to-do list for a couple (or household): every task has an **owner** (a
person or "Shared") and, if it matters when it's done, a **due date**, both
taken from how you say it.

> "Add call the electrician to my list by Friday" · "Add plan the trip to our
> list, no rush" · "What are Kenz's tasks?" · "I finished the taxes" ·
> "Move the dentist to next week" · "Mark 2 and 5 as done" · "Undo that"

**Due dates** come from your words: "asap" or "today" → today, "this week" →
Sunday, "this month" → its last day, "no rush" or nothing → no date. Lists run
from overdue to no date, so a task moves up as its day comes closer.

**Numbers.** A list in this bot's chat is numbered, and "2" or "2 done" means
the second task on the list *you* last saw there, whatever was added or ticked
off since. If it hasn't shown you one, it asks which task you mean. (In
Jarvis's chat, numbers are the morning brief's.)

Saying "I bought the shoes" marks the matching task done. If a task isn't on
the list, the reply says so and nothing changes. What was added, done, moved or
deleted is said from what the sheet took, never from Claude's own words, with
whose it is and the day ("Added Buy stamps for Kenz, due Friday December 25"):
if it heard you wrong, you notice right away.

## Use it on its own (Telegram bot)

1. Bot and chat ids: [setup.md §4](../../docs/setup.md#4-telegram-bots). Each
   person messages the bot from their own Telegram account — that's how it
   knows whose "my list" is meant.
2. Google access: [setup.md §3](../../docs/setup.md#3-google-sheets-and-calendar-access-one-oauth-client-for-everything).
3. Create a sheet with a tab named **`Tasks`** and these headers:

   | ID | Task | Owner | Priority | Priority Score | Added By | Date Added | Status | Due Date |
   |---|---|---|---|---|---|---|---|---|

   You can type tasks into the sheet too (they're picked up within the hour):
   the task is enough. A missing `ID` is filled in for you, no `Owner` counts
   as Shared, and a `Due Date` needs its year (`12/25/2026`).

   `Priority` and `Priority Score` (1–5) are filled in from the due date when
   it's set, for sorting the sheet. A sheet from before there were due dates
   gets the column by itself; a task without one is then due by its old
   priority, counted from `Date Added`: 1 that day, 2 a week later, 3 two weeks
   later, 4 at the end of that month, 5 never. "Move it to Friday" sets a real
   date.
4. `cp .env.example .env`, fill it in, and run `python pi_run.py`.

## With Jarvis

Port **5004**. Sensitivity tier: **personal**, and `needs_speaker` — by voice,
Jarvis needs to know whose list: a name in the request ("Kenz's list"),
"our / shared", a recognized voice, or it asks "Is that for Gio or Kenz?".

"What do I have this week?" combines this list with home maintenance: your own
and shared tasks (everyone's for "what do *we* have") that are overdue or due by
then. That, and ticking off a number from the morning brief, needs no Claude
call: Jarvis asks for the tasks themselves (`list_tasks`) or sends the exact
names (`complete_tasks`).

## Customizing

Owner names and pronoun rules ("his/her") are in the prompt in `agent.py`.

## Files

`agent.py` (prompt, commands) · `sheets.py` · `main.py` · `pi_run.py`
