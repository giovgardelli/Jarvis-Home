"""Will Due and Shawn Ping against an in-memory Google Sheet: what is written,
and that a reply never claims something the sheet didn't take."""
import json
import os
import types
import unittest
from datetime import date
from unittest import mock

from helpers import AGENTS, FakeSheet, fake_message, install_stubs, isolated_modules, load_file


def load(agent, handle, sheet):
    """(agent.py, sheets.py) with the worksheet replaced and Claude's reply set
    through agent.reply: a text, or one for each time it's asked."""
    install_stubs()
    os.environ.setdefault("ANTHROPIC_API_KEY", "test")
    path = os.path.join(AGENTS, agent)
    with isolated_modules(path=path, drop=("sheets", "agent")):
        import sheets
        setattr(sheets, handle, lambda: sheet)
        module = load_file(os.path.join(path, "agent.py"), f"{agent}_agent_lists_test")
    module.asked = []

    def create(**kwargs):
        module.asked.append(kwargs["messages"][-1]["content"])
        return fake_message(module.reply if isinstance(module.reply, str) else module.reply.pop(0))
    module.client = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
    return module, sheets


class ToDoList(unittest.TestCase):
    # As it was before the Due Date column; today is Tuesday December 22
    HEADERS = ["ID", "Task", "Owner", "Priority", "Priority Score", "Added By", "Date Added", "Status"]

    def setUp(self):
        self.sheet = FakeSheet(self.HEADERS, [
            [1, "Call dentist", "Gio", "Urgent", 1, "Gio", "12/20/2026", "Pending"],
            [2, "Book flights", "Kenz", "This week", 2, "Kenz", "12/18/2026", "Pending"],
            [3, "Plan the trip", "Shared", "Next few weeks", 3, "Gio", "12/12/2026", "Pending"],
            [4, "Sort photos", "Gio", "No rush", 5, "Gio", "12/01/2026", "Pending"],
            [5, "Old errand", "Gio", "Urgent", 1, "Gio", "12/01/2026", "Done"],
            [6, "Renew passport", "Gio", "This month", 4, "Gio", "12/01/2026", "Pending"],
        ])
        self.agent, self.sheets = load("will_due", "_tasks", self.sheet)
        for module in (self.agent, self.sheets, self.agent.task_list):
            patch = mock.patch.object(module, "today", lambda: date(2026, 12, 22))
            patch.start()
            self.addCleanup(patch.stop)

    def say(self, text, reply="ok", sender="Gio", **kw):
        self.agent.reply = reply
        return self.agent.process_message(text, sender, **kw)

    def chat(self, text, reply="ok", sender="Gio"):
        """In Will Due's own chat."""
        return self.say(text, reply, sender, own_chat=True)["response_text"]

    def cells(self, task):
        return next(dict(zip(self.sheet.headers, r)) for r in self.sheet.rows if r[1] == task)

    def status(self, task):
        return self.cells(task)["Status"]

    # ── what is written ──
    def test_commands_change_the_sheet(self):
        out = self.say("I called the dentist", "COMPLETE_TASKS|1\nGot it! ✅")
        self.assertEqual((out["status"], out["response_text"]), ("completed", "Marked Call dentist as done."))
        self.assertEqual(self.status("Call dentist"), "Done")
        self.say("undo that", "Reopened.\nREOPEN_TASK|1")
        self.assertEqual(self.status("Call dentist"), "Pending")
        self.say("delete the photos one and the trip", "Gone.\nDELETE_TASK|4\nDELETE_TASK|3")
        self.assertEqual([r[0] for r in self.sheet.rows], [1, 2, 5, 6])

    def test_nothing_is_claimed_that_the_sheet_didnt_take(self):
        nothing = "I couldn't find that on the list, so nothing was changed."
        for command in ("COMPLETE_TASKS|9", "DELETE_TASK|9", "REOPEN_TASK|9", "SET_DUE|9|2026-12-25", "SET_DUE|1|Friday"):
            out = self.say("x", f"Done! ✅\n{command}\nVOICE|All done.", voice_mode=True)
            self.assertEqual((out["status"], out["response_text"], out["voice_text"]),
                             ("not_found", nothing, None), command)
        out = self.say("x", "Both done! ✅\nCOMPLETE_TASKS|1,9")
        self.assertEqual(out["response_text"], "Marked Call dentist as done. I couldn't find the rest on the list.")
        out = self.say("x", "COMPLETE_TASKS|2\nTASK_NOT_FOUND|moon\nBoth done! ✅\nVOICE|Both done.", voice_mode=True)
        self.assertEqual([out["status"], out["response_text"], out["voice_text"]],
                         ["not_found"] + ["Marked Book flights as done. I couldn't find moon on the list."] * 2)

    def test_done_without_a_command_is_checked_first(self):
        right = json.dumps({"change": True, "commands": ["COMPLETE_TASKS|1", "SET_DUE|4|2026-12-25"], "reply": ""})
        out = self.say("dentist is done, photos can wait until Friday", ["Done! Dentist ticked off, photos moved.", right])
        self.assertEqual((out["status"], out["response_text"]),
                         ("moved", "Marked Call dentist as done. Sort photos is now due Friday December 25."))
        self.assertEqual((self.status("Call dentist"), self.cells("Sort photos")["Due Date"]), ("Done", "12/25/2026"))
        out = self.say("delete the trip", ["Deleted!"] * 2)
        self.assertEqual((out["status"], out["response_text"]), ("error", self.agent.commands.NOTHING_CHANGED_TEXT))
        self.assertEqual(self.status("Plan the trip"), "Pending")

    def test_what_was_added_is_said_with_whose_it_is_and_when(self):
        for line, said in (("Buy stamps|Kenz|2026-12-25|Gio", "Added Buy stamps for Kenz, due Friday December 25."),
                           ("Clean up|shared|2026-12-23|Gio", "Added Clean up as a shared task, due tomorrow."),
                           ("Pay the rent|gio|2026-12-22|Gio", "Added Pay the rent, due today."),
                           ("Learn Greek|Gio|2028-01-05|Gio", "Added Learn Greek, due Wednesday January 5, 2028.")):
            self.assertEqual(self.say("add it", f"ADD_TASK|{line}\nAdded it for Friday.")["response_text"], said)

    def test_a_command_without_a_sentence_is_still_answered(self):
        for reply, said in (("COMPLETE_TASKS|1", "Marked Call dentist as done."),
                            ("ADD_TASK|Buy stamps|Gio|none|Gio", "Added Buy stamps."),
                            ("SET_DUE|4|2026-12-25", "Sort photos is now due Friday December 25."),
                            ("SET_DUE|4|none", "Sort photos has no due date now."),
                            ("TASK_NOT_FOUND|moon", "I couldn't find moon on the list."),
                            ("COMPLETE_TASKS|2,3", "Marked Book flights and Plan the trip as done."),
                            ("", self.agent.commands.NOTHING_CHANGED_TEXT)):
            self.assertEqual(self.say("x", reply)["response_text"], said)
        for reply in ("SHOW_TASKS|99", ""):
            self.assertEqual(self.say("what's left?", reply)["response_text"], self.agent.llm.NO_ANSWER_TEXT)

    def test_only_the_ids_at_the_start_of_a_command_count(self):
        self.say("x", "Done.\nCOMPLETE_TASKS|1, 3 (call 2 plumbers)")
        self.assertEqual([self.status(t) for t in ("Call dentist", "Plan the trip", "Book flights")],
                         ["Done", "Done", "Pending"])

    # ── due dates ──
    def test_a_due_date_is_kept_in_a_column_of_its_own(self):
        self.say("add buy stamps by Friday", "Added!\nADD_TASK|Buy stamps|Kenz|2026-12-25|Gio")
        self.assertEqual(self.sheet.headers, [*self.HEADERS, "Due Date"], "added to an older sheet by itself")
        self.assertEqual(self.sheet.rows[-1], [7, "Buy stamps", "Kenz", "This week", 2, "Gio", "12/22/2026",
                                               "Pending", "12/25/2026"])
        self.say("no rush for that", "Sure.\nSET_DUE|7|none")
        self.assertEqual([self.cells("Buy stamps")[c] for c in ("Priority", "Priority Score", "Due Date")],
                         ["No rush", 5, ""])

    def test_a_sheet_laid_out_differently_works_too(self):
        self.sheet.headers = ["Task", "Due Date", "Status", "ID", "Notes", "Owner", "Added By", "Date Added"]
        self.sheet.rows = [["Call dentist", "12/24/2026", "", 3, "ask for Sam", "Gio", "", ""]]
        self.say("add buy stamps", "Added!\nADD_TASK|Buy stamps")
        self.assertEqual(self.sheet.rows[-1], ["Buy stamps", "", "Pending", 4, "", "Gio", "Gio", "12/22/2026"])
        self.say("x", "ok\nCOMPLETE_TASKS|3")
        self.assertEqual(self.sheet.rows[0], ["Call dentist", "12/24/2026", "Done", 3, "ask for Sam", "Gio", "", ""])

    def test_older_tasks_get_a_date_from_when_they_were_added(self):
        self.assertEqual({t["task"]: t["due"] for t in self.agent._pending()}, {
            "Call dentist": "2026-12-20", "Book flights": "2026-12-25", "Plan the trip": "2026-12-26",
            "Renew passport": "2026-12-31", "Sort photos": None})
        self.say("move the passport to February 1st", "Moved.\nSET_DUE|6|2027-02-01")
        self.assertEqual(self.agent._pending()[-2]["due"], "2027-02-01", "a real date wins")

    def test_claude_gets_a_calendar_and_every_date_in_words(self):
        self.say("what's up")
        asked = self.agent.asked[-1]
        self.assertIn("Today is Tuesday 2026-12-22. Then: Wed 2026-12-23, Thu 2026-12-24, Fri 2026-12-25,", asked)
        self.assertIn("Last day of this week: 2026-12-27, of next week: 2027-01-03, of this month: 2026-12-31.", asked)
        self.assertIn("ID:1 | Task:Call dentist | Owner:Gio | Due:overdue since Sun Dec 20\n"
                      "ID:2 | Task:Book flights | Owner:Kenz | Due:Fri Dec 25 (in 3 days)\n", asked)
        self.assertIn("ID:4 | Task:Sort photos | Owner:Gio | Due:no date\n"
                      "ID:5 | Task:Old errand | Owner:Gio | Done\n", asked)
        self.agent.today = lambda: date(2026, 12, 26)       # a Saturday
        self.assertIn("Last day of this week: 2027-01-03, of next week: 2027-01-10", self.agent._calendar())

    # ── rows typed into the sheet ──
    def test_a_new_task_never_reuses_an_id(self):
        self.sheets.get_tasks()     # cached before a row is typed into the sheet
        self.sheet.rows.append([7, "Typed in by hand", "Gio", "", "", "", "", "Pending"])
        self.say("add buy stamps", "Added!\nADD_TASK|Buy stamps|Gio|none|Gio")
        self.assertEqual(self.sheet.rows[-1][:2], [8, "Buy stamps"])

    def test_a_row_typed_in_without_an_id_gets_one(self):
        self.sheet.rows += [["", "", "", "", "", "", "", ""], ["", "Typed in by hand", "", "", "", "", "", ""],
                            [2, "Typed in too", "Gio", "", "", "", "", ""]]
        self.assertEqual([t["task"] for t in self.agent._pending()][-2:], ["Typed in by hand", "Typed in too"])
        self.assertEqual([r[0] for r in self.sheet.rows], [1, 2, 3, 4, 5, 6, "", 7, 8])
        self.say("x", "Done.\nCOMPLETE_TASKS|7")
        self.assertEqual([self.status(t) for t in ("Typed in by hand", "Typed in too")], ["Done", ""])

    # ── lists ──
    def test_claude_picks_the_tasks_and_code_writes_the_list(self):
        out = self.say("what do I have", "Here's your week:\nSHOW_TASKS|6,1,4,3")
        self.assertEqual(out["response_text"], "Here's your week:\n\n"
                         "📋 *Overdue*\n• Call dentist — since Sun Dec 20\n\n"
                         "*Next 7 days*\n• Plan the trip — Sat Dec 26 (shared)\n\n"
                         "*Later*\n• Renew passport — Thu Dec 31\n\n"
                         "*No date*\n• Sort photos")
        self.assertEqual((out["status"], [t["id"] for t in out["tasks"]]), ("list", [1, 3, 6, 4]))

    def test_a_list_after_a_change_shows_what_is_left(self):
        out = self.say("dentist done, what's left?", "Done! Left:\nCOMPLETE_TASKS|1\nSHOW_TASKS|1,3")
        self.assertEqual((out["status"], [t["id"] for t in out["tasks"]]), ("completed", [3]))

    def test_an_overview_needs_no_claude_call(self):
        def names(text, sender="Gio"):
            out = self.agent.list_tasks(text, sender)
            self.assertEqual(out["status"], "list")
            return [t["task"] for t in out["tasks"]]
        gio = ["Call dentist", "Plan the trip"]
        self.assertEqual(names("what do I have this week"), gio)
        self.assertEqual(names("what do I have today"), ["Call dentist"])
        self.assertEqual(names("what do I have this week", "Kenz"), ["Book flights", "Plan the trip"])
        self.assertEqual(names("what do I have to do"), [*gio, "Renew passport", "Sort photos"])
        self.assertEqual(names("what's on Kenz's list"), ["Book flights", "Plan the trip"])
        self.assertEqual(names("What’s on Kenz’s list?"), ["Book flights", "Plan the trip"], "an iPhone's apostrophe")
        self.assertEqual(names("what's on our list this week"), ["Call dentist", "Book flights", "Plan the trip"])
        for everyone in ("show me everything", "show all tasks", "what's on her list"):
            self.assertEqual(len(names(everyone)), 5, everyone)
        self.assertEqual(self.agent.list_tasks("what's due today", "Kenz")["response_text"], "Nothing due today! 🎉")
        self.assertEqual(self.agent.asked, [])

    # ── numbers ──
    def test_a_number_means_the_list_that_was_shown(self):
        shown = self.chat("my tasks", "Here you go:\nSHOW_TASKS|1,4,6")
        self.assertIn("#1 Call dentist — since Sun Dec 20", shown)
        self.assertIn("#2 Renew passport — Thu Dec 31", shown)
        self.assertTrue(shown.endswith("#3 Sort photos\n\n" + self.agent.task_list.HOW_TO_TICK_OFF))
        # Kenz adds one in between, and another chat sees other numbers
        self.say("add pay the rent, today", "Added.\nADD_TASK|Pay the rent|Gio|2026-12-22|Kenz", sender="Kenz")
        self.chat("my tasks", "Yours:\nSHOW_TASKS|2", sender="Kenz")
        self.assertEqual(self.chat("2"), "✅ Done: Renew passport.")
        self.assertEqual(self.chat("mark 1 and 3 done"), "✅ Done: Call dentist, Sort photos.")
        self.assertEqual(self.chat("1", sender="Kenz"), "✅ Done: Book flights.")
        self.assertEqual(len(self.agent.asked), 3, "ticking off needs no Claude call")

    def test_a_number_nobody_was_shown_is_never_guessed(self):
        asked = self.chat("2")
        self.assertTrue(asked.startswith("Which ones do you mean? Send me the numbers from this list:\n\n📋 *Overdue*\n#1"))
        self.assertNotIn("Book flights", asked, "that's Kenz's")
        self.assertEqual(self.chat("9"), asked, "nor is one that isn't on it")
        self.assertEqual(self.chat("2"), "✅ Done: Plan the trip.")
        self.sheet.rows = []
        self.sheets.cache.refresh()
        self.assertEqual(self.chat("1"), "I couldn't find that on the list, so nothing was changed.")
        self.assertEqual(self.chat("7"), "Nothing on the list — you're all caught up! 🎉")

    def test_claude_is_told_which_id_a_number_is(self):
        self.chat("my tasks", "Here you go:\nSHOW_TASKS|4,6")
        self.chat("move 2 to Friday", "SET_DUE|4|2026-12-25")
        self.assertIn("Numbers in the message: 1 = ID 6, 2 = ID 4\n\nMessage: move 2 to Friday", self.agent.asked[-1])
        self.say("move 2 to Friday", "Which one is that?")
        self.assertNotIn("Numbers in the message", self.agent.asked[-1], "in Jarvis's chat they're the brief's")

    def test_a_numbered_brief_item_is_ticked_off_by_its_exact_name(self):
        self.sheet.rows.insert(0, [7, "Buy a gift", "Kenz", "", "", "", "", ""])
        self.sheet.rows.append([8, "Buy a gift", "Gio", "", "", "", "", ""])
        out = self.agent.complete_tasks(["Buy a gift", "Plan the trip"], "Gio")
        self.assertEqual((out["status"], [r[7] for r in self.sheet.rows]),
                         ("completed", ["", "Pending", "Pending", "Done", "Pending", "Done", "Pending", "Done"]))
        out = self.agent.complete_tasks(["Buy a boat"], "Gio")
        self.assertEqual((out["status"], out["response_text"]),
                         ("not_found", "I couldn't find that on the list, so nothing was changed."))
        self.assertEqual(self.agent.asked, [])


class ShoppingList(unittest.TestCase):
    HEADERS = ["#", "Item", "Added By", "Date"]

    def setUp(self):
        self.sheet = FakeSheet(self.HEADERS, [])
        self.agent, self.sheets = load("shawn_ping", "_list", self.sheet)
        self.fill("milk", "eggs", "bread", "steak", "rice")

    def fill(self, *items):
        self.sheet.rows = [[n, item, "Gio", "12/01/2026"] for n, item in enumerate(items, 1)]
        self.sheet.writes = 0
        self.sheets.cache.refresh()

    def say(self, text, reply="ok", voice=True):
        self.agent.reply = reply
        return self.agent.process_message(text, "Gio", voice_mode=voice)

    def chat(self, text, reply="ok", who="Gio"):
        """In Shawn's own chat."""
        self.agent.reply = reply
        return self.agent.process_message(text, who, own_chat=True)["response_text"]

    def items(self):
        self.assertEqual([r[0] for r in self.sheet.rows], list(range(1, len(self.sheet.rows) + 1)), "numbered 1, 2, 3…")
        return [r[1] for r in self.sheet.rows]

    def test_a_command_without_a_sentence_is_still_answered(self):
        for reply, said in (("ADD_ITEM|jam", "Added jam."), ("REMOVE_ITEM|eggs\nREMOVE_NUMBERS|1", "Removed milk and eggs."),
                            ("REMOVE_ITEM|rice\nADD_ITEM|pasta", "Removed rice. Added pasta."),
                            ("REMOVE_ITEM|bread\nREMOVE_ITEM|steak\nREMOVE_ITEM|jam\nREMOVE_ITEM|pasta",
                             "Removed bread, steak, jam and pasta, so the list is empty now."),
                            ("", self.agent.commands.NOTHING_CHANGED_TEXT)):
            self.assertEqual(self.say("x", reply)["response_text"], said)
        self.assertEqual(self.say("what's on it?", "")["response_text"], self.agent.llm.NO_ANSWER_TEXT)

    def test_every_item_is_added_when_the_list_gets_long(self):
        out = self.say("add jam, salt, oil and figs",
                       "Added jam, salt, oil and figs.\nADD_ITEM|jam\nADD_ITEM|salt\nADD_ITEM|oil\nADD_ITEM|figs\n"
                       "VOICE|Added all four.")
        self.assertEqual(self.items()[5:], ["jam", "salt", "oil", "figs"])
        self.assertEqual(self.sheet.writes, 1, "one write, however many items")
        self.assertEqual(out["voice_text"],
                         "Added jam, salt, oil and figs. That's 9 items now. Want me to text you the list?")
        self.assertIn("• figs", out["response_text"], "what a yes sends is the list, not the question")
        out = self.say("add soap", "Added soap.\nADD_ITEM|soap\nVOICE|Added soap.")
        self.assertEqual(out["voice_text"], "Added soap.", "offered once, on reaching 7")

    def test_on_telegram_the_long_list_is_in_the_reply(self):
        reply = self.chat("add jam and salt", "Added both.\nADD_ITEM|jam\nADD_ITEM|salt")
        self.assertTrue(reply.startswith("Added jam and salt.\n\n🛒 *Shopping List:*\n\n1. milk\n"), reply)
        self.assertIn("7. salt", reply)
        self.fill("milk", "eggs", "bread", "steak", "rice")
        out = self.say("add jam and salt", "Added both.\nADD_ITEM|jam\nADD_ITEM|salt", voice=False)
        self.assertIn("• milk\n", out["response_text"], "in Jarvis's chat the numbers are the brief's")

    def test_a_number_means_the_list_they_last_saw(self):
        self.chat("what's on the list", "You have milk, eggs, bread, steak and rice.")
        self.chat("got the milk", "Nice.\nREMOVE_ITEM|milk", who="Kenz")
        self.assertEqual(self.chat("1 3"), "✅ Removed *bread*! milk was already off the list.")
        self.assertEqual(self.chat("1"), "milk was already off the list.")
        self.chat("take off 4, please", "Done.\nREMOVE_NUMBERS|4")
        self.assertIn("Current shopping list:\n🛒 *Shopping List:*\n\n1. eggs\n2. steak\n3. rice\n\nIt has changed since "
                      "they last saw it. Numbers in the message mean the list they saw:\n1. milk\n2. eggs\n",
                      self.agent.asked[-1])
        self.assertEqual(self.items(), ["eggs", "rice"])
        self.assertEqual(self.chat("1", who="Kenz"), "✅ Removed *eggs*!", "nothing shown: as it is now")
        with mock.patch.object(self.agent, "today", lambda: date(2099, 1, 1)):
            self.assertEqual(self.chat("1"), "✅ Removed *rice*!", "nor today")

    def test_numbers_in_a_sentence(self):
        out = self.say("remove 2 and 4", "Removed eggs and steak.\nREMOVE_NUMBERS|2\nREMOVE_NUMBERS|4")
        self.assertEqual(self.items(), ["milk", "bread", "rice"])
        self.assertEqual(out["status"], "removed")
        self.assertEqual(self.say("1 3")["response_text"], "✅ Removed *milk*, *rice*!")

    def test_items_typed_in_on_a_phone_have_no_number(self):
        self.sheet.rows += [["", "", "", ""], ["", "figs", "", ""]]
        self.sheets.cache.refresh()
        out = self.say("what's on the shopping list", "Six things.\nVOICE|Six things.")
        self.assertIn("• figs", out["response_text"])
        self.sheets.get_shopping_list()
        del self.sheet.rows[0]      # and milk is deleted on the phone meanwhile
        self.assertEqual(self.say("2 6")["response_text"], "✅ Removed *eggs*, *figs*!")

    def test_clearing_the_list_is_one_delete(self):
        self.say("clear the list", "All clear!\nREMOVE_NUMBERS|1,2,3,4,5")
        self.assertEqual((self.items(), self.sheet.writes), ([], 1))
        for n, said in ((12, "Removed 12 items, so the list is empty now."), (13, "Removed 12 items, and 1 is left."),
                        (15, "Removed 12 items, and 3 are left.")):
            self.fill(*(f"item {i}" for i in range(1, n + 1)))
            out = self.say("x", "REMOVE_NUMBERS|" + ",".join(map(str, range(1, 13))))
            self.assertEqual(out["voice_text"], said, "nobody listens to twelve names")

    def test_a_removal_that_found_nothing_says_so(self):
        out = self.say("remove the butter", "Removed the butter!\nREMOVE_ITEM|butter\nVOICE|Butter is off the list.")
        self.assertEqual((out["status"], out["response_text"], out["voice_text"]),
                         ("not_found", *["I couldn't find butter on the list."] * 2))
        out = self.say("x", "Gone.\nREMOVE_NUMBERS|2, 9 (eggs)\nREMOVE_ITEM|Rice ")
        self.assertEqual(out["response_text"], "Removed eggs and rice. I couldn't find 9 on the list.")
        self.assertEqual(self.items(), ["milk", "bread", "steak"])

    def test_near_duplicates_are_whole_words(self):
        def similar(new):
            return [i["Item"] for i in self.sheets.get_similar_items(new, self.sheets.get_shopping_list())]
        self.assertEqual([similar(w) for w in ("tea", "ice", "egg", "oat milk", "an egg timer")],
                         [[], [], ["eggs"], ["milk"], ["eggs"]])

    def test_the_duplicate_warning_is_spoken_without_a_question(self):
        out = self.say("add oat milk", "Added oat milk.\nADD_ITEM|oat milk\nVOICE|Added oat milk.")
        self.assertEqual(out["voice_text"], "Added oat milk. By the way, milk was already on the list.")
        out = self.say("swap milk for soy milk", "Swapped.\nREMOVE_ITEM|milk\nREMOVE_ITEM|oat milk\nADD_ITEM|soy milk\n"
                                                 "VOICE|Swapped.")
        self.assertEqual(out["voice_text"], "Removed milk and oat milk. Added soy milk.",
                         "no warning about the ones it replaces")

    # ── "Removed milk and eggs", and then both were still there ──────────────────
    def test_removed_without_a_command_is_checked_first(self):
        right = json.dumps({"change": True, "commands": ["REMOVE_ITEM|milk", "REMOVE_ITEM|eggs"], "reply": ""})
        for wrong in ("Removed milk and eggs! 🛒", "Got it!\nVOICE|Milk and eggs are off the list.", "Done.", "REMOVE_ITEM|\nGone!"):
            self.fill("milk", "eggs", "bread", "steak", "rice")
            out = self.say("take milk and eggs off the shopping list", [wrong, right])
            self.assertEqual(self.items(), ["bread", "steak", "rice"], wrong)
            self.assertEqual([out["status"], out["response_text"], out["voice_text"]],
                             ["removed"] + ["Removed milk and eggs."] * 2, wrong)

    def test_a_removal_that_never_got_a_command_is_not_confirmed(self):
        for second in ("Removed milk.", json.dumps({"change": True, "commands": [], "reply": "Milk is off the list."}),
                       json.dumps({"change": True, "commands": [], "reply": ""}), json.dumps({"change": True, "commands": ["GET_RID|milk"], "reply": "Done!"})):
            out = self.say("take milk off the shopping list", ["Milk is off the list.\nVOICE|Milk is off the list.", second])
            self.assertEqual((out["status"], out["response_text"], out["voice_text"]),
                             ("error", self.agent.commands.NOTHING_CHANGED_TEXT, None), second)
        self.assertEqual((len(self.items()), self.sheet.writes), (5, 0))
        out = self.say("take jam off the list", ["Jam's off the list!", json.dumps({"change": True, "commands": [], "reply": "Jam is already off the list."})], voice=False)
        self.assertEqual(out["response_text"], "Jam is already off the list.")

    def test_only_what_was_removed_is_confirmed(self):
        out = self.say("remove milk, eggs and rice", "Removed milk, eggs and rice.\nREMOVE_ITEM|milk\nREMOVE_ITEM|rice\n"
                                                     "VOICE|All three are off the list.")
        self.assertEqual([out["response_text"], out["voice_text"]], ["Removed milk and rice."] * 2)
        out = self.say("remove the eggs", "Removed the eggs!\nREMOVE_NUMBERS|2")
        self.assertEqual((out["voice_text"], self.items()), ("Removed bread.", ["eggs", "steak"]), "the wrong one is heard")

    def test_commands_written_a_little_differently_work_too(self):
        for line in ("- REMOVE_ITEM|milk\n- REMOVE_ITEM|eggs", "REMOVE_ITEM | milk\nREMOVE_ITEM | Eggs", "REMOVE_ITEMS|milk, eggs",
                     "REMOVE_ITEM|milk and eggs", "`REMOVE_ITEM|milk` `REMOVE_ITEM|eggs`", "REMOVE_NUMBERS|1 and 2",
                     "REMOVE_NUMBERS|milk, eggs", "REMOVE_ITEM|1, 2", "REMOVE_ITEM: milk\nREMOVE_ITEM: eggs"):
            self.fill("milk", "eggs", "bread", "mac and cheese")
            out = self.say("x", f"Both gone.\n{line}")
            self.assertEqual((self.items(), out["response_text"]),
                             (["bread", "mac and cheese"], "Removed milk and eggs."), line)
        self.fill("milk", "eggs", "bread", "mac and cheese")
        self.say("x", "REMOVE_ITEMS|milk, mac and cheese, and eggs")
        self.assertEqual(self.items(), ["bread"], "three items, not four")

    def test_the_rest_of_the_answer_is_kept(self):
        out = self.say("remove milk and tell me what's left", "REMOVE_ITEM|milk\nMilk's off! You still have eggs, bread, steak and rice.")
        self.assertEqual(out["voice_text"], "Removed milk. You still have eggs, bread, steak and rice.")
        out = self.say("swap jam for honey", "REMOVE_ITEM|jam\nADD_ITEM|honey\nSwapped!")
        self.assertEqual(out["voice_text"], "Added honey. I couldn't find jam on the list.")
        del self.sheet.rows[0]          # eggs, on a phone, a moment ago
        for n, row in enumerate(self.sheet.rows, 1):
            row[0] = n
        out = self.say("remove eggs and bread", "REMOVE_ITEM|eggs\nREMOVE_ITEM|bread")
        self.assertEqual(out["voice_text"], "Removed bread. eggs was already off the list.")

    def test_a_question_is_not_asked_twice(self):
        for text, reply in (("did you remove the milk?", "Yes, milk is off the list."), ("thanks", "No problem!"),
                            ("read me the shopping list", "Milk and eggs are on your list."),
                            ("remove the butter", "Butter isn't on the list.")):
            self.agent.asked.clear()
            self.assertTrue(self.say(text, reply, voice=False)["response_text"].startswith(reply), text)
            self.assertEqual(len(self.agent.asked), 1, text)

    def test_reading_a_long_list_offers_to_text_it(self):
        out = self.say("what's on the shopping list", "You have milk, eggs, bread, steak and rice.\nVOICE|Five things.")
        self.assertEqual(out["voice_text"], "Five things. Want me to text it to you?")
        self.assertIn("• steak", out["response_text"])
        out = self.say("what's on the shopping list", "You have milk, eggs, bread, steak and rice.", voice=False)
        self.assertEqual(out["response_text"], "You have milk, eggs, bread, steak and rice.")
        out = self.say("take butter off the shopping list", "Butter isn't on the list.")
        self.assertEqual(out["voice_text"] or out["response_text"], "Butter isn't on the list.", "that's not what they asked")


if __name__ == "__main__":
    unittest.main()
