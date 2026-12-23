# Miles Ahead — Southwest fare-drop alerts

Southwest typically lets you rebook at a lower fare and keep the difference
as travel credit (check their current policy).
Miles Ahead finds your booked Southwest flights in Google Calendar, tracks
what you paid, checks current fares every morning (6:00), and messages you
when the same flight — or another Southwest flight within an hour of it —
gets cheaper. Other airlines' flights are ignored here (Drew Parture still
sends their delay and departure alerts).

A flight is picked up when the calendar event's title has its flight number
(`WN 1234`) and the route can be read from the event: two airport codes
(`LAX … SFO`) in the title or description. An event that only says where to
("Flight to Baltimore") is left out, unless that's one end of the route you
usually fly: set `USUAL_ROUTE=BOS-BWI` in `.env`. To add an airline with the
same kind of policy, add it to `TRACKED_AIRLINES` in `calendar_reader.py`.

- Looks at each flight every 3 days, and daily from the day before departure.
  Asking ("check my prices") checks them all right away
- Only alerts when you'd save **more than $5**
- Skips flights bought for under $55
- Stops tracking flights you cancel (removed from the calendar)
- Sends a short "checked, nothing cheaper" note so you know it ran, and a
  warning when the check couldn't run

> "List my tracked flights" · "Any price drops on my flights?" · "Pause WN1234"
> · "Resume monitoring the 14th" · "Pause everything" · "Rebooked Denver Feb 3
> at $120"

## After you rebook

Tell him, or the same deal comes up again. Each alert ends with the words to use
("rebooked DEN Feb 3 at $120"); he puts the new price in the sheet and from then
on compares with that.

- **Several deals open?** Name the flight by its number, date, city, or any mix:
  "rebooked WN1234 at 120", "rebooked the 14th for $99", "paid $88 for the flight
  from Denver". If that fits more than one he asks: "Which flight: San Francisco
  on January 11 or Denver on February 3?" ("Denver", "the 11th", "the second
  one"). One flight per message.
- **In Telegram** you can also reply to the alert itself with "done" or "$120".
- **No price?** He takes the fare from the alert and says so. If he can't know
  it (he restarted since, or you used points) he asks.
- "I haven't rebooked yet", "did I rebook Denver?" and "the price dropped to $99"
  change nothing, and he says he can't do it when asked to book or rebook.

## Use it on its own (Telegram bot)

1. Bot and chat ids: [setup.md §4](../../docs/setup.md#4-telegram-bots).
   `RECIPIENT_CHAT_ID` receives the alerts.
2. Google access (Calendar + Sheets): [setup.md §3](../../docs/setup.md#3-google-sheets-and-calendar-access-one-oauth-client-for-everything).
3. A [SerpApi](https://serpapi.com) key (fares come from Google Flights via
   SerpApi; you're bound by its terms).
4. Create a sheet with a tab named **`Flights`**:

   | Flight | Date | Route | Departure | Confirmation | Paid Price | Last Checked | Status | Cheaper Found |
   |---|---|---|---|---|---|---|---|---|

   New calendar flights are added automatically, at the fare of that day. If
   you paid something else, or it couldn't be found (Miles tells you), say
   "paid $150 for WN1234" or type it in **Paid Price**.
5. `cp .env.example .env`, fill it in, `python pi_run.py`.

## With Jarvis

Port **5005**. Sensitivity tier: **personal**.

## Files

`checker.py` (daily check, alert rules) · `scraper.py` (SerpApi) ·
`calendar_reader.py` · `sheets.py` · `main.py` (requests, Telegram) ·
`rebooked.py` (the new price after a deal) · `flight_words.py` (which flight and
what price a message means) · `pi_run.py` · `jarvis_core/flight_calendar.py`
(reads Google Calendar, city names; shared with Drew Parture)
