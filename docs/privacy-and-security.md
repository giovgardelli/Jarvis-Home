# Privacy and security

Commercial smart speakers send your voice to someone else's servers, keep
your history in someone else's account, and can change what they do with it
at any time. Running your own assistant changes that — but only if you're
clear about which parts are actually local. This page is that honest map.

## The short version

Jarvis is **local-first for control, cloud-assisted for intelligence**: the
parts that decide *when* something is recorded, *who* is speaking, and *who
can reach your home* run on the Pi; understanding speech and writing replies
use cloud AI because a Raspberry Pi can't do them fast enough yet.

## What stays on the Pi, and what doesn't

| Stays on the Pi | Leaves the house (and to whom) |
|---|---|
| **Wake word detection** (openWakeWord) — nothing is sent until "Hey Jarvis" | **Your spoken command** → Deepgram (speech-to-text) |
| **Voice prints and voice ID** (Resemblyzer) — never uploaded | **The request text** → Anthropic (routing and replies) |
| Timers, alarms, LEDs, keyword shortcuts | **Spoken replies** → ElevenLabs (text-to-speech) |
| Conversation history, state and the **household memory** (SQLite file) — only facts relevant to a request are sent with it ([household-memory.md](household-memory.md)) | **Web questions** → Google Gemini; **radio searches** → Radio Browser (and Anthropic for the closest genre) |
| All API keys and secrets | **Lists and calendar** → your own Google Sheets / Calendar |
| The agents themselves (localhost only) | **Telegram messages** → Telegram |
| The thermostat limits (enforced in code) | **Thermostat commands and readings** → Google Nest |

Each provider's own data-retention policy applies to what you send it. Review
them, and prefer providers and account settings that don't train on your
data or keep it longer than needed.

**Door codes and passwords:** a request that looks like one is kept out of the
household memory and of the files the [local experiments](going-local.md) learn
from. It still goes to the services above like any other request, and stays on
the Pi for a while in the running log (`journalctl`) and in the last few
exchanges Jarvis keeps for follow-up questions. Better not to tell him any.

## Design choices that protect you

**1. No doors into your home.** The Telegram bots *poll* Telegram for new
messages instead of receiving webhooks, so you never open a port or expose a
URL. Each agent's web server listens on `127.0.0.1` only — reachable from the
Pi itself, not from your network, let alone the internet. Two optional
exceptions: [AirPlay](music.md) makes the speaker visible on your home Wi-Fi
(still not the internet), so anyone on it can play music to it. Set an AirPlay
password if that matters. And [Pi-hole](../pihole/README.md), if you
run it: it answers DNS for your home network (port 53) and has a
password-protected web page on port 8080 — again home network only. It is
set not to store the website names it looks up ([details](../pihole/README.md#privacy)).

**2. Agents only trust Jarvis.** Requests between Jarvis and the agents carry
a shared secret (`JARVIS_SECRET`); anything without it is refused, and so is
everything if the secret isn't set.

**3. Bots only answer your household.** Each Telegram bot has an allow-list
(`ALLOWED_CHAT_IDS`); messages from anyone else are ignored.

**4. Recording starts at the wake word.** The microphone is always listening
*locally* for "Hey Jarvis", but audio is only sent for transcription after
it's heard, and only until you stop speaking.

**5. Biometrics stay home.** If you enable voice ID, the voice profiles are
small files on the Pi and the comparison happens on the Pi.

**6. Secrets never touch git.** Keys live in `~/.jarvis_env` and
`agents/<name>/.env` (both gitignored). `deploy/push_secrets_from_windows.sh`
copies them to the Pi over ssh so they never pass through GitHub. Error
messages are stripped of bot tokens and API keys before they're logged.

**7. Failures fail safe.** If voice ID can't analyze a voice, Jarvis asks you
to repeat rather than assuming it's you. If routing fails, Jarvis says so
rather than pretending the request went through.

**8. The Google key opens only what Jarvis uses.** It can read and change your
Google Sheets and read your calendar. It can't open the rest of your Drive, your
mail or your photos. It does open *all* your Sheets, not just Jarvis's.

## Why gate personal information by voice

A kitchen speaker is a shared device in a shared room. Guests, a visiting
contractor, kids' friends, or a TV ad saying "Hey Jarvis" can all reach it.
Phones solve this with a lock screen; a speaker has nothing like that unless
it can tell *who* is talking.

That's what **voice ID** is for. Jarvis sorts every request into a
**sensitivity tier** and only answers the sensitive ones for a recognized
voice:

| Tier | Examples | Who can use it by voice |
|---|---|---|
| **Public** | Timers, alarms, web questions, small talk, the thermostat | Anyone — guests welcome |
| **Household** | Shopping list, home maintenance | A recognized voice, or "probably someone who lives here" |
| **Personal** | To-do list, calendar and flights, fare tracking, "text me that", messages to each other, the morning brief | A confirmed voice only |

Each agent's tier is one line in `registry.json` (`"access"`), so you decide
what counts as personal in your home.

**Be realistic about what this protects.** Voice ID on a hobbyist microphone
is a **deterrent against casual access, not a security boundary**. A
recording of your voice can fool it, and a poor far-field mic will
sometimes fail to recognize *you* (the project's own household turned voice
ID off for that reason until they upgrade the mic — see
[voice-id.md](voice-id.md)). The tiers keep the cost of mistakes low: a
misfire only matters for personal requests, and public ones always work.

Telegram doesn't need voice ID: identity comes from the Telegram account,
already limited by the allow-list.

## Going more local

Everything that goes to the cloud has a local alternative. The trade-off is
speed and quality on a Pi; a small mini-PC or a Pi 5 with an accelerator
narrows it.

**Two are built in as safe experiments** — a local routing classifier and
local speech-to-text (Moonshine). They run in shadow mode first and you only
switch them on when a report shows they're no slower and no less accurate:
see [going-local.md](going-local.md).

| Cloud piece today | Local alternative | Trade-off |
|---|---|---|
| Deepgram speech-to-text | [whisper.cpp](https://github.com/ggerganov/whisper.cpp) or faster-whisper | Slower on a Pi; tiny/base models are fast but less accurate |
| ElevenLabs text-to-speech | [Piper](https://github.com/rhasspy/piper) | Very fast and fully offline; voices are less natural |
| Anthropic routing and replies | A local model via [Ollama](https://ollama.com) | Needs more hardware; smaller models route less reliably |
| Gemini web answers | — | Inherently online; you can leave web questions out |
| Google Sheets / Calendar | A local SQLite store or CalDAV server | You lose the easy phone/desktop editing |

The router already decides where many common requests go with keyword
shortcuts instead of an AI call (shopping list, flights, timers, "what are my
priorities", explicit web searches), so a local routing model would only see
what's left.

## Keeping it safe

New flaws are found every week in the software under Jarvis: the system, its
kernel, Docker, the libraries. So look once a month, and when you read about a
flaw in something you use, from the repo's folder:

```bash
python3 deploy/security_check.py
```

It only reads, and never shows a key. It says what is out of date (`UPDATE`),
which settings to change (`FIX`), and what only you can judge (`LOOK`). Its
list of known flaws has a date, and ages with it.

| It says | What to do |
|---|---|
| There is an extra driver | Do this before you update the system: a driver that can't be rebuilt for the new kernel stops that update halfway. If its device is gone, remove it: `sudo dkms status` shows its version, then `sudo dkms remove <name>/<version> --all` |
| The system, its kernel, Docker or the system's certificates are old | `sudo apt update`, `sudo apt full-upgrade`, `sudo reboot`. A new kernel only works after a restart, which stops everything on the Pi for a moment. If it asks about a settings file, Enter keeps yours. Leave `apt autoremove` until Jarvis hears and speaks as before: it deletes the previous kernel, your way back |
| Jarvis's libraries or certificates are old | Install the versions it names, not the newest: [below](#jarviss-libraries) |
| Pi-hole is old | `cd ~/jarvis-home/pihole && ./pihole.sh update` |
| Another container is old | In its folder: `docker compose pull --ignore-buildable`, `docker compose build --pull --no-cache`, `docker compose up -d`. Does its `docker-compose.yml` use `profiles`? Then write `docker compose --profile <name>` each time, or those parts are skipped |
| Security updates don't install by themselves | [Below](#updates-that-install-by-themselves) |
| Memory limits are off | Add `cgroup_enable=memory cgroup_memory=1` at the end of the only line in `/boot/firmware/cmdline.txt` and restart. A container gets its limit when it's made, so make it again: `docker compose up -d --force-recreate` in its folder |
| SSH takes a password | [Below](#ssh-with-keys-only) |
| Files with keys are open to every program | `chmod 600` on each file, `chmod 700` on each folder |
| Port 111 (rpcbind) answers | It's a helper for network drives (NFS). If the Pi uses none: `sudo systemctl disable --now rpcbind.socket rpcbind.service` |
| Bluetooth is on | `sudo systemctl disable --now bluetooth`, unless a Bluetooth device is connected to the Pi |
| The GitHub key opens all your repos | On GitHub, make a fine-grained token for this repository only, with *Contents: Read-only*. Whoever gets into the Pi then can't change your other projects |

### The Google key

A key from the old way of signing in (on a computer, with a `credentials.json`)
also opens the rest of your Google Drive: to read, change and delete. Whoever
gets into the Pi gets that too. For a smaller one, on the Pi, from the repo's
folder:

```bash
python3 agents/andy_mann/get_token.py
```

It switches the old key off, so that copies of it open nothing, and has you sign
in again. That takes a few minutes, and Jarvis can't reach the lists and the
calendar meanwhile. Google switches off everything an app may do at once: the
link to your Nest thermostats can go too, and then the script says how to make
it again. What each app may do with your account, and the button to take it
away: [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

### Jarvis's libraries

There are two sets: `agents/venv` in the repo's folder for the agents, and
`~/jarvis-env` for the voice. Write down what is there, then install the
versions that the check names, not the newest: a new generation of a library
can leave out something that Jarvis needs. (`setuptools` 82 did. Voice ID only
works with an older one.)

```bash
agents/venv/bin/pip freeze > agents/venv/before.txt
agents/venv/bin/pip install certifi==2026.10.18        # each one it names, with the version after the arrow
bash deploy/pi_deploy.sh
```

If something stops working, go back with `agents/venv/bin/pip install -r
agents/venv/before.txt` and run `pi_deploy.sh` again.

For the voice, use `~/jarvis-env` instead, and `systemctl --user restart jarvis`
in place of `pi_deploy.sh`.

The line about certificates names, in brackets, the libraries that bring their
own list of whom to trust. Updating those libraries updates the list.

### Updates that install by themselves

The standard settings only cover Debian's packages. The kernel comes from
Raspberry Pi, so it has to be named:

```bash
sudo apt install -y unattended-upgrades
sudo tee /etc/apt/apt.conf.d/52jarvis-updates > /dev/null <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Origins-Pattern:: "origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation";
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:15";
EOF
sudo unattended-upgrade --dry-run -v
```

"Allowed origins are" should name Raspberry Pi Foundation. Updates then install
in the early morning. When one needs a restart, the Pi restarts at the next
4:15 am; timers and alarms are kept. Docker and what runs in it stay yours to
update.

### SSH with keys only

Put your computer's key on the Pi with `ssh-copy-id` (on Windows, add the line
in `id_ed25519.pub` to the Pi's `~/.ssh/authorized_keys`). Check in a new window
that `ssh` lets you in without asking for a password. Only then, with that
window still open:

```bash
echo "PasswordAuthentication no" | sudo tee /etc/ssh/sshd_config.d/10-keys-only.conf
sudo systemctl reload ssh
```

## A checklist for your own install

- [ ] `~/.jarvis_env` and every `.env` are `chmod 600` and not in git
- [ ] `JARVIS_SECRET` is long and random
- [ ] `ALLOWED_CHAT_IDS` is set for every bot
- [ ] No port forwarding to the Pi on your router; agents bind to `127.0.0.1`
      (with Pi-hole, never forward port 53 — that makes it a public DNS server)
- [ ] Decide which agents are `personal` in `registry.json`
- [ ] If others use the room, consider enabling voice ID (with a decent mic)
- [ ] Review the retention settings of each AI provider you use
- [ ] Updates install by themselves, the kernel's included, and
      `deploy/security_check.py` has nothing left to say ([Keeping it safe](#keeping-it-safe))
- [ ] The router is up to date too: it's the door in front of the Pi
