# Drew Parture — flight alerts

Reads flights from **your Google Calendar** (Gmail can add them from airline
confirmation emails automatically) and keeps you posted:

- **7:00 heads-up** for flights in the next day. Flights between 7 and 9am
  that same morning are skipped (you're already on your way); anything before
  9am *tomorrow* is announced today, so an early flight is never a surprise.
- **Live alerts** from 2 hours before departure: on time or delayed,
  **cancelled** or diverted, every change of 10 minutes or more in a delay
  (shorter ones too), **departed**, **landed** — including red-eyes landing
  after midnight. Checked every 30 minutes, with a pause from takeoff until 30
  minutes before it should land: a diversion is noticed only then, but a
  5-hour flight takes about 9 lookups instead of 14 (AviationStack's free plan
  has 100 a month). When there is no live status yet, the message says so
  instead of "on time". An alert Telegram didn't accept is sent again at the
  next check.

> "When is my next flight?" · "Any flights this week?" · "Is my flight on
> time?" (looks up the live status)

## Use it on its own (Telegram bot)

1. Bot and chat ids: [setup.md §4](../../docs/setup.md#4-telegram-bots).
   `RECIPIENT_CHAT_ID` receives the alerts.
2. Google access (Calendar, read-only): [setup.md §3](../../docs/setup.md#3-google-sheets-and-calendar-access-one-oauth-client-for-everything).
3. An [AviationStack](https://aviationstack.com) key for live status.
4. `cp .env.example .env`, fill it in, `python pi_run.py`.

A calendar event counts as a flight when its title has a flight number
(`AS 1234`), the word "flight" or "airlines", or an airline and "to" ("Delta to
Atlanta"), or when it names an airline and a flight number together. An
airline's name alone doesn't count ("Dinner with the Alaska cousins"); Southwest
events get a dedicated parser. Destination comes from airport codes or common
city names in the title. Alerts need the flight number.

AviationStack labels its times as UTC, but other users report that they are the
airport's own clock. Drew reads them both ways and keeps the reading that agrees
with the calendar; the log shows "Matched a departure … min from the calendar's
time".

## With Jarvis

Port **5002**. Voice: "when do I land" / "my flight" go straight here.
Sensitivity tier: **personal**. Feeds the morning brief.

## Customizing

Alert wording names the traveller ("Gio's flight has departed") — it reads
one person's calendar by design. Change it in `main.py`; the heads-up window
is in `morning_flight_check()`.

## Files

`calendar_reader.py` (find and parse flight events) · `flight_tracker.py`
(AviationStack) · `main.py` (alerts, Telegram, `/jarvis`) · `agent.py` (Q&A) ·
`pi_run.py` (schedules) · `jarvis_core/flight_calendar.py` (reads Google
Calendar; shared with Miles Ahead)
