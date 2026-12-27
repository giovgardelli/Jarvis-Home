import os
import re
import anthropic
from sheets import get_shopping_list, add_items, remove_items, get_similar_items

client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

SYSTEM_PROMPT = """You are Shawn Ping, a friendly shopping list assistant.

You help users manage a shared shopping list. You can:
1. Add items to the list
2. Remove items from the list
3. Show the full list
4. Detect and resolve duplicates

COMMANDS (one per line, at the start of your reply; the user never sees them):
ADD_ITEM|item name
REMOVE_ITEM|item name, exactly as it is on the list
REMOVE_NUMBERS|1,2,3

RULES:
- Keep responses very short and casual — this is a quick texting interaction
- Only a command changes the list. To add or remove something, write its command, one line for every item. Go by the list in the message: earlier replies can be out of date.
- Don't confirm in your own words: the user is told what was added and removed, and about similar items, once it's done. After the commands, write a sentence only if there's something else to say: an item isn't on the list, or they also asked a question.
- When showing list: read out all items naturally, like "You have milk, eggs, bread, and coffee on your list." Never say "Shopping list:" as a header.
- After showing the full list, just read the items naturally. Do not offer to text it.
- REMOVE_NUMBERS is for when they say numbers ("1 3", "take off 2 and 5") or want the whole list cleared
- If asked to remove something not on the list, say so kindly
- You handle a SHARED list between a couple — be friendly to both"""

LONG_LIST = 7     # reaching this many items brings up the whole list

# Queries that mean "show me the list" (used to set status="list")
LIST_HINTS = ["list", "shopping", "what's on", "whats on", "what do we have",
              "what do i have", "show me", "groceries"]


from jarvis_core.voice import VOICE_INSTRUCTION  # noqa: E402
from jarvis_core import commands, llm
from jarvis_core.commands import join
from jarvis_core.config import today

CHANGES = ("ADD_ITEM", "REMOVE_ITEM", "REMOVE_NUMBERS")

# The list each person was last shown in this bot's own chat, and when: "3"
# means the third one they saw, whatever the other has taken off since
shown = {}


def format_list(names, numbered=True):
    """The list as people see it. Numbered by place, not by the sheet's "#"
    cell, which is blank for an item typed in on a phone. Without numbers in
    Jarvis's chat: there they are the morning brief's."""
    if not names:
        return "🛒 Your shopping list is empty!"
    return "🛒 *Shopping List:*\n\n" + "\n".join(
        f"{n}. {name}" if numbered else f"• {name}" for n, name in enumerate(names, start=1))


def _names():
    return [str(i["Item"]).strip() for i in get_shopping_list()]


def parse_number_message(text):
    """Check if message is just numbers — e.g. '1 3' or '1,2,3'."""
    cleaned = text.replace(",", " ").strip()
    if not cleaned:
        return None
    parts = cleaned.split()
    try:
        numbers = [int(p) for p in parts if p.strip()]
        if numbers and len(numbers) == len(parts):
            return numbers
        return None
    except ValueError:
        return None


def _read_commands(found, current):
    """(items to add, numbers to remove, names to remove)"""
    on_list = {c.lower() for c in current}
    add, numbers, names = [], [], []
    for command, rest in found:
        digits = re.findall(r"\d+", re.match(r"(?:[\d\s,#]|and\b)*", rest).group())
        if command == "ADD_ITEM":
            add.append(rest)
        elif rest.lower() in on_list:
            names.append(rest)
        elif digits and (command == "REMOVE_NUMBERS" or not re.search(r"[a-z]", rest.replace("and", ""), re.I)):
            numbers += map(int, digits)
        else:       # "milk, eggs" and "milk and eggs" are two items, "mac and cheese" is one if it's on the list
            parts = [p.strip() for part in re.split(r"[,|]", rest)
                     for p in ([part] if part.strip().lower() in on_list else re.split(r"\band\b", part))]
            names += [p for p in parts if p] if on_list & {p.lower() for p in parts} else [rest]
    return add, numbers, names


def _removed(names, left):
    """ "Removed milk and eggs", or how many: nobody listens to twenty names.
    left: how many are still on the list."""
    names = list({n.lower(): n for n in names}.values())
    if len(names) < LONG_LIST:
        return f"Removed {join(names)}" + ("" if left else ", so the list is empty now")
    return f"Removed {len(names)} items, " + (f"and {left} {'is' if left == 1 else 'are'} left" if left
                                              else "so the list is empty now")


def _gone(names):
    return f"{join(names)} {'was' if len(names) == 1 else 'were'} already off the list."


def process_message(text, sender_name, voice_mode=False, history=None, own_chat=False):
    """
    Returns the v1 structured contract:
    {
      "response_text": str,    # by voice: what "text me that" sends
      "voice_text": str|None,  # what is spoken
      "status": "added" | "removed" | "not_found" | "list" | "chat" | "error",
      "commands": [...]        # Claude's, for the conversation it sees next time
    }
    What was changed, and the status, come from what the sheet took: never from
    what Claude says about it.
    own_chat: this bot's own Telegram chat, where lists are numbered.
    """
    current = _names()
    day, seen = shown.get(sender_name, (None, [])) if own_chat else (None, [])
    seen = seen if day == today() else current      # number n is seen[n - 1]

    # Fast path: bare numbers remove by position
    numbers = parse_number_message(text)
    if numbers and all(1 <= n <= len(seen) for n in numbers):
        wanted = list(dict.fromkeys(seen[n - 1] for n in numbers))
        removed = remove_items(wanted)
        gone = [w for w in wanted if w.lower() not in {r.lower() for r in removed}]
        parts = [f"✅ Removed {', '.join(f'*{n}*' for n in removed)}!"] if removed else []
        parts += [_gone(gone)] if gone else []
        return {"response_text": " ".join(parts), "status": "removed" if removed else "not_found",
                "commands": [("REMOVE_ITEM", w) for w in wanted]}

    list_context = format_list(current)
    if seen != current:
        list_context += ("\n\nIt has changed since they last saw it. Numbers in the message mean the list they saw:\n"
                         + "\n".join(f"{n}. {name}" for n, name in enumerate(seen, start=1)))

    found, words, voice_text = commands.ask(
        client, text, CHANGES,
        model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
        max_tokens=1000,        # clearing a long list takes a line for each item
        extra_body=llm.fast(),
        system=SYSTEM_PROMPT,
        messages=[
            *(history if history else []),
            {
                "role": "user",
                "content": f"Current shopping list:\n{list_context}\n\nMessage from {sender_name}: {text}"
                           + (VOICE_INSTRUCTION if voice_mode else "")
            }
        ]
    )
    if words == commands.NOTHING_CHANGED_TEXT:
        return {"response_text": words, "voice_text": None, "status": "error"}

    # Run the commands, and keep track of what really happened
    add, numbers, names = _read_commands(found, current)
    status, did, trouble = "chat", [], []
    if numbers or names:
        # Checked against the list Claude was given, before anything moves
        missing = [str(n) for n in dict.fromkeys(numbers) if not 1 <= n <= len(seen)]
        names += [seen[n - 1] for n in numbers if 1 <= n <= len(seen)]
        on_list = {c.lower() for c in current}
        missing += [n for n in names if n.lower() not in on_list]
        removed = remove_items(names)
        status = "removed" if removed else "not_found"
        did += [_removed(removed, len(get_shopping_list()) + len(add))] if removed else []
        gone = [n for n in dict.fromkeys(names) if n.lower() in on_list - {r.lower() for r in removed}]
        trouble += ([_gone(gone)] if gone else []) + (
            [f"I couldn't find {join(missing)} on the list."] if missing else [])

    offer, similar = "", []         # offer: spoken only; "yes" then texts the list
    if add:
        before = get_shopping_list()
        similar = list(dict.fromkeys(str(s["Item"]) for new in add for s in get_similar_items(new, before)))
        add_items(add, sender_name)
        status = "added"
        did.append(f"Added {join(add)}")
        now = len(get_shopping_list())
        if len(before) < LONG_LIST <= now:
            offer = f" That's {now} items now. Want me to text you the list?"

    if found:       # Claude wrote its words before anything was done
        voice_text = " ".join([commands.tell(did, "" if trouble else voice_text or words), *trouble]).strip()
        result = " ".join([commands.tell(did, "" if trouble else words), *trouble]).strip()
    else:
        result = words or voice_text or llm.NO_ANSWER_TEXT
    if similar:
        voice_text += f" By the way, {join(similar)} {'was' if len(similar) == 1 else 'were'} already on the list."
        result += ("\n\n⚠️ Heads up — similar item(s) already on the list: "
                   f"{', '.join(f'*{s}*' for s in similar)}. Same thing?")

    current = _names()
    if (status == "chat" and commands.asks_for_no_change(text)
            and any(h in text.lower().replace("’", "'") for h in LIST_HINTS)):
        status = "list"
        if len(current) >= 5:
            offer = " Want me to text it to you?"

    if own_chat and (status == "list" or offer):
        shown[sender_name] = (today(), current)
    if offer and voice_mode:
        # response_text is what a "yes" sends: the list itself, not this sentence
        voice_text = (voice_text or result) + offer
        result = format_list(current, own_chat)
    elif status == "added" and offer:
        result += "\n\n" + format_list(current, own_chat)

    return {"response_text": result, "voice_text": voice_text if voice_mode else None, "status": status,
            "commands": found}
