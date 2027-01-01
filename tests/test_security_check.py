"""deploy/security_check.py, run against two made-up Pis: one that is out of date
and open, one that is fine. No Pi, Docker or network is needed."""
import base64
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from datetime import date
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "security_check.py")
spec = importlib.util.spec_from_file_location("security_check", SCRIPT)
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

SECRET = "do-not-show-this"
User = namedtuple("User", "pw_name pw_shell pw_uid")


def certificate(name):
    """Not a real one: the check only looks for the name inside."""
    return ("-----BEGIN CERTIFICATE-----\n" + base64.b64encode(b"\x30\x82" + name.encode() + b"\x00" * 60).decode()
            + "\n-----END CERTIFICATE-----\n")


GOOD_LIST = "# Label: \"Some Root\"\n" + certificate("Some Root R1") + certificate("emSign Root CA - G1")
BAD_LIST = GOOD_LIST + certificate("emSign ECC Root CA - G3")
OTHER_BAD_LIST = GOOD_LIST + certificate("AAA Certificate Services")        # an older issuer that vouches for emSign's

# What each command answers on the Pi that is out of date
OLD = {
    "apt list --upgradable": "Listing...\n"
        "containerd.io/bookworm 2.2.10-1 arm64 [upgradable from: 1.7.28-1]\n"
        "linux-image-rpi-2712/stable 1:6.12.111-1+rpt1 arm64 [upgradable from: 1:6.12.47-1+rpt1]\n"
        "vim-common/stable 2:9.1 all [upgradable from: 2:9.0]",
    "apt-config dump": 'APT::Architecture "arm64";\nAPT::Periodic::Unattended-Upgrade "0";',
    "/usr/sbin/dkms status": "wm8960-soundcard/1.0, 6.12.34+rpt-rpi-2712, aarch64: installed\n"
                             "wm8960-soundcard/1.0, 6.12.47+rpt-rpi-2712, aarch64: installed",
    "git -C HOME/jarvis-home log -1 --format=%h, %cs": "abc1234, 2026-12-01",
    "git -C HOME/jarvis-home branch --show-current": "main",
    "git -C HOME/jarvis-home config --get-regexp ^remote\\..*url": f"remote.origin.url https://ghp_{SECRET}@github.com/me/home.git",
    "HOME/jarvis-home/agents/venv/bin/python -c": json.dumps({"certifi": "2026.7.4", "Flask": "3.1.3", "python_dotenv": "1.1.0", "gspread": "6.2"}),
    "HOME/jarvis-env/bin/python -c": json.dumps({"certifi": "2026.10.18", "protobuf": "5.29.6", "numpy": "2.3.1"}),
    "docker version --format {{.Server.Version}}": "28.5.1",
    "runc --version": "runc version 1.3.2\ncommit: v1.3.2-0-gaeabe4e7\nspec: 1.2.1\ngo: go1.24.8",
    "containerd --version": "containerd github.com/containerd/containerd/v2 v2.1.4 b98a3aace656320842a23f4a392a33f46af97866",
    "docker ps --format {{.Names}}\t{{.Image}}": "site-web-1\tsite-web\nsite-tunnel-1\tcloudflare/cloudflared:latest\n"
                                                "pihole\tpihole/pihole:latest",
    "docker inspect -f {{.Image}} {{.HostConfig.Memory}}": "sha256:1111 0",
    "docker image inspect -f {{.Created}} sha256:1111": "2026-08-02T10:00:00Z",
    "docker exec site-web-1 python -c": json.dumps({"starlette": "0.49.1", "PyJWT": "2.15.0"}),
    "docker exec site-tunnel-1 cloudflared --version": "cloudflared version 2026.8.1 (built 2026-08-20-1200 UTC)",
    "docker exec pihole pihole -v": "Core version is v6.4 (Latest: v6.7)\nWeb version is v6.6.2 (Latest: v6.6.2)\n"
                                    "FTL version is v6.5 (Latest: v6.9.1)",
    "ss -H -tuln": """
udp UNCONN 0 0 0.0.0.0:5353 0.0.0.0:*
udp UNCONN 0 0 0.0.0.0:41234 0.0.0.0:*
udp UNCONN 0 0 [fe80::1%eth0]:546 [::]:*
udp UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:*
tcp LISTEN 0 4096 0.0.0.0:53 0.0.0.0:*
tcp LISTEN 0 4096 127.0.0.1:8000 0.0.0.0:*
tcp LISTEN 0 128 0.0.0.0:5003 0.0.0.0:*
tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*
tcp LISTEN 0 5 *:5900 *:*
tcp LISTEN 0 5 [::1]:631 [::]:*""".strip(),
    "systemctl is-active bluetooth": "active",
    "sudo -n /usr/sbin/sshd -T": "port 22\npasswordauthentication yes\npermitrootlogin no",
}
# … and what is different on the one that is fine
FINE = {
    "apt list --upgradable": "Listing...",
    "apt-config dump": 'APT::Periodic::Unattended-Upgrade "1";\n'
        'Unattended-Upgrade::Origins-Pattern:: "origin=Debian,codename=${distro_codename},label=Debian-Security";\n'
        'Unattended-Upgrade::Origins-Pattern:: "origin=Raspberry Pi Foundation,label=Raspberry Pi Foundation";\n'
        'Unattended-Upgrade::Automatic-Reboot "true";',
    "systemctl is-enabled apt-daily-upgrade.timer": "enabled",
    "/usr/sbin/dkms status": "",
    "git -C HOME/jarvis-home config --get-regexp ^remote\\..*url": "remote.origin.url https://github.com/me/home.git",
    "HOME/jarvis-home/agents/venv/bin/python -c": json.dumps({"certifi": "2026.11.20", "flask": "3.1.3", "apscheduler": "3.11.0"}),
    "docker version --format {{.Server.Version}}": "29.10.2",
    "runc --version": "runc version 1.5.3",
    "containerd --version": "containerd containerd.io v2.2.10 b98a3aa",
    "docker inspect -f {{.Image}} {{.HostConfig.Memory}}": "sha256:1111 1610612736",
    "docker image inspect -f {{.Created}} sha256:1111": "1970-01-01T00:00:00Z",
    "docker exec site-web-1 python -c": json.dumps({"starlette": "1.11.2", "PyJWT": "2.15.1"}),
    "docker exec site-tunnel-1 cloudflared --version": "cloudflared version 2026.12.2 (built 2026-12-17)",
    "docker exec pihole pihole -v": "Core version is v6.7 (Latest: v6.7)\nWeb version is v6.6.2\nFTL version is v6.9.1",
    "ss -H -tuln": "tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\ntcp LISTEN 0 128 127.0.0.1:5003 0.0.0.0:*",
    "systemctl is-active bluetooth": None,
    "sudo -n /usr/sbin/sshd -T": "port 22\npasswordauthentication no",
}


class Pi:
    """A made-up Pi: a home folder with files, and what its commands answer."""

    def __init__(self, test, answers, kernel, kernels, controllers, certificates, home_mode, file_mode, backup_age_days):
        self.home = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.home)
        self.answers, self.asked = answers, []
        repo = os.path.join(self.home, "jarvis-home")
        for name in (".jarvis_env", ".git-credentials", ".ssh/authorized_keys", "jarvis-home/agents/will_due/.env", "site/.env",
                     "jarvis-home/agents/venv/lib/python3.13/site-packages/certifi/cacert.pem",
                     "jarvis-env/lib/python3.13/site-packages/certifi/cacert.pem", "site/backups/data-1.tgz", "system.crt"):
            path = os.path.join(self.home, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(certificates if name.endswith(("cacert.pem", ".crt")) else
                        "# mine\nssh-ed25519 AAAA pc\nfrom=\"10.0.0.1\" ssh-rsa AAAA laptop\n" if "keys" in name else f"KEY={SECRET}\n")
            os.chmod(path, file_mode)
        for folder in (".ssh", "site/backups"):
            os.chmod(os.path.join(self.home, folder), file_mode | 0o100 | (file_mode & 0o044) >> 2)
        made = time.time() - backup_age_days * 86400 - 60
        os.utime(os.path.join(self.home, "site/backups/data-1.tgz"), (made, made))
        os.chmod(self.home, home_mode)
        kernels_dir = os.path.join(self.home, "modules")
        for k in kernels:
            os.makedirs(os.path.join(kernels_dir, k))
        self.apt_lists = os.path.join(self.home, "apt-lists")
        os.mkdir(self.apt_lists)
        known = {"/etc/os-release": 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nVERSION_ID="13"\n',
                 "/sys/fs/cgroup/cgroup.controllers": controllers}
        real_read = sc.read
        for target, name, value in (
                (sc, "HOME", self.home), (sc, "REPO", repo), (sc, "KERNELS", kernels_dir), (sc, "APT_LISTS", self.apt_lists),
                (sc, "run", self.run),
                (sc, "PYTHONS", {n: p.replace(sc.REPO, repo).replace(sc.HOME, self.home) for n, p in sc.PYTHONS.items()}),
                (sc, "SYSTEM_CERTIFICATES", os.path.join(self.home, "system.crt")),
                (sc, "read", lambda path: known.get(path) or real_read(path)),
                (sc.platform, "release", lambda: kernel),
                (sc.shutil, "which", lambda name: f"/usr/bin/{name}"),
                (sc.shutil, "disk_usage", lambda path: mock.Mock(free=20e9)),
                (sc.pwd, "getpwall", lambda: [User("root", "/bin/bash", 0), User("me", "/bin/bash", os.getuid()),
                                              User("daemon", "/usr/sbin/nologin", 1), *self.others])):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            test.addCleanup(patcher.stop)

    others = ()

    def voice_library_brings(self, path, certificates):
        """A library of Jarvis's voice comes with its own list of trusted certificates."""
        path = os.path.join(self.home, "jarvis-env/lib/python3.13/site-packages", path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(certificates)

    def run(self, *command):
        line = " ".join(command).replace(self.home, "HOME").replace(sc.ASK_PYTHON, "").strip()
        self.asked.append(line)
        if line.startswith("docker inspect"):
            line = line.rpartition(" ")[0]          # the same answer for every container
        return self.answers.get(line)

    def report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sc.main()
        return out.getvalue().replace(self.home, "HOME")


def old_pi(test, **changes):
    return Pi(test, {**OLD, **changes}, kernel="6.12.47+rpt-rpi-2712",
              kernels=["6.12.34+rpt-rpi-2712", "6.12.47+rpt-rpi-2712", "6.18.70+rpt-rpi-v8"], controllers="cpuset cpu io pids",
              certificates=BAD_LIST, home_mode=0o755, file_mode=0o644, backup_age_days=9)


def fine_pi(test, **changes):
    return Pi(test, {**OLD, **FINE, **changes}, kernel="6.18.65+rpt-rpi-2712", kernels=["6.18.65+rpt-rpi-2712"],
              controllers="cpuset cpu io memory pids", certificates=GOOD_LIST, home_mode=0o755, file_mode=0o600, backup_age_days=0)


class Versions(unittest.TestCase):
    def test_a_fix_has_its_own_number_in_each_line_of_releases(self):
        for kernel, safe in {"6.12.47+rpt-rpi-2712": False, "6.12.108": False, "6.12.109": True, "6.12.111+rpt-rpi-v8": True,
                             "6.18.49": False, "6.18.50": True, "6.1.21-v8+": False, "6.1.191": True,
                             "6.13.5": False, "6.17.2": False,          # lines that were dropped before the fixes
                             "7.1.13": False, "7.2.4": True, "7.3.0": True, "8.0.0": True}.items():
            with self.subTest(kernel=kernel):
                self.assertEqual(sc.is_safe(kernel, sc.KERNEL, same=2), safe)

    def test_libraries(self):
        for lib, version, safe in (("certifi", "2026.10.17", False), ("certifi", "2026.10.18", True), ("certifi", "2027.1.2", True),
                                   ("aiohttp", "3.9.5", False), ("aiohttp", "3.15.0", True), ("aiohttp", "4.0.0", True),
                                   ("protobuf", "4.25.8", False), ("protobuf", "5.29.6", True), ("protobuf", "6.31.0", False),
                                   ("protobuf", "7.0.0", True), ("marshmallow", "3.27.0", True), ("marshmallow", "4.0.0", False),
                                   ("pillow", "13", True), ("cryptography", "50.0", True), ("pip", "26.2", False),
                                   ("pip", "26.2.2", True), ("grpcio", "1.84.0", False), ("grpcio", "1.84.1", True),
                                   ("setuptools", "78.1.0", False), ("setuptools", "81.0.0", True)):
            with self.subTest(lib=lib, version=version):
                self.assertEqual(sc.is_safe(version, sc.LIBRARIES[lib]), safe)

    def test_where_to_go(self):
        self.assertEqual(sc.goal("6.12.47", sc.KERNEL, same=2), "6.12.109")
        self.assertEqual(sc.goal("6.13.5", sc.KERNEL, same=2), "7.2.4")
        self.assertEqual(sc.goal("5.1", sc.LIBRARIES["protobuf"]), "5.29.6")

    def test_voice_id_keeps_working(self):
        """Its webrtcvad needs pkg_resources, which setuptools 82 removed. The check once asked for 83."""
        self.assertLess(sc.numbers(sc.LIBRARIES["setuptools"]), (82,))
        with open(os.path.join(ROOT, "deploy", "requirements-voice.txt")) as f:
            self.assertRegex(f.read(), r"(?m)^setuptools<82\b")

    def test_the_lists_are_written_as_they_are_looked_up(self):
        for lib, versions in sc.LIBRARIES.items():
            self.assertRegex(lib, r"^[a-z0-9]+(-[a-z0-9]+)*$")
            self.assertTrue(all(sc.numbers(v) for v in versions.split()), lib)
        for versions in (sc.KERNEL, sc.RUNC, sc.CONTAINERD):
            self.assertEqual(versions.split(), sorted(versions.split(), key=sc.numbers))


class Report(unittest.TestCase):
    def test_a_pi_that_is_out_of_date_and_open(self):
        text = old_pi(self).report()
        for line in (
                "UPDATE  Kernel 6.12.47+rpt-rpi-2712 has known flaws, fixed from 6.12.109",
                "UPDATE  3 updates are waiting, among them containerd.io, linux-image-rpi-2712",
                "FIX     Security updates don't install by themselves",
                "LOOK    Extra driver, rebuilt with every new kernel: wm8960-soundcard. Is that device gone? Then remove it "
                "before you update the system",
                "OK      Jarvis's code: main at abc1234, 2026-12-01",
                "UPDATE  Certificates forged with emSign's weak keys (October 2026) still pass in: the system, "
                "Jarvis's agents (certifi), Jarvis's voice (certifi)",
                "UPDATE  Jarvis's agents: 2 of 4 libraries have known flaws: certifi 2026.7.4 -> 2026.10.18, "
                "python-dotenv 1.1.0 -> 1.2.2",
                "OK      Jarvis's voice: 3 libraries, none with a flaw on the list",
                "UPDATE  Docker 28.5.1 has known flaws, fixed from 29.10.2",
                "UPDATE  runc 1.3.2 has known flaws, fixed from 1.3.7",
                "UPDATE  containerd 2.1.4 has known flaws, fixed from 2.4.2",
                "UPDATE  site-web-1: 1 of 2 libraries have known flaws: starlette 0.49.1 -> 1.3.1 (image of 2026-08-02)",
                "UPDATE  site-tunnel-1 2026.8.1 has known flaws, fixed from 2026.12.2 (image of 2026-08-02)",
                "UPDATE  Pi-hole has known flaws: Core 6.4 -> 6.7, FTL 6.5 -> 6.9.1 (image of 2026-08-02)",
                "FIX     Memory limits are off in the kernel",
                "OK      Expected: DHCP (546), Pi-hole's DNS (53), SSH (22), device discovery (5353)",
                "LOOK    Port 5003 (tcp) also answers: one of Jarvis's agents, which should answer the Pi only",
                "LOOK    Port 5900 (tcp) also answers: VNC, the Pi's screen",
                "LOOK    Bluetooth is on",
                "FIX     SSH takes a password, so any device at home can try to guess it (2 keys are set up)",
                "FIX     Open to every program on the Pi, not just yours: ~/.jarvis_env, ~/.ssh, ~/.git-credentials, "
                "~/jarvis-home/agents/will_due/.env, ~/site/.env, ~/site/backups",
                "LOOK    The Pi's GitHub key is of the kind that opens all your repos",
                "FIX     ~/site/backups: 1, the newest 9 days old"):
            with self.subTest(line=line):
                self.assertIn("  " + line, text)
        for port in ("41234", "8000", "631"):       # a port to ask from, and two that only the Pi itself reaches
            self.assertNotIn(port, text)
        self.assertNotIn("broke off", text)

    def test_a_pi_that_is_fine(self):
        text = fine_pi(self).report()
        self.assertNotRegex(text, r"(?m)^\s*(UPDATE|FIX|LOOK|\?)\s")
        self.assertIn("\nAll OK.", text)
        self.assertIn("Memory limits: site-web-1 1.5 GB", text)
        self.assertIn("OK      Security updates install by themselves, with a restart when needed", text)
        self.assertNotIn("1970", text)

    def test_no_key_is_ever_shown(self):
        for pi in (old_pi, fine_pi):
            self.assertNotIn(SECRET, pi(self).report())

    def test_it_only_asks_and_never_changes(self):
        pi = old_pi(self)
        pi.report()
        self.assertGreater(len(pi.asked), 15)
        for line in pi.asked:
            self.assertRegex(line, r"^(sudo -n )?(apt list|apt-config dump|/usr/sbin/dkms status|git -C HOME/jarvis-home (log|branch --show|config --get)"
                                   r"|HOME/\S+/python -c|docker (version|ps|inspect|image inspect)|(runc|containerd) --version"
                                   r"|docker exec \S+ (python -c|cloudflared --version|pihole -v)$"
                                   r"|docker exec \S+ python|ss -H|systemctl is-|/usr/sbin/sshd -T)")

    def test_a_new_kernel_that_waits_for_a_restart(self):
        pi = old_pi(self)
        os.makedirs(os.path.join(pi.home, "modules", "6.12.111+rpt-rpi-2712"))
        self.assertIn("FIX     Kernel 6.12.47+rpt-rpi-2712 has known flaws, fixed from 6.12.109; "
                      "6.12.111+rpt-rpi-2712 is installed: restart the Pi to use it", pi.report())

    def test_no_updates_waiting_means_little_if_it_has_not_looked(self):
        pi = fine_pi(self)
        os.utime(pi.apt_lists, (time.time() - 40.5 * 86400,) * 2)
        self.assertIn("?       No updates are waiting. It last looked 40 days ago (sudo apt update looks again)", pi.report())

    def test_automatic_updates_that_leave_the_kernel_out(self):
        debian_only = 'APT::Periodic::Unattended-Upgrade "1";\nUnattended-Upgrade::Origins-Pattern:: "origin=Debian";'
        self.assertIn("FIX     Security updates install by themselves, but not the kernel's",
                      fine_pi(self, **{"apt-config dump": debian_only}).report())
        self.assertIn("FIX     Security updates are set to install by themselves, but the timer that starts them is off",
                      fine_pi(self, **{"systemctl is-enabled apt-daily-upgrade.timer": None}).report())

    def test_a_closed_home_folder_protects_what_is_inside(self):
        for mode in (0o700, 0o750):         # 750: open to your own group, which is you
            pi = old_pi(self)
            os.chmod(pi.home, mode)
            self.assertIn("OK      Your home folder is closed to other accounts", pi.report())

    def test_a_closed_home_folder_says_nothing_about_jarvis_elsewhere(self):
        pi = old_pi(self)
        os.chmod(pi.home, 0o700)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        shutil.copytree(os.path.join(pi.home, "jarvis-home/agents/will_due"), f"{elsewhere}/agents/will_due")
        with mock.patch.object(sc, "REPO", elsewhere):
            text = pi.report()
        self.assertNotIn("closed to other accounts", text)
        self.assertRegex(text, rf"FIX     Open to every program on the Pi, not just yours: .*{elsewhere}/agents/will_due/\.env")

    def test_files_left_over_from_the_setup_and_other_accounts(self):
        pi = fine_pi(self)
        pi.others = [User("pi", "/bin/bash", 1001)]
        for name in ("token.json", "jarvis-home/token.json", "jarvis-home/agents/will_due/credentials.json"):
            open(os.path.join(pi.home, name), "w").close()
        text = pi.report()
        self.assertIn("FIX     Google's sign-in files from the setup, no longer needed: ~/token.json, "
                      "~/jarvis-home/token.json, ~/jarvis-home/agents/will_due/credentials.json\n", text)
        self.assertIn("LOOK    Other accounts with a command line: pi", text)

    def test_what_it_cannot_see_is_never_ok(self):
        pi = old_pi(self)
        pi.answers = {}
        shutil.rmtree(os.path.join(pi.home, "jarvis-env"))
        text = pi.report()
        for line in ("Updates that are waiting: apt doesn't answer", "No list of trusted certificates found for: Jarvis's voice",
                     "Jarvis's agents: its libraries couldn't be listed", "Docker doesn't answer", "ss doesn't answer",
                     "SSH: whether it takes passwords (2 keys are set up)"):
            self.assertIn("  ?       " + line, text)
        self.assertNotIn("broke off", text)

    def test_it_names_the_library_whose_certificates_are_old(self):
        pi = fine_pi(self)
        pi.voice_library_brings("grpc/_cython/_credentials/roots.pem", BAD_LIST)
        pi.voice_library_brings("pip/_vendor/certifi/cacert.pem", BAD_LIST)
        text = pi.report()
        forged = "Certificates forged with emSign's weak keys (October 2026)"
        self.assertIn(f"UPDATE  {forged} still pass in: Jarvis's voice (grpcio, pip)\n", text)
        self.assertIn(f"OK      {forged} no longer pass in: the system, Jarvis's agents\n", text)

    def test_a_list_without_emsign_can_still_let_it_in(self):
        pi = fine_pi(self)
        pi.voice_library_brings("grpc/_cython/_credentials/roots.pem", OTHER_BAD_LIST)
        self.assertIn("still pass in: Jarvis's voice (grpcio)\n", pi.report())

    def test_what_an_image_was_built_with_is_no_alarm(self):
        """Its own pip comes back with every rebuild. Jarvis's pip is another matter: it fetches the updates."""
        tools = {"pip": "25.0.1", "setuptools": "70.0.0", "wheel": "0.45.1"}
        text = fine_pi(self, **{"docker exec site-web-1 python -c": json.dumps({"starlette": "1.11.2", "PyJWT": "2.15.1", **tools}),
                                "HOME/jarvis-env/bin/python -c": json.dumps({"numpy": "2.3.1", **tools})}).report()
        self.assertIn("OK      site-web-1: 2 libraries, none with a flaw on the list", text)
        self.assertIn("UPDATE  Jarvis's voice: 3 of 4 libraries have known flaws: pip 25.0.1 -> 26.2.2, "
                      "setuptools 70.0.0 -> 78.1.1, wheel 0.45.1 -> 0.46.2\n", text)

    def test_a_list_that_no_program_uses_is_no_alarm(self):
        pi = fine_pi(self)
        folder = os.path.join(pi.home, "jarvis-home/agents/venv/lib/python3.13/site-packages/httplib2")
        os.mkdir(folder)
        with open(os.path.join(folder, "cacerts.txt"), "w") as f:
            f.write(BAD_LIST)
        self.assertIn("\nAll OK.", pi.report())

    def test_a_part_that_breaks_does_not_stop_the_others(self):
        text = fine_pi(self, **{"HOME/jarvis-home/agents/venv/bin/python -c": "not json"}).report()
        self.assertIn("  ?       This part broke off: JSONDecodeError", text)
        self.assertIn("OK      SSH takes keys only", text)

    def test_it_says_when_its_own_list_is_old(self):
        class Later(date):
            @classmethod
            def today(cls):
                return cls(2027, 6, 1)
        pi = fine_pi(self)
        self.assertNotIn("Its list of known flaws", pi.report())
        with mock.patch.object(sc, "date", Later):
            self.assertIn(f"LOOK    Its list of known flaws is from {sc.LIST_DATE:%b %d, %Y}: git pull may bring a newer one", pi.report())

    def test_it_runs_on_its_own(self):
        """As its own program, on a computer where none of the commands is found."""
        with tempfile.TemporaryDirectory() as empty:
            done = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, cwd=empty,
                                  env={"PATH": empty, "HOME": empty})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertNotIn("broke off", done.stdout)
        self.assertIn("What to do about each", done.stdout)


if __name__ == "__main__":
    unittest.main()
