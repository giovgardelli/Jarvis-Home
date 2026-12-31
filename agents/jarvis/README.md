# Jarvis — central service (port 5006)

The Telegram front door to every agent, and the household's morning brief.
Runs as the user service `jarvis-jarvis` (`pi_run.py`). It:

- answers **@JarvisHomeBot** on Telegram (long-polling) through the shared
  router in `jarvis_core/router.py` (`agent.py` is the thin adapter);
- builds the **7am morning brief**: asks the agents for this week's tasks,
  maintenance and flights (in parallel), sends each person a Telegram
  summary, and keeps a short spoken version for the Pi to fetch. Claude
  picks the tasks to show (the top 2–3 plus key home maintenance); their
  names and dates come straight from the lists. They are **numbered** (`#1`,
  `#2`…); reply "1 done" or "mark 2 and 3 done" to tick them off on the
  right list (to-do or home maintenance). By voice, say "done" too ("Hey
  Jarvis, one is done"): a bare number on its own isn't enough there. If an
  agent can't be reached the brief says which, instead of "nothing due"; if
  Claude can't, a plain brief goes out with the first five tasks;
- runs the **Google auth check** (6:30am; it messages Gio only when the sign-in
  itself needs fixing, not for a network hiccup) and the **model check**
  (6:40am, every 14 days — `model_watch.py`);
- runs the **household memory** learning at 3:30am; new facts appear at the end
  of each person's brief, along with any date reminders due that day
  ("🗓 Coming up": birthdays, anniversaries, visits) ([docs/household-memory.md](../../docs/household-memory.md)).

## Endpoints (localhost only)

| Route | Used by |
|---|---|
| `POST /get-brief-text` | Voice loop, 7:05–7:45am, to fetch today's brief |
| `POST /send-text` | The voice loop and the router: "text me that", "text Kenz I'm late" (502 if Telegram didn't take it) |
| `POST /model-check` | Manual: run the model check now, result to Gio on Telegram |
| `GET/POST /morning-briefing` | Manual: rebuild and resend the brief |
| `GET/POST /auth-check` | Manual: run the Google auth check now (see below) |
| `GET /health` | Health check |

`/get-brief-text`, `/send-text` and `/model-check` require the `X-Jarvis-Secret` header.

## Google auth check

At 6:30am it asks Google for an access token with the `GOOGLE_*` keys. If that
works, nothing happens. If not, Gio gets a Telegram alert naming the setting to
fix, followed by Google's own words: "The OAuth client was not found." means
`GOOGLE_CLIENT_ID` is wrong, "Unauthorized" means `GOOGLE_CLIENT_SECRET` is.

Services read `~/.jarvis_env` only when they start, so after editing it:

```bash
systemctl --user restart jarvis 'jarvis-*'
curl -s localhost:5006/auth-check   # {"status": "ok"}, or "failed" with the reason
```

A new key: `python3 agents/andy_mann/get_token.py` on the Pi
([docs/setup.md](../../docs/setup.md), step 3).

## Files

| File | |
|---|---|
| `main.py` | Flask app, Telegram handling, morning brief |
| `agent.py` | Telegram → shared router; morning-brief data gathering |
| `model_watch.py` | Model deprecation/upgrade check |
| `speaker.py` | Telegram chat id ↔ gio / kenz |
| `generate_acks.py` | Makes the voice loop's optional "on it" clips (`~/acks/`) |
| `pi_run.py` | Entrypoint: poller + scheduler + Flask |

## Setup

`cp .env.example .env` (your main bot's token and each person's chat id);
shared keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `JARVIS_SECRET`,
`GOOGLE_*`) come from `~/.jarvis_env`. Who gets a brief is set in `main.py`
and `speaker.py` (chat id → person) — see [customizing](../../docs/customizing.md).

To add an agent, add it to `registry.json` at the repo root — the router
builds its prompt and allowed agents from it.
