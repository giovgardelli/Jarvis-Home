# The voice assistant (`jarvis-pi.py`)

A "Hey Jarvis" speaker on a Raspberry Pi. It handles timers, alarms, the time
and web questions on its own, and everything else through the
[router](router.md) and the agents.

## What happens when you talk to it

1. **Wake word** — [openWakeWord](https://github.com/dscripka/openWakeWord)
   listens on the Pi for "Hey Jarvis". Nothing leaves the Pi before this.
2. **Recording** — until you stop talking (~0.8 s of silence), max 6 s.
3. **In parallel:** speech-to-text (Deepgram) and, if enabled,
   [voice ID](voice-id.md) on the Pi.
4. **Routing** — the router works on your request. A short "on it" clip
   can play meanwhile; it's off by default now that replies come fast
   (`export JARVIS_ACKS=on` in `~/.jarvis_env` turns it back on).
5. **Reply** — streamed from ElevenLabs straight to the speaker: it starts
   playing while the rest is still being generated.
6. **Follow-up** — only when Jarvis asks something it needs answered ("want to
   hear the rest?", "is that for Gio or Kenz?", "want me to text it to you?")
   does the mic reopen for 4 s without the wake word. After statements and
   courtesy questions ("anything else?") it goes straight back to waiting for
   "Hey Jarvis", so it doesn't pick up conversations in the room
   (`expects_reply` in `jarvis_core/voice.py`). Your answer is handled like any
   other request, so Jarvis can ask again (at most 4 times in a row).
7. **Overheard speech gets no reply** — if what was heard isn't meant for
   Jarvis (a false wake or the follow-up window caught other people talking:
   a fragment, gibberish, a conversation), the router says so and Jarvis stays
   silent and remembers nothing. Logged as `[Ignored]`. Anything that could be
   a request still gets an answer.
8. **Settling after he speaks** — for ~2 s after Jarvis goes back to
   listening, a wake word is ignored and logged (`[WW] … ignored`): the wake
   word model has just been reset and needs ~2 s of real sound before its
   scores mean anything. `export JARVIS_WAKE_SETTLE=` (seconds) changes it; `0` turns
   it off. Ignored wakes are still saved to `~/wakeword_samples/`.

Also built in:

- **Timers and alarms** — "set a pasta timer for 10 minutes", "wake me up at
  7:30", "cancel my alarm", "how much time is left?". Without a name they go by
  their length or time ("cancel the 5 minute timer", "cancel my 7:30 alarm"), so
  you can have several; "cancel the timer" is enough when only one is running,
  and "change my alarm to 8" moves the one that's set. Questions about running
  timers are answered straight from them; house alarms ("when did I last test
  the smoke alarm") go to Andy Mann, not the timers.
  - **A timer** is announced once. If the announcement can't be made (no
    internet), you hear beeps instead.
  - **An alarm rings until you stop it**: beeps and what it's for, over and
    over, for up to 10 minutes. "Hey Jarvis" quiets it so he can hear you;
    "stop", "turn it off" or "okay, I'm up" ends it, and so does asking for your
    morning brief. After anything else, or nothing, it rings on. If there's no
    internet to understand you, "Hey Jarvis" alone ends it.
  - They survive restarts; one that went off during a restart is announced late
    instead of lost.
- **Music** — free internet radio ("play some jazz", "louder", "stop") and
  AirPlay from your phone. The music turns down as soon as you say "Hey
  Jarvis" and comes back up after the answer. Optional: [music.md](music.md).
- **Morning brief** — the central service builds it at 7:00; the speaker
  fetches it and plays it when you say "good morning" or "what's my brief".
- **"Text me that"** — sends the full version of the last answer to Telegram.
  "Text me the shopping list" looks it up first. It goes to whoever the answer
  was for ("send it to Kenz" also works).
- **"Text Kenz I'm late"** — sends it to Kenz's Telegram and says what was sent.
  "Tell Gio…", "let Kenz know…", "ask Kenz if she's home" and "text Kenz the
  shopping list" work too. If you only say "text Kenz", he asks what to say. It
  goes out right away: "let Kenz know when I land" isn't possible. A request
  lasts 6 seconds at most, so keep it short: what's cut off isn't sent.
- **"Tell me more"** — reads what was left out of a long answer.
- **LEDs** (BlinkStick) — listening, heard you, who's speaking, errors; dark
  10pm–7am. Jarvis keeps answering at night.
- **Resilience** — a failed request plays an offline "sorry" clip and goes
  back to listening; a disconnected mic is found and reopened once it's
  plugged back in.

## Run just the voice assistant

The voice loop needs the router, which needs at least Anthropic. Agents are
optional: without them, timers, the time, web questions and small talk still
work, and requests for missing agents get a "couldn't reach…" reply.
Remove agents you don't run from `registry.json`.

Setup: [setup.md](setup.md) steps 2, 5 and 8. Keys: `ANTHROPIC_API_KEY`,
`DEEPGRAM_API_KEY`, `ELEVENLABS_API_KEY`, `GEMINI_API_KEY` (web answers),
`JARVIS_SECRET`.

## Tuning

| Want | Change |
|---|---|
| Fewer false wakes (TV) | Raise `WAKEWORD_THRESHOLD` (0.6) in `jarvis-pi.py` |
| False wakes right after he speaks | Raise `export JARVIS_WAKE_SETTLE=2.1` in `~/.jarvis_env` |
| It cuts you off mid-sentence | Raise `SILENCE_DURATION` in `record_command()` |
| Quiet mic / far away | The 3x boost in `prepare_audio()` (re-enroll voice ID if you change it) |
| Better recognition of your words | Add to the `keyterm` list in `transcribe()`; names come from `household.json` |
| A different voice | `export ELEVENLABS_VOICE_ID=…` in `~/.jarvis_env` |
| Music quieter or louder while Jarvis listens | `DUCK_RATIO` in `music_player.py` ([music.md](music.md)) |
| The "on it" clip while Jarvis works | `export JARVIS_ACKS=on` (off by default); replace the mp3s in `~/acks/` for different ones |

The loop saves one short audio sample per near-miss wake word to
`~/wakeword_samples/` (newest 500 kept), handy if you ever train a custom
wake word.
