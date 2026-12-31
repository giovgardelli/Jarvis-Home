# Jarvis Home

A home assistant you run yourself on a Raspberry Pi: a voice speaker ("Hey
Jarvis") plus Telegram bots, backed by small single-purpose agents for a
shared shopping list, to-do list, home maintenance, flight alerts and
fare-drop tracking.

It was built for one household (Gio and Kenz — you'll see their names in the
examples) and is shared so you can **clone it and make it yours**. Take the
whole thing, or just the piece you want.

```
"Hey Jarvis" ─► voice loop (jarvis-pi.py) ─┐
                                           ├─► router (jarvis_core/router.py) ─► agents on localhost
Telegram ─────► central service ───────────┘                │
                                                            └─► web answers / direct replies
```

It's built to feel quick: requests are routed straight away, several agents
are asked in parallel, and spoken replies start playing while they're still
being generated.

## Pick your piece

Every piece has its own guide. Most agents also work **on their own as a
Telegram bot**, without the voice assistant.

| Piece | What it does | Needs | Guide |
|---|---|---|---|
| **Voice assistant** | Wake word, speech-to-text, routing, streamed speech, LEDs, timers & alarms, morning brief, music | Pi + USB mic/speaker, Deepgram, ElevenLabs, Anthropic | [docs/voice-assistant.md](docs/voice-assistant.md) |
| **Router** | Sends each request to the right agent: instant keyword shortcuts, then Claude with structured output; one overview of everything that's due | Anthropic (+ Gemini for web answers) | [docs/router.md](docs/router.md) |
| **Shawn Ping** | Shared shopping list | Telegram, Google Sheets, Anthropic | [agents/shawn_ping](agents/shawn_ping/README.md) |
| **Will Due** | Shared to-do list with owners and due dates | Telegram, Google Sheets, Anthropic | [agents/will_due](agents/will_due/README.md) |
| **Andy Mann** | Home maintenance schedule, warranties, contractors, weather & air-quality alerts | Telegram, Google Sheets, Anthropic (+ AirNow) | [agents/andy_mann](agents/andy_mann/README.md) |
| **Drew Parture** | Flights from your Google Calendar: morning heads-up, delay, departure and landing alerts | Telegram, Google Calendar, AviationStack, Anthropic | [agents/drew_parture](agents/drew_parture/README.md) |
| **Ray Mote** *(optional)* | Nest thermostats by voice: set, warmer/cooler, heat/cool/eco, what it's set to, within limits you choose; the fan, for as long as you say | Google Nest (Device Access), Anthropic for unusual phrasing | [agents/ray_mote](agents/ray_mote/README.md) |
| **Miles Ahead** | Watches your booked Southwest fares and alerts you when the price drops | Telegram, Google Calendar + Sheets, SerpApi | [agents/miles_ahead](agents/miles_ahead/README.md) |
| **Jarvis (central)** | Telegram front door to all agents, 7am morning brief with numbered tasks (reply "1 done" to tick one off), model-update check | Telegram, Anthropic, Gemini | [agents/jarvis](agents/jarvis/README.md) |
| **Household memory** | Learns facts about your home over time (city, team, visits) to answer household questions and make vague ones specific; stored on the Pi | Anthropic (+ Gemini for web answers) | [docs/household-memory.md](docs/household-memory.md) |
| **Music** *(optional)* | Free internet radio by voice ("play some jazz") and AirPlay from your phone; music turns down when you say "Hey Jarvis" | Voice assistant, `mpv`, `shairport-sync` (no accounts) | [docs/music.md](docs/music.md) |
| **Pi-hole** *(optional)* | Ad blocking for the whole home network on the same Pi; devices fall back to public DNS if the Pi is down | Docker, a router where you can set DNS | [pihole/README.md](pihole/README.md) |
| **Voice ID** *(optional)* | Recognizes who's speaking and gates personal information | Voice assistant + a decent mic | [docs/voice-id.md](docs/voice-id.md) |

## Privacy and security, in short

Jarvis is **local-first for control** and uses cloud AI where a Pi can't keep
up. Specifically:

- **Nothing in your home is reachable from the internet.** Telegram bots poll
  for messages (no webhooks, no open ports); agents listen on localhost only
  and require a shared secret.
- **Audio only leaves the house after the wake word.** "Hey Jarvis" is
  detected on the Pi; nothing is sent before it.
- **Voice prints never leave the device.** Voice ID runs entirely on the Pi.
- **Your keys and data stay yours.** Secrets live in files on the Pi (never
  in git); lists live in your own Google Sheets; history in a local SQLite file.
- **Personal answers can be gated by voice.** A speaker in a shared room can be
  reached by guests; Voice ID lets anyone set a timer but keeps your to-do list
  and travel plans to recognized voices.

What *does* go to the cloud — your spoken command, the request text, spoken
replies, web questions — and how to keep more of it local is covered in
**[docs/privacy-and-security.md](docs/privacy-and-security.md)**.

## Getting started

- **Whole thing on a Pi:** [docs/setup.md](docs/setup.md) — accounts, Google
  and Telegram setup, secrets, services, first run.
- **Just one agent:** open its guide from the table above.
- **Make it yours** (names, timezone, new agents, which agents need a
  recognized voice): [docs/customizing.md](docs/customizing.md).
- **Hardware and running costs:** [docs/hardware-and-costs.md](docs/hardware-and-costs.md).

## Repository layout

| Path | What it is |
|---|---|
| `jarvis-pi.py` | Voice loop |
| `jarvis_core/` | Shared code: router, agent registry, household, Telegram poller and sender (`service.py`), Google auth and the sign-in scripts' shared part (`sign_in.py`), the hour-old copy of each Google Sheet (`sheet_cache.py`), task lists in writing and out loud (`task_list.py`), what Claude asks to change in a list, and saying what was changed (`commands.py`), reading flights from the calendar (`flight_calendar.py`), state, config |
| `registry.json` | The agents: endpoints, routing hints, sensitivity tier |
| `household.json` | Who lives here: names and spellings speech-to-text might produce |
| `agents/<name>/` | One agent per folder, each a small Flask app + Telegram bot (`pi_run.py`) |
| `music_player.py`, `stations.json` | Radio and AirPlay ducking; radio presets |
| `timer_manager.py`, `led_controller.py`, `voice_id.py`, `enroll.py` | Voice-loop helpers |
| `deploy/` | Pi setup script, security check, requirements, settings template, voice service file |
| `pihole/` | Optional Pi-hole (network-wide ad blocking) in Docker, with its setup and health script |
| `tests/` | Test suite — standard library only: `python3 -m unittest discover -s tests -b` |

## Recent changes

- **Dec 2026** — A full review. Jarvis no longer says something is done when it
  isn't: "Removed milk and eggs" is said only once they're off the sheet,
  cancelled flights aren't "on time", a list or calendar that can't be read
  isn't "nothing due", and a price check really checks. Asking whether
  something was done never does it. New: to-dos have real due dates ("by
  Friday", "move it to next week"), and "2 done" means the second task on the
  list you were shown. An alarm rings until you say "stop", and timers without a
  name no longer replace each other. "Text Kenz I'm late" sends it. Andy warns
  of a freezing night the evening before. "Rebooked Denver Feb 3 at $120" gives
  Miles the new price to beat. "Forget everything" asks if you're sure. Ray Mote
  runs the fan of a Nest thermostat: "run the fan upstairs for 30 minutes",
  "turn off the fan". Requests with a password or a code in them no longer end up
  in the log files (older files: [docs/going-local.md](docs/going-local.md)).
  Jarvis's Google key opens your Sheets and calendar only, no longer all of
  Drive, and `deploy/security_check.py` says what on the Pi is out of date or
  open ([Keeping it safe](docs/privacy-and-security.md#keeping-it-safe)).
  *Updating an older copy:* your Google key still opens all of Drive until you
  [sign in again](docs/privacy-and-security.md#the-google-key). `JARVIS_SECRET`
  in `~/.jarvis_env` can't be blank any more: the agents then refuse every
  request. Drew's Uber links and Telegram voice notes are gone, and a flight that
  only says where to ("Flight to Baltimore") has its fare tracked only if you set
  `USUAL_ROUTE` ([Miles Ahead](agents/miles_ahead/README.md)).
- **Nov 2026** — "1 done" from the morning brief ticks off the exact task, with
  no AI call in between. Agents' conversation memory resets each day, so an
  old message can't contradict today's data. The "on it" clips while Jarvis
  works are off by default now that replies are fast (`JARVIS_ACKS=on` brings
  them back).
- **Oct 2026** — Music: free internet radio by voice and AirPlay, turned down
  whenever Jarvis listens or talks ([docs/music.md](docs/music.md)). Optional
  Ray Mote for Nest thermostats and optional Pi-hole ad blocking. The morning brief
  numbers this week's tasks. Household memory with birthday and visit
  reminders. Local experiments (routing classifier, Moonshine speech-to-text)
  running in shadow mode ([docs/going-local.md](docs/going-local.md)). Every
  Claude call on Haiku 5.5.

## Status

A personal project shared as-is. It runs daily in one home; issues and pull
requests are welcome, but support is best-effort. Licensed under the
Apache License 2.0 — see [LICENSE](LICENSE).
