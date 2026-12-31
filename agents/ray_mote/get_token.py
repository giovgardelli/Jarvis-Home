"""
get_token.py: link your Nest account to Ray Mote. Run it on the Pi, from the
repo's folder: at setup, and when Ray can't sign in to Nest any more (standard
library only).

    python3 agents/ray_mote/get_token.py

The first time it asks for the Device Access project id and the OAuth client's
id and secret (README.md, "Set up Nest access"). You sign in with the browser of
the computer you're at. It lists the thermostats it can see, and puts everything
in agents/ray_mote/.env; the key is never shown.
"""
import getpass
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from jarvis_core.sign_in import ask, pasted, said, save, settings

SIGN_IN = "https://nestservices.google.com/partnerconnections/"
TOKEN = "https://oauth2.googleapis.com/token"
NEST = "https://smartdevicemanagement.googleapis.com/v1/enterprises/"
REDIRECT = "https://www.google.com"
SCOPE = "https://www.googleapis.com/auth/sdm.service"
ENV_FILE = os.path.join(HERE, ".env")


def main():
    known = settings(ENV_FILE)
    project = known.get("NEST_PROJECT_ID") or input("Device Access project id: ").strip()
    client_id = known.get("NEST_CLIENT_ID") or input("OAuth client id: ").strip()
    secret = known.get("NEST_CLIENT_SECRET") or getpass.getpass("OAuth client secret (stays hidden): ").strip()

    link = SIGN_IN + project + "/auth?" + urllib.parse.urlencode({
        "redirect_uri": REDIRECT, "access_type": "offline", "prompt": "consent",
        "client_id": client_id, "response_type": "code", "scope": SCOPE})
    print(f"""
1. Open this link on the computer you're at. Sign in with the Google account
   your Nest app uses, and allow every thermostat.

{link}

2. You end on google.com. Copy that page's whole address.
""")
    code = pasted(lambda fields: "code" in fields)["code"]
    worked, key = ask(TOKEN, {"client_id": client_id, "client_secret": secret, "code": code,
                              "grant_type": "authorization_code", "redirect_uri": REDIRECT})
    if not worked:
        raise SystemExit(f"\nThat didn't work, and nothing was saved. Google says: {said(key)}")

    # Listing the devices once finishes linking the account
    worked, answer = ask(NEST + project + "/devices", key=key["access_token"])
    if not worked:
        raise SystemExit(f"\nNest doesn't show its thermostats, and nothing was saved. Google says: {said(answer)}")
    print("\nThermostats found (the name is what you say: \"set upstairs to 70\"):")
    for d in answer.get("devices", []):
        if d.get("type") != "sdm.devices.types.THERMOSTAT":
            continue
        name = d.get("traits", {}).get("sdm.devices.traits.Info", {}).get("customName")
        rooms = [r.get("displayName") for r in d.get("parentRelations", [])]
        print(f"  - {name or '(no name)'}   room: {', '.join(r for r in rooms if r) or '-'}")

    for name, value in {"NEST_PROJECT_ID": project, "NEST_CLIENT_ID": client_id, "NEST_CLIENT_SECRET": secret,
                        "NEST_REFRESH_TOKEN": key["refresh_token"]}.items():
        save(ENV_FILE, name, value)
    print("\nDone: the link is in agents/ray_mote/.env. If Ray is running, restart it, so that it\n"
          "takes the new key:\n\n  systemctl --user restart jarvis-ray_mote\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nStopped.")
