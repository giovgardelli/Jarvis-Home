"""Voice loop (jarvis-pi.py): recovery from failures, wake word samples,
routing overlapping the ack, and the audio sent to voice ID."""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
import wave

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

        music = []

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
            jp.timer_manager = types.SimpleNamespace(init=lambda **k: None)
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
        kept = os.listdir(samples_dir)
        self.assertEqual(len(kept), 3, "one sample per event, capped")
        shutil.rmtree(samples_dir)


class WakeWordSettling(unittest.TestCase):
    """After Jarvis speaks the wake word model is reset, and for ~2 s its window
    still holds placeholder audio: a wake then is logged and ignored. Both
    false wakes have been seen moments after a reply."""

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
            jp.timer_manager = types.SimpleNamespace(init=lambda **k: None)
            jp.music_player = types.SimpleNamespace(init=lambda: None, duck=lambda: None, unduck=lambda: None)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                jp.main()
        finally:
            for k, v in saved.items():
                setattr(jp, k, v)
        self.assertEqual(len(commands), 2, "the 0.95 one chunk after the reply was not a command")
        self.assertIn("[WW] 0.95 ignored", out.getvalue())
        self.assertIn(0.95, samples, "the ignored wake's audio is still saved, to check it later")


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
        jp._to_speaker_locked = lambda args, feed: log.append("sound")
        try:
            jp.play_file("timer.mp3")
        finally:
            jp.music_player, jp._to_speaker_locked = saved
        self.assertEqual(log, ["down", "sound", "up"])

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

    @unittest.skipIf(any(os.environ.get(k) for k in ("JARVIS_HOME", "JARVIS_AUDIO_OUT", "JARVIS_MIC_NAME", "JARVIS_TIMEZONE")),
                     "settings overridden in the environment")
    def test_defaults_match_the_pi(self):
        from jarvis_core import config
        self.assertEqual((config.HOME, config.AUDIO_OUT_DEVICE, config.MIC_NAME, config.TIMEZONE),
                         (os.path.expanduser("~"), "hw:2,0", "EMEET", "America/Los_Angeles"))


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
