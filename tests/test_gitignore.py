"""Keys, and what Jarvis keeps about people, must stay out of git. So must the
copies that an editor or a sign-in script makes of a file with keys."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from helpers import REPO

PRIVATE = [
    "agents/will_due/.env", "agents/ray_mote/.env.k3x9", "agents/ray_mote/.env.save", "token.json", "credentials.json",
    # with JARVIS_HOME, or the whole home folder, in here
    ".jarvis_env", ".jarvis_env.save", ".jarvis_env~", ".jarvis_env.k3x9", "jarvis_state.db", "routing_log.csv",
    "timers.json", "music.json", "voice_profiles/ann.npy", "pihole/etc-pihole/pihole.toml",
]
OURS = [".gitignore", "jarvis-pi.py", "agents/will_due/.env.example", "deploy/jarvis_env.example",
        "pihole/docker-compose.yml"]


class IgnoreList(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_takes_in_the_code_and_nothing_private(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for name in PRIVATE + OURS:
            os.makedirs(os.path.dirname(os.path.join(folder, name)), exist_ok=True)
            open(os.path.join(folder, name), "w").close()
        shutil.copy(os.path.join(REPO, ".gitignore"), folder)

        def git(*args):
            return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, check=True).stdout
        git("init", "-q")
        self.assertEqual(set(re.findall(r"^add '(.*)'$", git("add", "-A", "-n"), re.M)), set(OURS))


if __name__ == "__main__":
    unittest.main()
