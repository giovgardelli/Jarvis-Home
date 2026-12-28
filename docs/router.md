# The router (`jarvis_core/router.py`)

One routing brain for every way in: the voice loop and the Telegram bot both
call `route()`. If you're building a multi-agent assistant, this is the part
worth borrowing.

## The idea: cheap and certain first, AI second

```
request
  ├─ "text Kenz I'm late"                     → send it to Kenz's Telegram
  ├─ "text me that" / "tell me more"          → send the last answer / say the rest of it
  ├─ "text me the shopping list"              → look it up, send it as a text
  ├─ "1 is done" / "mark 2 and 3 done"        → tick off tasks numbered in today's brief
  ├─ "remember that…" / "forget…"             → household memory
  ├─ "what time is it"                        → the clock
  ├─ timer / alarm                            → handled on the Pi (voice only)
  ├─ music: play / stop / louder / what's on  → the radio on the Pi (voice only)
  ├─ "what are my priorities"                 → to-do list + home maintenance, no AI call
  ├─ explicit web search ("search for…")      → Gemini with Google Search
  ├─ unambiguous shortcut (shopping, flights,
  │   thermostat and its fan)                 → that agent, no AI call
  └─ everything else                          → Claude Haiku picks the agent
                                                (by voice it can also say "not meant
                                                for me": overheard talk gets no reply)
```

- **Keyword shortcuts** are whole-word matches (`"land"` matches "when do I
  land", not "island") and deliberately few — only phrases that can't mean
  anything else. Everything ambiguous goes to the model.
- **A question is never carried out.** "Did you stop the music?" and "is
  upstairs at 70?" contain the words of a command, so the rules that act
  without asking Claude (music, timers, thermostat, pausing a flight) check for
  questions first (`jarvis_core/questions.py`) and answer them.
- **Structured output:** Haiku must return JSON whose `agent` field is one of
  the agents in `registry.json` (plus `gemini_search` and `jarvis`), so
  routing can't produce an unparseable reply or a non-existent agent.
- **Overviews are put together in code:** the agents are asked at the same time
  and send their tasks as data (`list_tasks`). The list, sorted by due date, and
  its spoken version ("You have 5 things due this week. Overdue: …") are written
  by `jarvis_core/task_list.py`: no AI call, so it's quick and nothing in it can
  be invented.
- **Voice-ready replies:** in voice mode agents write a short spoken version
  in the same model call as the full answer, so there's no second
  "shorten this" call. The full answer is kept for "text me that", and "tell
  me more" reads out what the spoken version left out.
- **Overview questions** need more than a day in them: "what's due today" asks
  the to-do list and home maintenance, "what's the weather today" doesn't.
- **Follow-up web questions:** "what about tomorrow?" means nothing to a search
  engine, so Haiku adds one sentence saying what you mean. Gemini gets that
  sentence, never the conversation.
- **Messages to each other:** only a request that starts that way is one ("text
  Kenz…", "let Gio know…", "send it to Kenz"), so "did you tell Kenz?", "don't
  send it to Kenz" or "remind me to text Kenz" never send anything. Plain words
  go out as they were said; the rest Claude turns into what the other person
  should read ("ask Kenz if she's home" → "Are you home?") or recognises as
  something else ("tell Kenz a joke"). They only go out right away: "let Kenz
  know when I land" is turned down. The reply repeats what was sent. By voice
  the sender isn't known, and isn't guessed: "Message from home". Claude's own
  replies may never claim that something was sent, booked or switched on.
- **Follow-ups to a change** ("remove the bread too") belong to the agent that
  keeps the list. If the router answers one itself after all, "I've taken it off"
  or a mere "Right away" isn't passed on: nobody did anything. The reply is then
  "that didn't go through, so nothing has changed".
- **Household memory:** facts that match the request (and only those) are
  added to Haiku's prompt, and facts marked safe for search are given to
  Gemini to make vague questions specific — see
  [household-memory.md](household-memory.md).
- **Honest failures:** if routing fails, or an agent sends back an empty answer,
  the reply says so — it never answers "done" for something that didn't happen.
  An overview that is missing an agent's part says which one.

## Who's asking, and are they allowed?

- **Sensitivity tiers** — each agent is `public`, `household` or `personal`
  in `registry.json`; with voice ID on, the router blocks requests a voice
  isn't recognized for. [Details](voice-id.md).
- **Unknown speaker** — with voice ID off, agents marked `needs_speaker` (the
  to-do list) take a name from the request or ask "Is that for Gio or Kenz?",
  then run the original request with the answer.
- **An agent's question** — an agent that needs one more detail (Ray Mote:
  "Upstairs or downstairs?") returns `status: "question"` and the words that
  answer it (`answers`; `"<number>"` stands for any number, as in Miles Ahead's
  "What did you pay for Denver?"). A short reply containing one of them goes
  straight back to that agent; anything else is treated as a new request. An
  agent can send `answers` without asking anything: after "The upstairs fan is
  on for 1 hour", "turn it off" goes to Ray Mote. Open
  questions are kept per chat, so one person's message never answers a
  question the other was asked.
- **Jarvis's own questions** ("What should I tell Kenz?", or "Are you sure?"
  after "forget everything") — `_ask()` keeps what it was about and
  `_own_question()` hands it to the next request in that chat, once. By voice
  it's forgotten after 30 seconds.
- **Numbered brief** — the morning brief numbers this week's tasks in code and
  remembers which list each came from, so "1 is done" (or just "1 3") is
  ticked off on the right list without a routing call. They're the only numbers
  in Jarvis's chat: other lists there have bullets. Only today's numbers
  count; a number that isn't in the brief is treated as a normal request. By
  voice the words must also say it's done ("3 is done", "mark 3 done"): a
  bare "three" could be overheard conversation, so it ticks nothing off.
- **Task hints** — "I cleaned the gutters": if that task appears in today's
  morning-brief list for one agent, Haiku is told so, and if the first agent
  can't find it, the router retries on the other.

## Using it elsewhere

```python
from jarvis_core.router import route

result = route("add oat milk to the list", speaker="gio",
               voice_mode=False, channel="telegram")
print(result["response_text"])
```

Inputs: the text, who's asking (`None` if unknown), recent `history`, the
previous full answer (`last_full`), `voice_mode`, `channel` (`"voice"` /
`"telegram"`), and optionally `voice_status` from voice ID. Output:
`response_text`, `full_response`, `force_text` (send as text), `speaker` when
the request said who it's for, `ignored` when it wasn't meant for Jarvis, and
`gate` when it was blocked.

The phrase table in `tests/test_router_rules.py` documents which path each
example request takes — add your phrasing there when you add shortcuts.
