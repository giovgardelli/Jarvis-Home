"""jarvis_core/commands.py: Claude's words never stand for a change that has no
command. ("Removed milk and eggs", and both were still there.)"""
import json
import types
import unittest

from helpers import fake_message, install_stubs

install_stubs()
from jarvis_core import commands  # noqa: E402

CHANGES = ("ADD_ITEM", "REMOVE_ITEM", "REMOVE_NUMBERS")

SAYS_IT_WAS_DONE = """Removed milk and eggs.
Milk and eggs are off the list.
Milk's gone.
Done — milk and eggs are gone.
Got it, took off the milk and eggs.
I've taken milk and eggs off the list.
I just removed milk and eggs for you.
I’ve removed milk and eggs.
Sure thing! Milk and eggs have been removed.
✅ Removed *milk* and *eggs*!
I'll take milk and eggs off the list.
Let me take those off for you.
Removing milk and eggs now.
Milk and eggs removed.
Milk was removed from your list.
Milk is no longer on your list.
There's nothing left on your list!
Milk isn't on the list anymore.
Sure, milk's gone 👍 Which eggs do you mean?
Milk: off the list!
Both removed!
Consider it done.
Your shopping list is now empty.
Added jam to the list.
Got it — added jam, butter, and rice.
Put jam on the list.
Put mac and cheese on the list.
I've put mac and cheese on the list.
Butter isn't there, I've put milk, eggs and rice on the list.
Swapped milk for oat milk.
Great — marked Water plants as completed today.
The dentist is done!
Dentist marked as done.
Moved the dentist to Friday.
I've set it for Friday.
I couldn't find butter, but I took off the milk.
VOICE|Milk and eggs are off the list.""".split("\n")

# The same without a word that says so: never an answer to "take milk off the list"
MAYBE = ["Jam is on the list!", "All clear!", "You're all set!", "Got it!", "Will do.", "Sorted 👍", "Milk is history.",
         "Bye bye, milk!", "Your wish is my command.", "No sweat, milk is history!", "You have milk and eggs on your list.", "No problem!",
         "You have no items on your list.", "",
         "Milk: sorted 👍 Which eggs do you mean?", "Farewell, milk! Butter isn't on the list."]

SAYS_NOTHING_OF_THE_KIND = """Butter isn't on the list.
There's no butter on your shopping list.
Nothing was removed, since butter isn't on the list.
Should I take both milks off the list?
Sorry, I can't help with that one.
Which milk do you mean, *whole or oat?*
I don't see butter, but there's peanut butter. Did you mean that? 🥜""".split("\n")

# To a question, or when nobody asked for a change
ANSWERS = """You have milk, eggs, bread, and coffee on your list.
Your shopping list is empty.
You're welcome!
I can only mark tasks as completed. New ones go in the Google Sheet.
If you want it removed, tell me which one.
Call the plumber, set up a visit, and put a bucket under it.
Adding insulation would help.
The dentist is due on Friday.""".split("\n")

NO_CHANGE_ASKED = """show me the list
read me the shopping list
our grocery list please
Kenz's tasks
what's on the list?
whats on the list
do we have milk?
did you remove the milk?
milk?
What's left? Thanks!
great, thank you Jarvis
no, never mind
nice, that's all
I need to see the whole shopping list
anything due today
tasks for tomorrow""".split("\n")

CHANGE_ASKED = """take milk off the list
can you remove the milk?
can you get the milk off there?
show me the list and remove milk
what's on the list and remove the milk
What's on the list? And remove the milk.
what's on the list, remove the milk
reset the list
we're out of jam
I got the milk
clear my shopping list
yes
ok
perfect
no
do it
no, the eggs""".split("\n")


class Claude:
    """Answers with the given replies in turn, and keeps what it was asked."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []
        self.messages = types.SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        self.asked.append(kwargs)
        return fake_message(self.replies.pop(0))


def again(*lines, reply="", change=True):
    """What Claude says when it's asked again."""
    return json.dumps({"change": change, "commands": lines, "reply": reply})


class TheWords(unittest.TestCase):
    def test_what_counts_as_saying_it_was_done(self):
        for words in SAYS_IT_WAS_DONE:
            self.assertTrue(commands.claims_change(words), words)
        for words in MAYBE + SAYS_NOTHING_OF_THE_KIND + ANSWERS:
            self.assertFalse(commands.claims_change(words), words)

    def test_what_asks_for_no_change(self):
        for text in NO_CHANGE_ASKED:
            self.assertTrue(commands.asks_for_no_change(text), text)
        for text in CHANGE_ASKED:
            self.assertFalse(commands.asks_for_no_change(text), text)

    def test_what_was_done_replaces_what_claude_says_was(self):
        for words, rest in (
                ("Got it! Milk and eggs are off the list. 🛒", ""),
                ("Removed milk, eggs, and bread, but butter and jam weren't on the list.", "Butter and jam weren't on the list."),
                ("I couldn't find butter, but I took off the eggs.", "I couldn't find butter."),
                ("Removed milk (butter wasn't on the list).", "Butter wasn't on the list."),
                ("Added — call the plumber by Friday.", ""),
                ("Marked the visit with Dr. Smith as done.", ""),
                ("Great — marked it as completed. It's next due January 10.", "It's next due January 10."),
                ("Sure, you have eggs left.", "You have eggs left."),
                ("Done!\n\nYou still have:\n• Eggs\n• Rice", "You still have:\n• Eggs\n• Rice"),
                ("Milk removed. Which eggs do you mean, brown or white?", "Which eggs do you mean, brown or white?")):
            self.assertEqual(commands.tell(["Removed milk"], words), f"Removed milk. {rest}".strip(), words)


class TheCommands(unittest.TestCase):
    def test_reading_them(self):
        for reply, found, words in (
                ("REMOVE_ITEM|milk\nREMOVE_ITEM|eggs\nBye.", [("REMOVE_ITEM", "milk"), ("REMOVE_ITEM", "eggs")], "Bye."),
                ("Gone. remove_items | milk, eggs", [("REMOVE_ITEM", "milk, eggs")], "Gone."),
                ("**REMOVE_ITEM|milk**\n- REMOVE_NUMBER: 1, 2", [("REMOVE_ITEM", "milk"), ("REMOVE_NUMBERS", "1, 2")], ""),
                ("VOICE|Milk's off. REMOVE_ITEM|milk", [("REMOVE_ITEM", "milk")], "VOICE|Milk's off."),
                ("REMOVE_ITEM|\nVOICE|Removed it.", [], "VOICE|Removed it."),
                ("ADD_ITEM|half-and-half\nADD_ITEM|Eggs (12)", [("ADD_ITEM", "half-and-half"), ("ADD_ITEM", "Eggs (12)")], ""),
                ("DELETE_ITEM|milk\nIt's gone.", [], "It's gone."),      # there's no such command
                ("Milk | eggs", [], "Milk | eggs")):
            self.assertEqual(commands.read(reply, CHANGES), (found, words), reply)

    def ask(self, claude, text="take milk off the list"):
        return commands.ask(claude, text, CHANGES, says_no=("NOT_FOUND",), others=("SHOW_ITEMS",), model="m", system="s",
                            extra_body={"x": 1}, messages=[{"role": "user", "content": text}])

    def test_with_its_command_nothing_is_asked_twice(self):
        claude = Claude("REMOVE_ITEM|milk\nRemoved.\nVOICE|Milk's off.")
        self.assertEqual(self.ask(claude), ([("REMOVE_ITEM", "milk")], "Removed.", "Milk's off."))
        self.assertEqual(len(claude.asked), 1)

    def test_words_without_a_command_go_back_to_claude(self):
        for words in SAYS_IT_WAS_DONE + MAYBE + ["SHOW_ITEMS|1\nWhat's left:", "DELETE_ITEM|milk"]:
            for text in ("take milk off the list", "yes", "we're out of milk", "the milk too", "I got the milk"):
                claude = Claude(words, again("REMOVE_ITEM|milk", reply="Removed."))
                self.assertEqual(self.ask(claude, text), ([("REMOVE_ITEM", "milk")], "", None), (text, words))
        first, second = claude.asked
        self.assertEqual([m["role"] for m in second["messages"]], ["user", "assistant", "user"])
        self.assertTrue(all(m["content"] for m in second["messages"]), "the API takes no empty ones")
        self.assertEqual((second["messages"][:1], second["system"]), (first["messages"], "s"))
        self.assertIn("nothing was changed", second["messages"][2]["content"])
        self.assertEqual(second["extra_body"]["output_config"]["format"]["type"], "json_schema")

    def test_a_no_or_a_question_back_goes_out_as_it_is(self):
        for words in SAYS_NOTHING_OF_THE_KIND:
            claude = Claude(words)
            self.assertEqual(self.ask(claude), ([], words, None))
            self.assertEqual(len(claude.asked), 1, words)
        for words in ("", "The moon is new to me."):
            self.assertEqual(self.ask(Claude(f"NOT_FOUND|moon\n{words}")), ([("NOT_FOUND", "moon")], words, None))
        for words in ("Milk's gone.", "Got it!"):
            self.assertEqual(self.ask(Claude(f"NOT_FOUND|moon\n{words}", again("REMOVE_ITEM|milk"))),
                             ([("REMOVE_ITEM", "milk")], "", None))

    def test_an_answer_stays_the_answer(self):
        for words in SAYS_NOTHING_OF_THE_KIND + ANSWERS:
            for text, times in (("what's on the list?", 1), ("thanks", 1), ("filter history", 2)):
                claude = Claude(f"SHOW_ITEMS|1\n{words}\nVOICE|In short.", again(reply="Something else.", change=False))
                self.assertEqual(self.ask(claude, text), ([("SHOW_ITEMS", "1")], words, "In short."), (text, words))
                self.assertLessEqual(len(claude.asked), times, (text, words))
        for words, times in (("Yes, milk is off the list.", 1), ("Yes, I removed it.", 2)):
            claude = Claude(words, again(reply="Yes, milk is off the list."))
            self.assertEqual(self.ask(claude, "did you remove the milk?"), ([], "Yes, milk is off the list.", None))
            self.assertEqual(len(claude.asked), times, words)
        self.assertEqual(self.ask(Claude("", again(reply="Milk and eggs.")), "what's left?"), ([], "Milk and eggs.", None))
        self.assertEqual(self.ask(Claude("", again()), "what's left?"), ([], "", None))

    def test_when_asking_again_doesnt_settle_it_nothing_is_confirmed(self):
        for second in ("Removed.", again(), again("REMOVE_ITEM|"), again("DELETE_ITEM|milk"), "[]", "null",
                       '{"change": true, "commands": null, "reply": ""}', '{"change": false, "commands": [], "reply": null}',
                       *(again(reply=r) for r in ("Milk's off the list.", "Done!", "Got it!", "It's on the list now."))):
            for first in ("Removed.", "Milk is history."):
                self.assertEqual(self.ask(Claude(first, second)), ([], commands.NOTHING_CHANGED_TEXT, None), second)
        for honest in ("Milk isn't on the list.", "Milk was already off the list.", "It's already marked as done."):
            self.assertEqual(self.ask(Claude("Removed.", again(reply=honest))), ([], honest, None))
        for reply in ("Milk is history.", "New tasks go in the Google Sheet."):
            self.assertEqual(self.ask(Claude("Sorted!", again(reply=reply))), ([], f"{reply} Nothing was changed.", None))
        self.assertEqual(self.ask(Claude("Done!", again("SHOW_ITEMS|1"))), ([("SHOW_ITEMS", "1")], "", None))

    def test_the_second_answer_can_be_untidy_too(self):
        for reply in ("Milk isn't on the list.\nVOICE|No milk there.", "VOICE|Milk isn't on the list."):
            self.assertEqual(self.ask(Claude("Done!", again(reply=reply))), ([], "Milk isn't on the list.", None))
        self.assertEqual(self.ask(Claude("Done!", again(reply="REMOVE_ITEM|milk"))), ([("REMOVE_ITEM", "milk")], "", None))

    def test_claude_sees_its_commands_in_the_conversation(self):
        result = {"response_text": "Removed milk and eggs.", "commands": [("REMOVE_ITEM", "milk"), ("REMOVE_ITEM", "eggs")]}
        self.assertEqual(commands.with_commands("Removed milk and eggs.", result),
                         "REMOVE_ITEM|milk\nREMOVE_ITEM|eggs\nRemoved milk and eggs.")
        self.assertEqual(commands.with_commands("Hi!", {"response_text": "Hi!"}), "Hi!")


if __name__ == "__main__":
    unittest.main()
