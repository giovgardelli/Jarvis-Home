"""
timer_manager.py — Timer and alarm management for Jarvis Pi

A timer is announced once. An alarm rings until someone stops it.
"""
import os
import re
import json
import time
import threading
from datetime import datetime
import pytz

from jarvis_core.config import TIMEZONE, home_path

PT = pytz.timezone(TIMEZONE)

# Active timers are saved here so a restart doesn't lose them
TIMERS_FILE = home_path("timers.json")
# Timers that came due while Jarvis was restarting are still announced if
# they're at most this late; older ones are dropped
LATE_GRACE_SECONDS = 15 * 60
RING_FOR_SECONDS = 10 * 60   # an alarm nobody stops gives up after this
RING_PAUSE_SECONDS = 5       # quiet between two rings, so "Hey Jarvis" is heard
CLOCK_CHECK_SECONDS = 30     # after a power cut the Pi starts with an old time, and
                             # corrects it once it's online: waiting has to notice

# Active timers and alarms, by what they're called ("pasta", "5 minute",
# "7:30 AM"): {"end_time": float, "type": "timer"|"alarm", "unnamed": True when
# that is only its length or time, "cancel_event": Event, "ringing": bool}
_timers = {}
_lock = threading.Lock()
_hushed = threading.Event()   # set while someone talks to Jarvis: no ringing over them

# Callbacks set by jarvis-pi.py for audio playback
_play_callback = None
_synthesize_callback = None
_fallback_callback = None


def init(play_fn, synthesize_fn, fallback_fn=None):
    """Called at startup to wire in audio functions, then restore saved timers.
    fallback_fn: beeps, which need no internet. They are an alarm's ring, and
    what a timer gets when its announcement can't be made: neither may end in
    silence. An alarm passes both sounds an Event that cuts them short."""
    global _play_callback, _synthesize_callback, _fallback_callback
    _play_callback = play_fn
    _synthesize_callback = synthesize_fn
    _fallback_callback = fallback_fn
    _restore()


_save_lock = threading.Lock()


def _save():
    """Persist active timers. Caller must NOT hold _lock.
    Saves are serialized (timer threads can fire while another save runs) and
    the snapshot is taken inside the save lock, so the newest state wins."""
    with _save_lock:
        with _lock:
            data = {n: {k: e[k] for k in ("end_time", "type", "unnamed")} for n, e in _timers.items()}
        try:
            tmp = TIMERS_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, TIMERS_FILE)
        except Exception as e:
            print(f"[Timer] Save error: {e}", flush=True)


def _restore():
    """Re-arm what was set before a restart, an alarm that was ringing included."""
    try:
        with open(TIMERS_FILE) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return
    now = time.time()
    for name, entry in saved.items():
        end_time, kind = entry["end_time"], entry.get("type", "timer")
        if now - end_time <= LATE_GRACE_SECONDS:
            _schedule(name, end_time, kind, entry.get("unnamed", name == kind), late=end_time <= now, save=False)
            print(f"[Timer] Restored '{name}' ({int(end_time - now)}s left)", flush=True)
    _save()  # drops expired entries


# ── Going off ─────────────────────────────────────────────────────────────────

def _announcement(name, kind, late):
    label = f"your {kind}" if name == kind else f"your {name} {kind}"
    if late:
        return f"Sorry, {label} went off while I was restarting."
    return f"It's time — {label}." if kind == "alarm" else f"Time's up — {label} is done."


def _announce(text):
    """A timer: said once."""
    if _synthesize_callback and _play_callback:
        try:
            _play_callback(_synthesize_callback(text))  # waits its turn if Jarvis is mid-reply
        except Exception as e:
            print(f"[Timer] Audio error: {e}", flush=True)
            try:
                if _fallback_callback:
                    _fallback_callback()
            except Exception as e2:
                print(f"[Timer] Fallback sound error: {e2}", flush=True)


def _ring(entry, text):
    """An alarm: beeps and what it's for, over and over, until it's cancelled
    or has rung for RING_FOR_SECONDS."""
    words = []

    def get_words():        # from the internet: the beeps don't wait for them
        try:
            words.append(_synthesize_callback(text))
        except Exception as e:
            print(f"[Timer] Ringing without words: {e}", flush=True)
    threading.Thread(target=get_words, daemon=True).start()

    stopped, give_up = entry["cancel_event"], time.time() + RING_FOR_SECONDS
    while not stopped.is_set() and time.time() < give_up:
        if _hushed.is_set():
            stopped.wait(0.2)
            continue
        try:
            if _fallback_callback:
                _fallback_callback(_hushed)
            if words and not _hushed.is_set():
                _play_callback(words[0], _hushed)
        except Exception as e:
            print(f"[Timer] Audio error: {e}", flush=True)
        stopped.wait(RING_PAUSE_SECONDS)
    if not stopped.is_set():
        print(f"[Timer] Gave up ringing after {RING_FOR_SECONDS // 60} minutes", flush=True)


def _forget(name, entry):
    with _lock:
        if _timers.get(name) is entry:      # not one set since under the same name
            del _timers[name]
    _save()


def _run(name, entry, late):
    """Background thread: wait until it's time unless cancelled, then go off."""
    while (left := entry["end_time"] - time.time()) > 0:
        if entry["cancel_event"].wait(min(left, CLOCK_CHECK_SECONDS)):
            return
    print(f"[Timer] '{name}' fired!", flush=True)
    text = _announcement(name, entry["type"], late)
    if entry["type"] == "alarm":
        entry["ringing"] = True     # and still set, so it can be cancelled and outlives a restart
        _ring(entry, text)
        _forget(name, entry)
    else:
        _forget(name, entry)
        _announce(text)


def hush():
    """Someone is talking to Jarvis: an alarm that's ringing falls silent."""
    _hushed.set()


def unhush():
    """They're done. An alarm they didn't stop rings on."""
    _hushed.clear()


def stop_ringing() -> str:
    """Stop the alarm that's ringing. Returns what to say, "" when none is."""
    with _lock:
        ringing = [n for n, e in _timers.items() if e["ringing"]]
    for name in ringing:
        cancel_existing(name)
    return "Alarm off." if ringing else ""


# ── Setting ───────────────────────────────────────────────────────────────────

ORDINALS = ["", "second ", "third ", "fourth ", "fifth ", "sixth ", "seventh ", "eighth ", "ninth ", "tenth "]


def _schedule(name, end_time, kind, unnamed=False, late=False, save=True):
    """Start the timer or alarm of this name, in place of any that has it."""
    cancel_existing(name, save=False)
    entry = {"end_time": end_time, "type": kind, "unnamed": unnamed,
             "cancel_event": threading.Event(), "ringing": False}
    with _lock:
        _timers[name] = entry
    threading.Thread(target=_run, args=(name, entry, late), daemon=True).start()
    if save:
        _save()


def _running(kind):
    """[(name, entry)] of the timers, or the alarms, that are set, soonest first."""
    with _lock:
        return sorted(((n, e) for n, e in _timers.items() if e["type"] == kind), key=lambda x: x[1]["end_time"])


def _make_way(kind):
    """ "Change my alarm to 7:30": takes away the one that is set and returns
    the name to give the new one. With several, which one they mean isn't
    clear: they all stay."""
    running = _running(kind)
    if len(running) != 1:
        return ""
    name, entry = running[0]
    cancel_existing(name, save=False)
    return "" if entry["unnamed"] else name


def _still_on(name, kind):
    """What else is set without a name, so nobody is surprised by it later."""
    others = [_label(n, kind) for n, e in _running(kind) if e["unnamed"] and n != name]
    return (f" {_capital(_spoken_list(others))} {'is' if len(others) == 1 else 'are'} "
            f"still {'on' if kind == 'alarm' else 'running'}." if others else "")


def set_timer(name: str, seconds: int, change=False) -> str:
    """Set a countdown timer. Returns confirmation string. name: "" for one
    without a name: it goes by its length, so a second one doesn't replace the
    first. change: "change the timer to 10 minutes" is about the one running."""
    name = name.lower().strip() or (_make_way("timer") if change else "")
    length, ends = _duration(seconds), time.time() + seconds
    if name:
        _schedule(name, ends, "timer")
        return f"{_capital(name)} timer set for {length}."
    name = _duration(seconds, as_name=True)
    name = next((o + name for o in ORDINALS if o + name not in _timers), name)
    _schedule(name, ends, "timer", unnamed=True)
    return f"Timer set — I'll let you know in {length}.{_still_on(name, 'timer')}"


def set_alarm(name: str, target_timestamp: float, change=False) -> str:
    """Set an alarm for a specific time. Returns confirmation string. One
    without a name goes by its time, like the timers above."""
    name = name.lower().strip() or (_make_way("alarm") if change else "")
    at = _clock(target_timestamp)
    _schedule(name or at, target_timestamp, "alarm", unnamed=not name)
    return f"{_capital(name)} alarm set for {at}." if name else f"Alarm set for {at}.{_still_on(at, 'alarm')}"


# ── In words ──────────────────────────────────────────────────────────────────

NO_TIMERS = "There's no timer running."


def _duration(seconds, as_name=False):
    """"1 hour and 5 minutes"; as what a timer is called: "1 hour 5 minute"."""
    hours, rest = divmod(int(seconds), 3600)
    parts = [(hours, "hour"), (rest // 60, "minute"), (0 if hours else rest % 60, "second")]
    return (" " if as_name else " and ").join(
        f"{n} {unit}{'s' if n != 1 and not as_name else ''}" for n, unit in parts if n)


def _clock(timestamp):
    return datetime.fromtimestamp(timestamp, PT).strftime("%-I:%M %p")


def _capital(text):
    return text[:1].upper() + text[1:]


def _label(name, kind):
    """"the pasta timer", "the 5 minute timer", "the 7:30 AM alarm"."""
    return f"your {kind}" if name == kind else f"the {name} {kind}"


def _spoken_list(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# ── Cancelling and listing ────────────────────────────────────────────────────

def cancel_existing(name: str, save=True):
    """Cancel a timer by name if it exists."""
    with _lock:
        entry = _timers.pop(name, None)
    if entry:
        entry["cancel_event"].set()
        if save:
            _save()


def _alarm_at(at):
    """The name of the alarm set for "07:30", "7:30 am" or "7" — morning or
    evening, whichever there is."""
    said = re.match(r"(\d{1,2})(?::(\d\d))?", at or "")
    for name, entry in _running("alarm"):
        when = datetime.fromtimestamp(entry["end_time"], PT)
        if said and (when.hour % 12, when.minute) == (int(said[1]) % 12, int(said[2] or 0)):
            return name
    return None


def cancel_timer(name: str = "", kind: str = "timer", seconds=None, at=None) -> str:
    """Cancel one timer or alarm: the one of this name, else of this length
    ("the 5 minute timer") or set for this time ("my 7:30 alarm"). If the
    request says none of these it means the only one running.
    Returns response string."""
    name = name.lower().strip()
    running = dict(_running("timer") + _running("alarm"))
    if not (name or seconds or at):
        same_kind = [n for n, _ in _running(kind)]
        if len(same_kind) > 1:
            return f"You have {_spoken_list([_label(n, kind) for n in same_kind])}. Tell me which one to cancel."
        name = same_kind[0] if same_kind else kind
    elif name not in running:
        name = _alarm_at(at or name) if kind == "alarm" else _duration(seconds or 0, as_name=True)
    if name in running:
        cancel_existing(name)
        return f"{_capital(_label(name, running[name]['type']).split(' ', 1)[1])} cancelled."
    if not running:
        return NO_TIMERS if kind == "timer" else "There's no alarm set."
    return f"I don't see that one. {list_timers()}"


def cancel_all(kind: str | None = None) -> str:
    """Cancel every timer and alarm, or only one kind."""
    going = [(n, k) for k in ("timer", "alarm") if kind in (None, k) for n, _ in _running(k)]
    for name, _ in going:
        cancel_existing(name, save=False)
    _save()
    if going:
        return f"Cancelled {_spoken_list([_label(n, k) for n, k in going])}."
    return "There's no alarm set." if kind == "alarm" else NO_TIMERS


def list_timers() -> str:
    """What's running, as a spoken sentence: "The pasta timer has 9 minutes and
    59 seconds left, and your alarm is set for 7:30 AM." """
    now, alarms = time.time(), _running("alarm")
    lines = [f"{_label(n, 'timer')} has {_duration(e['end_time'] - now)} left"
             for n, e in _running("timer") if e["end_time"] - now >= 1]
    lines += [f"{_label(n, 'alarm')} is ringing" for n, e in alarms if e["ringing"]]
    lines += [f"{_label(n, 'alarm')} is set for {_clock(e['end_time'])}"
              for n, e in alarms if not e["ringing"] and not e["unnamed"]]
    times = [_clock(e["end_time"]) for _, e in alarms if not e["ringing"] and e["unnamed"]]
    if times:
        lines.append(f"your alarm{'s are' if len(times) > 1 else ' is'} set for {_spoken_list(times)}")
    if not lines:
        return NO_TIMERS
    return _capital(", ".join(lines[:-1]) + ", and " + lines[-1] if len(lines) > 1 else lines[0]) + "."


def get_current_time() -> str:
    """Return current time in PT as a spoken string."""
    now = datetime.now(PT)
    return now.strftime("%-I:%M %p")
