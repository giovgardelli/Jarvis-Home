"""Reading a message about the tracked flights: what it asks for, which flights
it means, and the price in it. "Rebooked Denver Feb 3 at $120"."""
import calendar
import re
from dataclasses import dataclass, field

from calendar_reader import TRACKED_AIRLINES
from jarvis_core.flight_calendar import PLACES
from sheets import flight_date, route

RESUME = re.compile(r"\b(resume|restart|unpause|reactivate|start (?:tracking|monitoring|watching|scanning))\b")
PAUSE = re.compile(r"\b(pause|stop|skip|ignore)\b")
SHOW = re.compile(r"\b(list|show)\b")
CHECK = re.compile(r"\b(check|scan|run|prices?|cheaper|cheap|fares?|deals?|drop(?:s|ped)?)\b")
FLIGHTS = re.compile(r"\b(flights?|track(?:ed|ing)|monitor(?:ed|ing)|watching)\b")

NUMBER = re.compile(rf"\b({'|'.join(TRACKED_AIRLINES).lower()}) ?(\d{{1,4}})\b")

MONTHS = {name.lower(): number for names in (calendar.month_name, calendar.month_abbr)
          for number, name in enumerate(names) if name}
MONTHS["sept"] = 9
_MONTH, _DAY = f"(?P<month>{'|'.join(MONTHS)})", r"(?P<day>0?[1-9]|[12]\d|3[01])"
# 2027-02-03 · 2/3 · Feb 3 · 3rd of February · the 3rd
DATES = [re.compile(pattern) for pattern in (
    rf"\b\d{{4}}-(?P<month>\d\d)-{_DAY}\b",
    rf"(?<![\d/$.])(?P<month>0?[1-9]|1[0-2])/{_DAY}(?:/\d{{2,4}})?(?![\d/])",
    rf"\b{_MONTH}\.? {_DAY}(?:st|nd|rd|th)?(?:,? 20\d\d)?\b",
    rf"\b{_DAY}(?:st|nd|rd|th)?(?: of)? {_MONTH}\b",
    rf"\b{_DAY}(?:st|nd|rd|th)\b")]
TIME = re.compile(r"\b\d{1,2}(?::\d\d(?: ?[ap]\.?m\b)?| ?[ap]\.?m\b)")

# A known name, or three letters that may be a tracked flight's airport
PLACE = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, PLACES), key=len, reverse=True)) + r"|[a-z]{3})\b")
FROM = re.compile(r"\b(?:from|leaving|out of) $")          # "from Denver"
ONWARDS = re.compile(r" ?(?:to|-+>?|–|—|→|>) ?")            # "Denver to LA"

AMOUNT = re.compile(r"(?<![\w.])(?<!\d,)(?P<sign>\$ ?)?(?P<value>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d\d?)?)(?!\d)"
                    r"(?P<word> ?\$| ?(?:dollars|bucks|usd)\b)?(?!\w)")
PAID_BEFORE = re.compile(r"\b(?:paid|paying) (?:only |just |about )?$")
# Not what was paid: "saved $80", "$80 less", "2 people"
SAVED = re.compile(r"\b(?:sav(?:ed?|es|ing)(?: me| us)?|by) $")
NOT_A_PRICE = re.compile(r" ?(?:%|(?:in |travel |flight )*(?:percent|less|off|cheaper|back|credits?|savings?|min|mins|"
                         r"minutes|hours?|days?|weeks?|people|passengers?|seats?|stops?)\b)")
OLD_PRICE = re.compile(r"\b(?:from|was|than|not|instead of|had paid|used to be|originally) $")    # "from $200 to $120"
POINTS = re.compile(r"\b(?:points?|pts)\b")
# What may be left of a message that is only a flight and a price: "yes, Denver for $120"
FILLER = re.compile(r"(?:\b(?:the|flight|one|on|at|for|to|now|it|was|yes|yep|ok|okay|southwest)\b|[\W_])*")


def _number(flight):
    return str(flight.get("Flight", "")).replace(" ", "").lower()


@dataclass
class Words:
    """What a message says about a flight and its price."""
    numbers: set = field(default_factory=set)       # "wn1234", or just "1234"
    dates: set = field(default_factory=set)         # (month or None, day)
    origins: set = field(default_factory=set)       # airport codes
    destinations: set = field(default_factory=set)
    price: float | None = None
    sure: bool = False          # said as a price ("$120", "paid 120", "for 120"), not just a number
    unclear: bool = False       # more than one price, or points
    nothing_else: bool = False  # only a flight and a price

    @property
    def names_flight(self):
        return bool(self.numbers or self.dates or self.origins or self.destinations)


def read(text, flights):
    """What a message says. flights: the tracked ones, to know "1234" for a flight number."""
    text = re.sub(r"\s+", " ", text.lower().replace("’", "'").replace("*", ""))
    words = Words()

    def take(pattern, keep=lambda match: None):
        """Note what a pattern finds and blank it, so its digits aren't taken for a price."""
        nonlocal text
        for match in pattern.finditer(text):
            keep(match)
        text = pattern.sub("_", text)

    def date(match):
        month = match.groupdict().get("month")
        words.dates.add((MONTHS.get(month) or int(month) if month else None, int(match["day"])))

    take(NUMBER, lambda match: words.numbers.add(match[1] + match[2]))
    for pattern in DATES:
        take(pattern, date)
    take(TIME)

    known = {**PLACES, **{code.lower(): {code} for f in flights for code in route(f) if code}}
    places = [match for match in PLACE.finditer(text) if match[0] in known]
    for place, following in zip(places, places[1:] + [None]):
        leaves = FROM.search(text[:place.start()]) or (
            following and ONWARDS.fullmatch(text[place.end():following.start()]))
        (words.origins if leaves else words.destinations).update(known[place[0]])

    points, tracked, prices = POINTS.search(text), {_number(f)[2:] for f in flights}, []
    for amount in AMOUNT.finditer(text):
        before, after, digits = text[:amount.start()], text[amount.end():], amount["value"]
        dollars = bool(amount["sign"] or amount["word"] or PAID_BEFORE.search(before))
        if NOT_A_PRICE.match(after) or SAVED.search(before):
            continue
        if not dollars and not before.endswith("at ") and (
                digits in tracked and len(digits) > 2 or before.endswith(("flight ", "southwest ", "number ", "#"))):
            words.numbers.add(digits)
        elif dollars or len(digits) > 1 and not points:
            sure = dollars or before.endswith(("at ", "for ", "to "))
            prices.append((float(digits.replace(",", "")), sure, bool(OLD_PRICE.search(before))))
    prices = [p for p in prices if not p[2]] or prices      # the new price…
    prices = [p for p in prices if p[1]] or prices          # …rather than a number that may be something else
    if len({price for price, *_ in prices}) == 1:
        words.price, words.sure, _ = prices[0]
    words.unclear = words.price is None and bool(prices or points)
    rest = PLACE.sub(lambda match: "_" if match[0] in known else match[0], AMOUNT.sub("_", text))
    words.nothing_else = FILLER.fullmatch(rest) is not None
    return words


def meant(words, flights):
    """The flights a message can mean: everything it says about one has to fit."""
    def narrow(flights, *tests):
        """Those that pass the first test that any of them passes."""
        return next((found for test in tests if (found := [f for f in flights if test(f)])), [])

    def on(flight, date):
        day = flight_date(flight)
        return day is not None and date[1] == day.day and date[0] in (None, day.month)

    if words.numbers:
        flights = narrow(flights, lambda f: {_number(f), _number(f)[2:]} & words.numbers)
    if words.dates:
        flights = narrow(flights, lambda f: all(on(f, d) for d in words.dates),
                         lambda f: any(on(f, d) for d in words.dates))
    if words.destinations:
        flights = narrow(flights, lambda f: route(f)[1] in words.destinations
                         and (not words.origins or route(f)[0] in words.origins),
                         lambda f: route(f)[1] in words.destinations,
                         lambda f: not words.origins and route(f)[0] in words.destinations)     # the way back
    elif words.origins:
        flights = narrow(flights, lambda f: route(f)[0] in words.origins)
    return flights
