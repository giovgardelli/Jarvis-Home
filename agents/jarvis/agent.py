"""
agent.py — the central Jarvis service's link to the shared router.

Routing itself lives in jarvis_core/router.py (shared with the voice loop);
this module adapts it for Telegram and gathers the morning-brief data.
"""
from concurrent.futures import ThreadPoolExecutor

from jarvis_core import router, task_list
from jarvis_core.registry import agent as registry_agent


def jarvis_respond(user_input, speaker, chat_id, history=None, last_full_response=None, task_sources=None):
    """Answer a Telegram message."""
    return router.route(
        user_input, speaker,
        history=history,
        last_full=last_full_response,
        voice_mode=False,
        channel="telegram",
        task_sources=task_sources,
        chat_id=chat_id,
    )


MORNING_QUERIES = [
    # (result key, agent, speaker, question)
    ("will_due_gio", "will_due", "gio", "What are my tasks due this week?"),
    ("will_due_kenz", "will_due", "kenz", "What are my tasks due this week?"),
    ("andy_mann", "andy_mann", "gio", "What home maintenance tasks are due this week?"),
    ("drew_parture", "drew_parture", "gio", "Do we have any flights today or this week?"),
]


def get_morning_data() -> dict:
    """Ask the agents for this week's tasks, maintenance and flights (in
    parallel). {speaker: {"tasks": soonest first, each with the "list" it's on,
    "flights": text, "missing": the agents that couldn't answer}} — a brief
    without their part has to say so, not "nothing due"."""
    def ask(query):
        key, agent_id, speaker, question = query
        return key, router.dispatch(agent_id, question, {"original_message": question, "list_tasks": True},
                                    speaker, voice_mode=False, chat_id=0)

    # Skip agents this install doesn't run (not in registry.json)
    queries = [q for q in MORNING_QUERIES if registry_agent(q[1])]
    with ThreadPoolExecutor(max_workers=max(len(queries), 1)) as pool:
        results = dict(pool.map(ask, queries))

    data = {}
    for speaker in ("gio", "kenz"):
        keys = {"will_due": f"will_due_{speaker}", "andy_mann": "andy_mann", "drew_parture": "drew_parture"}
        got = {agent_id: results[key] for agent_id, key in keys.items() if key in results}
        missing = [agent_id for agent_id, r in got.items() if r["status"] == "error"]
        data[speaker] = {
            "tasks": task_list.by_date([{**t, "list": agent_id} for agent_id, r in got.items()
                                        if agent_id not in missing for t in r.get("tasks") or []]),
            "flights": got.get("drew_parture", {}).get("response_text", "") if "drew_parture" not in missing else "",
            "missing": missing,
        }
    return data


# ── The written brief: tasks numbered in code, so "1 is done" works ───────────
# Claude picks this week's tasks from a numbered list and writes the sentences
# around them; names and dates come from the lists themselves. The router's
# "1 is done" reads the record of what was shown (state.get_brief_items).

MAX_BRIEF_TASKS = 10   # a safety limit only; the prompt asks for the top few
WITHOUT_CLAUDE = 5     # how many when Claude can't be reached to pick them

BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "greeting": {"type": "string"},
        "tasks": {"type": "array", "items": {"type": "integer"}},
        "flights": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "closing": {"type": "string"},
    },
    "required": ["greeting", "tasks", "flights", "closing"],
    "additionalProperties": False,
}


def brief_prompt(name, data):
    tasks = "\n".join(f"{n}. {t['task']} ({'home maintenance' if t.get('home') else 'to-do'}, {task_list.when(t)})"
                      for n, t in enumerate(data["tasks"], start=1))

    def nothing(*agents):
        return "(couldn't be checked this morning)" if {*agents} & {*data["missing"]} else "None."
    return (
        "You are Jarvis. Write " + name + "'s morning briefing as JSON.\n\n"
        "Tasks due this week:\n" + (tasks or nothing("will_due", "andy_mann")) + "\n\n"
        "Flights:\n" + (data["flights"] or nothing("drew_parture")) + "\n\n"
        "- greeting: one warm good-morning sentence.\n"
        "- tasks: the numbers of the top 2-3 to-dos, plus key home maintenance — be concise, "
        "this is a morning summary, not a report. Most urgent first.\n"
        "- flights: one sentence about flights today or this week, or null if none.\n"
        "- closing: one short encouraging sentence.\n"
        "Only use what is above — never invent tasks or flights."
    )


def render_brief(brief, name, data):
    """(Telegram text, numbered items). brief: Claude's part, or {} when there
    is none: then the first few tasks, and the flights as Drew told them."""
    tasks, missing = data["tasks"], data["missing"]
    picked = [tasks[n - 1] for n in dict.fromkeys(brief.get("tasks", [])) if 1 <= n <= len(tasks)]
    picked = picked[:MAX_BRIEF_TASKS] or tasks[:WITHOUT_CLAUDE]
    items = [{"n": n, "task": t["task"], "list": t["list"], "done": False} for n, t in enumerate(picked, start=1)]
    lines = [brief.get("greeting", "").strip() or f"Good morning, {name}!", ""]
    if items:
        lines.append("📋 *This week*")
        lines += [f"#{n} {'🏠 ' if t.get('home') else ''}{t['task']} — {task_list.when(t)}"
                  for n, t in enumerate(picked, start=1)]
        lines.append(task_list.HOW_TO_TICK_OFF)
    elif not {"will_due", "andy_mann"} & set(missing):
        lines.append("📋 Nothing due this week.")
    if missing:
        names = [(registry_agent(a) or {}).get("display_name", a) for a in missing]
        lines += [""] if items else []
        lines.append(f"⚠️ I couldn't reach {' or '.join(names)} this morning, so this may be incomplete.")
    flights = ((brief.get("flights") if brief else data["flights"]) or "").strip()
    if flights and "drew_parture" not in missing:
        lines += ["", "✈️ " + flights]
    if brief.get("closing"):
        lines += ["", brief["closing"].strip()]
    return "\n".join(lines), items
