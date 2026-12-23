"""Voice loop (jarvis-pi.py): recovery from failures, wake word samples,
routing overlapping the ack, and the audio sent to voice ID."""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from unittest import mock

from helpers import REPO, have, install_stubs, load_file

HAVE_NUMPY = have("numpy")


def _install_voice_stubs():
    install_stubs()
    if not HAVE_NUMPY and "numpy" not in sys.modules:
        class Arr(list):
            def __getitem__(self, k):
                r = list.__getitem__(self, k)
                return Arr(r) if isinstance(k, slice) else r

            def copy(self):
                return Arr(self)

            def astype(self, t):
                return self

            def tobytes(self):
                return b"\x00" * (2 * len(self))
        sys.modules["numpy"] = types.SimpleNamespace(
            int16="int16", int32="int32", float32="float32", ndarray=Arr,
            frombuffer=lambda b, dtype=None: Arr([0] * (len(b) // 2)),
            concatenate=lambda xs: Arr([v for x in xs for v in x]))
    for name, attrs in {
        "pyaudio": {"paInt16": 8, "PyAudio": type("PyAudio", (), {"terminate": lambda self: None})},
        "deepgram": {"DeepgramClient": lambda *a, **k: None},
        "elevenlabs": {"ElevenLabs": lambda **k: types.SimpleNamespace(text_to_speech=None)},
    }.items():
        if not have(name):
            sys.modules[name] = types.SimpleNamespace(**attrs)
    if not have("openwakeword"):
        sys.modules["openwakeword"] = types.ModuleType("openwakeword")
        sys.modules["openwakeword.model"] = types.SimpleNamespace(Model=object)
    for key in ("ELEVENLABS_API_KEY", "JARVIS_SECRET", "DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY"):
        os.environ.setdefault(key, "test")


_jp = None


def voice_loop():
    global _jp
    if _jp is None:
        _install_voice_stubs()
        from router_under_test import get_router
        get_router()  # the voice loop imports the router; load it the test way
        _jp = load_file(os.path.join(REPO, "jarvis-pi.py"), "jarvis_pi_under_test")
    return _jp


class MainLoopRecovery(unittest.TestCase):
    def test_failed_request_mic_error_and_samples(self):
        jp = voice_loop()
        saved = {k: getattr(jp, k) for k in ("Model", "wakeword_model_path", "find_audio_device", "_open_stream", "_handle_command",
                                             "_apologize", "_reopen_audio", "SAMPLE_RATE", "CHUNK",
                                             "WAKEWORD_SAMPLES_DIR", "WAKEWORD_MAX_SAMPLES", "timer_manager",
                                             "music_player")}
        samples_dir = tempfile.mkdtemp()
        events = []
        # per-chunk wake scores: near-miss event, failed command, mic error, good command, 2 near-misses
        # (a wake is only trusted 2 chunks = "2 s" after a reset: WAKE_SETTLE_SECONDS)
        scores = [0.1, 0.35, 0.5, 0.4, 0.1, 0.7, 0.1, "OSERR", 0.1, 0.1, 0.8, 0.1, 0.4, 0.1, 0.45, 0.1, "STOP"]

        class Stream:
            def read(self, n, exception_on_overflow=True):
                if scores and scores[0] == "OSERR":
                    scores.pop(0)
                    raise OSError("device gone")
                if scores and scores[0] == "STOP":
                    raise KeyboardInterrupt
                return b"\x00" * 4096

            def stop_stream(self):
                pass

            def close(self):
                pass

        class WakeModel:
            def __init__(self, **k):
                pass

            def predict(self, audio):
                return {"hey_jarvis": scores.pop(0) if scores and isinstance(scores[0], float) else 0.0}

            def reset(self):
                pass

        calls = {"n": 0}

        music, alarm = [], []

        def handle(p, device, t0):
            calls["n"] += 1
            events.append(f"command {calls['n']}")
            music.append("command")
            if calls["n"] == 1:
                raise ConnectionError("Deepgram unreachable")

        real_reopen = jp._reopen_audio
        try:
            jp.Model = WakeModel
            jp.wakeword_model_path = lambda: "hey_jarvis.onnx"
            jp.find_audio_device = lambda name: 3
            jp._open_stream = lambda p, d: Stream()
            jp._handle_command = handle
            jp._apologize = lambda: events.append("apologized")
            jp._reopen_audio = lambda *a: (events.append("mic reopened"), real_reopen(*a))[1]
            jp.SAMPLE_RATE = jp.CHUNK = 1024           # 1 chunk = "1 second": short warm-ups
            jp.WAKEWORD_SAMPLES_DIR, jp.WAKEWORD_MAX_SAMPLES = samples_dir, 3
            jp.timer_manager = types.SimpleNamespace(
                init=lambda **k: self.assertIs(k["fallback_fn"], jp.play_timer_tone),
                hush=lambda: alarm.append("hush"), unhush=lambda: alarm.append("unhush"),
                stop_ringing=lambda: alarm.append("stop"))
            jp.music_player = types.SimpleNamespace(init=lambda: music.append("init"),
                                                    duck=lambda: music.append("duck"),
                                                    unduck=lambda: music.append("unduck"))
            jp.main()
        finally:
            for k, v in saved.items():
                setattr(jp, k, v)
        self.assertEqual(events, ["command 1", "apologized", "mic reopened", "command 2"])
        # music down from the wake word to the end of the exchange, even when it failed
        self.assertEqual(music, ["init", "duck", "command", "unduck", "duck", "command", "unduck"])
        # so does an alarm; it rings on afterwards, unless "stop" couldn't be heard
        self.assertEqual(alarm, ["hush", "stop", "unhush", "hush", "unhush"])
        kept = os.listdir(samples_dir)
        self.assertEqual(len(kept), 3, "one sample per event, capped")
        shutil.rmtree(samples_dir)


class WakeWordSettling(unittest.TestCase):
    """After Jarvis speaks the wake word model is reset, and for ~2 s its window
    still holds placeholder audio: a wake then is logged and ignored.
    False wakes have been seen moments after a reply."""

    def test_wake_right_after_a_reply_is_ignored(self):
        jp = voice_loop()
        keys = ("Model", "wakeword_model_path", "find_audio_device", "_open_stream", "_handle_command",
                "SAMPLE_RATE", "CHUNK", "WAKE_SETTLE_SECONDS", "WAKEWORD_SAMPLES_DIR", "timer_manager",
                "music_player", "_save_wakeword_sample")
        saved = {k: getattr(jp, k) for k in keys}
        # 1 chunk = "1 s". Startup settles 2 chunks, then: a real wake → reply →
        # a false wake one chunk later (ignored) → a real wake once settled
        scores = [0.1, 0.1, 0.9, 0.1, 0.95, 0.1, 0.1, 0.85, "STOP"]
        commands, samples = [], []

        class Stream:
            def read(self, n, exception_on_overflow=True):
                if scores and scores[0] == "STOP":
                    raise KeyboardInterrupt
                return b"\x00" * 4096

            def stop_stream(self):
                pass

            def close(self):
                pass

        class WakeModel:
            def __init__(self, **k):
                pass

            def predict(self, audio):
                return {"hey_jarvis": scores.pop(0)}

            def reset(self):
                pass
        try:
            jp.Model, jp.wakeword_model_path = WakeModel, lambda: "hey_jarvis.onnx"
            jp.find_audio_device = lambda name: 3
            jp._open_stream = lambda p, d: Stream()
            jp._handle_command = lambda p, device, t0: commands.append(len(scores))
            jp.SAMPLE_RATE = jp.CHUNK = 1024
            jp.WAKE_SETTLE_SECONDS = 2.1
            jp.WAKEWORD_SAMPLES_DIR = tempfile.mkdtemp()
            jp._save_wakeword_sample = lambda score, frames: samples.append(score)
            jp.timer_manager = types.SimpleNamespace(init=lambda **k: None, hush=lambda: None, unhush=lambda: None)
            jp.music_player = types.SimpleNamespace(init=lambda: None, duck=lambda: None, unduck=lambda: None)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                jp.main()
        finally:
            for k, v in saved.items():
                setattr(jp, k, v)
        self.assertEqual(len(commands), 2, "the 0.95 one chunk after the reply was not a command")
        self.assertIn("[WW] 0.95 ignored", out.getvalue())
        self.assertIn(0.95, samples, "the ignored wake's audio is still saved, to check it later")


class AlarmRinging(unittest.TestCase):
    """The real voice loop, router and timers: only the sounds and the mic are fake."""

    def test_hey_jarvis_quiets_it_and_stop_ends_it(self):
        jp = voice_loop()
        log, wakes, said = [], [0.9, 0.9, 0.9], ["", "what's playing", "Okay, stop."]

        def ring(cut=None):
            log.append("ring")
            time.sleep(0.01)

        def score():
            """The wake word, each time the alarm has been heard again."""
            time.sleep(0.01)
            if not wakes:
                raise KeyboardInterrupt
            return wakes.pop() if log and log[-1] == "ring" and log[-3:].count("ring") >= min(2, len(log)) else 0.0

        def transcribe(wav):
            log.append(f"heard {said[0]!r}")
            time.sleep(0.25)            # long enough to ring over it
            return said.pop(0)

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        with contextlib.ExitStack() as stack:
            for target, name, value in (
                    (jp, "Model", lambda **k: types.SimpleNamespace(predict=lambda a: {"w": score()}, reset=lambda: None)),
                    (jp, "wakeword_model_path", lambda: "hey_jarvis.onnx"), (jp, "find_audio_device", lambda name: 3),
                    (jp, "_open_stream", lambda p, d: mock.Mock(read=lambda n, **k: b"\x00" * 4096)),
                    (jp, "record_command", lambda *a, **k: b"\x00" * 128), (jp, "transcribe", transcribe),
                    (jp, "prepare_audio", lambda raw: (b"stt", b"id")), (jp, "synthesize", lambda text: b"words"),
                    (jp, "play_audio_bytes", lambda audio, cut=None: None), (jp, "play_timer_tone", ring),
                    (jp, "speak", lambda text: log.append(f"said {text!r}")), (jp, "_record_for_memory", lambda *a: None),
                    (jp, "WAKE_SETTLE_SECONDS", 0), (jp, "_save_wakeword_sample", lambda *a: None),
                    (jp, "router_warm_up", lambda: None), (jp, "_was_quiet", False),
                    (jp, "conversation_history", []), (jp, "last_full_response", None),
                    (jp, "music_player", mock.Mock()), (jp.timer_manager, "TIMERS_FILE", os.path.join(folder, "t.json")),
                    (jp.timer_manager, "RING_PAUSE_SECONDS", 0.02),
                    (jp.router_route.__globals__["_music"](), "now_playing", lambda: "Nothing is playing.")):
                stack.enter_context(mock.patch.object(target, name, value))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            jp.timer_manager.set_alarm("", time.time())
            jp.main()
            time.sleep(0.2)
        heard = [x for n, x in enumerate(log) if x != "ring" or log[n - 1] != "ring" or n == 0]
        self.assertEqual(heard, ["ring", "heard ''", "ring", 'heard "what\'s playing"', "said 'Nothing is playing.'",
                                 "ring", "heard 'Okay, stop.'", "said 'Alarm off.'"])
        self.assertEqual(jp.timer_manager._timers, {})


class CommandFlow(unittest.TestCase):
    def test_routing_overlaps_ack_and_voice_checks(self):
        jp = voice_loop()
        log, state = [], {}
        start = [time.time()]

        def ev(x):
            log.append((round(time.time() - start[0], 1), x))

        def router(**k):
            state["routed_speaker"] = k.get("speaker")
            state["voice_status"] = k.get("voice_status")
            ev("router start"); time.sleep(0.5); ev("router done")
            if k.get("voice_status") == "unauthorized":      # the real router gates personal tiers
                return {"response_text": "only residents", "full_response": None, "gate": "unauthorized"}
            if k.get("voice_status") in ("uncertain", "error"):
                return {"response_text": "try again?", "full_response": None, "gate": "repeat"}
            return {"response_text": "Added dentist to your list.", "full_response": "full"}
        patches = {
            "record_command": lambda *a, **k: b"\x00\x00" * 64,
            "prepare_audio": lambda raw: (b"stt", b"id"),
            "transcribe": lambda wav: state["text"],
            "identify_speaker_voice": lambda wav: state["voice"],
            "router_route": router,
            "play_ack": lambda: (ev("ack start"), time.sleep(0.5), ev("ack done")),
            "speak": lambda t: ev(f"speak: {t}"),
            "play_file": lambda f: ev(f"play {os.path.basename(f)}"),
            "play_brief_if_available": lambda: (ev("brief"), True)[1],
            "_play_gate": lambda gate, text="": ev(f"gate: {gate}"),
        }
        saved = {k: getattr(jp, k) for k in patches}
        jp.__dict__.update(patches)
        try:
            gio = {"status": "confirmed", "speaker": "gio"}
            for text, voice, expect in [
                ("remind me to call the dentist", gio, "speak: Added dentist to your list."),
                ("add milk to the list", {"status": "unauthorized", "speaker": None}, "gate: unauthorized"),
                ("add milk to the list", {"status": "error", "speaker": None}, "gate: repeat"),
                ("give me my brief", {"status": "unauthorized", "speaker": None}, "gate: unauthorized"),
                ("give me my brief", gio, "brief"),
                ("remind me to call the dentist", {"status": "disabled", "speaker": None, "score": 0.0},
                 "speak: Added dentist to your list."),
            ]:
                state.update(text=text, voice=voice); log.clear(); start[0] = time.time()
                jp._handle_command(None, None, time.time())
                self.assertEqual(log[-1][1], expect, text)
                if voice["status"] == "disabled":
                    self.assertIsNone(state["routed_speaker"], "voice ID off → router resolves who it's for")
            # routing ran during the ack: answer ready at ~0.5s, not ~1.0s
            state.update(text="remind me to call the dentist", voice=gio); log.clear(); start[0] = time.time()
            jp._handle_command(None, None, time.time())
            self.assertLessEqual(dict((x, t) for t, x in log)["speak: Added dentist to your list."], 0.7)
        finally:
            jp.__dict__.update(saved)


class FollowUps(unittest.TestCase):
    """After a question Jarvis needs answered, the reply is heard without the
    wake word and handled exactly like a first request."""

    def converse(self, *turns, can_send=True, **patches):
        """turns: (what is heard, what the router returns)."""
        jp = voice_loop()
        self.heard = [t for t, _ in turns]
        replies = [r for _, r in turns]
        self.asked, self.said, self.sent, self.windows = [], [], [], []

        def router(**k):
            self.asked.append(k)
            return {"full_response": None, "force_text": False, **replies.pop(0)}

        def text_person(member, text):
            self.sent.append((member, text))
            return can_send
        patches = {
            "record_command": lambda p, device, max_seconds=6: self.windows.append(max_seconds) or b"\x00\x00" * 64,
            "prepare_audio": lambda raw: (b"stt", b"id"),
            "transcribe": lambda wav: self.heard.pop(0),
            "identify_speaker_voice": lambda wav: {"status": "disabled", "speaker": None, "score": 0.0},
            "router_route": router,
            "play_ack": lambda: None,
            "speak": self.said.append,
            "service": types.SimpleNamespace(text_person=text_person),
            "_record_for_memory": lambda *a: None,
            "conversation_history": [], "last_full_response": None, "last_full_for": None,
            **patches}
        saved = {k: getattr(jp, k) for k in patches}
        jp.__dict__.update(patches)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                jp._handle_command(None, None, time.time())
            self.last_full, self.history = jp.last_full_response, list(jp.conversation_history)
        finally:
            jp.__dict__.update(saved)

    OFFER = {"response_text": "Six items: milk, eggs and bread. Want me to text it to you?", "full_response": "THE LIST"}

    def test_yes_to_texting_sends_it_instead_of_reading_it_out(self):
        self.converse(("what's on the shopping list", self.OFFER),
                      ("Yes.", {"response_text": "THE LIST", "full_response": "THE LIST", "force_text": True}))
        self.assertEqual(self.said, [self.OFFER["response_text"]])
        self.assertEqual(self.sent, [("gio", "THE LIST")])
        self.assertEqual(self.windows, [6, 4])
        self.assertEqual(self.asked[1]["last_full"], "THE LIST")

    def test_goes_on_while_jarvis_keeps_asking(self):
        question = {"response_text": "Upstairs or downstairs?"}
        self.converse(("turn on the heat", question), ("the bedroom", question),
                      ("upstairs", {"response_text": "Heat is on upstairs.", "full_response": "full answer"}))
        self.assertEqual(self.said[-1], "Heat is on upstairs.")
        self.assertEqual(self.last_full, "full answer", '"text me that" means the last answer')
        self.assertEqual([m["content"] for m in self.history][-2:], ["upstairs", "Heat is on upstairs."])
        self.converse(*[("the bedroom", question)] * 9)
        self.assertEqual(len(self.said), 5, "but not forever")

    def test_whoever_was_named_gets_the_text(self):
        self.converse(("text me my to do list", {"response_text": "Is that for Gio or Kenz?"}),
                      ("Kenz", {"response_text": "KENZ'S LIST", "force_text": True, "speaker": "kenz"}))
        self.assertEqual(self.sent, [("kenz", "KENZ'S LIST")])
        # the same when it's asked for afterwards
        self.converse(("what's on my list", {"response_text": "Is that for Gio or Kenz?"}),
                      ("Kenz", {**self.OFFER, "speaker": "kenz"}),
                      ("yes", {"response_text": "THE LIST", "force_text": True, "speaker": None}))
        self.assertEqual(self.sent, [("kenz", "THE LIST")])
        self.assertEqual(self.asked[-1]["speaker"], "kenz")

    def test_a_text_that_cannot_be_sent_is_not_silent(self):
        self.converse(("text me that", {"response_text": "THE LIST", "force_text": True}), can_send=False)
        self.assertEqual(self.said, ["Sorry, I couldn't send that to Telegram."])

    def test_a_whole_message_needs_more_time_than_a_name(self):
        self.converse(("text Kenz", {"response_text": "What should I tell Kenz?"}),
                      ("that I'm on my way", {"response_text": "Sent to Kenz: I'm on my way"}))
        self.assertEqual(self.windows, [6, 8])
        self.assertEqual(self.said[-1], "Sent to Kenz: I'm on my way")

    def test_silence_and_other_conversations_end_it(self):
        for heard, reply in (("", None), ("Hm", None), ("so I told her no", {"response_text": "", "ignored": True})):
            self.converse(("what's on the shopping list", self.OFFER), (heard, reply))
            self.assertEqual((self.said, len(self.history)), ([self.OFFER["response_text"]], 2), heard)
            self.assertEqual(self.last_full, "THE LIST", heard)


class BriefPlayback(unittest.TestCase):
    def setUp(self):
        self.jp = voice_loop()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.played = []
        patches = {"BRIEF_AUDIO_PATH": os.path.join(folder, "brief.mp3"),
                   "BRIEF_TEXT_PATH": os.path.join(folder, "text.txt"),
                   "BRIEF_SPOKEN_PATH": os.path.join(folder, "spoken.txt"),
                   "conversation_history": [], "last_full_response": "yesterday's weather", "last_full_for": None,
                   "synthesize": lambda text: b"mp3 of " + text.encode(),
                   "play_file": self.played.append}
        saved = {k: getattr(self.jp, k) for k in patches}
        self.jp.__dict__.update(patches)
        self.addCleanup(self.jp.__dict__.update, saved)

    def fetch(self, **answer):
        asked = []

        def post(url, json=None, **k):
            asked.append(json["speaker"])
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)
        saved, self.jp.requests = self.jp.requests, types.SimpleNamespace(post=post)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.jp.fetch_and_store_brief()
        finally:
            self.jp.requests = saved
        return asked

    def test_the_brief_is_the_last_answer(self):
        """ "Text me that" right after the brief used to send whatever was
        answered before it."""
        jp = self.jp
        self.assertEqual(self.fetch(brief_text="*Weather* …", brief_audio_text="Sunny today.", date=jp.today_str()),
                         [jp.SPEAKER_ID])
        stopped = []
        with mock.patch.object(jp, "_hear", lambda *a, **k: ("good morning", {"status": "disabled", "speaker": None}, b"", None)), \
                mock.patch.object(jp, "router_route", lambda **k: self.fail("the stored brief needs no router")), \
                mock.patch.object(jp.timer_manager, "stop_ringing", lambda: stopped.append(1)):
            jp._handle_command(None, None, time.time())
        self.assertTrue(stopped, "whoever asks for it is up: the alarm has done its job")
        self.assertEqual(self.played, [jp.BRIEF_AUDIO_PATH])
        self.assertEqual(jp.last_full_response, "*Weather* …")
        self.assertEqual([m["content"] for m in jp.conversation_history], ["good morning", "Sunny today."])

    def test_only_todays(self):
        self.fetch(brief_text="old", brief_audio_text="old", date="2020-01-01")
        self.assertFalse(self.jp.play_brief_if_available(), "a brief of another day is not stored")
        with open(self.jp.BRIEF_AUDIO_PATH, "wb") as f:
            f.write(b"mp3")
        self.assertTrue(self.jp.play_brief_if_available())
        os.utime(self.jp.BRIEF_AUDIO_PATH, (1, 1))
        self.assertFalse(self.jp.play_brief_if_available())


class Microphone(unittest.TestCase):
    def test_a_hiccup_does_not_fail_the_request_and_the_mic_is_always_released(self):
        jp = voice_loop()
        log = []

        class Stream:
            def __init__(self, fails):
                self.fails = fails

            def read(self, n, exception_on_overflow=True):
                if self.fails:
                    raise OSError("unplugged")
                log.append(exception_on_overflow)
                return b"\x00\x00" * n * jp.CHANNELS

            def close(self):
                log.append("closed")
        saved = (jp._open_stream, jp.np.sqrt if hasattr(jp.np, "sqrt") else None)
        try:
            if saved[1] is None:                   # without numpy: every chunk is silence
                jp.np.sqrt, jp.np.mean = lambda x: 0, lambda x: 0
                jp.np.ndarray.__pow__ = lambda self, n: self
            jp._open_stream = lambda p, d: Stream(fails=False)
            jp.record_command(None, 3, max_seconds=1)
            self.assertEqual(set(log[:-1]), {False}, "buffer overflows are not errors")
            self.assertEqual(log[-1], "closed")
            log.clear()
            jp._open_stream = lambda p, d: Stream(fails=True)
            with self.assertRaises(OSError):
                jp.record_command(None, 3, max_seconds=1)
            self.assertEqual(log, ["closed"], "a stream left open would keep the mic busy")
        finally:
            jp._open_stream = saved[0]
            if saved[1] is None:
                del jp.np.sqrt, jp.np.mean, jp.np.ndarray.__pow__

    def test_a_replugged_mic_is_found_after_audio_restarts(self):
        """PortAudio lists the devices when it starts: while the old one is
        still running, a re-plugged microphone never shows up."""
        jp = voice_loop()
        running, log = set(), []

        class PyAudio:
            def __init__(self):
                self.sees_the_mic = not running and len(log) > 1     # plugged back in at the second try
                running.add(self)

            def get_device_count(self):
                return 1

            def get_device_info_by_index(self, i):
                return {"name": "EMEET M0" if self.sees_the_mic else "HDMI", "maxInputChannels": 2}

            def open(self, **k):
                return types.SimpleNamespace(close=lambda: None)

            def terminate(self):
                running.discard(self)
        old = PyAudio()
        saved = (jp.pyaudio.PyAudio, jp.time)
        jp.pyaudio.PyAudio = PyAudio
        jp.time = types.SimpleNamespace(sleep=log.append)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                p, stream, device = jp._reopen_audio(old, types.SimpleNamespace(reset=lambda: None),
                                                     types.SimpleNamespace(close=lambda: None))
        finally:
            jp.pyaudio.PyAudio, jp.time = saved
        self.assertEqual(log, [5, 5], "two tries while it was unplugged")
        self.assertEqual((running, device), ({p}, 0), "one audio system running, and it's the one returned")


class SpeechHints(unittest.TestCase):
    def test_keyterms_are_plain_words(self):
        """nova-3 takes keyterms literally: "HVAC:5" is not a weighted HVAC."""
        jp = voice_loop()
        seen = {}

        def transcribe_file(payload, options):
            seen.update(options)
            alternative = types.SimpleNamespace(transcript=" hello ")
            return types.SimpleNamespace(results=types.SimpleNamespace(
                channels=[types.SimpleNamespace(alternatives=[alternative])]))
        rest = types.SimpleNamespace(v=lambda n: types.SimpleNamespace(transcribe_file=transcribe_file))
        saved = jp._deepgram_client
        jp._deepgram_client = types.SimpleNamespace(listen=types.SimpleNamespace(rest=rest))
        try:
            self.assertEqual(jp.transcribe(b"wav"), "hello")
        finally:
            jp._deepgram_client = saved
        self.assertEqual([k for k in seen["keyterm"] if ":" in k], [])
        for name in jp.household.keyterms():
            self.assertIn(name, seen["keyterm"])


class MusicDucking(unittest.TestCase):
    def test_every_jarvis_sound_turns_the_music_down(self):
        jp = voice_loop()
        log = []

        class Ducked:
            def __enter__(self):
                log.append("down")

            def __exit__(self, *exc):
                log.append("up")
        saved = (jp.music_player, jp._to_speaker_locked)
        jp.music_player = types.SimpleNamespace(ducked=Ducked)
        jp._to_speaker_locked = lambda args, feed, cut: log.append("sound")
        try:
            jp.play_file("timer.mp3")
        finally:
            jp.music_player, jp._to_speaker_locked = saved
        self.assertEqual(log, ["down", "sound", "up"])

    def test_an_alarm_can_be_cut_short(self):
        jp = voice_loop()

        class Process:
            def __init__(self, cmd, **k):
                self.name, self.stdin, self.stdout, self.ended = cmd[0], io.BytesIO(), io.BytesIO(), threading.Event()
                running.append(self)
                if self.name == "ffmpeg":
                    self.ended.set()

            def poll(self):
                return 0 if self.ended.is_set() else None

            def wait(self):
                self.ended.wait(5)

            terminate = property(lambda self: self.ended.set)
        running, cut = [], threading.Event()
        with mock.patch.object(jp, "subprocess", types.SimpleNamespace(Popen=Process, PIPE=-1, DEVNULL=-3)), \
                mock.patch.object(jp, "music_player", types.SimpleNamespace(ducked=contextlib.nullcontext)):
            sound = threading.Thread(target=jp.play_timer_tone, args=(cut,))
            sound.start()
            sound.join(0.3)
            self.assertTrue(sound.is_alive(), "still beeping")
            cut.set()
            sound.join(1)
            self.assertFalse(sound.is_alive())
            running.clear()
            sound = threading.Thread(target=jp.play_audio_bytes, args=(b"mp3",))     # a reply isn't
            sound.start()
            sound.join(0.3)
            self.assertTrue(sound.is_alive())
            running[1].ended.set()
            sound.join(1)

    def test_sounds_go_to_the_playback_device(self):
        jp = voice_loop()
        self.assertEqual(jp.APLAY_CMD[-1], jp.PLAYBACK_DEVICE)


class Acks(unittest.TestCase):
    def test_off_by_default_and_switchable(self):
        jp = voice_loop()
        played = []
        saved = (jp.ACKS_ENABLED, jp.play_file, jp.ACK_FILES)
        jp.play_file = played.append
        jp.ACK_FILES = [__file__]                  # any file that exists
        try:
            jp.ACKS_ENABLED = False
            jp.play_ack()
            self.assertEqual(played, [], "no clip while off")
            jp.ACKS_ENABLED = True
            jp.play_ack()
            self.assertEqual(played, [__file__])
        finally:
            jp.ACKS_ENABLED, jp.play_file, jp.ACK_FILES = saved

    def test_setting(self):
        import importlib
        from jarvis_core import config
        saved = os.environ.pop("JARVIS_ACKS", None)
        try:
            self.assertFalse(importlib.reload(config).ACKS_ENABLED)
            os.environ["JARVIS_ACKS"] = "on"
            self.assertTrue(importlib.reload(config).ACKS_ENABLED)
        finally:
            os.environ.pop("JARVIS_ACKS", None)
            if saved is not None:
                os.environ["JARVIS_ACKS"] = saved
            importlib.reload(config)


class OverheardSpeech(unittest.TestCase):
    def test_ignored_request_gets_no_reply_no_memory_no_window(self):
        jp = voice_loop()
        log = []
        patches = {
            "record_command": lambda *a, **k: log.append("record") or b"\x00\x00" * 64,
            "prepare_audio": lambda raw: (b"stt", b"id"),
            "transcribe": lambda wav: "Put it next to the other box.",
            "identify_speaker_voice": lambda wav: {"status": "disabled", "speaker": None, "score": 0.0},
            "router_route": lambda **k: {"response_text": "", "full_response": None,
                                         "force_text": False, "ignored": True},
            "play_ack": lambda: None,
            "speak": lambda t: log.append(f"speak: {t}"),
            "_record_for_memory": lambda *a: log.append("memory"),
        }
        saved = {k: getattr(jp, k) for k in patches}
        saved_state = (list(jp.conversation_history), jp.last_full_response)
        jp.__dict__.update(patches)
        jp.last_full_response = "the earlier answer"
        try:
            jp._handle_command(None, None, time.time())
            history, last_full = list(jp.conversation_history), jp.last_full_response
        finally:
            jp.__dict__.update(saved)
            jp.conversation_history[:] = saved_state[0]
            jp.last_full_response = saved_state[1]
        self.assertEqual(log, ["record"], "nothing spoken, nothing remembered, no follow-up recording")
        self.assertEqual(history, saved_state[0])
        self.assertEqual(last_full, "the earlier answer", '"tell me more" still refers to the last real answer')


class VoiceIdSwitch(unittest.TestCase):
    def test_off_means_default_speaker_and_no_analysis(self):
        jp = voice_loop()
        calls = []
        saved = (jp.VOICE_ID_ENABLED, jp.voice_id_identify)
        jp.voice_id_identify = lambda wav, rate: calls.append(wav) or {"status": "confirmed", "speaker": "kenz", "score": 0.9}
        try:
            jp.VOICE_ID_ENABLED = False
            self.assertEqual(jp.identify_speaker_voice(b"wav"), {"status": "disabled", "speaker": None, "score": 0.0})
            self.assertEqual(calls, [], "voice model not used while off")
            jp.VOICE_ID_ENABLED = True
            self.assertEqual(jp.identify_speaker_voice(b"wav")["speaker"], "kenz")
            self.assertEqual(calls, [b"wav"])
        finally:
            jp.VOICE_ID_ENABLED, jp.voice_id_identify = saved

    def test_off_by_default(self):
        import importlib
        from jarvis_core import config
        saved = os.environ.pop("VOICE_ID_ENABLED", None)
        try:
            self.assertFalse(importlib.reload(config).VOICE_ID_ENABLED)
            os.environ["VOICE_ID_ENABLED"] = "true"
            self.assertTrue(importlib.reload(config).VOICE_ID_ENABLED)
        finally:
            os.environ.pop("VOICE_ID_ENABLED", None)
            if saved is not None:
                os.environ["VOICE_ID_ENABLED"] = saved
            importlib.reload(config)


class Config(unittest.TestCase):
    def test_wakeword_model_found_from_installed_package(self):
        from jarvis_core import config
        fake_pkg = types.ModuleType("openwakeword")
        fake_pkg.__file__ = "/opt/venv/lib/python3.99/site-packages/openwakeword/__init__.py"
        saved = sys.modules.get("openwakeword")
        sys.modules["openwakeword"] = fake_pkg
        try:
            os.environ.pop("JARVIS_WAKEWORD_MODEL", None)
            self.assertEqual(config.wakeword_model_path(),
                             "/opt/venv/lib/python3.99/site-packages/openwakeword/resources/models/hey_jarvis_v0.1.onnx")
            os.environ["JARVIS_WAKEWORD_MODEL"] = "/custom/model.onnx"
            self.assertEqual(config.wakeword_model_path(), "/custom/model.onnx")
        finally:
            os.environ.pop("JARVIS_WAKEWORD_MODEL", None)
            if saved is None:
                sys.modules.pop("openwakeword", None)
            else:
                sys.modules["openwakeword"] = saved

    def test_defaults_match_the_pi(self):
        import importlib
        from jarvis_core import config
        try:
            with mock.patch.dict(os.environ):
                for name in ("JARVIS_HOME", "JARVIS_AUDIO_OUT", "JARVIS_MIC_NAME", "JARVIS_TIMEZONE"):
                    os.environ.pop(name, None)
                importlib.reload(config)
                self.assertEqual((config.HOME, config.AUDIO_OUT_DEVICE, config.MIC_NAME, config.TIMEZONE),
                                 (os.path.expanduser("~"), "hw:2,0", "EMEET", "America/Los_Angeles"))
        finally:
            importlib.reload(config)

    def test_the_tests_keep_away_from_the_real_files(self):
        """They run on the Pi too, where the home folder has the household's memory and timers."""
        import music_player
        import timer_manager
        from jarvis_core import config, memory, state
        for path in (config.HOME, state.DB_PATH, memory.DB_PATH, timer_manager.TIMERS_FILE, music_player.STATE_FILE):
            self.assertTrue(path.startswith(tempfile.gettempdir()), path)


@unittest.skipUnless(HAVE_NUMPY, "needs numpy (runs on the Pi)")
class AudioForVoiceId(unittest.TestCase):
    def test_voice_id_gets_boosted_stereo_like_before(self):
        import numpy as np
        jp = voice_loop()
        left = np.array([1000, -2000, 15000], dtype=np.int16)
        right = np.array([3000, -4000, 15000], dtype=np.int16)
        raw = np.column_stack([left, right]).ravel().tobytes()
        stt, vid = jp.prepare_audio(raw)

        def read(w):
            with wave.open(io.BytesIO(w)) as wf:
                return wf.getnchannels(), np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).tolist()
        self.assertEqual(read(vid), (2, [3000, 9000, -6000, -12000, 32767, 32767]))
        self.assertEqual(read(stt), (1, [6000, -9000, 32767]))



class MemoryVoiceGuess(unittest.TestCase):
    """With voice ID off, a background guess only files memories — under a
    person when the match is confident and clear, else under the household."""

    def test_guess_needs_confirmed_and_a_clear_winner(self):
        jp = voice_loop()
        saved = (jp.voice_id_identify, jp.MEMORY_VOICE_GUESS, jp.memory.record_exchange)
        recorded = []
        jp.memory.record_exchange = lambda text, reply, channel, speaker=None: recorded.append(speaker)
        jp.MEMORY_VOICE_GUESS = True
        try:
            for result, want in [
                ({"status": "confirmed", "speaker": "kenz", "score": 0.85, "scores": {"kenz": 0.85, "gio": 0.7}}, "kenz"),
                ({"status": "confirmed", "speaker": "kenz", "score": 0.80, "scores": {"kenz": 0.80, "gio": 0.78}}, None),
                ({"status": "uncertain", "speaker": "gio", "score": 0.75, "scores": {"gio": 0.75, "kenz": 0.6}}, None),
            ]:
                jp.voice_id_identify = lambda wav, rate, r=result: r
                jp._record_for_memory("we're out of oat milk", "Added.", b"wav", {"status": "disabled"})
                self.assertEqual(recorded[-1], want, result)
            jp.voice_id_identify = lambda wav, rate: (_ for _ in ()).throw(RuntimeError("no model"))
            jp._record_for_memory("hi", "Hello.", b"wav", {"status": "disabled"})
            self.assertIsNone(recorded[-1], "a failed guess still records, under the household")
        finally:
            jp.voice_id_identify, jp.MEMORY_VOICE_GUESS, jp.memory.record_exchange = saved


if __name__ == "__main__":
    unittest.main()
