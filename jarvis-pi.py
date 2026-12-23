import os
from jarvis_core.config import TIMEZONE
import io
import time
import wave
import random
import threading
import traceback
import subprocess
from collections import deque
import requests
import pyaudio
import numpy as np
import timer_manager
import music_player
import led_controller as led
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
from openwakeword.model import Model
import pytz
from jarvis_core.router import route as router_route, warm_up as router_warm_up
from jarvis_core.voice import expects_reply
from jarvis_core.config import VOICE_ID_ENABLED, ACKS_ENABLED
from voice_id import identify as voice_id_identify
from voice_id import warmup as voice_id_warmup
if VOICE_ID_ENABLED:
    voice_id_warmup()  # loads the voice model (skipped entirely while voice ID is off)
from concurrent.futures import ThreadPoolExecutor
from jarvis_core.config import PLAYBACK_DEVICE, MIC_NAME, home_path, wakeword_model_path
from jarvis_core import household, service
_executor = ThreadPoolExecutor(max_workers=2)
# Local speech-to-text shadow runs here, one at a time, after Jarvis has answered
_shadow_executor = ThreadPoolExecutor(max_workers=1)
from jarvis_core import local_stt
from jarvis_core import memory

# Household memory (jarvis_core/memory.py) — each exchange is queued for the
# nightly learning, off the critical path. While voice ID is switched off for
# answering, it still runs in the background (after the reply) to make a best
# guess at who spoke, used only to file a learned fact under that person; an
# unsure guess files it under the household. MEMORY_VOICE_GUESS=off disables it.
MEMORY_VOICE_GUESS = (memory.ENABLED and not VOICE_ID_ENABLED
                      and os.environ.get("MEMORY_VOICE_GUESS", "on").strip().lower() not in ("0", "off", "false", "no"))
GUESS_MARGIN = 0.05   # best voice must beat the other one by this much
if MEMORY_VOICE_GUESS:
    threading.Thread(target=voice_id_warmup, daemon=True).start()
 
# ── Config ────────────────────────────────────────────────────────────────────
JARVIS_BRIEF_URL = f"{service.CENTRAL_URL}/get-brief-text"
ELEVENLABS_API_KEY  = os.environ["ELEVENLABS_API_KEY"]
ELEVENLABS_VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "onwK4e9ZLuTAKqWW03F9")
SPEAKER_ID       = household.DEFAULT_SPEAKER
JARVIS_SECRET    = os.environ["JARVIS_SECRET"]
 
BRIEF_AUDIO_PATH = home_path("brief_gio.mp3")
BRIEF_TEXT_PATH  = home_path("brief_gio_text.txt")      # as written, for "text me that"
BRIEF_SPOKEN_PATH = home_path("brief_gio_spoken.txt")   # the short version that is played

WAKEWORD_SAMPLES_DIR = home_path("wakeword_samples")
WAKEWORD_LOG_THRESHOLD = 0.3
WAKEWORD_BUFFER_SECONDS = 2.5
WAKEWORD_MAX_SAMPLES = 500   # oldest samples are deleted beyond this
WAKEWORD_THRESHOLD = 0.6
# After a reset the wake word model's ~2 s window is filled with placeholder
# audio (openwakeword fills it with random noise), so its scores are unreliable
# until it has heard ~2 s of real sound. Wakes in that time are logged and
# ignored. False wakes have been seen moments after Jarvis spoke.
# JARVIS_WAKE_SETTLE=0 turns it off.
WAKE_SETTLE_SECONDS = float(os.environ.get("JARVIS_WAKE_SETTLE", "2.1"))
VOICE_RESPONSES_DIR = home_path("voice_responses")
ERROR_AUDIO_PATH = os.path.join(VOICE_RESPONSES_DIR, "error.mp3")
 
SAMPLE_RATE  = 16000
CHANNELS     = 2
CHUNK        = 1024
FORMAT       = pyaudio.paInt16
PT           = pytz.timezone(TIMEZONE)
 
 
# Conversation history — last 6 exchanges (12 messages)
conversation_history = []
last_full_response = None
last_full_for = None   # who it was for, when known: "text me that" goes to them
_was_quiet = False  # LED quiet hours (10pm-7am): lights off, still listening
MAX_HISTORY = 12

# Answers to Jarvis's own questions ("Gio or Kenz?", "want to hear them?") are
# heard without the wake word: this long, and this many times in a row
FOLLOW_UP_SECONDS = 4
OPEN_QUESTION_SECONDS = 8    # "What should I tell Kenz?" takes a whole sentence to answer
MAX_FOLLOW_UPS = 4


# ── Helpers ───────────────────────────────────────────────────────────────────
 
def today_str() -> str:
    return datetime.now(PT).strftime("%Y-%m-%d")


def identify_speaker_voice(audio_bytes: bytes) -> dict:
    """Identify the speaker. Any failure returns status "error", which is
    treated as "please repeat" — never as a default speaker (fail closed).
    With voice ID off the speaker is unknown (status "disabled", speaker None):
    the router asks "Gio or Kenz?" when it matters (the to-do list)."""
    if not VOICE_ID_ENABLED:
        return {"status": "disabled", "speaker": None, "score": 0.0}
    try:
        return voice_id_identify(audio_bytes, SAMPLE_RATE)
    except Exception as e:
        print(f"[VoiceID] Error: {e}", flush=True)
        return {"status": "error", "speaker": None, "score": 0.0}
 
 
DEEPGRAM_API_KEY = os.environ["DEEPGRAM_API_KEY"]
from deepgram import DeepgramClient
_deepgram_client = DeepgramClient(DEEPGRAM_API_KEY)
from elevenlabs import ElevenLabs
_elevenlabs_client = ElevenLabs(api_key=ELEVENLABS_API_KEY)
 
 
def find_audio_device(name_fragment: str) -> int:
    p = pyaudio.PyAudio()
    try:
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if name_fragment.lower() in d["name"].lower() and d["maxInputChannels"] > 0:
                print(f"Found audio device: {d['name']} at index {i}", flush=True)
                return i
    finally:
        p.terminate()
    raise RuntimeError(f"Audio device '{name_fragment}' not found")


TTS_KWARGS = dict(model_id="eleven_flash_v2_5", output_format="mp3_44100_128")
APLAY_CMD = ["aplay", "-r", "48000", "-f", "S16_LE", "-c", "2", "-D", PLAYBACK_DEVICE]
ACK_FILES = [home_path("acks", f) for f in
             ("on_it.mp3", "one_moment.mp3", "let_me_check.mp3", "looking_into_that.mp3", "right_away.mp3")]


def synthesize(text: str) -> bytes:
    """Full MP3 for text (used where audio is stored or replayed: brief, timers)."""
    audio = _elevenlabs_client.text_to_speech.convert(
        voice_id=ELEVENLABS_VOICE_ID, text=text, **TTS_KWARGS
    )
    return b"".join(audio)


# One Jarvis sound at a time: a timer going off mid-reply waits for the reply
# to finish (on a raw hw: speaker it would fail; on the "jarvis" mixing device
# the two would talk over each other). Music keeps playing, turned down.
_speaker_lock = threading.Lock()


def _to_speaker(input_args, feed=None, cut=None):
    """Decode audio with ffmpeg (resampled to the speaker's 48kHz stereo) and
    pipe it straight into aplay. `feed` is an iterable of MP3 chunks written
    to ffmpeg's stdin as they arrive; without it ffmpeg reads input_args.
    `cut` is an Event that ends the sound early: an alarm has to stop at "Hey
    Jarvis", or it drowns out what comes next.
    Music is turned down while it plays (timers and the brief included)."""
    with music_player.ducked(), _speaker_lock:
        _to_speaker_locked(input_args, feed, cut)


def _to_speaker_locked(input_args, feed, cut):
    ffmpeg = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "quiet", *input_args,
         "-ar", "48000", "-ac", "2", "-f", "s16le", "pipe:1"],
        stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
    )
    aplay = subprocess.Popen(APLAY_CMD, stdin=ffmpeg.stdout)
    ffmpeg.stdout.close()
    try:
        if feed is not None:
            try:
                for chunk in feed:
                    if chunk:
                        ffmpeg.stdin.write(chunk)
            except BrokenPipeError:
                pass
            finally:
                ffmpeg.stdin.close()
    finally:
        while cut is not None and aplay.poll() is None:
            if cut.wait(0.05):
                aplay.terminate()
                break
        aplay.wait()
        ffmpeg.wait()


def play_audio_bytes(audio_bytes: bytes, cut=None):
    """Play MP3 bytes. Single decode, no temp file (it used to decode twice)."""
    _to_speaker(["-f", "mp3", "-i", "pipe:0"], feed=[audio_bytes], cut=cut)


def play_file(path: str):
    _to_speaker(["-i", path])


def play_timer_tone(cut=None):
    """Six beeps made on the Pi: an alarm's ring, and for a timer that can't be
    announced (no internet, or ElevenLabs is down)."""
    _to_speaker(["-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*880*t)*lt(mod(t,0.5),0.3)':d=3"], cut=cut)


def speak(text: str):
    """Synthesize and play, streaming: playback starts on the first audio
    chunk from ElevenLabs instead of after the whole clip is generated."""
    tts = _elevenlabs_client.text_to_speech
    # .stream() is ElevenLabs' progressive endpoint; older SDKs only have .convert()
    synth = tts.stream if hasattr(tts, "stream") else tts.convert
    _to_speaker(["-f", "mp3", "-i", "pipe:0"],
                feed=synth(voice_id=ELEVENLABS_VOICE_ID, text=text, **TTS_KWARGS))


def play_ack():
    """The "on it" clip while routing runs. Off unless JARVIS_ACKS=on."""
    if not ACKS_ENABLED:
        return
    ack_file = random.choice(ACK_FILES)
    if os.path.exists(ack_file):
        play_file(ack_file)

def _save_wakeword_sample(score: float, frames: list):
    """Save one near-miss/wake sample (mono WAV) for wake word tuning.
    Called once per event with the audio at the event's peak score (it used
    to save on every chunk above the threshold — dozens of files per
    "Hey Jarvis"). Keeps at most WAKEWORD_MAX_SAMPLES files."""
    if not frames:
        return
    os.makedirs(WAKEWORD_SAMPLES_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    score_str = f"{score:.2f}".replace(".", "")
    filename = f"wakeword_{timestamp}_score{score_str}.wav"
    try:
        with wave.open(os.path.join(WAKEWORD_SAMPLES_DIR, filename), "wb") as wf:
            wf.setnchannels(1)  # mono — buffer is already downmixed
            wf.setsampwidth(2)  # 16-bit
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(np.concatenate(frames).astype(np.int16).tobytes())
        print(f"[WW Sample] Saved {filename} (score={score:.2f})", flush=True)
        samples = sorted(
            (os.path.join(WAKEWORD_SAMPLES_DIR, f) for f in os.listdir(WAKEWORD_SAMPLES_DIR)
             if f.startswith("wakeword_")),
            key=os.path.getmtime,
        )
        for old in samples[:-WAKEWORD_MAX_SAMPLES]:
            os.remove(old)
    except Exception as e:
        print(f"[WW Sample] Save error: {e}", flush=True)


def record_command(p, device, max_seconds=6) -> bytes:
    """Record with VAD — stops early when silence detected after speech.
    Returns raw interleaved PCM; prepare_audio() turns it into WAVs."""
    print("Recording command...", flush=True)

    SILENCE_THRESHOLD = 300
    SILENCE_DURATION  = 0.8   # seconds of silence that end the command (was 1.0)
    MIN_SPEECH_DURATION = 0.5

    frames = []
    silence_chunks = 0
    speech_chunks = 0
    silence_limit = int(SAMPLE_RATE / CHUNK * SILENCE_DURATION)
    min_speech_chunks = int(SAMPLE_RATE / CHUNK * MIN_SPEECH_DURATION)
    max_chunks = int(SAMPLE_RATE / CHUNK * max_seconds)
    heard_speech = False

    stream = _open_stream(p, device)
    try:
        for _ in range(max_chunks):
            # A short hiccup (buffer overflow) loses a few milliseconds of
            # sound; it must not fail the whole request
            data = stream.read(CHUNK, exception_on_overflow=False)
            frames.append(data)
            rms = np.sqrt(np.mean(_to_mono(data).astype(np.float32) ** 2))

            if rms > SILENCE_THRESHOLD:
                speech_chunks += 1
                silence_chunks = 0
                if speech_chunks >= min_speech_chunks:
                    heard_speech = True
            else:
                if heard_speech:
                    silence_chunks += 1
                    if silence_chunks >= silence_limit:
                        print(f"[VAD] Speech ended after {len(frames)*CHUNK/SAMPLE_RATE:.1f}s", flush=True)
                        break
    finally:
        stream.close()      # left open, the mic stays busy for the next listener
    return b"".join(frames)


def _wav(samples: np.ndarray, channels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


def prepare_audio(raw: bytes):
    """Raw mic PCM → (WAV for Deepgram, WAV for voice ID), both with the 3x
    software gain the far-field mic needs.

    Voice ID gets the boosted stereo WAV exactly as before — the saved voice
    profiles and thresholds are tuned to it, so don't change it without
    re-enrolling. Deepgram gets the same boosted audio averaged to mono
    (half the upload, same content)."""
    GAIN = 3
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.int32)
    boosted = np.clip(pcm * GAIN, -32768, 32767)
    stt = boosted.reshape(-1, 2).mean(axis=1) if CHANNELS == 2 else boosted
    return _wav(stt, 1), _wav(boosted, CHANNELS)
 

def transcribe(audio_bytes: bytes) -> str:
    deepgram = _deepgram_client
    payload = {"buffer": audio_bytes, "mimetype": "audio/wav"}
    options = {
        "model": "nova-3",
        "language": "en",
        "smart_format": True,
        # Plain words only: nova-3 has no weights, "HVAC:5" would be taken
        # literally (that notation belongs to the older models' "keywords")
        "keyterm": [
            # Music
            "radio", "music", "louder", "quieter",
            # Commands
            "add", "remove", "delete", "mark", "complete",
            "create", "cancel", "update", "check", "refresh",
            # Jarvis + agents
            "Jarvis", "Andy", "Drew", "Shawn", "Will",
            # Will Due — tasks
            "task", "tasks", "to-do", "todo", "priority",
            "priorities", "overdue", "pending",
            # Shawn Ping — shopping
            "shopping", "groceries", "milk", "eggs", "bread",
            "butter", "juice", "fruit", "vegetables", "chicken",
            "pasta", "coffee", "wine", "cheese", "yogurt",
            # Andy Mann — home maintenance
            "maintenance", "HVAC", "filter", "plumber",
            "contractor", "warranty", "appliance", "roof",
            "gutters", "furnace", "heater", "electrical",
            "inspection", "seasonal", "repair",
            # Drew Parture — flights
            "flight", "flights", "Southwest", "departure",
            "arrival", "boarding", "airport", "LAX", "SFO",
            "JFK", "confirmation", "airline", "travel",
            # Miles Ahead — price tracking
            "price", "fare", "savings", "miles", "rebooked",
            # Messaging / reminders
            "text", "message", "remind",
            # Time and appointments
            "today", "tomorrow", "morning", "afternoon",
            "evening", "appointment", "barber", "dentist", "meeting",
            "brief", "summary",
            # People in household.json (names + extra keyterms)
            *household.keyterms(),
        ]
    }
    response = deepgram.listen.rest.v("1").transcribe_file(payload, options)
    try:
        # Try object access first (SDK v3)
        transcript = response.results.channels[0].alternatives[0].transcript
    except (AttributeError, TypeError):
        # Fall back to dict access
        transcript = response["results"]["channels"][0]["alternatives"][0]["transcript"]
    print(f"[Deepgram] Raw transcript: {transcript}", flush=True)
    return transcript.strip() 
 
# ── Morning brief ─────────────────────────────────────────────────────────────
 
def brief_ready_today() -> bool:
    """True if today's brief audio has already been fetched and generated."""
    if not os.path.exists(BRIEF_AUDIO_PATH):
        return False
    modified = datetime.fromtimestamp(os.path.getmtime(BRIEF_AUDIO_PATH), PT).date()
    return modified == datetime.now(PT).date()


def fetch_and_store_brief():
    """Fetch Gio's brief from the central Jarvis service and generate audio.

    Scheduled several times between 7:05 and 7:45 because the central service
    only starts generating the brief at 7:00 and it takes a while. Each run is
    a no-op once today's brief is stored, and a brief dated any other day is
    rejected so yesterday's brief is never replayed as today's.
    """
    if brief_ready_today():
        return
    print("Fetching morning brief...", flush=True)
    try:
        resp = requests.post(
            JARVIS_BRIEF_URL,
            json={"speaker": SPEAKER_ID},
            headers={"X-Jarvis-Secret": JARVIS_SECRET},
            timeout=60
        )
        resp.raise_for_status()
        data = resp.json()
        brief_text = data.get("brief_text", "")
        brief_audio_text = data.get("brief_audio_text", brief_text)
 
        if not brief_text:
            print("No brief text returned yet — will retry.", flush=True)
            return
        if data.get("date") != today_str():
            print(f"Brief is dated {data.get('date')}, not today — will retry.", flush=True)
            return
 
        for path, text in ((BRIEF_TEXT_PATH, brief_text), (BRIEF_SPOKEN_PATH, brief_audio_text)):
            with open(path, "w") as f:
                f.write(text)
 
        # Generate and save audio
        print("Generating brief audio...", flush=True)
        audio_bytes = synthesize(brief_audio_text)
        with open(BRIEF_AUDIO_PATH, "wb") as f:
            f.write(audio_bytes)
        print("Morning brief ready.", flush=True)
 
    except Exception as e:
        print(f"Brief fetch error: {e}", flush=True)
 
 
BRIEF_TRIGGERS = [
    "morning brief", "daily brief", "today's brief", "today's summary",
    "morning summary", "daily summary", "good morning", "goodmorning",
    "what's my brief", "whats my brief", "give me my brief",
    "morning update", "daily update", "today's update"
]

def is_brief_request(text: str) -> bool:
    t = text.lower()
    return any(trigger in t for trigger in BRIEF_TRIGGERS)

def play_brief_if_available() -> bool:
    """Play today's audio brief. Returns True if played."""
    if not brief_ready_today():
        return False
    try:
        play_file(BRIEF_AUDIO_PATH)
        return True
    except Exception as e:
        print(f"Brief playback error: {e}", flush=True)
        return False


def _remember_brief(transcript):
    """The brief was the last answer: "tell me more" and "text me that" are
    about its written version."""
    global last_full_response, last_full_for
    try:
        with open(BRIEF_TEXT_PATH) as f:
            last_full_response = f.read()
        with open(BRIEF_SPOKEN_PATH) as f:
            _remember(transcript, f.read())
        last_full_for = SPEAKER_ID
    except OSError as e:
        print(f"[Brief] Text not found: {e}", flush=True)


# ── Main loop ─────────────────────────────────────────────────────────────────

def _open_stream(p, device):
    return p.open(format=FORMAT, channels=CHANNELS, rate=SAMPLE_RATE,
                  input=True, input_device_index=device,
                  frames_per_buffer=CHUNK)


def _to_mono(data: bytes) -> np.ndarray:
    audio = np.frombuffer(data, dtype=np.int16)
    return audio[::2] if CHANNELS == 2 else audio


def _resume_listening(p, device, oww_model):
    """Reopen the mic and get the wake word model ready for the next command.

    reset() clears the model's buffers (which still hold the last "Hey
    Jarvis"), but refills them with placeholder audio, so the main loop
    doesn't trust a wake word until the model has heard real sound for
    WAKE_SETTLE_SECONDS — it still listens meanwhile, and logs what it
    ignores. Falls back to a 2s flush on openwakeword versions without
    reset()."""
    stream = _open_stream(p, device)
    if hasattr(oww_model, "reset"):
        oww_model.reset()
        flush_seconds = 0
    else:
        flush_seconds = 2
    for _ in range(int(SAMPLE_RATE / CHUNK * flush_seconds)):
        oww_model.predict(_to_mono(stream.read(CHUNK, exception_on_overflow=False)))
    led.listening()
    print("Listening... say 'Hey Jarvis'", flush=True)
    return stream


def _remember(transcript, response_text):
    global conversation_history
    conversation_history.append({"role": "user", "content": transcript})
    conversation_history.append({"role": "assistant", "content": response_text})
    conversation_history = conversation_history[-MAX_HISTORY:]


def _timed(fn, *args):
    t = time.time()
    return fn(*args), time.time() - t


def _transcribe_local_first(stt_wav):
    """LOCAL_STT=on: Moonshine on the Pi, Deepgram if it fails or hears nothing."""
    try:
        text = local_stt.transcribe(stt_wav)
        if text:
            print(f"[LocalSTT] Transcript: {text}", flush=True)
            return text
    except Exception as e:
        print(f"[LocalSTT] Failed, using Deepgram: {e}", flush=True)
    return transcribe(stt_wav)


def _stt_shadow(stt_wav, deepgram_text, deepgram_seconds):
    """LOCAL_STT=shadow: transcribe the same recording locally and log both."""
    from jarvis_core.router import offline_decision
    try:
        local_text, local_seconds = _timed(local_stt.transcribe, stt_wav)
        error = ""
    except Exception as e:
        local_text, local_seconds, error = "", 0.0, str(e)
    local_stt.log_shadow(
        deepgram_text, local_text, deepgram_seconds, local_seconds,
        offline_decision(deepgram_text) if deepgram_text else "",
        offline_decision(local_text) if local_text else "",
        error,
    )


def _handle_command(p, audio_device, t0):
    """Record → transcribe → route → speak, for one wake-word activation.
    Afterwards (whatever path the request took) runs the local speech-to-text
    shadow comparison if LOCAL_STT=shadow."""
    shadow = {}
    try:
        _handle_command_inner(p, audio_device, t0, shadow)
    finally:
        if shadow and local_stt.MODE == "shadow":
            _shadow_executor.submit(_stt_shadow, *shadow["stt"])


def _hear(p, audio_device, **recording):
    """Record one utterance, then transcribe it and identify the voice in
    parallel. Returns (transcript, voice result, audio for voice ID, and what
    the speech-to-text shadow comparison needs)."""
    t0 = time.time()
    stt_wav, id_wav = prepare_audio(record_command(p, audio_device, **recording))
    print(f"[TIMER] Record: {time.time()-t0:.2f}s", flush=True)

    t1 = time.time()
    on_the_pi = local_stt.MODE == "on" and local_stt.available()
    future_transcript = _executor.submit(_timed, _transcribe_local_first if on_the_pi else transcribe, stt_wav)
    future_voice = _executor.submit(identify_speaker_voice, id_wav)
    transcript, seconds = future_transcript.result()
    voice_result = future_voice.result()
    print(f"[TIMER] Transcribe+VoiceID parallel: {time.time()-t1:.2f}s", flush=True)
    print(f"[VoiceID] {voice_result}", flush=True)
    return transcript, voice_result, id_wav, (stt_wav, transcript, seconds)


def _send_text(text, speaker):
    """Send a reply to someone's Telegram, through the central service. Silent
    when it worked (their phone buzzes); says so when it didn't."""
    if not service.text_person(speaker, text):
        speak("Sorry, I couldn't send that to Telegram.")


def _answer(transcript, speaker, status, id_wav, voice_result):
    """Route one request, then speak the reply or send it as a text. Returns
    (spoken reply or "", who it's for: `speaker`, or who the router was told)."""
    global last_full_response, last_full_for

    # Start routing right away and play the ack while it runs (the ack used
    # to finish before routing even began). The ack is off by default
    # (JARVIS_ACKS); routing still starts here either way.
    t2 = time.time()
    future_result = _executor.submit(
        router_route,
        text=transcript,
        speaker=speaker,
        history=list(conversation_history),
        last_full=last_full_response,
        voice_mode=True,
        voice_status=status,
    )
    play_ack()
    result = future_result.result()
    print(f"[TIMER] Router (overlapping ack): {time.time()-t2:.2f}s", flush=True)

    # Blocked by its sensitivity tier: play the offline clip, remember nothing
    if result.get("gate"):
        _play_gate(result["gate"], result.get("response_text", ""))
        return "", speaker

    # Overheard speech, not meant for Jarvis: say nothing, remember nothing,
    # and no follow-up window
    if result.get("ignored"):
        print(f"[Ignored] Not directed at Jarvis: {transcript!r}", flush=True)
        return "", speaker

    response_text = result.get("response_text", "")
    print(f"[Jarvis response]: {response_text[:150]}", flush=True)
    speaker = result.get("speaker") or speaker
    text_to = speaker or last_full_for or SPEAKER_ID
    last_full_response = result.get("full_response", response_text)
    last_full_for = speaker
    if not response_text:
        return "", speaker

    _remember(transcript, response_text)
    if result.get("force_text"):
        last_full_for = text_to
        _send_text(response_text, text_to)
    else:
        t3 = time.time()
        speak(response_text)
        print(f"[TIMER] Speak (streamed TTS + playback): {time.time()-t3:.2f}s", flush=True)
    _shadow_executor.submit(_record_for_memory, transcript, response_text, id_wav, voice_result)
    return "" if result.get("force_text") else response_text, speaker


def _handle_command_inner(p, audio_device, t0, shadow):
    transcript, voice_result, id_wav, shadow["stt"] = _hear(p, audio_device)
    if not transcript:
        return

    # Who's speaking. Unrecognized or unknown voices aren't turned away here:
    # the router decides per request what they may do (sensitivity tiers —
    # timers and web questions are public, personal lists are not).
    status = voice_result["status"]
    if status == "confirmed":
        identified_speaker = voice_result.get("speaker") or SPEAKER_ID
        led.identified(identified_speaker)
    elif status == "no_profiles":          # voice ID on but nobody enrolled yet
        identified_speaker = SPEAKER_ID
        led.identified(identified_speaker)
    else:                                  # disabled / uncertain / unauthorized / error
        identified_speaker = None          # the router resolves who it's for
        if status == "disabled":
            led.identified(SPEAKER_ID)
        else:
            led.public_query()

    # The morning brief is personal
    if is_brief_request(transcript):
        if status in ("confirmed", "no_profiles", "disabled"):
            if play_brief_if_available():
                timer_manager.stop_ringing()      # whoever asks for their brief is up
                _remember_brief(transcript)
                return
        else:
            _play_gate("repeat" if status in ("uncertain", "error") else "unauthorized")
            return

    reply, speaker = _answer(transcript, identified_speaker, status, id_wav, voice_result)
    print(f"[TIMER] Total: {time.time()-t0:.2f}s", flush=True)

    # Follow-up window only when Jarvis asked something it needs answered
    # (not after statements or "anything else?" — it would pick up the room)
    for _ in range(MAX_FOLLOW_UPS):
        if not expects_reply(reply):
            return
        seconds = OPEN_QUESTION_SECONDS if reply.startswith("What ") else FOLLOW_UP_SECONDS
        print(f"[Follow-up] Response ended with a question, opening {seconds}s window...", flush=True)
        transcript, voice_result, id_wav, _stt = _hear(p, audio_device, max_seconds=seconds)
        # Same person must answer the follow-up. Short replies ("yes")
        # score lower, so "uncertain" for the same speaker is accepted.
        same_speaker = (
            voice_result["status"] in ("no_profiles", "disabled")
            or (voice_result["status"] in ("confirmed", "uncertain")
                and voice_result.get("speaker") == identified_speaker)
        )
        if not same_speaker:
            print("[Follow-up] Different or unrecognized voice — ignoring.", flush=True)
            return
        if len((transcript or "").strip()) <= 2:
            return
        reply, speaker = _answer(transcript, speaker, status, id_wav, voice_result)


def _guess_speaker(id_wav):
    """Background best guess at who spoke (for filing memories), or None."""
    try:
        r = voice_id_identify(id_wav, SAMPLE_RATE)
    except Exception as e:
        print(f"[Memory] Voice guess error: {e}", flush=True)
        return None
    scores = sorted((r.get("scores") or {}).values(), reverse=True)
    clear_winner = len(scores) < 2 or scores[0] - scores[1] >= GUESS_MARGIN
    guess = r.get("speaker") if r.get("status") == "confirmed" and clear_winner else None
    print(f"[Memory] Voice guess: {guess or 'unsure'} ({r.get('status')}, {r.get('score', 0):.2f})", flush=True)
    return guess


def _record_for_memory(transcript, reply, id_wav, voice_result):
    """Queue the exchange for tonight's learning (runs after the reply)."""
    if not memory.ENABLED:
        return
    speaker = voice_result.get("speaker") if voice_result.get("status") == "confirmed" else None
    if speaker is None and MEMORY_VOICE_GUESS and not memory.is_command(transcript):
        speaker = _guess_speaker(id_wav)
    memory.record_exchange(transcript, reply, "voice", speaker)


def _play_gate(gate, text=""):
    """A request blocked by voice ID: "unauthorized" (not a household voice) or
    "repeat" (couldn't tell who it was). Plays the pre-recorded clip
    (generate_voice_responses.py), or speaks the text if it's missing."""
    if gate == "unauthorized":
        led.unauthorized()
        clip, fallback = "unauthorized.mp3", "I'm only able to help the people who live here with that."
    else:
        led.uncertain()
        clip, fallback = "repeat.mp3", "I didn't quite catch who's speaking. Could you try again?"
    path = os.path.join(VOICE_RESPONSES_DIR, clip)
    try:
        if os.path.exists(path):
            play_file(path)
        else:
            speak(text or fallback)
    except Exception as e:
        print(f"[Gate] Could not play {clip}: {e}", flush=True)


def _apologize():
    """Tell the user something failed. Prefers a pre-recorded clip, since the
    failure may be ElevenLabs itself."""
    led.error()
    try:
        if os.path.exists(ERROR_AUDIO_PATH):
            play_file(ERROR_AUDIO_PATH)
        else:
            speak("Sorry, something went wrong. Please try again.")
    except Exception as e:
        print(f"[Error] Could not play apology: {e}", flush=True)


def _reopen_audio(p, oww_model, old_stream=None):
    """Recover the mic after an audio error (USB hiccup, unplugged): shut audio
    down completely, find the device again (its index can change) and reopen.
    PortAudio lists the devices once, when it starts, so it only sees a
    re-plugged microphone after a full restart. Retries until it works rather
    than letting the service die. Returns (PyAudio, stream, device)."""
    for close in (old_stream.close if old_stream is not None else None, p.terminate):
        try:
            if close:
                close()
        except Exception:
            pass
    while True:
        p = None
        try:
            device = find_audio_device(MIC_NAME)
            p = pyaudio.PyAudio()
            stream = _open_stream(p, device)
            if hasattr(oww_model, "reset"):
                oww_model.reset()
            print("[Audio] Microphone reopened.", flush=True)
            return p, stream, device
        except Exception as e:
            if p is not None:
                p.terminate()
            print(f"[Audio] Reopen failed ({e}) — retrying in 5s", flush=True)
            time.sleep(5)


def main():
    global _was_quiet

    print("Finding audio device...", flush=True)
    try:
        audio_device = find_audio_device(MIC_NAME)
    except RuntimeError as e:
        print(f"Audio device error: {e}", flush=True)
        return
    timer_manager.init(
        play_fn=play_audio_bytes,
        synthesize_fn=synthesize,
        fallback_fn=play_timer_tone,
    )
    music_player.init()
    threading.Thread(target=router_warm_up, daemon=True).start()

    if local_stt.MODE in ("shadow", "on"):
        # load the local speech model in the background so timings stay fair
        threading.Thread(target=local_stt.warmup, daemon=True).start()

    print("Loading wake word model...", flush=True)
    oww_model = Model(wakeword_model_paths=[wakeword_model_path()])

    # Schedule jobs
    scheduler = BackgroundScheduler(timezone=PT)
    scheduler.add_job(fetch_and_store_brief, "cron", hour=7, minute="5,15,25,35,45")
    scheduler.start()

    p = pyaudio.PyAudio()
    stream = _open_stream(p, audio_device)
    # The last few seconds heard, saved when something sounds like the wake word
    recent_audio = deque(maxlen=int(SAMPLE_RATE / CHUNK * WAKEWORD_BUFFER_SECONDS))

    print("Jarvis is listening... say 'Hey Jarvis'", flush=True)
    led.listening()

    ww_peak = None  # (score, frames) at the highest score of the current wake event
    settle_chunks = int(SAMPLE_RATE / CHUNK * WAKE_SETTLE_SECONDS)
    settling = settle_chunks  # chunks left before a wake word is trusted (model just reset)

    try:
        while True:
            try:
                audio_mono = _to_mono(stream.read(CHUNK, exception_on_overflow=False))
            except OSError as e:
                print(f"[Audio] Read error: {e}", flush=True)
                p, stream, audio_device = _reopen_audio(p, oww_model, stream)
                settling = settle_chunks
                continue

            # LED quiet hours: lights go dark at 10pm and come back at 7am.
            # Jarvis keeps listening and answering around the clock.
            quiet = led.is_quiet_hours()
            if quiet != _was_quiet:
                _was_quiet = quiet
                if quiet:
                    led.off()
                else:
                    led.listening()

            recent_audio.append(audio_mono.copy())
            prediction = oww_model.predict(audio_mono)
            score = list(prediction.values())[0]
            just_reset = settling > 0
            settling = max(0, settling - 1)

            # Keep one sample per wake event: the audio at its peak score,
            # saved once the score drops back (or the wake word fires)
            if score > WAKEWORD_LOG_THRESHOLD:
                print(f"[WW] {score:.2f}", flush=True)
                if ww_peak is None or score > ww_peak[0]:
                    ww_peak = (score, list(recent_audio))
            elif ww_peak is not None:
                _save_wakeword_sample(*ww_peak)
                ww_peak = None

            if score > WAKEWORD_THRESHOLD and just_reset:
                # its sample is still saved once the score drops back
                print(f"[WW] {score:.2f} ignored — wake word model still settling after a reset", flush=True)
            elif score > WAKEWORD_THRESHOLD:
                print(f"Wake word detected ({score:.2f})", flush=True)
                timer_manager.hush()
                led.wake_word()
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                stream.close()

                # One failed request (network blip, API error) must not take
                # Jarvis down: apologize and go back to listening.
                # Music stays turned down, and an alarm silent, until the
                # whole exchange is over.
                music_player.duck()
                try:
                    _handle_command(p, audio_device, time.time())
                except Exception as e:
                    print(f"[Error] Command failed: {e}", flush=True)
                    print(traceback.format_exc(), flush=True)
                    timer_manager.stop_ringing()    # without internet nobody could tell it to
                    _apologize()
                finally:
                    music_player.unduck()
                    timer_manager.unhush()
                # Saved only now: writing it before recording would clip the
                # first words of the request
                if ww_peak is not None:
                    _save_wakeword_sample(*ww_peak)
                    ww_peak = None
                try:
                    stream = _resume_listening(p, audio_device, oww_model)
                except Exception as e:
                    print(f"[Audio] Resume failed: {e}", flush=True)
                    p, stream, audio_device = _reopen_audio(p, oww_model)
                    led.listening()
                settling = settle_chunks
    except KeyboardInterrupt:
        print("Stopping...", flush=True)
        led.off()
    finally:
        scheduler.shutdown()
        try:
            stream.stop_stream()
            stream.close()
        except Exception:
            pass
        p.terminate()


if __name__ == "__main__":
    main()
