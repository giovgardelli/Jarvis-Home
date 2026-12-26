"""
agent.py — Ray Mote: the Nest thermostats by voice and Telegram.

Common requests ("set upstairs to 70", "make it warmer", "what's it set to")
are read with keyword rules, with no Claude call; anything else is parsed by
Claude into the same command. Code, never the model, decides what is sent to
Nest and writes the reply, so the temperature limits can't be talked around.

The fan is the heating and cooling system's own. Nest runs it on a timer only:
"run the fan upstairs for 30 minutes".

When Ray needs an answer ("Upstairs or downstairs?"), the reply has
status "question" and the words that answer it; the router sends the
answer back here.
"""
import json
import math
import os
import re
import time
from datetime import datetime

import anthropic
import pytz

import nest
from jarvis_core import lengths, llm
from jarvis_core.config import TIMEZONE
from jarvis_core.questions import is_question

MIN_F = int(os.environ.get("RAY_MOTE_MIN_F", "68"))
MAX_F = int(os.environ.get("RAY_MOTE_MAX_F", "75"))
STEP_F = 2              # "make it warmer" / "cooler"
RANGE_GAP_F = 3         # heat-and-cool mode keeps the two set points this far apart
PENDING_SECONDS = 120   # how long a question stays open
FAN_SECONDS = 15 * 60   # "turn on the fan", with no length: what Nest does by itself
FAN_MAX_SECONDS = 12 * 60 * 60      # Nest's limit

client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

ALL_WORDS = ["both", "all", "everywhere", "whole house", "the house", "every floor", "every room",
             "both floors", "all of them", "each floor"]
YES_WORDS = ["yes", "yeah", "yep", "sure", "ok", "okay", "please", "do it", "go ahead", "fine"]
NO_WORDS = ["no", "nope", "don't", "cancel", "never mind", "leave it"]
# After "The upstairs fan is on"
IT_OFF = [f"{verb} {it} off" for verb in ("turn", "switch", "shut") for it in ("it", "them", "that")]
IT_OFF_RE = re.compile(r"\b(turn|switch|shut) (?:it|them|that) off\b")

HEAT_WORDS = ["heat", "heater", "heating", "furnace"]
COOL_WORDS = ["ac", "a/c", "air conditioning", "air conditioner", "air con", "cooling", "cool"]
ON_VERBS = ["turn on", "switch on", "start", "put on", "switch to", "set it to", "put it on", "change to"]
OFF_VERBS = ["turn off", "switch off", "shut off", "shut down", "stop"]
UP_WORDS = ["warmer", "warm it up", "warm up", "heat it up", "turn up", "turn it up", "raise",
            "increase", "bump up", "bump it up", "crank", "higher", "up", "i'm cold", "i'm freezing",
            "too cold", "it's cold", "it's freezing"]
DOWN_WORDS = ["cooler", "colder", "cool it down", "cool down", "turn down", "turn it down", "lower",
              "decrease", "drop", "down", "i'm hot", "too hot", "too warm", "it's hot"]
SMALL_WORDS = ["a bit", "a little", "a degree", "one degree", "slightly", "a touch"]
STATUS_WORDS = ["what", "what's", "how", "is it", "is the", "status", "check", "tell me"]
# Schedules aren't supported: say so rather than change it now
SCHEDULE_WORDS = ["o'clock", "tonight", "tomorrow", "schedule", "in the morning", "at night",
                  "when i", "when we", "remind"]
SCHEDULE = re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\bevery (?!floor|room|thermostat)")
# (lengths.tidy() has put every length in minutes or seconds)
LATER = re.compile(r"\b(?:in|after)(?: about| around)? \d+ (?:minutes|seconds)\b|\b\d+ (?:minutes|seconds) from now\b")

# How a request starts: "can you turn…", "please set…"
ASKING = r"why don't you|is it possible to|see if you can"
POLITE = (rf"(?:(?:{ASKING}|hey|hi|ok|okay|so|now|also|just|please|jarvis|ray|can|could|would|will|you|we|let's|go|ahead"
          r"|i|i'd|want|need|like|to)\b[ ,.]*)*")
VERBS = (r"(?:turn|switch|shut|run|start|stop|set|put|make|keep|leave|raise|lower|increase|decrease|bump|crank"
         r"|drop|change|adjust|kill|cancel|warm|cool|heat)\b")
REQUEST = re.compile(POLITE + VERBS)
NOT_TO = re.compile(POLITE + r"(?<!why )(?:don't|do not|never) " + VERBS)

CLIMATE_WORDS = HEAT_WORDS + COOL_WORDS + ["thermostat", "temperature", "degrees", "warm", "hot", "cold", "set to"]

# ── The fan ──
FAN_WORDS = ["fan", "fans"]
SYSTEM_FAN = re.compile(r"\b(?:hvac|ac|a/c|air|furnace|heater|heating|cooling|system|nest|thermostat|central)(?:'s)?(?= fans?\b)")
FAN_ON, FAN_OFF = ["run", "running", "start", "on"], ["stop", "off", "kill", "cancel"]
FAN_WAY = re.compile(rf"\b(?:({'|'.join(FAN_ON)})|{'|'.join(FAN_OFF)})\b")
# Ray acts on a request about the fan only when these are all its words, with the
# floors and the length. Claude reads the rest: "not the fan", "the fan over the
# stove", "until bedtime"
FAN_PLAIN = set("""hey hi ok okay so and then now also just please jarvis ray can could would will you we let's go ahead
    i i'd want need like to the a an my our it them of in for again back right away too thanks thank
    another about around at least next only one ones
    turn switch put keep leave shut set fan fans timer
    both all every each everywhere whole house home floor floors room rooms""".split()) | set(FAN_ON + FAN_OFF)

UNSUPPORTED_TEXT = ("I can set the temperature, make it warmer or cooler, switch heat, cooling or "
                    "eco mode, run the fan, and tell you what it's set to.")
LATER_TEXT = "I can only do that now, not later."
LEAVE_TEXT = "Okay, I'll leave it as it is."
FAN_TEXT = ("I can run the heating and cooling fan now, for up to 12 hours, or turn it off. "
            "I can't start it later or change its speed.")
NO_DEVICES_TEXT = "I can't see any thermostats on the Nest account."

_pending = {}   # speaker -> {"kind": "zone"|"confirm", "cmds": [...], "expires": time},
                # or {"fan": "the upstairs fan", "expires": time}: what "it" is


# ── Words ──────────────────────────────────────────────────────────────────────

def _norm(text):
    return text.lower().replace("’", "'").strip()


def _has(text, words):
    return any(re.search(r"(?<![\w/])" + re.escape(w) + r"(?![\w/])", text) for w in words)


def says_what(text):
    """Does it name the fan or the heat? "Turn it off" doesn't."""
    return _has(_norm(text), FAN_WORDS + CLIMATE_WORDS + ["eco"])


def _fmt(f):
    return str(int(round(f)))


def _clamp(f, low=None, high=None):
    return max(MIN_F if low is None else low, min(MAX_F if high is None else high, f))


def _join(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# ── Zones (one per thermostat) ─────────────────────────────────────────────────

def _aliases():
    """NEST_ZONES="upstairs=Hallway, downstairs=Living Room" → {"hallway": "upstairs", ...}"""
    out = {}
    for pair in os.environ.get("NEST_ZONES", "").split(","):
        if "=" in pair:
            spoken, nest_name = pair.split("=", 1)
            out[nest_name.strip().lower()] = spoken.strip().lower()
    return out


def zone_name(device):
    """The name people say for this thermostat ("upstairs")."""
    aliases = _aliases()
    for key in (device["label"].lower(), device["room"].lower()):
        if key and key in aliases:
            return aliases[key]
    return re.sub(r"\s*thermostat$", "", device["label"].lower()).strip() or "thermostat"


def _find_zone(text, devices):
    """The thermostats a request names, "all", or None."""
    t, named = _norm(text), set()
    # The longest names first, crossed out once found: "the main bedroom" isn't "the bedroom"
    for name in sorted({zone_name(d) for d in devices}, key=len, reverse=True):
        t, found = re.subn(rf"(?<![\w/]){re.escape(name)}(?![\w/])", " ", t)
        if found:
            named.add(name)
    if named:
        return [d for d in devices if zone_name(d) in named]
    if _has(t, ALL_WORDS):
        return "all"
    return None


def _zone_question(devices):
    names = [zone_name(d).capitalize() if i == 0 else zone_name(d) for i, d in enumerate(devices)]
    return (", ".join(names[:-1]) + " or " + names[-1] + "?") if len(names) > 1 else names[0] + "?"


# ── Understanding the request ──────────────────────────────────────────────────

def _command(action=None, **kw):
    """of: the set point the request names ("set the AC to 72" → COOL). seconds: the
    length it names. stop: about a fan that's running, to turn it off now (seconds 0) or
    in a while. more: on top of the time it has left. why: what to say when it's
    unsupported."""
    cmd = dict.fromkeys(("target", "delta", "mode", "eco", "zone", "of", "seconds", "stop", "more", "why"))
    return {**cmd, "action": action, **kw}


def quick_parse(text, zones):
    """The common requests, without Claude. None when unsure."""
    t = lengths.tidy(_norm(text))

    if NOT_TO.match(t):  # "don't turn off the heat"
        return _command("leave")
    if _has(t, FAN_WORDS):
        return _parse_fan(t, zones)
    if _has(t, SCHEDULE_WORDS) or SCHEDULE.search(t) or LATER.search(t):
        return _command("unsupported", why=LATER_TEXT)
    if is_question(t):   # "did you turn off the heat?" doesn't turn it off
        return _command("status")
    if _has(t, ["eco", "eco mode"]):
        return _command("eco", eco=not _has(t, OFF_VERBS + ["off", "exit", "leave", "out of", "disable"]))

    # "turn on the heat" or "turn the heat on"
    turn = _has(t, ["turn", "switch", "shut"])
    on = _has(t, ON_VERBS) or (turn and _has(t, ["on"]))
    off = _has(t, OFF_VERBS) or (turn and _has(t, ["off"]))
    mode = None
    if _has(t, ["heat and cool", "heat cool", "heat-cool", "auto mode"]):
        mode = "HEATCOOL"
    elif on and off and _has(t, HEAT_WORDS) and _has(t, COOL_WORDS):
        return None         # "turn off the heat and turn on the AC"
    elif off and _has(t, HEAT_WORDS + COOL_WORDS + ["thermostat", "hvac", "system"]):
        return _command("mode", mode="OFF")
    elif on and _has(t, HEAT_WORDS):
        mode = "HEAT"
    elif on and _has(t, COOL_WORDS):
        mode = "COOL"

    # "by 3", "3 degrees warmer", "up 2 degrees"
    rel = (re.search(r"\bby (\d{1,2})\b", t)
           or re.search(r"\b(\d{1,2}) degrees? (?:warmer|cooler|colder|up|down|higher|lower)\b", t)
           or re.search(r"\b(?:up|down) (\d{1,2}) degrees?\b", t))
    up, down = _has(t, UP_WORDS), _has(t, DOWN_WORDS)
    if rel and (up or down) and up != down:
        n = int(rel.group(1))
        return _command("adjust", delta=n if up else -n, mode=mode)

    absolute = (re.search(r"\b(?:to|at|(?:make|keep|set|put) (?:the )?\w+)\s+(\d{2})\b", t)
                or re.search(r"\b(\d{2})\s*(?:degrees|°)", t))
    if absolute and 40 <= int(absolute.group(1)) <= 99:
        heat, cool = _has(t, HEAT_WORDS), _has(t, COOL_WORDS)
        return _command("set", target=int(absolute.group(1)), mode=mode,
                        of="HEAT" if heat and not cool else "COOL" if cool and not heat else None)

    if mode:
        return _command("mode", mode=mode)

    if up != down and not _has(t, ["what", "how", "?"]):
        step = 1 if _has(t, SMALL_WORDS) else STEP_F
        return _command("adjust", delta=step if up else -step)

    if _has(t, STATUS_WORDS) or t.endswith("?"):
        return _command("status")
    return None


def _parse_fan(t, zones):
    """What a request asks of the fan; t is tidied, and may leave the fan itself out
    ("…and downstairs for an hour"). None unless every word in it is plain."""
    t = SYSTEM_FAN.sub("", t).replace("shut down", "shut off")
    if is_question(t):
        return _command("fan_status")
    until = lengths.until(t, datetime.now(pytz.timezone(TIMEZONE)))
    if until:
        until = math.ceil(until / 60) * 60
    rest = lengths.UNTIL.sub(" ", t) if until else t
    if _has(rest, SCHEDULE_WORDS) or SCHEDULE.search(rest):
        return _command("unsupported", why=FAN_TEXT)

    later, length, way = LATER.search(rest), lengths.seconds(rest), FAN_WAY.search(rest)
    more = lengths.tidy(LATER.sub(" ", rest))
    others = re.sub(rf"\b\d+ (?:minutes|seconds)\b|\b(?:{ASKING})\b", " ", more)
    plain = FAN_PLAIN.union(*(zone.split() for zone in zones))
    if set(re.findall(r"[\w'/]+", others)) - plain or not (way or length or until):
        return None

    if later:       # only turning it off can wait: "turn it off in an hour", "run it, then turn it off in an hour"
        before = list(FAN_WAY.finditer(rest[:later.start()]))
        what = before[-1] if before else way
        if not what or what.group(1):
            return _command("unsupported", why=FAN_TEXT)
    if (length and until) or (re.search(r"\d", more) and not length):       # two lengths
        return None
    if not way or way.group(1):
        return _command("fan", seconds=length or until, more=_has(rest, ["another"]) or None)
    if (length or until) and not later:     # "turn it off for 30 minutes": and then on again?
        return None
    return _command("fan", stop=True, seconds=length or 0)


PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string",
                   "enum": ["set", "adjust", "mode", "eco", "status", "fan", "fan_status", "unsupported"]},
        "zone": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "target_f": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "delta_f": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "mode": {"anyOf": [{"type": "string", "enum": ["HEAT", "COOL", "HEATCOOL", "OFF"]}, {"type": "null"}]},
        "eco": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "fan_on": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "fan_minutes": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
    },
    "required": ["action", "zone", "target_f", "delta_f", "mode", "eco", "fan_on", "fan_minutes"],
    "additionalProperties": False,
}


def claude_parse(text, devices):
    zones = [zone_name(d) for d in devices]
    prompt = (
        "Turn this request to a home's Nest thermostats into JSON.\n"
        f"Thermostats: {', '.join(zones)}. Temperatures are Fahrenheit. "
        f"It is {datetime.now(pytz.timezone(TIMEZONE)):%I:%M %p}.\n"
        "- set: an exact temperature (target_f). adjust: warmer/cooler (delta_f, + is warmer; "
        f"{STEP_F} if no amount is given).\n"
        "- mode: switch to HEAT, COOL, HEATCOOL (heat and cool) or OFF. eco: eco mode on (true) or off.\n"
        "- status: asking what it's set to or how warm it is inside.\n"
        "- fan: run the heating and cooling system's own fan now (fan_on true; fan_minutes: for how long, "
        "null if not said) or turn it off (fan_on false).\n"
        "- fan_status: asking about that fan.\n"
        "- unsupported: anything else (schedules, starting later, the fan's speed, a ceiling, bathroom or other "
        "fan, other devices), asking NOT to do something, or a remark that asks for nothing.\n"
        f"- zone: one of {', '.join(zones)}, \"all\", or null if none is said.\n\n"
        f"Request: \"{text}\""
    )
    try:
        resp = client.messages.create(
            model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
            extra_body=llm.fast({"output_config": {"format": {"type": "json_schema", "schema": PARSE_SCHEMA}}}),
        )
        data = json.loads(llm.text(resp))
    except Exception as e:
        print(f"[Ray Mote] Parse error: {e}", flush=True)
        return _command("unsupported")
    zone = (data.get("zone") or "").lower()
    named = [d for d in devices if zone_name(d) == zone]
    cmd = _command(data.get("action"), target=data.get("target_f"), delta=data.get("delta_f"),
                   mode=data.get("mode"), eco=data.get("eco"),
                   zone="all" if zone == "all" else (named or None))
    if cmd["action"] == "fan":
        minutes = max(data.get("fan_minutes") or 0, 0)
        if data.get("fan_on") is None:
            return _command("unsupported")
        cmd.update({"seconds": minutes * 60 or None} if data["fan_on"] else {"stop": True, "seconds": 0})
    return cmd


def _parts(text, devices):
    """"Set upstairs to 72 and downstairs to 69" → a part per floor; "turn off the heat
    and run the fan" → one for each. What gets the same ("turn on the heat upstairs and
    downstairs", "run the fan upstairs and downstairs for an hour") stays in one."""
    zones = [zone_name(d) for d in devices]
    topics = {"fan": FAN_WORDS, "heat": HEAT_WORDS + COOL_WORDS + ["thermostat", "eco", "eco mode"]}
    naming = {"the", "both", "all", "too", "also", "please", "for", "in", "on", "off", "minutes", "seconds"}.union(
        *(w.split() for w in FAN_WORDS + HEAT_WORDS + COOL_WORDS + zones))

    def floor(t):
        """The floor t is about, if it also says what to do there."""
        says = re.search(r"\d", t) or _has(t, FAN_WORDS + HEAT_WORDS + COOL_WORDS + ON_VERBS + OFF_VERBS + UP_WORDS
                                           + DOWN_WORDS + STATUS_WORDS + ["run", "on", "off", "eco"])
        return _find_zone(t, devices) if says else None

    def topic(t):
        named = [name for name, words in topics.items() if _has(SYSTEM_FAN.sub("", t), words)]
        cmd = None if named else quick_parse(t, zones)
        return named[0] if named else "heat" if cmd and cmd["action"] in ("set", "adjust") else None

    def is_new(piece, before):
        """Does piece ask for something else than what came before it?"""
        request = REQUEST.match(piece) or _has(piece, ["on", "off"])
        # "…and run the fan", "…and the fan", but not "…, the heat is so noisy"
        if {topic(piece), topic(before)} == {"fan", "heat"} and (
                REQUEST.match(piece) or not set(re.findall(r"[a-z'/]+", piece)) - naming):
            return True
        if not floor(piece) or not floor(before) or floor(piece) == floor(before):
            return False
        if request:
            return True
        # "Set the heat upstairs | and downstairs to 70": how much is for both
        cmd = quick_parse(before, zones)
        if not cmd:
            return bool(re.search(r"\d", before) or not REQUEST.match(before))
        return not (cmd["action"] == "fan" and cmd["seconds"] is None
                    or cmd["action"] == "adjust" and not re.search(r"\d", before) and re.search(r"\bby \d", piece))

    parts = [""]
    for piece in re.split(r"[,;]|\b(?:and|but|then)\b", text):
        piece = piece.strip()
        if is_new(piece, parts[-1]):
            parts.append(piece)
        else:
            parts[-1] = f"{parts[-1]} {piece}".strip()
    return parts


def _continued(part, before, last, zones):
    """The command in a part that leaves out what was just said: "…and 69 downstairs",
    "turn off the heat | and the fan"."""
    number = re.search(r"\b(\d{2})\b(?! (?:minutes|seconds))", part)
    if last["action"] == "set" and number:
        return _command("set", target=int(number.group(1)), mode=last["mode"], of=last["of"])
    way = FAN_WAY.search(before)
    return quick_parse(f"turn {'on' if way.group(1) else 'off'} {part}", zones) if way else None


def understand(text, devices):
    """The commands in a request: one, or one for each part when they differ."""
    zones = [zone_name(d) for d in devices]
    # "Upstairs for an hour and 30 minutes downstairs" is a length for each
    floor = rf"\b(?:{'|'.join(map(re.escape, zones))})\b"
    tidy = re.sub(rf"({floor}.*) and (?=[\w -]+ (?:hours?|minutes?) (?:(?:in|on) )?(?:the )?{floor})", r"\1; ", _norm(text))
    tidy = lengths.tidy(tidy)       # now "an hour and a half" has no "and"
    whole = quick_parse(tidy, zones)
    # A question or a schedule is about the whole sentence
    if whole and whole["action"] in ("status", "fan_status", "unsupported", "leave"):
        parts = [tidy]
    else:
        parts = _parts(tidy, devices)

    cmds = []
    for i, part in enumerate(parts):
        cmd = whole if len(parts) == 1 else None
        if cmds:
            if cmds[-1]["action"] == "fan":         # "…and downstairs for an hour"
                cmd = _parse_fan(part, zones)
            cmd = cmd or quick_parse(part, zones) or _continued(part, parts[i - 1], cmds[-1], zones)
        elif len(parts) > 1:
            cmd = quick_parse(part, zones)
        cmd = cmd or claude_parse(text if len(parts) == 1 else part, devices)
        cmd["zone"] = cmd["zone"] or _find_zone(part, devices)
        if cmd["action"] == "unsupported":
            fan = _has(part, FAN_WORDS) or cmds and cmds[-1]["action"] == "fan"
            cmd["why"] = cmd["why"] or (FAN_TEXT if fan else None)
        elif cmd["action"] != "fan":
            cmd["seconds"] = lengths.seconds(part)
        elif not cmd["stop"]:       # "the fans": every one. A length that's said once is for both parts
            cmd["zone"] = cmd["zone"] or ("all" if _has(part, ["fans"]) else None)
            if not cmd["zone"] and _has(part, ["keep", "leave", "another"]):        # "for another 20 minutes"
                cmd["zone"] = [d for d in devices if _fan_on(d)] or None
            cmd["seconds"] = cmd["seconds"] or lengths.seconds(tidy)
        cmds.append(cmd)

    # "Turn off the heat and run the fan upstairs": both are upstairs. (To stop the
    # fan needs no floor: it's the one that's running.)
    said = [c["zone"] for c in cmds if c["zone"]]
    for cmd in cmds:
        if said and not cmd["stop"]:
            cmd["zone"] = cmd["zone"] or said[0]
    # "Is the fan on, and how warm is it upstairs?"
    if whole and whole["action"] == "fan_status" and _has(SYSTEM_FAN.sub("", tidy), CLIMATE_WORDS):
        cmds.insert(0, _command("status", zone=whole["zone"]))
    return cmds


# ── Doing it ───────────────────────────────────────────────────────────────────

def _range_around(target):
    """Heat-and-cool mode: a comfortable band around one temperature."""
    heat, cool = _clamp(target - 2), _clamp(target + 2)
    if cool - heat < RANGE_GAP_F:
        if cool >= MAX_F:
            heat = cool - RANGE_GAP_F
        else:
            cool = heat + RANGE_GAP_F
    return heat, cool


def _fresh(device):
    return next((d for d in nest.thermostats(fresh=True) if d["name"] == device["name"]), device)


def _apply(cmd, d):
    """Carry out cmd on one thermostat; returns what happened, e.g. "set to 70"."""
    if not d["online"]:
        return "is offline, so I couldn't change it"
    action = cmd["action"]

    if action == "eco":
        nest.set_eco(d, cmd["eco"])
        return "is in eco mode" if cmd["eco"] else "is out of eco mode"

    if cmd.get("mode"):
        if cmd["mode"] != "OFF" and cmd["mode"] not in d["modes"]:
            return {"HEAT": "has no heating", "COOL": "has no cooling",
                    "HEATCOOL": "can't do heat and cool"}[cmd["mode"]]
        nest.set_mode(d, cmd["mode"])
        if action == "mode":
            return {"HEAT": "is on heat", "COOL": "is on cooling", "HEATCOOL": "is on heat and cool",
                    "OFF": "is switched off"}[cmd["mode"]]
        d = {**d, "mode": cmd["mode"]}

    if d["eco"]:
        nest.set_eco(d, False)   # Nest ignores set points while in eco mode
        # "warmer" needs the set point eco mode was hiding
        d = _fresh(d) if action == "adjust" else {**d, "eco": False}
    mode = d["mode"]
    if mode == "OFF":
        return "is switched off, so I left it. Say \"turn on the heat\" first"

    if action == "set":
        if {cmd.get("of"), mode} == {"HEAT", "COOL"}:
            return ("is on heat, so I left it. Say \"turn on the AC\" first" if mode == "HEAT"
                    else "is on cooling, so I left it. Say \"turn on the heat\" first")
        target = int(_clamp(cmd["target"]))
        if mode == "HEAT":
            nest.set_heat(d, target)
        elif mode == "COOL":
            nest.set_cool(d, target)
        else:
            heat, cool = _range_around(target)
            nest.set_range(d, heat, cool)
            return f"is kept between {_fmt(heat)} and {_fmt(cool)}"
        return f"is set to {target}"

    # adjust
    delta = cmd["delta"] or STEP_F
    if None in ((d["heat_f"], d["cool_f"]) if mode == "HEATCOOL" else
                (d["heat_f"] if mode == "HEAT" else d["cool_f"],)):
        return "didn't report its set point. Try again in a moment"
    if mode == "HEATCOOL":
        heat = _clamp(round(d["heat_f"]) + delta, high=MAX_F - RANGE_GAP_F)
        cool = _clamp(round(d["cool_f"]) + delta, low=MIN_F + RANGE_GAP_F)
        if (heat, cool) == (round(d["heat_f"]), round(d["cool_f"])):
            return f"is already as {'warm' if delta > 0 else 'cool'} as I can set it"
        nest.set_range(d, heat, cool)
        return f"is kept between {_fmt(heat)} and {_fmt(cool)}"
    current = round(d["heat_f"] if mode == "HEAT" else d["cool_f"])
    new = int(_clamp(current + delta))
    if new == current:
        return f"is already at {current}, the {'most' if delta > 0 else 'least'} I can set"
    (nest.set_heat if mode == "HEAT" else nest.set_cool)(d, new)
    return f"is set to {new}"


def _describe(d):
    zone = zone_name(d).capitalize()
    if not d["online"]:
        return f"{zone} is offline."
    now = f"{zone} is {_fmt(d['ambient_f'])} degrees" if d["ambient_f"] is not None else zone
    if d["eco"]:
        return f"{now}, in eco mode."
    if d["mode"] == "OFF":
        return f"{now}, with the system off."
    points = {"HEAT": [d["heat_f"]], "COOL": [d["cool_f"]]}.get(d["mode"], [d["heat_f"], d["cool_f"]])
    if None in points:   # Nest leaves it out now and then
        return f"{now}." if d["ambient_f"] is not None else f"{zone} didn't report its temperature."
    if len(points) == 2:
        return f"{now}, kept between {_fmt(points[0])} and {_fmt(points[1])}."
    if d["hvac"] in ("HEATING", "COOLING"):
        return f"{now}, {d['hvac'].lower()} to {_fmt(points[0])}."
    return f"{now}, set to {_fmt(points[0])}."


# ── The fan ────────────────────────────────────────────────────────────────────

def _fan_on(d):
    return d["fan"] == "ON" and (d["fan_until"] is None or d["fan_until"] > time.time())


def _time_left(d):
    """", with 12 minutes left", or "" when Nest doesn't say."""
    if d["fan_until"] is None:
        return ""
    return f", with {lengths.words(math.ceil((d['fan_until'] - time.time()) / 60) * 60)} left"


def _set_fan(cmd, d):
    """Run one floor's fan for a while, or stop it → (worked?, what to say): see _fan_line."""
    if not d["online"]:
        return False, "{zones} {are} offline, so I couldn't change the fan."
    if d["fan"] is None:
        return False, "Nest shows no fan I can run for {zones}."
    idle = "The {zones} {fans} {are}n't on a timer."
    if cmd["stop"] and cmd["seconds"] and not _fan_on(d):       # "turn it off in 10 minutes"
        return True, idle
    if not cmd["stop"] and not cmd["seconds"] and _fan_on(d):      # don't cut it short
        return True, "The {zones} {fans} {are} already on" + _time_left(d) + "."

    seconds = FAN_SECONDS if cmd["seconds"] is None else cmd["seconds"]
    if cmd["more"] and _fan_on(d) and d["fan_until"]:
        seconds += math.ceil((d["fan_until"] - time.time()) / 60) * 60
    seconds = min(seconds, FAN_MAX_SECONDS)
    try:
        nest.set_fan(d, seconds)
    except nest.WrongMode as e:
        if cmd["stop"] and not _fan_on(d):
            return True, idle
        d = _fresh(d)
        why = ("in eco mode. Turn off eco mode first." if d["eco"] else
               "switched off. Turn on the heat or the AC first." if d["mode"] == "OFF" else None)
        return False, (f"Nest won't {'run' if seconds else 'stop'} the fan while {{zones}} {{are}} {why}" if why else str(e))
    except nest.NestError as e:
        return False, str(e)
    if not seconds:
        return True, "The {zones} {fans} {are} off."
    length = lengths.words(seconds)
    if seconds == FAN_MAX_SECONDS:
        length += ", the longest Nest allows"
    return True, "The {zones} {fans} " + (f"will stop in {length}." if cmd["stop"] else f"{{are}} on for {length}.")


def _fan_line(line, zones):
    """"The upstairs fan is off.", "The upstairs and downstairs fans are off."."""
    one = len(zones) == 1
    line = line.format(zones=_join(zones), fans="fan" if one else "fans", are="is" if one else "are")
    return line[0].upper() + line[1:]


def _still_blowing(devices):
    """Why there may be a fan to hear with no timer on, or ""."""
    busy = [f"{zone_name(d)} is {d['hvac'].lower()}" for d in devices if d["hvac"] in ("HEATING", "COOLING")]
    return f" {_join(busy).capitalize()}, so you may still hear the fan." if busy else ""


def _same_together(lines):
    """[(zone, line)] → the text, with the floors that get the same line in one."""
    zones = {}
    for zone, line in lines:
        zones.setdefault(line, []).append(zone)
    return " ".join(_fan_line(line, names) for line, names in zones.items())


def _run_fan(cmd, devices):
    if cmd["zone"]:
        targets = devices if cmd["zone"] == "all" else cmd["zone"]
    else:                   # no floor said. To stop it: whichever is running
        targets = [d for d in devices if d["fan"]]
        if cmd["stop"]:
            targets = [d for d in targets if _fan_on(d)] or (targets if not cmd["seconds"] else [])
    if not targets:
        return _reply(_fan_status(devices), status="done" if any(d["fan"] for d in devices) else "error")
    results = []
    for d in targets:
        worked, line = _set_fan(cmd, d)
        if len(targets) > 1 and "{zones}" not in line:      # Nest's own error: say which floor
            line = "{zones}: " + line
        results.append((d, worked, line))
    text = _same_together([(zone_name(d), line) for d, _, line in results])
    done = [d for d, worked, _ in results if worked]
    if cmd["stop"] and not cmd["seconds"]:
        text += _still_blowing(done)
    return _reply(text, status="done" if done else "error")


def _fan_status(devices, asked=False):
    """asked: about these floors, so one without a fan is worth a word."""
    usual = [d for d in devices if d["fan"] or not d["online"]]
    if not asked and usual and not any(_fan_on(d) or not d["online"] for d in usual):
        return "No fan timer is running." + _still_blowing(usual)
    lines = [(zone_name(d), "{zones} {are} offline." if not d["online"] else
              "Nest shows no fan I can run for {zones}." if d["fan"] is None else
              "The {zones} {fans} {are} on" + _time_left(d) + "." if _fan_on(d) else
              "The {zones} {fans} {are}n't on a timer.")
             for d in (devices if asked else usual or devices)]
    return _same_together(lines) + _still_blowing([d for d in devices if d["fan"] and not _fan_on(d)])


# ── Answering ──────────────────────────────────────────────────────────────────

def _reply(text, status="done", answers=None):
    # Short and plain, so it's spoken as is (no shortening call in the router)
    return {"response_text": text, "voice_text": text, "status": status, "answers": answers or []}


def _ask(speaker, kind, cmds, question, answers):
    _pending[speaker] = {"kind": kind, "cmds": cmds, "expires": time.time() + PENDING_SECONDS}
    return _reply(question, status="question", answers=answers)


def _where(zone, devices):
    if isinstance(zone, list):
        return _join([zone_name(d) for d in zone])
    if zone == "all":
        return "both" if len(devices) == 2 else "all of them"
    return zone_name(devices[0]) if len(devices) == 1 else "it"


def run(cmds, devices, speaker):
    """Carry out a request, or ask first when a temperature is outside the limits."""
    sets = [c for c in cmds if c["action"] == "set" and c["target"] is not None]
    if any(not MIN_F <= c["target"] <= MAX_F for c in sets):
        for c in sets:
            c["target"] = int(_clamp(c["target"]))
        wanted = _join([f"{_where(c['zone'], devices)} to {c['target']}" for c in sets])
        return _ask(speaker, "confirm", cmds, f"I can only set between {MIN_F} and {MAX_F}. Set {wanted}?",
                    YES_WORDS + NO_WORDS)
    if any(_which_floor(c, devices) for c in cmds):
        return _ask(speaker, "zone", cmds, _zone_question(devices), [zone_name(d) for d in devices] + ALL_WORDS)
    cmds = _fan_before_off(cmds)
    replies = [_run_one(c, devices) for c in cmds]
    if len(replies) == 1:
        if cmds[0]["action"] == "fan" and not cmds[0]["stop"] and replies[0]["status"] == "done":
            floors = [zone_name(d) for d in cmds[0]["zone"]] if isinstance(cmds[0]["zone"], list) else []
            _pending[speaker] = {"fan": " ".join(["the", *floors, "fan"]), "expires": time.time() + PENDING_SECONDS}
            return {**replies[0], "answers": IT_OFF}
        return replies[0]
    failed = [r["status"] == "error" for r in replies]
    text = " ".join(f"{_where(c['zone'], devices).capitalize()}: {r['response_text']}"
                    if bad and c["action"] != "fan" else r["response_text"]
                    for c, r, bad in zip(cmds, replies, failed))
    return _reply(text, status=replies[0]["status"] if len({r["status"] for r in replies}) == 1 else "done")


def _fan_before_off(cmds):
    """Nest may refuse the fan once a floor is off or in eco mode, so "turn off the
    heat and run the fan" starts with the fan."""
    ordered = []
    for cmd in cmds:
        at = len(ordered)
        while cmd["action"] == "fan" and at and (ordered[at - 1]["mode"] == "OFF" or ordered[at - 1]["eco"]):
            at -= 1
        ordered.insert(at, cmd)
    return ordered


def _which_floor(cmd, devices):
    """Is it a change that doesn't say which floor, with more than one to choose from?"""
    if cmd["zone"] or cmd["stop"] or cmd["action"] not in ("set", "adjust", "mode", "eco", "fan"):
        return False
    if cmd["action"] == "set" and cmd["target"] is None:
        return False
    return len([d for d in devices if d["fan"]] if cmd["action"] == "fan" else devices) > 1


def _run_one(cmd, devices):
    action, zone = cmd["action"], cmd["zone"]
    if action == "leave":
        return _reply(LEAVE_TEXT)
    if action in ("status", "fan_status"):
        chosen = zone if isinstance(zone, list) else devices
        text = (" ".join(_describe(d) for d in chosen) if action == "status" else
                _fan_status(chosen, asked=isinstance(zone, list)))
        return _reply(text, status="status")
    if action == "fan":
        return _run_fan(cmd, devices)
    if action not in ("set", "adjust", "mode", "eco"):
        return _reply(cmd["why"] or UNSUPPORTED_TEXT, status="unsupported")
    if action == "set" and cmd["target"] is None:
        return _reply("What temperature would you like?", status="unsupported")

    targets = zone if isinstance(zone, list) else devices
    results = []
    for d in targets:
        try:
            results.append((zone_name(d), _apply(cmd, d)))
        except nest.NestError as e:
            results.append((zone_name(d), None))
            print(f"[Ray Mote] {zone_name(d)}: {e}", flush=True)
            if len(targets) == 1:
                return _reply(str(e), status="error")
    # "Upstairs and downstairs are set to 70." when they all ended the same
    outcomes = {r for _, r in results}
    if len(results) > 1 and len(outcomes) == 1 and None not in outcomes:
        what = results[0][1]
        what = "are" + what[2:] if what.startswith("is ") else what
        text = f"{_join([z for z, _ in results]).capitalize()} {what}."
    else:
        text = " ".join(f"{z.capitalize()} {r}." if r else f"{z.capitalize()}: Nest didn't accept that."
                        for z, r in results)
    if cmd["seconds"]:      # "turn on the heat for 2 hours"
        text += f" I can't change it back after {lengths.words(cmd['seconds'])}, so tell me when."
    return _reply(text, status="done" if any(r for _, r in results) else "error")


def _answer(pending, text, devices, speaker):
    """A reply to Ray's last question, or None if it's a new request
    ("what's it like upstairs?" names a floor but asks something else)."""
    if len(_norm(text).split()) > 5 or quick_parse(text, [zone_name(d) for d in devices]):
        return None
    cmds = pending["cmds"]
    if pending["kind"] == "zone":
        zone, length = _find_zone(text, devices), lengths.seconds(text)
        for c in cmds:
            c["zone"] = c["zone"] or zone
            if c["action"] == "fan" and length:         # "downstairs, for 20 minutes"
                c["seconds"] = length
        return run(cmds, devices, speaker) if zone else None
    t = _norm(text)
    if _has(t, NO_WORDS):
        return _reply(LEAVE_TEXT)
    if _has(t, YES_WORDS):
        return run(cmds, devices, speaker)
    return None


def _what_it_is(text, pending, devices):
    """"Turn it off" → "turn the upstairs fan off", when Ray just started it or it's
    running: the heat is turned off by name while a fan is on."""
    started = pending.get("fan") if pending else None
    if says_what(text) or not (started or any(_fan_on(d) for d in devices)):
        return text
    fan = started if started and not _find_zone(text, devices) else "the fan"
    return IT_OFF_RE.sub(rf"\1 {fan} off", _norm(text))


def process_message(text, speaker="gio"):
    """{response_text, voice_text, status, answers}. status: done / status /
    question / unsupported / error. answers: the words that answer the question, or
    that would be about what was just done ("turn it off")."""
    try:
        # (someone may have just started the fan in the Nest app)
        devices = nest.thermostats(fresh=_has(_norm(text), FAN_WORDS))
        if not devices:
            return _reply(NO_DEVICES_TEXT, status="error")
        pending = _pending.pop(speaker, None)
        if pending and pending["expires"] < time.time():
            pending = None
        text = _what_it_is(text, pending, devices)
        answered = _answer(pending, text, devices, speaker) if pending and "cmds" in pending else None
        if answered:
            return answered
        cmds = understand(text, devices)
        for cmd in cmds:
            print(f"[Ray Mote] {text[:60]!r} → {_where(cmd['zone'], devices)}: {cmd['action']} "
                  + " ".join(f"{k}={cmd[k]}" for k in ("target", "delta", "mode", "eco", "seconds", "stop")
                             if cmd[k] is not None), flush=True)
        return run(cmds, devices, speaker)
    except nest.NestError as e:
        return _reply(str(e), status="error")
