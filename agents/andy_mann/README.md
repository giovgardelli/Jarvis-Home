# Andy Mann — home maintenance

Keeps track of recurring home maintenance, warranties and contractors, and
warns you about weather and air quality that affect the house.

> "When is the HVAC filter due?" · "I replaced the furnace filter today" ·
> "Who's our plumber?" · "When does the dishwasher warranty run out?"

Marking a task as done is the only change it makes: new tasks, warranties and
contractors are typed into the sheet, and picked up within the hour.

Weather alerts (US: National Weather Service; air quality: AirNow; earthquakes:
USGS) run at 7:00 and 19:00 and can suggest related tasks (e.g. check the filter
when air quality is poor). Each one is sent once, until it's over. Temperatures
are checked 12 hours ahead: a night below 32°F is announced the evening before, a
day above 90°F in the morning, once for the whole spell (it's over after a day
within the limits; change them in `weather_triggers.py`).

## Use it on its own (Telegram bot)

1. Bot and chat ids: [setup.md §4](../../docs/setup.md#4-telegram-bots).
2. Google access: [setup.md §3](../../docs/setup.md#3-google-sheets-and-calendar-access-one-oauth-client-for-everything).
3. Create a sheet with these tabs and headers:

   **`Task_Library`** — recurring tasks
   | Task | System | Frequency Value | Frequency Unit | Last Completed | Reminder Notice (Days) | Next Due | Weather Triggers |
   |---|---|---|---|---|---|---|---|

   (`Frequency Unit`: days / weeks / months / years. `Next Due` is worked out
   from the last two when it's empty or older than `Last Completed`.
   `Weather Triggers` is optional: the alert types below that should mention
   the task.)

   **`Warranties`**
   | Item | Category | Purchase Date | Warranty Years | Expiry Date | Model | Serial | Cost | Vendor | Notes |
   |---|---|---|---|---|---|---|---|---|---|

   **`Contractors`**
   | Name | Trade | Rank | Phone | Email | Website | Rate | Notes |
   |---|---|---|---|---|---|---|---|

   **`Property_Profile`** — two columns, `Field` and `Value`; include a row
   `Zip Code` for weather alerts.

   **`Weather_Preferences`** (optional) — `Field` / `Value` rows to switch
   alerts off: `heat_phase1` = `false` (phase 1 is a heads-up, phase 2 is
   happening now), or `disabled_triggers` = `hail, winds` for whole types.
   Types: `fire`, `high_aqi`, `winds`, `santa_ana`, `rain`, `heat`, `cold`,
   `hail`, `earthquake`. One warning can be of two types (a Red Flag Warning is
   both `fire` and `santa_ana`): it's one message with the tasks of both, and
   the message says which rows switch it off.

4. `cp .env.example .env` (add `AIRNOW_API_KEY` for air quality), then `python pi_run.py`.

## With Jarvis

Port **5001**. Part of "what are my priorities" together with Will Due: it adds
what is overdue or due by then (today, this month, or the next 7 days), straight
from the sheet, without a Claude call (`list_tasks`). Sensitivity tier:
**household**.

**Ticking off from the morning brief** ("1 done"): Jarvis sends the exact task
name (`complete_tasks`), and Andy marks it in the sheet directly — no Claude
call. Free-form completions ("I cleaned the gutters") still go through Claude, but
"Marked X as completed today" is written by the code, from what the sheet took:
if Claude says so without the command for it, or the update fails, the reply
says that nothing was marked.

**Conversation history** (last 3 exchanges, used for follow-ups) starts fresh
each day: it carries no dates, so yesterday's "marked X as done" would read as
current. Claude sees its earlier replies with their commands: without them they
would teach it that the words are enough. The sheet is the truth about what's
done.

## Files

`agent.py` · `sheets.py` · `weather.py`, `weather_triggers.py` (alerts) ·
`scheduler.py` · `main.py` · `pi_run.py` · `get_token.py` (the Google sign-in
for every Sheets agent and the calendar: [docs/setup.md](../../docs/setup.md), step 3)
