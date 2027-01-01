# Setup — the whole thing on a Raspberry Pi

This sets up all agents plus the voice assistant. For a single agent, follow
its own README instead — the account steps below are the same, just fewer.

Plan for an evening. Most of the time goes into creating accounts and keys.

## 1. What you need

**Hardware:** a Raspberry Pi 4 or 5 (4 GB+), a USB microphone and a speaker
(a USB speakerphone does both), optionally a BlinkStick LED. See
[hardware-and-costs.md](hardware-and-costs.md).

**Accounts / keys** — only for the pieces you want:

| Service | Used by | Get it at |
|---|---|---|
| Anthropic API | Router, all agents except Miles Ahead | console.anthropic.com |
| Telegram bots | Every agent (one bot each) | @BotFather in Telegram |
| Google Cloud OAuth client | Sheets/Calendar agents | console.cloud.google.com |
| Deepgram | Voice assistant (speech-to-text) | deepgram.com |
| ElevenLabs | Voice assistant (speech) | elevenlabs.io |
| Gemini API | Web answers, model check | aistudio.google.com |
| AviationStack | Drew Parture (flight status) | aviationstack.com |
| SerpApi | Miles Ahead (fares) | serpapi.com |
| AirNow *(optional)* | Andy Mann (air quality, US) | docs.airnowapi.org |
| Google Device Access *(US$5 once)* | Ray Mote (Nest thermostats) | [agents/ray_mote](../agents/ray_mote/README.md#set-up-nest-access-about-an-hour-once) |

## 2. Prepare the Pi

Raspberry Pi OS (64-bit), then:

```bash
sudo apt update && sudo apt install -y git python3-venv python3-dev ffmpeg portaudio19-dev alsa-utils
cd ~ && git clone https://github.com/<you>/jarvis-home.git
cd ~/jarvis-home
```

## 3. Google Sheets and Calendar access (one OAuth client for everything)

1. In Google Cloud Console, create a project and **enable** the Google Sheets
   and Google Calendar APIs.
2. Configure the **OAuth consent screen** (External; add yourself as a test
   user), then set its publishing status to **In production**. *Apps left in
   "Testing" get refresh tokens that expire after 7 days*, which silently breaks
   every Sheets agent a week later. (Unverified is fine for personal use; you'll
   click through a warning once.)
3. Create an **OAuth client ID** of type *Desktop app*. Its client ID and client
   secret go into `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in step 5.
4. Once they're there, sign in, on the Pi:
   ```bash
   python3 agents/andy_mann/get_token.py
   ```
   It asks Google for two things only: to read and change your Google Sheets,
   and to read your calendar. Open its link on the computer you're at, sign in
   with the account that owns them, tick both boxes, and paste back the address
   of the page you land on. That page doesn't open ("This site can't be
   reached"), and it doesn't have to: the address is all the script needs. It
   tries the key on both, says so if Google gave more than that, and puts it
   straight into `~/.jarvis_env` (`GOOGLE_REFRESH_TOKEN`) without showing it.

The central service checks this key every morning (6:30) and messages you
on Telegram if it stops working: what to do, followed by Google's own words
(e.g. "The OAuth client was not found." means `GOOGLE_CLIENT_ID` is wrong). For
a new key, run the same script: it switches off the one it replaces.
Services read `~/.jarvis_env` only when they start, so after changing it run
`systemctl --user restart jarvis 'jarvis-*'` (the alert reminds you if you
haven't), then check straight away with `curl -s localhost:5006/auth-check`.

## 4. Telegram bots

1. In Telegram, talk to **@BotFather** → `/newbot`, once per agent you want
   (e.g. a "Jarvis" bot, a shopping-list bot…). Note each token.
2. Send any message to each bot, then find your **chat id**:
   ```bash
   curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | grep -o '"chat":{"id":[0-9-]*'
   ```
   Do this for each household member.

Bots use long-polling, so there's nothing to expose to the internet.

## 5. Secrets and settings

```bash
cp deploy/jarvis_env.example ~/.jarvis_env && chmod 600 ~/.jarvis_env
nano ~/.jarvis_env                                  # shared keys
python3 agents/andy_mann/get_token.py               # sign in to Google (step 3)

for a in andy_mann drew_parture shawn_ping will_due miles_ahead ray_mote jarvis; do
  cp agents/$a/.env.example agents/$a/.env && chmod 600 agents/$a/.env
done
nano agents/shawn_ping/.env                         # …and each agent you use
```

Two rules, or a setting silently does nothing:

- In `~/.jarvis_env`, every line starts with `export`.
- In an agent's `.env`, no `export`, and no comment after a value
  (`KEY=abc # my key` makes the comment part of the key).

If you edit secrets on another computer, `deploy/push_secrets_from_windows.sh`
copies the agents' `.env` files to the Pi over ssh. They replace the ones there:
don't keep a `ray_mote/.env` on that computer, or an old Nest link comes back.

Then make it yours — names in `household.json`, timezone in `~/.jarvis_env`
(`JARVIS_TIMEZONE`). See [customizing.md](customizing.md).

## 6. Google Sheets

Each Sheets agent expects specific tabs and column headers — create one
spreadsheet per agent (or one with all tabs) and put its id (the long part of
the URL) in that agent's `GOOGLE_SHEET_ID`. The layouts are in each agent's
README: [Shawn Ping](../agents/shawn_ping/README.md),
[Will Due](../agents/will_due/README.md),
[Andy Mann](../agents/andy_mann/README.md),
[Miles Ahead](../agents/miles_ahead/README.md).

## 7. Start the agents

```bash
bash deploy/pi_deploy.sh
```

This creates a virtualenv (`agents/venv`), installs dependencies, and installs
one **user systemd service per agent** (`jarvis-<name>`), started now and at
every boot. At the end it waits for each agent to answer on its local port.

**Not using every agent?** Remove the ones you don't want from `registry.json`
*before* running the script: it skips them (and stops one you had installed),
and the router never sends requests to them. An agent without a filled-in
`.env` would otherwise be installed and keep failing.

## 8. The voice assistant

```bash
python3 -m venv ~/jarvis-env
~/jarvis-env/bin/pip install -r deploy/requirements-voice.txt

# find your devices: mic name for JARVIS_MIC_NAME, speaker for JARVIS_AUDIO_OUT
arecord -l && aplay -l

# record the offline replies (sorry / unauthorized / repeat)
set -a && source ~/.jarvis_env && set +a && ~/jarvis-env/bin/python generate_voice_responses.py

# install and start the service
REPO=~/jarvis-home
sed "s|@REPO@|$REPO|g" deploy/jarvis-voice.service.example > ~/.config/systemd/user/jarvis.service
systemctl --user daemon-reload && systemctl --user enable --now jarvis
loginctl enable-linger "$USER"     # keep user services running without a login
```

Optional: the short "on it" clips played while Jarvis works are off by
default (`export JARVIS_ACKS=on` in `~/.jarvis_env` turns them on). To use them,
generate them in your chosen voice — they go to `~/acks/`:

```bash
set -a && source ~/.jarvis_env && set +a && ~/jarvis-env/bin/python agents/jarvis/generate_acks.py
```

Any short mp3s named `on_it.mp3`, `one_moment.mp3`, `let_me_check.mp3`,
`looking_into_that.mp3` and `right_away.mp3` in `~/acks/` work too.

**Optional: music.** Radio by voice and AirPlay from your phone. One script,
no accounts: `bash deploy/setup_music.sh`. See [music.md](music.md).

## 9. Check it works

- Say **"Hey Jarvis, what time is it"** (no agents involved)
- **"Hey Jarvis, add eggs to the shopping list"** (Shawn Ping)
- Message your Jarvis bot on Telegram: **"what are my priorities"**
- Run the tests: `~/jarvis-env/bin/python -m unittest discover -s tests -b`

## Day to day

```bash
# update after pulling changes
cd ~/jarvis-home && git pull && systemctl --user restart jarvis 'jarvis-*'
# (re-run deploy/pi_deploy.sh when deploy/, requirements or registry.json changed;
#  it restarts the agents and the voice loop)

# once a month: is anything out of date, or open? It only reads
python3 deploy/security_check.py          # what to do: privacy-and-security.md, "Keeping it safe"

# logs
journalctl --user -u jarvis -f            # voice loop
journalctl --user -u jarvis-will_due -f   # an agent
```

Logs and reboots: Raspberry Pi OS keeps logs in memory by default, so
`journalctl --user` says "No journal files were found" and every reboot
clears the history. Save logs to disk once (size is capped automatically):

```bash
sudo mkdir -p /var/log/journal && sudo systemctl restart systemd-journald
```

Until then, read a service's logs with
`journalctl _SYSTEMD_USER_UNIT=jarvis.service` (or `jarvis-<name>.service`).

**Jarvis said something that wasn't true?** Before you restart the Pi, get the
lines about it. For the shopping list (`shawn_ping`):

```bash
journalctl _SYSTEMD_USER_UNIT=jarvis.service _SYSTEMD_USER_UNIT=jarvis-jarvis.service _SYSTEMD_USER_UNIT=jarvis-shawn_ping.service --since "3 days ago" --no-pager --no-hostname | grep -vE "TIMER|VoiceID|HTTP/1" | grep -iE -A3 "shawn|claude|shopping|remov|\blist\b" | tail -n 150
```

`[Shawn Ping] Received` is the request, `[Claude] Commands` what Claude asked to
change (`No command for a change`: it only said so), `[Cache] Shawn Ping: 6 rows`
the sheet, read again after a change, and `status=` what the person was told. The
lines hold what people said around that time: read them before you share them, and
not on a public page. The Google Sheet's **File → Version history** shows what
changed, and when.

## Troubleshooting

| Symptom | Look at |
|---|---|
| An agent shows "no response" after deploy | `journalctl --user -u jarvis-<name> -n 40` — usually a missing key in its `.env` |
| Every request: "Sorry, I didn't manage to process that" | `journalctl --user -u jarvis -n 50` for `[Router] Haiku routing error` — check `ANTHROPIC_API_KEY` |
| `journalctl --user`: "No journal files were found" | Logs are in memory only — see "Logs and reboots" above |
| Sheets agents stop working after a week | OAuth app still in "Testing" — see step 3 |
| Telegram: "⚠️ Google auth check failed" | The alert says what to do. After a change to `~/.jarvis_env`, restart the services, then `curl -s localhost:5006/auth-check` — see step 3 |
| No sound | `aplay -l`, then set `JARVIS_AUDIO_OUT` (e.g. `hw:1,0`) |
| "Audio device not found" | `arecord -l`, then set `JARVIS_MIC_NAME` to part of the mic's name |
| Jarvis wakes up to the TV | Raise `WAKEWORD_THRESHOLD` (0.6) in `jarvis-pi.py`, or move the mic |
