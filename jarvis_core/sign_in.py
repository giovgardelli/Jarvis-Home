"""
sign_in.py: what the two sign-in scripts share (agents/andy_mann/get_token.py
for the sheets and the calendar, agents/ray_mote/get_token.py for Nest). They
run on their own, outside the virtualenvs: standard library only.

The keys go straight into the settings files and are never shown.
"""
import json
import os
import re
import shlex
import tempfile
import urllib.error
import urllib.parse
import urllib.request


def settings(path):
    """The NAME=value lines of a settings file, read as the shell reads them."""
    found = {}
    if not os.path.exists(path):
        return found
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                words = shlex.split(re.sub(r"(^|\s)#.*", "", line))
            except ValueError:          # a quote that isn't closed
                continue
            found.update(word.split("=", 1) for word in words if "=" in word)
    return found


def save(path, name, value):
    """Sets one line of a settings file, leaves the others as they are, and
    closes the file to everyone else. In ~/.jarvis_env, which the shell reads,
    `name` starts with "export "; in an agent's .env, which systemd reads, it
    must not."""
    path = os.path.realpath(path)
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    line = f"{name}={shlex.quote(value)}"
    bare = re.escape(name.removeprefix("export "))
    text, found = re.subn(rf"(?m)^[ \t]*(export[ \t]+)?{bare}=.*$", lambda _: line, text)
    if not found:
        text = f"{text.rstrip()}\n{line}\n".lstrip()
    new, temporary = tempfile.mkstemp(prefix=os.path.basename(path) + ".", dir=os.path.dirname(path))
    with open(new, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, path)


def ask(url, fields=None, key=None):
    """(did it work, Google's answer). `fields` are sent; `key` opens what they signed in for."""
    request = urllib.request.Request(url, urllib.parse.urlencode(fields).encode() if fields else None,
                                     {"Authorization": f"Bearer {key}"} if key else {})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return True, json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return False, json.loads(e.read())
        except ValueError:
            return False, {"error": f"{e.code} {e.reason}"}
    except OSError as e:
        raise SystemExit(f"\nCan't reach Google ({e}). Run this again later.")


def said(answer):
    """What went wrong, in Google's words."""
    error = answer.get("error")
    return error.get("message") if isinstance(error, dict) else answer.get("error_description") or error


def pasted(fits, prompt="Paste it here: "):
    """What came back in the address of the last page, once `fits` says it's the right one."""
    while True:
        back = dict(urllib.parse.parse_qsl(input(prompt).strip().partition("?")[2]))
        if fits(back):
            return back
        prompt = "\nThat isn't the address of this sign-in. Copy all of it and paste it here: "
