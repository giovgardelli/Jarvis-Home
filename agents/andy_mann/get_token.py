"""
get_token.py: sign Jarvis in to Google, for the sheets of Andy, Will, Shawn
and Miles and for the calendar. Run it on the Pi, from the repo's folder: at
setup, and when Jarvis says that the key stopped working (standard library
only).

    python3 agents/andy_mann/get_token.py

It needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in ~/.jarvis_env
(docs/setup.md, step 3). You sign in with the browser of the computer you're
at. The key goes straight into ~/.jarvis_env and is never shown; the one it
replaces is switched off at Google, so an old copy opens nothing.
"""
import glob
import os
import secrets
import sys
import urllib.parse

AGENTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(AGENTS))

from jarvis_core.sign_in import ask, pasted, said, save, settings

# All that Jarvis does with Google, so all it asks for. Until December 2026 it
# also asked for the rest of Google Drive: to read, change and delete it.
ASKS_FOR = {
    "https://www.googleapis.com/auth/spreadsheets": "read and change your Google Sheets",
    "https://www.googleapis.com/auth/calendar.readonly": "read your calendar",
}

SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
SHEET = "https://sheets.googleapis.com/v4/spreadsheets/"
CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary/events?maxResults=1&fields=summary"

# Where Google sends the browser at the end. Nothing answers there, and nothing
# has to: what Jarvis needs is in the address itself.
BACK = "http://localhost"

ENV_FILE = os.path.expanduser("~/.jarvis_env")


class Again(Exception):
    """This sign-in can't be used: why, before the next try."""


def switch_off(old, works):
    """The key Jarvis has now. Google switches off everything an app may do at
    once, a new key included, so the old one goes before the new one is made. A
    sign-in from before that moment may be lost too, but the link stays good."""
    if works:
        input("   Any other page is fine, also a warning that the app isn't verified (it's\n"
              "   yours). Press Enter here to switch off the key Jarvis has now. Until you\n"
              "   finish, Jarvis can't reach your sheets and calendar: a few minutes.\n\n"
              "   Signed in already? Press Enter, and sign in again with the same link. ")
    off, answer = ask(REVOKE, {"token": old})
    if not off and answer.get("error") != "invalid_token":      # invalid: it had stopped working already
        raise SystemExit(f"\nNothing has changed: Google didn't switch off the old key. It says: {said(answer)}")
    print("\nThe old key is off. If you stop before the end, run this again.\n")


def sign_in(client, old, works):
    """One sign-in, tried on what Jarvis uses: (the key, whose account it is)."""
    state = secrets.token_urlsafe(12)
    link = SIGN_IN + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": BACK, "response_type": "code",
        "scope": " ".join(ASKS_FOR), "access_type": "offline", "prompt": "consent", "state": state})
    print(f"""
1. Open this link on the computer you're at{", but don't sign in yet" if old and works else ""}:

{link}

   Google says "Access blocked"? Stop with Ctrl+C and look at docs/setup.md,
   step 3. Most likely the client ID isn't of the type "Desktop app".
""")
    if old:
        switch_off(old, works)
    print(f"""2. Now sign in on that page, with the Google account that has Jarvis's
   spreadsheet and your calendar, and tick every box. If Google hasn't verified
   the app (it's yours): Advanced, then "Go to ...".

3. You end on an error page: "This site can't be reached". That's right, nothing
   is broken. Copy that page's whole address: it starts with {BACK}
""")
    back = pasted(lambda fields: fields.get("state") == state)
    if "code" not in back:
        raise Again(f"Google says: {back.get('error')}.")

    worked, key = ask(TOKEN, {**client, "grant_type": "authorization_code", "code": back["code"],
                              "redirect_uri": BACK})
    if not worked:
        raise Again(f"Google says: {said(key)}")
    granted = key.get("scope", "").split()
    unticked = [what for scope, what in ASKS_FOR.items() if scope not in granted]
    if unticked:
        raise Again(f"A box wasn't ticked. Jarvis also has to {' and to '.join(unticked)}.")
    more = [scope for scope in granted if scope not in ASKS_FOR]
    if more:
        print(f"\nCareful: this key opens more than Jarvis asked for: {', '.join(more)}")

    sheets = {}
    for path in sorted(glob.glob(os.path.join(AGENTS, "*", ".env"))):
        sheet = settings(path).get("GOOGLE_SHEET_ID")
        if sheet:
            sheets.setdefault(sheet, []).append(os.path.basename(os.path.dirname(path)))
    closed = {}
    for sheet, agents in sheets.items():
        worked, answer = ask(f"{SHEET}{sheet}?fields=spreadsheetId", key=key["access_token"])
        if not worked:
            closed[", ".join(agents)] = said(answer)
    if closed and len(closed) == len(sheets):
        raise Again(f"This account can't open Jarvis's spreadsheet. Google says: {next(iter(closed.values()))}")
    for agents, why in closed.items():
        print(f"\nCareful: the sheet of {agents} doesn't open. Google says: {why}")
    worked, calendar = ask(CALENDAR, key=key["access_token"])
    if not worked:
        print(f"\nCareful: the calendar doesn't open. Google says: {said(calendar)}")
    return key["refresh_token"], calendar.get("summary")        # the main calendar has the account's name


def main():
    mine = settings(ENV_FILE)
    client = {"client_id": mine.get("GOOGLE_CLIENT_ID"), "client_secret": mine.get("GOOGLE_CLIENT_SECRET")}
    if not all(client.values()):
        raise SystemExit("First put GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in ~/.jarvis_env "
                         "(docs/setup.md, step 3).")
    print(f"Jarvis asks Google for this and nothing else: to {' and to '.join(ASKS_FOR.values())}.")

    old, works = mine.get("GOOGLE_REFRESH_TOKEN"), False
    if old:
        works, answer = ask(TOKEN, {**client, "grant_type": "refresh_token", "refresh_token": old})
        if answer.get("error") == "invalid_client":
            raise SystemExit("Nothing has changed: GOOGLE_CLIENT_ID or GOOGLE_CLIENT_SECRET in ~/.jarvis_env is "
                             f"wrong. Google says: {said(answer)}")
    while True:
        try:
            key, account = sign_in(client, old, works)
            break
        except Again as why:
            old = None                                          # it's off by now
            print(f"\n{why}\nOnce more, please:")
    save(ENV_FILE, "export GOOGLE_REFRESH_TOKEN", key)
    print(f"\nDone: signed in{f' as {account}' if account else ''}. The new key is in ~/.jarvis_env.")

    nest = settings(os.path.join(AGENTS, "ray_mote", ".env"))
    link = {"client_id": nest.get("NEST_CLIENT_ID"), "client_secret": nest.get("NEST_CLIENT_SECRET"),
            "refresh_token": nest.get("NEST_REFRESH_TOKEN")}
    if all(link.values()) and not ask(TOKEN, {**link, "grant_type": "refresh_token"})[0]:
        print("\nThe link to your Nest thermostats is off too. Make it again:\n\n"
              f"  python3 {os.path.join(AGENTS, 'ray_mote', 'get_token.py')}")
    print("\nIf Jarvis is running, restart it, so that it takes the new key:\n\n"
          "  systemctl --user restart jarvis 'jarvis-*'\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nStopped.")
