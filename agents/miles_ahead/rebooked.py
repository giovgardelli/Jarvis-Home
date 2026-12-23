"""After a deal: "rebooked Denver Feb 3 at $120". Miles keeps the new price, so he
only writes if it drops again.

Several deals can be open at once. The flight is found by whatever was said about
it (number, date, city, or the alert it's a Telegram reply to), and asked for
when that fits more than one."""
import re
import time

from checker import MIN_TRACK_PRICE, deals, dollars, short_name, usd
from flight_words import CHECK, PAUSE, RESUME, SHOW, Words, meant, read
from jarvis_core.flight_calendar import PLACES, spoken_city
from jarvis_core.questions import is_question
from sheets import flight_date, get_flights, is_current, route, update_flight

NOT_FOUND_TEXT = "I couldn't find that flight. Try 'list' to see tracked flights."
CANT_BOOK_TEXT = ("I can't book flights myself. Once you've done it on the airline's site, tell me the flight "
                  "and the price, like \"rebooked Denver at $120\".")

REBOOKED = re.compile(r"\bre-?booked\b|^(?:(?:i(?:'ve| have|'m)? )?(?:just |all )?done|i did it)\b(?! with)")
NOT_REBOOKED = re.compile(r"(?:\b(?:not|never|be|get|getting|want|need|if)|n't)\b(?: \w+){0,3} re-?booked")
# These count only with a price: "paid $120 for Denver", "got it for 99", "I switched to the $99 one"
PAID = re.compile(r"\b(?:paid|paying|bought|booked|cost (?:me|us)|got (?:it|that|one|mine|the|my|our)"
                  r"|(?:set|update|changed?) .*(?:price|paid))\b"
                  r"|(?:^|\b(?:i|we)(?:'ve| have)? )(?:got|changed|switched|moved)\b")
NOT_PAID = re.compile(r"\b(?:not|never|will|should|would|if|when|once|under|below|less|cheaper|drops?|dropped|alert"
                      r"|notify|remind|want|let me know|tell me|find|get|buy|(?:re-?)?book)\b|n't\b|'ll\b")
BOOK = re.compile(r"\b(?:(?:re-?)?book|rebooking)\b")
NEVER_MIND = re.compile(r"(?:no|nope|never ?mind|cancel|forget it|nothing)\b")
FARE_FOUND = re.compile(r"now: \*?\$([\d.]+)")          # in the alert (checker.py)
POSITIONS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3, "last": -1}

PENDING_SECONDS = 15 * 60
_pending = {}       # chat -> an open question: {"flights": what it's about, "price", "unclear", "expires"}


def _reply(text, spoken=None, status="done", answers=()):
    return {"response_text": text, "voice_text": spoken or text, "status": status, "answers": list(answers)}


def _key(flight):
    """Number and date, as in checker.deals."""
    return str(flight.get("Flight", "")).strip(), str(flight_date(flight) or flight.get("Date", ""))


def _name(flight):
    """'Denver on February 3'"""
    day = flight_date(flight)
    when = f"{day:%B} {day.day}" if day else flight.get("Date")
    return f"{spoken_city(route(flight)[1]) or flight['Flight']} on {when}"


def _ask(question, answers, flights, words, chat):
    _pending[chat] = {"flights": [_key(f) for f in flights], "price": words.price, "unclear": words.unclear,
                      "expires": time.time() + PENDING_SECONDS}
    return _reply(question, status="question", answers=answers)


def _ask_which(flights, words, chat):
    names = [_name(f) for f in flights]
    names = [f"{name} ({f['Flight']})" if names.count(name) > 1 else name for name, f in zip(names, flights)]
    question = "Which flight: " + ", ".join(names[:-1]) + f" or {names[-1]}?"
    if len(flights) > 4:
        question = "Which flight? Tell me its city and date."
    if words.unclear:
        question = "One at a time, please. " + question
    answers = list(POSITIONS)       # by which Jarvis knows an answer, to pass it on
    for flight in flights:
        number, day = _key(flight)[0].lower(), flight_date(flight)
        answers += [number, number[2:], *(name for name, codes in PLACES.items() if route(flight)[1] in codes)]
        if day:
            answers += [f"{day:%B} {day.day}".lower(), f"{day:%b} {day.day}".lower(), f"{day.month}/{day.day}",
                        *(f"{day.day}{ending}" for ending in ("st", "nd", "rd", "th"))]
    return _ask(question, answers, flights, words, chat)


def _tells_price(text, own, words, flights, alert):
    """Does it say that a flight was rebooked, or what was paid for it?"""
    if is_question(own) or (own.endswith("?") and words.price is None):
        return False
    told = REBOOKED.search(text) or PAID.search(text)
    if told and (PAUSE.search(text, 0, told.start()) or RESUME.search(text, 0, told.start())):
        return False                    # "stop tracking WN1234, I rebooked it"
    if REBOOKED.search(text):
        return not NOT_REBOOKED.search(text)
    if words.price is None or NOT_PAID.search(own):
        return False
    if told:
        return words.sure
    # Just "$120" in reply to an alert, or "Denver 120" while there's a deal on it
    return words.nothing_else and bool(alert or any(
        _key(f) in deals for f in meant(words, flights) if words.names_flight))


def _answer(own, words, flights, waiting):
    """The flights and details meant by the answer to "Which flight?" or "What
    did you pay?", or None if it's a new request."""
    asked = [f for key in waiting["flights"] for f in flights if _key(f) == key]
    position = next((n for word, n in POSITIONS.items() if re.search(rf"\b{word}\b", own)), None)
    command = words.price is None and any(c.search(own) for c in (RESUME, PAUSE, SHOW, CHECK))
    if not asked or command or is_question(own) or (
            words.price is None and position is None and not words.names_flight):
        return None
    if position is not None and max(position, 0) < len(asked) and not (words.names_flight and meant(words, asked)):
        asked, words = [asked[position]], Words(price=words.price)      # "the second one"
    if words.price is None:
        words.price, words.unclear = waiting["price"], waiting["unclear"]
    return asked, words


def note_price(text, chat, said=None, alert=""):
    """Keep what was paid → the reply, or None if the message is about something
    else. said: the person's own words, when text is Jarvis's reading of them.
    alert: the text of the message it's a Telegram reply to."""
    own = (said or text).lower().replace("’", "'").strip()
    text = own if said in (None, text) else f"{own} {text.lower()}"
    waiting = _pending.pop(chat, None)
    if waiting and waiting["expires"] < time.time():
        waiting = None
    if not (waiting or alert or re.search(r"\d", text) or REBOOKED.search(text) or BOOK.search(own)):
        return None                     # without reading the sheet
    if waiting and NEVER_MIND.match(own):
        return _reply("Okay, I left the price as it was.")

    flights = [f for f in get_flights() if is_current(f)]
    words, about = read(text, flights), read(alert, flights)
    if about.names_flight:
        flights = meant(about, flights) or flights
    if not _tells_price(text, own, words, flights, alert):
        answer = waiting and _answer(own, words, flights, waiting)
        if not answer:
            return _reply(CANT_BOOK_TEXT, status="error") if BOOK.search(own) and not is_question(own) else None
        flights, words = answer

    if words.names_flight:
        flights = meant(words, flights)
    if not flights:
        return _reply(NOT_FOUND_TEXT, "I couldn't find that flight.", status="error")
    if len(flights) > 1:
        flights = [f for f in flights if _key(f) in deals] or flights       # those there was an alert about
    if len(flights) > 1:
        return _ask_which(flights, words, chat)

    flight, price, found = flights[0], words.price, None
    if price is None and not words.unclear:         # just "rebooked": the fare in the alert
        fare = FARE_FOUND.search(alert)
        price = found = float(fare[1]) if fare else deals.get(_key(flight))
    if price is None:
        return _ask(f"What did you pay for {_name(flight)}, in dollars?", ["<number>"], [flight], Words(), chat)
    return _save(flight, price, found)


def _save(flight, price, found):
    """Put the price in the sheet. found: it's the fare from the alert, not one they told."""
    (number, day), was = _key(flight), dollars(flight.get("Paid Price", ""))
    price = int(price) if price == int(price) else price
    if not update_flight(number, day, {"Paid Price": price, "Cheaper Found": "No"}):
        return _reply(f"I couldn't save that: {_name(flight)} is no longer in the sheet.", status="error")
    deals.pop((number, day), None)
    after = "I'll tell you if it drops again."
    if flight.get("Status") == "Paused":
        after = "It's still paused."
    elif price < MIN_TRACK_PRICE:
        after = "There's little left to save at that price, so I'll stop checking it."
    before = f" (was {usd(was)})" if was not in (None, price) else ""
    text = f"✅ *{number}* to {_name(flight)}: you paid *{usd(price)}*{before}. {after}"
    spoken = f"Got it, {usd(price)} for {_name(flight)}. {after}"
    if found:
        text += f" That's the fare I found. If you paid something else: \"paid $125 for {short_name(flight)}\"."
        spoken += " That's the fare I found, so tell me if you paid something else."
    return _reply(text, spoken)
