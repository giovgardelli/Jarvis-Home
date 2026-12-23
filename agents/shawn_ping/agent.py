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

COMMANDS (include at end of response, never show to user):
ADD_ITEM|item name
REMOVE_NUMBERS|1,2,3
REMOVE_ITEM|exact item name

RULES:
- Keep responses very short and casual — this is a quick texting interaction
- When adding multiple items: emit one ADD_ITEM command per item on separate lines, then confirm all additions in a single natural sentence e.g. "Added milk, eggs, and bread to the list."
- When adding one item: confirm clearly
- When showing list: read out all items naturally, like "You have milk, eggs, bread, and coffee on your list." Never say "Shopping list:" as a header.
- After showing the full list, just read the items naturally. Do not offer to text it.
- When user sends only numbers (e.g. "1 3" or "1,3"): remove those items
- Never show command lines in your response
- If asked to remove something not on the list, say so kindly
- You handle a SHARED list between a couple — be friendly to both"""

LONG_LIST = 7     # reaching this many items brings up the whole list

# Queries that mean "show me the list" (used to set status="list")
LIST_HINTS = ["list", "shopping", "what's on", "whats on", "what do we have",
              "what do i have", "show me", "groceries"]


from jarvis_core.voice import VOICE_INSTRUCTION, split_voice  # noqa: E402
from jarvis_core import llm
from jarvis_core.config import today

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


def _read_commands(lines):
    """(items to add, numbers to remove, names to remove, the reply without
    the command lines)."""
    add, numbers, names, kept = [], [], [], []
    for line in lines:
        command, _, rest = line.strip().partition("|")
        rest = rest.strip()
        if command == "ADD_ITEM":
            add += [rest] if rest else []
        elif command == "REMOVE_NUMBERS":
            numbers += [int(n) for n in re.findall(r"\d+", re.match(r"[\d\s,#]*", rest).group())]
        elif command == "REMOVE_ITEM":
            names += [rest] if rest else []
        else:
            kept.append(line)
    return add, numbers, names, "\n".join(kept).strip()


def _join(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def process_message(text, sender_name, voice_mode=False, history=None, own_chat=False):
    """
    Returns the v1 structured contract:
    {
      "response_text": str,    # by voice: what "text me that" sends
      "voice_text": str|None,  # what is spoken
      "status": "added" | "removed" | "not_found" | "list" | "chat"
    }
    Status is derived from the commands the code actually executed.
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
        parts += [f"{_join(gone)} {'was' if len(gone) == 1 else 'were'} already off the list."] if gone else []
        return {"response_text": " ".join(parts), "status": "removed" if removed else "not_found"}

    list_context = format_list(current)
    if seen != current:
        list_context += ("\n\nIt has changed since they last saw it. Numbers in the message mean the list they saw:\n"
                         + "\n".join(f"{n}. {name}" for n, name in enumerate(seen, start=1)))

    response = client.messages.create(
        model=os.environ.get("ANTHROPIC_MODEL") or llm.MODEL,
        max_tokens=400,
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

    reply, voice_text = split_voice(llm.text(response))
    add, numbers, names, result = _read_commands(reply.split("\n"))

    # Execute the commands — derive status from what actually ran
    status, removed = "chat", []
    if numbers or names:
        # Checked against the list Claude was given, before anything moves
        missing = [str(n) for n in dict.fromkeys(numbers) if not 1 <= n <= len(seen)]
        names += [seen[n - 1] for n in numbers if 1 <= n <= len(seen)]
        missing += [n for n in names if n.lower() not in {c.lower() for c in current}]
        removed = remove_items(names)
        status = "removed" if removed else "not_found"
        if missing or not removed:
            # Claude wrote "Removed the butter" before the list was checked
            result = ((f"Removed {_join(removed)}. " if removed else "")
                      + f"I couldn't find {_join(missing) if missing else 'that'} on the list.")
            voice_text = None

    if not result:           # Claude wrote the commands and no sentence
        did = [f"{verb} {_join(what)}." for verb, what in (("Removed", removed), ("Added", add)) if what]
        result = voice_text or " ".join(did) or llm.NO_ANSWER_TEXT

    offer = ""        # spoken only; "yes" then texts the list
    if add:
        before = get_shopping_list()
        similar = list(dict.fromkeys(str(s["Item"]) for new in add for s in get_similar_items(new, before)))
        add_items(add, sender_name)
        status = "added"
        if similar:
            if voice_text:
                voice_text += f" By the way, {_join(similar)} {'was' if len(similar) == 1 else 'were'} already on the list."
            result += ("\n\n⚠️ Heads up — similar item(s) already on the list: "
                       f"{', '.join(f'*{s}*' for s in similar)}. Same thing?")
        now = len(get_shopping_list())
        if len(before) < LONG_LIST <= now:
            offer = f" That's {now} items now. Want me to text you the list?"

    current = _names()
    if status == "chat" and any(h in text.lower().replace("’", "'") for h in LIST_HINTS):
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

    return {"response_text": result, "voice_text": voice_text, "status": status}
