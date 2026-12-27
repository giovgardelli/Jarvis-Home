"""
The command lines in Claude's replies ("REMOVE_ITEM|milk"), for the agents that
keep a list: Shawn Ping, Will Due and Andy Mann.

Only a command changes a list; the rest of a reply is words. And Claude does
write "Removed milk and eggs" without a command, or with one for the milk alone.
So that nobody hears about a change that didn't happen:
  - what was done is said by the code, from what the sheet took: tell()
  - a reply without a command goes back to Claude before anyone hears it, unless
    it answers a question, says no or asks something back: ask()
  - Claude sees its earlier replies with their commands: with_commands().
    Without them they'd teach it that the words are enough
"""
import json
import re

from jarvis_core import llm
from jarvis_core.questions import is_question
from jarvis_core.voice import split_voice

NOTHING_CHANGED_TEXT = "Sorry, that didn't go through, so nothing has changed. Could you say it another way?"


# ── Reading them ──────────────────────────────────────────────────────────────

def read(reply, known):
    """The commands in a reply as [(command, what comes after the bar)], and the
    reply without them. Also when they're written a little differently:
    "- REMOVE_ITEMS | milk"."""
    names = {name.rstrip("S"): name for name in known}
    reply = re.sub(rf"[ \t]*[-*•>`]*[ \t]*\b({'|'.join(names)})S?\b[`*]*[ \t]*[|:=>→–—-]*[ \t]*",
                   lambda m: f"\n{m.group(1).upper()}|", reply, flags=re.I)
    found, words = [], []
    for line in reply.split("\n"):
        name, bar, rest = line.partition("|")
        if bar and name in names:
            if rest.strip(" \t`*|"):        # nothing after the bar: nothing to do
                found.append((names[name], rest.strip(" \t`*")))
        elif not re.match(r"\W*[A-Z]+_[A-Z_]+\W*\|", line):     # a command that doesn't exist: not for people
            words.append(line)
    return found, "\n".join(words).strip()


# ── Do the words say that something was changed? ──────────────────────────────
# (Not "put a bucket under it", "set up a visit", "I took a look")
DID = (r"(?:removed|deleted|erased|scratched|crossed|struck|cleared|emptied|wiped|(?:took|taken)(?! a\b)|dropped|added"
       r"|put(?=.* on (?:the|your|our)\b)|set(?! up\b)(?=.* (?:for|to)\b)|checked(?=.* off\b)|ticked|marked"
       r"|completed|swapped|replaced|moved|pushed|popped|changed|updated|reopened|undid|undone|rescheduled|logged"
       r"|recorded|saved)")
DOING = (r"(?:removing|deleting|crossing|clearing|taking|dropping|adding|putting|marking|moving|setting|updating)"
         r"(?!.*\b(?:would|could|can|might|should|will|is|helps?)\b)")
WILL_DO = (r"(?:remove|delete|erase|wipe|cross|clear|take(?! a\b)|drop|add|put|mark|move|set|update|change|swap|replace"
           r"|reopen|undo|get (?:that|those|it|them))")
OPENERS = (r"(?:done|all done|(?:you're )?all set|all clear|got it|gotcha|sure|sure thing|ok|okay|alright|all right"
           r"|no problem|no worries|not a problem|will do|on it|you got it|consider it done|noted|great|perfect|nice"
           r"|right away|certainly|absolutely|of course|understood|there you go|yes|yep|awesome|sounds good|sorted)")

# "Removed the milk", "I've taken it off", "I'll take it off"
ACTIVE = re.compile(rf"(?:(?:{OPENERS}|so|just|also|then|now|and|have|gone ahead)\W+)*(?:{DID}|{DOING})\b"
                    rf"|.*\b(?:i|we)(?:'ve| have)?(?: (?:just|also|now|already|both|all))* (?:{DID}|put|set)\b"
                    rf"|.*\b(?:i|we)(?:'m| am|'re| are)(?: (?:just|also|now))* {DOING}\b"
                    rf"|.*\b(?:i'll|i will|let me|i'm going to)(?: (?:just|also|now|go ahead and))* {WILL_DO}\b")
# "Milk's off the list", "Both are marked as done", "Milk and eggs removed", "Milk is no longer on the list"
STATE = re.compile(r".*(?:'s|'re|\b(?:is|are|was|were|has|have))(?: (?:now|just|all|both|already|been))* "
                   rf"(?:{DID}|done|gone|off(?= (?:the|your|our)\b|$)|(?<=now )(?:empty|clear))\b"
                   r"|.*\bmarked (?:as )?(?:done|completed?)\b"
                   r"|(?=.* on (?:the|your|our)\b).*\b(?:no longer|no more|nothing left|any ?more)\b"
                   r"|(?!.*\b(?:can|could|would|should|want|need|you|as) )(?!(?:if|when|once|after|until)\b)"
                   r".*\b(?:removed|deleted|cleared|added|completed|moved|updated|swapped|replaced|done|gone"
                   r"|off the list)$")
# True or not, no answer to "add jam" when nothing was added
ON_LIST = re.compile(r".*(?:'s|'re|\bis|\bare)(?: (?:now|back|both|all))* on (?:the|your|our)\b")
# But "nothing left!" and "milk isn't on the list anymore" say that it was done
NEGATIVE = re.compile(r"(?:\b(?:no(?! (?:longer|more|items|tasks)\b)|(?:nothing|none)(?! (?:left|on)\b)|not|never"
                      r"|cannot)\b|n't\b)(?!.*\bany ?more\b)")
ASKING = re.compile(r"\?\W*$")

EMOJI = "[\u2600-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff\ufe0f\u200d]"
SENTENCE_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][*_)\"']))(?<!\b[dmjs]r\.)(?<!\bmrs\.)(?<!\bst\.)\s+|\n", re.I)


def _plain(text):
    text = re.sub(r"\b(what|who|when|where|how)s\b", r"\1's", text.lower().replace("’", "'"))
    return re.sub(r"\b(?:no (?:problem|worries|sweat|biggie)|not (?:a problem|to worry)|don't worry|why not)\b", "sure",
                  text)


def _sentences(text):
    """An emoji ends one too: "Milk's gone 👍 Which eggs do you mean?" """
    text = re.sub(r"(?im)^\W*voice\|", "", text)
    text = re.sub(rf"(\w\W*{EMOJI})\s+", r"\1\n", text)
    return [s.strip() for s in SENTENCE_END.split(text) if re.search(r"\w", s)]


def _any(patterns, words):
    """Is there such a clause in the words? One that asks ("Should I take both
    off the list?") or denies ("Nothing was removed") doesn't count."""
    for sentence in _sentences(_plain(words)):
        # Whole ("Put mac and cheese on the list"), then in smaller and smaller
        # parts ("Butter isn't there, but I put jam and rice on the list")
        parts = [sentence, *re.split(r"[;:—–(]| - |\b(?:but|though|however)\b", sentence)]
        parts += re.split(r"[,;:—–(]| - |\b(?:and|but|though|however)\b", sentence)
        for clause in [] if ASKING.search(sentence) else parts:
            clause = re.sub(r"^\W+|\W+$", "", clause)
            if any(p.match(clause) for p in patterns) and not NEGATIVE.search(clause):
                return True
    return False


def claims_change(words):
    """ "Removed the milk", "Milk and eggs are off your list"."""
    return _any((ACTIVE, STATE), words)


def _says_no(words):
    """ "Butter isn't on the list", "Which milk do you mean?": nothing else."""
    return all(ASKING.search(s) or NEGATIVE.search(s) for s in _sentences(_plain(words)))


# ── Does whoever said it want a change? ───────────────────────────────────────
CHANGE = rf"(?:{WILL_DO}|scratch|strike|empty|tick|check(?=.* off\b)|complete)\b"
# "Those too", "yes", "do it": about something said before
FOLLOW_UP = r"(?:too|also|as well|both|those|these|them|yes|yeah|yep|sure|go ahead|do (?:it|that)|rid of)\b"
# "Show me the list", "my tasks", "great, thanks"
LOOK = re.compile(r"(?:(?:hey|ok|okay|so|and|please|jarvis|can|could|would|will|you|just|now|i|i'd|want|need|like"
                  r"|to)\b[, ]*)*"
                  r"(?:(?:show|read|tell|give|text|send|say|repeat|hear|see|know|list|any(?:thing|one|body)?)\b"
                  r"|(?:(?:the|my|our|his|her|all|[\w-]+'s|whole|full|current|shared|shopping|grocery|to-?do) )*"
                  r"(?:list|tasks|to-?dos?|groceries)(?: (?:for|due|this|next|today|tomorrow|please)\b.*)?\W*$)"
                  r"|(?=.*\b(?:thanks|thank you|cheers|hi|hello|bye|good|never ?mind|that's)\b)"
                  r"(?:(?:thanks|thank you|cheers|hi|hello|bye|good (?:job|work|morning|afternoon|evening|night)"
                  r"|never ?mind|that's (?:all|it)|great|perfect|awesome|nice|cool|no(?:pe)?|ok|okay|hey|jarvis"
                  r"|very much|so much|for now)\b\W*)+$")


def asks_for_no_change(text):
    """A question, "show me the list" or "thanks"."""
    def only_asks(sentence):
        if is_question(sentence):        # but not "what's on the list, and remove the milk"
            return not re.search(rf"(?:\b(?:and|then|also),?|[,;]) (?:please )?{CHANGE}", sentence)
        maybe = rf"\b(?:{CHANGE}|(?:get|got|rid|off|out|need|buy|bought|done|finished)\b)"
        return (LOOK.match(sentence) is not None and not re.search(rf"\b{CHANGE}", sentence)
                or ASKING.search(sentence) is not None and not re.search(maybe, sentence))
    return all(only_asks(s) for s in _sentences(_plain(text)))


# ── Asking Claude ─────────────────────────────────────────────────────────────
CHECK = ("(Not from the user: there's no command in your reply that changes anything, so nothing was changed. "
         "Read their last message again.\n"
         "change: true if it means that something you keep for them should be added, taken off, marked done or "
         "altered (false if they want advice on doing something themselves).\n"
         "commands: the command lines for everything it asks for, each written exactly as described. Empty if none "
         "fits.\n"
         "reply: what the user is told if nothing can be changed: the answer to their question or, in one short "
         "sentence, what couldn't be done. It must not say or suggest that something was changed.)")
SCHEMA = {
    "type": "object",
    "properties": {
        "change": {"type": "boolean"},
        "commands": {"type": "array", "items": {"type": "string"}},
        "reply": {"type": "string"},
    },
    "required": ["change", "commands", "reply"],
    "additionalProperties": False,
}


def ask(client, text, changes, says_no=(), others=(), **request):
    """Claude's answer to `text`: (its commands, its other words, the spoken
    version or None). changes: the commands that change the list, says_no: the
    ones for what can't be done, others: the rest. request: what
    messages.create() takes.

    A reply without a command for a change goes out if it says no or asks
    something back or, when no change was asked for, if it doesn't say that there
    was one. Otherwise Claude is asked again, about a second slower. If that
    doesn't settle it, the words are NOTHING_CHANGED_TEXT."""
    known = (*changes, *says_no, *others)

    def has(kind, found):
        return any(command in kind for command, _ in found)

    reply = llm.text(client.messages.create(**request))
    found, words = read(reply, known)
    only_asks = asks_for_no_change(text)
    # An answer to a question may well say that milk is off the list
    claims = _any((ACTIVE,), words) if only_asks else claims_change(words)
    refused = has(says_no, found) and (_rest(words) or not words)       # not with a "Got it!"
    if has(changes, found) or not claims and (
            refused or only_asks and (found or words) or words and _says_no(words)):
        if found:
            print(f"[Claude] Commands: {_as_text(found)}", flush=True)
        return (found, *split_voice(words))

    print(f"[Claude] No command for a change, only {words[:80]!r}: asking again", flush=True)
    try:
        second = json.loads(llm.text(client.messages.create(**{
            **request,
            "messages": [*request["messages"], {"role": "assistant", "content": reply or "(no reply)"},
                         {"role": "user", "content": CHECK}],
            "extra_body": llm.fast({"output_config": {"format": {"type": "json_schema", "schema": SCHEMA}}}),
        })))
        wanted = second["change"] and not only_asks
        new = read("\n".join(second["commands"]), known)[0]
        more, answer = read(second["reply"], known)
        new, answer = new + more, next((a.strip() for a in answer.split("VOICE|") if a.strip()), "")
    except (ValueError, KeyError, TypeError, AttributeError):       # declined, or cut short
        wanted, answer, new = True, "", []
    print(f"[Claude] Commands, asked again: {_as_text(new)}{'' if wanted else ' (no change wanted)'}", flush=True)
    if has(changes, new):
        return new, "", None
    if not wanted and not claims and (found or words):      # an ordinary answer, after all
        return (found, *split_voice(words))
    if wanted and answer and not re.search(r"\balready\b", answer, re.I):      # "it's already off the list" can be true
        if claims_change(answer) or _any((ON_LIST,), answer) or not _rest(answer):
            answer = NOTHING_CHANGED_TEXT
        elif not _says_no(answer):
            answer += " Nothing was changed."
    return new, answer or ("" if new or only_asks else NOTHING_CHANGED_TEXT), None


def _as_text(found):
    return ", ".join("|".join(c) for c in found) or "none"


def pretends(words, text):
    """For an answer nobody acted on: does it tell whoever said `text` that it
    was done? "I've taken it off" does. So does "Right away, sir", if that's all
    there is to "remove the bread too"."""
    change, follow_up = (re.search(rf"\b{p}", _plain(text)) for p in (CHANGE, FOLLOW_UP))
    if asks_for_no_change(text) or not (change or follow_up):
        return False
    return claims_change(words) or bool(change and OPENING.match(words)) and len(_rest(words).split()) < 2


# ── Saying what was done ──────────────────────────────────────────────────────
# Where a sentence turns to something else: "Removed milk, but butter isn't on the list"
TURN = re.compile(r",? (?:but|though|although|however|while|since),? |[;:(]| ?[—–] ?| - ")
OPENING = re.compile(rf"(?:{OPENERS}(?:\s*[,!.:;—–-]+\s*|\W*$))+", re.I)


def _rest(words):
    """The words without what they say was changed: "Butter isn't on the list",
    "You still have eggs"."""
    lines = []
    for line in words.split("\n"):
        kept = []
        for sentence in _sentences(line):
            if claims_change(sentence):
                parts = [p.strip(" ,.!)") for p in TURN.split(sentence)]
                kept += [f"{p}." for p in parts if NEGATIVE.search(_plain(p)) and not claims_change(p)]
            else:
                opening = OPENING.match(sentence)
                kept.append(sentence[opening.end() if opening else 0:])
        kept = [k[0].upper() + k[1:] for k in kept if re.search(r"\w", k)]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def tell(did, words=""):
    """What the user hears after a change: what was done (did: "Removed milk and
    eggs", as the sheet took it), then what else Claude had to say."""
    return " ".join([*(f"{d}." for d in did), _rest(words)]).strip()


def join(names):
    """ "milk, eggs and bread" """
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def with_commands(said, result):
    """A reply as Claude sees it later in the conversation: the commands that
    went with it (result["commands"], as read() gives them), then the words."""
    return "\n".join(["|".join(c) for c in result.get("commands") or []] + [said])
