"""Is this a question? "Did you stop the music?" is to be answered, not carried
out. For the rules that act on words without asking Claude: music, timers, the
thermostat (Ray Mote) and fare tracking (Miles Ahead)."""
import re

# "Is it possible to…", "see if you can…", "why don't you…" and "will you…" are
# requests, however politely asked
QUESTION = re.compile(
    r"(?!.*\b(?:(?:possible|able|way) to|if you (?:can|could|would)|if it(?:'s| is) possible)\b)"
    r"(?:(?:hey|ok|okay|so|and|but|well|please|jarvis|ray|miles)[, ]+)*"
    r"(?:(?:is|isn't|are|aren't|was|wasn't|were|did|didn't|does|doesn't|has|hasn't|have (?:you|we|i)|do (?:i|we)"
    r"|should|shouldn't|(?:will|would) (?!you\b)\w+|which|who|who's|whose|where|where's|why(?! don't| not)"
    # Not "what about 70?", "what a song, turn it up", "when I get home…"
    r"|what(?:'s)?(?! (?:about|if|an?|do you say)\b)|when(?:'s| (?:did|do|does|will|is|was|are|should|can)\b)"
    r"|how (?:warm|hot|cold|cool|high|low|long|much|many|often|do|did|does))\b"
    # "Can you tell me if…", "I want to know what…", "I was wondering whether…":
    # only at the start. "A timer for 10 minutes to check if it's done" is a request
    r"|(?:(?:can|could|would|will|do) you |(?:please|just|go|go and|let me) "
    r"|i(?:'d| would)? (?:want|need|like) to |i(?:'m| am| was)? )*"
    r"(?:tell me|check|know|see|find out|remember|wonder|wondering) (?:if|whether|what|why|how)\b)")


def is_question(text):
    return QUESTION.match(text.lower().replace("’", "'").strip()) is not None
