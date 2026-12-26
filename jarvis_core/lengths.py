"""Lengths of time, heard and said: "an hour and a half" is 5400 seconds. For
the thermostats' fan (Ray Mote) and the timers' replies."""
import re

_ONES = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_NUMBERS = {
    "a": 1, "an": 1, "a couple of": 2, "a couple": 2,
    "half": 0.5, "half a": 0.5, "half an": 0.5, "a half": 0.5, "quarter": 0.25, "a quarter": 0.25,
    "quarter of an": 0.25, "a quarter of an": 0.25, "three quarters of an": 0.75,
    **{word: n for n, word in enumerate(_ONES, start=1)}, **_TENS,
    **{f"{ten} {one}": _TENS[ten] + n for ten in _TENS for n, one in enumerate(_ONES, start=1)},
    "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "sixty": 60, "ninety": 90,
}
_UNITS = {"h": 3600, "m": 60, "s": 1}

# "2 hours", "30-minute", "one and a half hours", "an hour and a quarter". Not the
# end of a number it can't read ("2 1/2 hours", "a hundred and twenty minutes")
_NUMBER = r"\d+(?:\.\d+)?|" + "|".join(n.replace(" ", "[ -]") for n in sorted(_NUMBERS, key=len, reverse=True))
_LENGTH = (r"(?<![\w./,-])(?<!hundred )(?<!hundred and )(?:%s)(?: and a half)?[ -]?(?:more )?"
           r"(?:%s)\b(?: and a (?:half|quarter)\b)?")
_HOURS, _MINUTES, _SECONDS = (_LENGTH % (_NUMBER, unit) for unit in ("hours?|hrs?", "minutes?|mins?", "seconds|secs"))
# "1 hour and 30 minutes" is one length; "30 minutes and an hour" is two
_WHOLE = re.compile(rf"{_HOURS}(?:,?(?: and)? {_MINUTES})?|{_MINUTES}(?:,?(?: and)? {_SECONDS})?|{_SECONDS}")
_PIECES = re.compile(rf"({_NUMBER})( and a half)?[ -]?(?:more )?([hms])[a-z]+(?: and a (half|quarter)\b)?")


def _add_up(length):
    total = 0
    for number, half, unit, more in _PIECES.findall(length):
        amount = float(number) if number[0].isdigit() else _NUMBERS[number.replace("-", " ")]
        total += (amount + (0.5 if half else _NUMBERS.get(more, 0))) * _UNITS[unit]
    return int(total)


def tidy(text):
    """Every length in digits: "an hour and a half" → "90 minutes", "another hour" →
    "another 60 minutes", "5 more minutes" → "another 5 minutes". (Lowercase text.)"""
    def digits(m):
        seconds = _add_up(m.group())
        return ("another " if " more " in m.group() else "") + (
            f"{seconds} seconds" if seconds % 60 else f"{seconds // 60} minutes")
    return _WHOLE.sub(digits, re.sub(r"\b(another|the next) (?=hour\b|minute\b)", r"\1 one ", text))


def seconds(text):
    """The length in a request; None when there's none, or more than one."""
    found = re.findall(r"\b(\d+) (minutes|seconds)\b", tidy(text.lower()))
    return int(found[0][0]) * (60 if found[0][1] == "minutes" else 1) if len(found) == 1 else None


def words(seconds, as_name=False):
    """"1 hour and 5 minutes"; as what a timer is called: "1 hour 5 minute"."""
    hours, rest = divmod(int(seconds), 3600)
    parts = [(hours, "hour"), (rest // 60, "minute"), (0 if hours else rest % 60, "second")]
    return (" " if as_name else " and ").join(
        f"{n} {unit}{'s' if n != 1 and not as_name else ''}" for n, unit in parts if n)


# "until 9 pm", "until 6 in the morning", "until noon"
UNTIL = re.compile(r"\b(?:until|till?) (?:(noon|midnight)|(\d{1,2})(?::(\d\d))?)(?![\d:])(?: ?o'clock)?(?: ?([ap])\.?m\b\.?)?"
                   r"(?: (?:in the |this |tomorrow )?(morning|afternoon|evening|tonight|tomorrow))?")


def until(text, now):
    """Seconds from now (a datetime) to the time in "until 9 pm"; None if there's none.
    Without am or pm it's whichever comes first."""
    m = UNTIL.search(text.lower())
    if not m:
        return None
    word, hour, minute, half, part = m.groups()
    hour, minute = {"noon": 12, "midnight": 0}[word] if word else int(hour), int(minute or 0)
    if hour > 23 or minute > 59:
        return None
    if word or hour > 12:
        hours = [hour]
    elif half == "a" or part == "morning":
        hours = [hour % 12]
    elif half == "p" or part in ("afternoon", "evening"):
        hours = [hour % 12 + 12]
    else:
        hours = [hour % 12, hour % 12 + 12]
    since_midnight = now.hour * 60 + now.minute
    wait = min((h * 60 + minute - since_midnight) % 1440 or 1440 for h in hours)
    return wait * 60 - now.second
