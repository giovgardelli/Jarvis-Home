# Ray Mote — the thermostats

Controls the Nest thermostats by voice (through Jarvis) and on Telegram.

> "Set upstairs to 70" · "Make it a bit warmer downstairs" · "Set both to 69"
> · "Turn on the AC" · "Put the house in eco mode" · "What's the thermostat
> set to?" · "I'm cold" · "Run the fan upstairs for 30 minutes"

- **Limits:** Ray only sets temperatures inside a range you choose, by
  default **68–75°F** (`RAY_MOTE_MIN_F` / `RAY_MOTE_MAX_F` in `.env`). Ask for 80 and it answers "I can only
  set between 68 and 75. Set upstairs to 75?", and changes nothing unless you
  say yes. "Warmer" at 75 says it's already at the most. The limit applies to
  Ray only: a change in the Nest app is reported, not undone.
- **Which thermostat:** say its name as the Nest app shows it (the examples
  here use "upstairs" and "downstairs"), or "both" / "all". With more than one
  and none named, Ray asks ("Upstairs or downstairs?") and the next thing you
  say answers it, without "Hey Jarvis". "Set upstairs to 72 and downstairs to
  69" does each. Questions ("what's it set to?") cover every thermostat, and
  never change anything: "is upstairs at 70?" is answered with what it's set
  to. One thermostat? Ray never asks.
- **Warmer / cooler** moves the set point by 2°F ("a bit": 1°F, "by 3": 3°F).
- **Eco mode** is switched off before setting a temperature, since Nest
  ignores set points in eco mode. A system switched **off** is left off: say
  "turn on the heat" first. "Set the AC to 72" while it's heating is left
  alone too, with a reply saying why.
- **Heat-and-cool mode:** "set to 72" keeps it between 70 and 74 (inside the
  limits, at least 3°F apart).
- **Speed:** common phrasings are understood by keyword rules, with no Claude
  call. Unusual ones ("make it toasty for movie night") are parsed by Claude
  into the same command. Either way, code decides what is sent to Nest and
  writes the reply, so the limits can't be talked around.
- **Now, not later:** "turn on the heat at 7pm" or "in 10 minutes" is turned
  down. "Turn on the heat for 2 hours" turns it on, and says that turning it
  back is up to you.
- Not supported (Ray says so): schedules, the fan's speed, other fans and
  devices.

## The fan

> "Run the fan upstairs for 30 minutes" · "Run the fans until 9 pm" · "Turn on
> the fan upstairs for an hour and downstairs for 20 minutes" · "Turn off the
> fan" · "How long will the fan run?"

This is the heating and cooling system's own fan: it moves the air around
without heating or cooling it.

- **For how long:** Nest only runs it on a timer, for 12 hours at most. If you
  don't say, it's 15 minutes. "For another 20 minutes" adds to the time that's
  left.
- **Which thermostat:** by its name, as with the heat ("run the fan in the living
  room"). If you don't say, Ray asks. "The fans" means all of them.
- **Turning it off** needs no name: Ray stops whichever fan is running. "Turn
  off the fan in 30 minutes" works too, for a fan that's running. Right after
  "run the fan…", "turn it off" means the fan.
- **When the system is off or in eco mode,** Nest may refuse to run the fan. Ray
  tries, and if it's refused says what to change first.
- **What Ray can see is the timer.** The fan also runs whenever the system heats
  or cools, and on a schedule set in the Nest app. So the answer is "No fan
  timer is running", with "Upstairs is heating, so you may still hear the fan"
  when that's why.
- **"Set the fan timer for 30 minutes"** runs the fan. "Set a timer for 30
  minutes to turn off the fan" is an ordinary timer: it rings.

## Set up Nest access (about an hour, once)

Works with thermostats on Google's Device Access program, which includes the
Nest Learning Thermostat (3rd gen) and later. The 1st and 2nd generation lost
Google's support for remote control in 2025.

1. **Device Access**: sign up at
   [console.nest.google.com/device-access](https://console.nest.google.com/device-access)
   (a one-time US$5 fee) with the Google account your Nest app uses.
2. **Google Cloud** (the project from [setup.md §3](../../docs/setup.md#3-google-sheets-and-calendar-access-one-oauth-client-for-everything)
   is fine):
   - enable the **Smart Device Management API**;
   - create an **OAuth client ID** of type *Web application* with the
     authorized redirect URI `https://www.google.com`;
   - the OAuth consent screen must be **In production**, or the token stops
     working after 7 days.
3. Back in Device Access, **create a project** and give it that OAuth client
   id (you can skip events / Pub/Sub). Note the **project id**.
4. **Name the thermostats** in the Nest app the way you say them ("Upstairs",
   "Downstairs"), or map them with `NEST_ZONES` in `.env`
   (`upstairs=Hallway, downstairs=Living Room`).
5. On the Pi, from the repo's folder:
   ```bash
   python3 agents/ray_mote/get_token.py
   ```
   It asks for the project id and the OAuth client's id and secret. Open its
   link on the computer you're at, sign in, **allow both thermostats**, and paste
   back the google.com address you land on. It lists the thermostats it can see
   and saves the link in `agents/ray_mote/.env`.
6. `bash deploy/pi_deploy.sh`. The optional settings are in `.env.example`.

Check: "Hey Jarvis, what's the thermostat set to?"

**"I couldn't sign in to Nest"?** Run step 5 again: this time it only asks you to
sign in. Then `systemctl --user restart jarvis-ray_mote`.

## With Jarvis

Port **5007**. Thermostat phrases go straight here (a keyword shortcut, no
routing call); "service the HVAC" and "when is the furnace filter due" still
go to Andy Mann, "temperature in Paris" to web search, and "remind me to turn
off the heat" to the to-do list. Sensitivity tier: **public**: anyone in the
room, guests included, can change the temperature or run the fan.

**Ray Mote is optional.** No Nest thermostats? Delete the `ray_mote` entry
from `registry.json` and re-run `deploy/pi_deploy.sh`: Jarvis stops routing
temperature requests to it, and its service isn't installed (or is stopped, if
it was).

Ray's own Telegram bot is optional: Jarvis's Telegram bot reaches Ray too. To
add one, fill the Telegram lines in `.env` ([setup.md §4](../../docs/setup.md#4-telegram-bots)).

## Files

`agent.py` (understanding requests, limits, replies) · `nest.py` (Google
Smart Device Management API, Fahrenheit ↔ Celsius) · `get_token.py` (the
link to the Nest account) · `main.py` (`/jarvis` endpoint + optional Telegram) · `pi_run.py`
