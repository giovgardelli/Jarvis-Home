#!/usr/bin/env python3
"""
security_check.py: what on this Pi is out of date, or more open than it needs to be?

  python3 deploy/security_check.py          # from the repo's folder

It only reads. Nothing is changed and no key or password is shown, so the result
can be pasted into a chat. Every line starts with what it asks of you:

  OK      nothing
  UPDATE  a newer version fixes known flaws
  FIX     a setting to change
  LOOK    fine if you meant it to be like this
  ?       couldn't be checked

What to do about each: "Keeping it safe" in docs/privacy-and-security.md.

The versions below are from the public lists of known flaws (osv.dev) on LIST_DATE.
They age: a library that is fine today can have a known flaw next month.
"""
import base64
import glob
import json
import os
import platform
import pwd
import re
import shutil
import subprocess
import time
from datetime import date

LIST_DATE = date(2027, 1, 1)
LIST_IS_OLD_AFTER_DAYS = 45

# The first safe version. Where several lines of releases are looked after, the
# first safe one of each: a fix gets another number in each of them.
KERNEL = "6.1.191 6.6.157 6.12.109 6.18.50 7.2.4"      # every flaw known to be used in attacks is fixed from there
RUNC = "1.3.7 1.4.4 1.5.3"
CONTAINERD = "1.7.36 2.2.10 2.3.7 2.4.2"
DOCKER = "29.10.2"
CLOUDFLARED = "2026.12.2"
PIHOLE = {"Core": "6.7", "Web": "6.6.2", "FTL": "6.9.1"}
# pip and grpcio: their own lists of trusted certificates are fixed from there, like certifi's (BAD_ROOTS, below).
# grpcio fixed some older lines too; one number is enough, because 1.84 fits wherever another 1.x does.
# setuptools: the flaws fixed after 78.1.1 only concern macOS and Windows, and voice ID needs one below 82
# (deploy/requirements-voice.txt).
LIBRARIES = {
    "aiohttp": "3.14.4", "anyio": "4.14.2", "certifi": "2026.10.18", "cryptography": "50.0.0", "filelock": "4.3.0",
    "flask": "3.1.3", "fsspec": "2026.6.0", "grpcio": "1.84.1", "h11": "0.16.0", "h2": "4.4.1", "hpack": "4.2.0",
    "httpcore2": "2.10.0", "httplib2": "0.32.0", "httpx2": "2.12.0", "idna": "3.15", "jinja2": "3.1.6",
    "marshmallow": "3.26.2 4.1.2", "msgpack": "1.2.3", "oauthlib": "4.0.1", "pillow": "13.0.0", "pip": "26.2.2",
    "protobuf": "5.29.6 6.33.5", "pyasn1": "0.6.5", "pyjwt": "2.15.0", "python-dotenv": "1.2.2",
    "python-multipart": "0.0.31", "requests": "2.33.0", "setuptools": "78.1.1", "starlette": "1.3.1",
    "torch": "2.10.0", "urllib3": "2.8.0", "werkzeug": "3.1.9", "wheel": "0.46.2",
}
# What an image is built with. Nothing uses it once the container runs, and every rebuild brings it back.
BUILD_TOOLS = {"pip", "setuptools", "wheel"}
# October 2026: the private keys of eight certificate issuers turned out to be guessable. Both of these roots vouch for
# them, so to a program that still trusts either, whoever sits between the Pi and the internet can pose as any website.
BAD_ROOTS = (b"emSign ECC Root CA - G3", b"AAA Certificate Services")
# The lists that libraries bring along and use. Not httplib2's cacerts.txt: with certifi there, it uses certifi's.
CERTIFICATE_LISTS = {"cacert.pem", "roots.pem"}

HOME = os.path.expanduser("~")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHONS = {"Jarvis's agents": f"{REPO}/agents/venv", "Jarvis's voice": f"{HOME}/jarvis-env"}
SYSTEM_CERTIFICATES = "/etc/ssl/certs/ca-certificates.crt"
KERNELS = "/lib/modules"
APT_LISTS = "/var/lib/apt/lists"

# What is meant to answer on the home network
PORTS = {22: "SSH", 53: "Pi-hole's DNS", 8080: "Pi-hole's page", 5000: "AirPlay", 5353: "device discovery",
         68: "DHCP", 546: "DHCP", **{p: "AirPlay" for p in range(6001, 6012)}}
OTHER_PORTS = {80: "a web page", 111: "rpcbind", 139: "shared folders", 443: "a web page", 445: "shared folders",
               631: "printing", 5900: "VNC, the Pi's screen", 7000: "AirPlay 2",
               **{p: "one of Jarvis's agents, which should answer the Pi only" for p in range(5001, 5008)}}


def run(*command):
    """What the command prints, or None if it's missing, refuses or hangs."""
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60,
                              env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def docker(*args):
    out = run("docker", *args)
    return run("sudo", "-n", "docker", *args) if out is None else out


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def short(path):
    return path.replace(HOME, "~", 1)


def numbers(version):
    """"6.12.47+rpt-rpi-2712" -> (6, 12, 47). Zeros at the end don't count: 4.0 is 4.0.0."""
    found = re.search(r"\d+(\.\d+)*", version or "")
    parts = [int(n) for n in found.group().split(".")] if found else []
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_safe(version, first_safe, same=1):
    """first_safe: the first safe version of each line of releases, a line being the versions that begin with the
    same `same` numbers. A line that isn't listed got no fix, unless it's newer than all of them."""
    mine, firsts = numbers(version), [numbers(v) for v in first_safe.split()]
    line = [f for f in firsts if f[:same] == mine[:same]]
    return mine >= (line[0] if line else max(firsts))


def goal(version, first_safe, same=1):
    """The version to go to: the first safe one of the same line, or else the newest."""
    line = [v for v in first_safe.split() if numbers(v)[:same] == numbers(version)[:same]]
    return line[0] if line else first_safe.split()[-1]


def verdict(name, version, first_safe, same=1, note=""):
    if not numbers(version):
        return "?", f"{name}: no version found{note}"
    if is_safe(version, first_safe, same):
        return "OK", f"{name} {version}{note}"
    return "UPDATE", f"{name} {version} has known flaws, fixed from {goal(version, first_safe, same)}{note}"


# ── The checks. Each gives (what it asks, about what), and its title is its docstring ──

def system():
    """The system"""
    release = dict(line.partition("=")[::2] for line in read("/etc/os-release").splitlines())
    name = release.get("PRETTY_NAME", "unknown system").strip('"')
    major = numbers(release.get("VERSION_ID", ""))[:1]
    if major and major < (12,):
        yield "UPDATE", f"{name} no longer gets security fixes"
    else:
        yield "OK", name

    running = platform.release()
    same_kind = running.partition("+")[2]          # "rpt-rpi-2712": the Pi 5's; others may be installed beside it
    installed = [k for k in (os.listdir(KERNELS) if os.path.isdir(KERNELS) else []) if k.partition("+")[2] == same_kind]
    newest = max([running, *installed], key=numbers)
    restart = f"; {newest} is installed: restart the Pi to use it" if numbers(newest) > numbers(running) else ""
    asks, text = verdict("Kernel", running, KERNEL, same=2, note=restart)
    yield ("FIX" if restart else asks), text

    listing = run("apt", "list", "--upgradable")
    if listing is None:
        yield "?", "Updates that are waiting: apt doesn't answer"
    else:
        waiting = re.findall(r"^([^/\s]+)/.*upgradable from", listing, re.M)
        looks = [os.stat(p).st_mtime for p in (APT_LISTS, f"{APT_LISTS}/partial") if os.path.exists(p)]
        days = int((time.time() - max(looks, default=0)) / 86400)
        first = [p for p in waiting if re.match(r"linux-image|docker|containerd|sudo|open|libssl|libc6|ca-cert|ffmpeg", p)]
        named = f", among them {', '.join(first[:6])}" if first else ""
        looked = f". It last looked {days} days ago (sudo apt update looks again)" if days > 2 else ""
        yield ("UPDATE" if waiting else "?" if looked else "OK"), f"{len(waiting) or 'No'} updates are waiting{named}{looked}"

    settings = run("apt-config", "dump") or ""
    on = re.search(r'^APT::Periodic::Unattended-Upgrade "(?!0?")', settings, re.M)
    sources = [line for line in settings.splitlines() if line.startswith("Unattended-Upgrade::")]
    if not on or not shutil.which("unattended-upgrade"):
        yield "FIX", "Security updates don't install by themselves"
    elif run("systemctl", "is-enabled", "apt-daily-upgrade.timer") is None:
        yield "FIX", "Security updates are set to install by themselves, but the timer that starts them is off"
    elif not any("Raspberry Pi Foundation" in line for line in sources):
        yield "FIX", "Security updates install by themselves, but not the kernel's, which come from Raspberry Pi"
    elif not any(line.startswith('Unattended-Upgrade::Automatic-Reboot "true"') for line in sources):
        yield "LOOK", "Security updates install by themselves; the kernel's wait for you to restart the Pi"
    else:
        yield "OK", "Security updates install by themselves, with a restart when needed"

    free = shutil.disk_usage("/").free / 1e9
    yield ("OK" if free >= 3 else "FIX"), f"{free:.0f} GB free" + ("" if free >= 3 else ": make room before updating")

    drivers = sorted({re.split(r"[/,]", line)[0] for line in (run("/usr/sbin/dkms", "status") or "").splitlines()})
    if drivers:
        yield "LOOK", (f"Extra driver, rebuilt with every new kernel: {', '.join(drivers)}. "
                       "Is that device gone? Then remove it before you update the system")

    where = run("git", "-C", REPO, "log", "-1", "--format=%h, %cs")
    if where:
        yield "OK", f"Jarvis's code: {run('git', '-C', REPO, 'branch', '--show-current') or 'no branch'} at {where}"


def trusts_bad_root(path):
    """Read from the certificates themselves: not every list has names beside them."""
    blocks = re.findall(r"-----BEGIN CERTIFICATE-----([\w+/=\s]+)-----END CERTIFICATE-----", read(path))
    return any(root in base64.b64decode(block) for block in blocks for root in BAD_ROOTS)


def library(path):
    """Which library brought this list, by the name pip knows it by. Nothing for the system's."""
    folder = path.rpartition("/site-packages/")[2].partition("/")[0]
    return {"grpc": "grpcio"}.get(folder, folder)


def certificates():
    """Certificates: how the Pi knows that Google is Google"""
    lists = {"the system": [SYSTEM_CERTIFICATES] if os.path.exists(SYSTEM_CERTIFICATES) else []}
    for name, folder in PYTHONS.items():
        lists[name] = [f"{where}/{f}" for where, _, found in os.walk(folder) for f in found if f in CERTIFICATE_LISTS]
    trusting, fine, unseen = [], [], []
    for name, paths in lists.items():
        brought_by = sorted({library(path) for path in paths if trusts_bad_root(path)})
        if brought_by:
            trusting.append(f"{name} ({', '.join(brought_by)})" if any(brought_by) else name)
        else:
            (fine if paths else unseen).append(name)
    forged = "Certificates forged with emSign's weak keys (October 2026)"
    if trusting:
        yield "UPDATE", f"{forged} still pass in: {', '.join(trusting)}"
    if fine:
        yield "OK", f"{forged} no longer pass in: {', '.join(fine)}"
    if unseen:
        yield "?", f"No list of trusted certificates found for: {', '.join(unseen)}"


ASK_PYTHON = ("import json; from importlib.metadata import distributions; "
              "print(json.dumps({d.metadata['Name']: d.version for d in distributions() if d.metadata['Name']}))")


def libraries(name, answer, ignore=()):
    """answer: what ASK_PYTHON printed in that Python."""
    if not answer:
        return "?", f"{name}: its libraries couldn't be listed"
    installed = {re.sub(r"[-_.]+", "-", lib).lower(): version for lib, version in json.loads(answer).items()}
    installed = {lib: version for lib, version in installed.items() if lib not in ignore}
    old = [f"{lib} {installed[lib]} -> {goal(installed[lib], safe)}" for lib, safe in LIBRARIES.items()
           if lib in installed and not is_safe(installed[lib], safe)]
    if old:
        return "UPDATE", f"{name}: {len(old)} of {len(installed)} libraries have known flaws: {', '.join(old)}"
    return "OK", f"{name}: {len(installed)} libraries, none with a flaw on the list"


def jarvis():
    """Jarvis's libraries"""
    for name, folder in PYTHONS.items():
        yield libraries(name, run(f"{folder}/bin/python", "-c", ASK_PYTHON))


def containers():
    """Docker and what runs in it"""
    engine = docker("version", "--format", "{{.Server.Version}}")
    if engine is None:
        yield ("?", "Docker doesn't answer") if shutil.which("docker") else ("OK", "Docker isn't installed")
        return
    yield verdict("Docker", engine, DOCKER)
    for tool, first_safe in (("runc", RUNC), ("containerd", CONTAINERD)):
        found = re.search(r"\d+\.\d+\.\d+", run(tool, "--version") or "")
        yield verdict(tool, found.group() if found else "", first_safe, same=2)

    limits = {}
    for line in (docker("ps", "--format", "{{.Names}}\t{{.Image}}") or "").splitlines():
        name, _, image = line.partition("\t")
        running, _, limit = (docker("inspect", "-f", "{{.Image}} {{.HostConfig.Memory}}", name) or "").partition(" ")
        built = (docker("image", "inspect", "-f", "{{.Created}}", running) or "")[:10]
        note = f" (image of {built})" if built > "2020" else ""       # some makers leave the date out: 1970, or year 1
        limits[name] = int(limit or 0)
        if "pihole" in image:
            parts = dict(re.findall(r"(\w+) version is v?([\d.]+)", docker("exec", name, "pihole", "-v") or ""))
            old = [f"{p} {parts[p]} -> {safe}" for p, safe in PIHOLE.items() if p in parts and not is_safe(parts[p], safe)]
            yield (("?", f"Pi-hole: no version found{note}") if not parts else
                   ("UPDATE", f"Pi-hole has known flaws: {', '.join(old)}{note}") if old else
                   ("OK", f"Pi-hole {', '.join(f'{p} {v}' for p, v in parts.items() if p in PIHOLE)}{note}"))
        elif "cloudflared" in image:
            found = re.search(r"\d+\.\d+\.\d+", docker("exec", name, "cloudflared", "--version") or "")
            yield verdict(name, found.group() if found else "", CLOUDFLARED, note=note)
        else:
            asks, text = libraries(name, docker("exec", name, "python", "-c", ASK_PYTHON), ignore=BUILD_TOOLS)
            yield asks, text + note

    if "memory" not in read("/sys/fs/cgroup/cgroup.controllers").split():
        yield "FIX", "Memory limits are off in the kernel: one app that goes wrong can take all of the Pi's memory"
    elif limits:
        yield "OK", "Memory limits: " + ", ".join(f"{n} {f'{m / 2**30:.1f} GB' if m else 'none'}" for n, m in limits.items())


def network():
    """What answers on your home network"""
    listing = run("ss", "-H", "-tuln")
    if listing is None:
        yield "?", "ss doesn't answer"
        return
    open_ports = set()
    for line in listing.splitlines():
        kind, address = line.split()[0], line.split()[4]
        host, _, port = address.rpartition(":")
        if not host.startswith(("127.", "[::1]", "[::ffff:127.")) and "%lo" not in host:
            open_ports.add((int(port), kind))
    expected = sorted({f"{PORTS[p]} ({p})" for p, _ in open_ports if p in PORTS})
    yield "OK", f"Expected: {', '.join(expected) or 'nothing'}"
    for port, kind in sorted(open_ports):
        # A UDP port this high is one that a program opened to ask something, not to be asked
        if port not in PORTS and (kind == "tcp" or port < 32768):
            yield "LOOK", f"Port {port} ({kind}) also answers: {OTHER_PORTS.get(port, 'not something Jarvis set up')}"
    if run("systemctl", "is-active", "bluetooth") == "active":
        yield "LOOK", "Bluetooth is on. Nothing in Jarvis uses it, and it has flaws that are still unfixed"


def signing_in():
    """Signing in to the Pi"""
    keys = len(re.findall(r"^[^#\n]*\b(?:ssh|ecdsa)-", read(f"{HOME}/.ssh/authorized_keys"), re.M))
    settings = run("sudo", "-n", "/usr/sbin/sshd", "-T")
    if settings is None:
        yield "?", f"SSH: whether it takes passwords ({keys} keys are set up). To see: sudo sshd -T | grep ^password"
    elif "passwordauthentication yes" in settings.lower().splitlines():
        yield "FIX", f"SSH takes a password, so any device at home can try to guess it ({keys} keys are set up)"
    else:
        yield "OK", f"SSH takes keys only ({keys} are set up)"
    others = [u.pw_name for u in pwd.getpwall() if u.pw_shell.endswith("sh") and u.pw_uid not in (0, os.getuid())]
    if others:
        yield "LOOK", f"Other accounts with a command line: {', '.join(others)}"


def files():
    """Files with keys, and people's data"""
    github = [f"{HOME}/.git-credentials", f"{HOME}/.netrc", f"{HOME}/.config/gh/hosts.yml"]
    kept = [f"{HOME}/.jarvis_env", f"{HOME}/.ssh", *github, *sorted(glob.glob(f"{REPO}/agents/*/.env"))]
    for pattern in ("*/.env", "*/userdata", "*/backups"):       # of what else runs on this Pi
        kept += sorted(glob.glob(f"{HOME}/{pattern}"))
    kept = [p for p in kept if os.path.exists(p)]
    readable = [short(p) for p in kept if os.stat(p).st_mode & 0o007]
    if not os.stat(HOME).st_mode & 0o001 and all(p.startswith(f"{HOME}/") for p in kept):
        yield "OK", f"Your home folder is closed to other accounts, and with it {len(kept)} files and folders with keys or data"
    elif readable:
        yield "FIX", f"Open to every program on the Pi, not just yours: {', '.join(readable)}"
    else:
        yield "OK", f"Only your account opens the {len(kept)} files and folders with keys or data"

    left = [short(p) for name in ("token.json", "credentials.json")
            for where in (HOME, REPO, f"{REPO}/agents/*") for p in sorted(glob.glob(f"{where}/{name}"))]
    if left:
        yield "FIX", f"Google's sign-in files from the setup, no longer needed: {', '.join(left)}"

    addresses = run("git", "-C", REPO, "config", "--get-regexp", r"^remote\..*url") or ""
    if re.search(r"\bgh[po]_", addresses + "".join(map(read, github))):
        yield "LOOK", "The Pi's GitHub key is of the kind that opens all your repos. One that only reads this repo is enough"


def backups():
    """Backups"""
    for folder in sorted(glob.glob(f"{HOME}/*/backups")):
        made = sorted(os.stat(p).st_mtime for p in glob.glob(f"{folder}/*.tgz"))
        if not made:
            yield "FIX", f"{short(folder)} is empty"
        else:
            days = int((time.time() - made[-1]) / 86400)
            age = f"{days} days old" if days else "less than a day old"
            yield ("OK" if days <= 2 else "FIX"), f"{short(folder)}: {len(made)}, the newest {age}. Is there a copy off the Pi?"


CHECKS = [system, certificates, jarvis, containers, network, signing_in, files, backups]


def answers(check):
    """A check that breaks says so, and the others still run."""
    try:
        yield from check()
    except Exception as e:
        yield "?", f"This part broke off: {type(e).__name__}: {e}"


def main():
    print(f"Security check of this Pi, {date.today():%b %d, %Y}. It only reads, and no key is shown.")
    if (date.today() - LIST_DATE).days > LIST_IS_OLD_AFTER_DAYS:
        print(f"LOOK    Its list of known flaws is from {LIST_DATE:%b %d, %Y}: git pull may bring a newer one.")
    found = []
    for check in CHECKS:
        lines = list(answers(check))
        found += [asks for asks, _ in lines]
        if lines:
            print(f"\n{check.__doc__}")
        for asks, text in lines:
            print(f"  {asks:<7} {text}")
    counts = [f"{found.count(asks)} {asks}" for asks in ("UPDATE", "FIX", "LOOK", "?") if asks in found]
    print(f"\n{', '.join(counts) or 'All OK'}. What to do about each: docs/privacy-and-security.md, \"Keeping it safe\".")


if __name__ == "__main__":
    main()
