"""The settings examples people copy: each must work as copied.

- agents/<name>/.env is read by systemd (EnvironmentFile), which keeps a
  comment after a value as part of the value.
- ~/.jarvis_env may be loaded with plain `source`, which only passes on
  exported settings."""
import glob
import json
import os
import re
import unittest

from helpers import AGENTS, REPO


def lines(path):
    with open(path) as f:
        return f.read().splitlines()


class SettingsExamples(unittest.TestCase):
    def test_agent_settings_have_no_comment_after_the_value(self):
        files = glob.glob(os.path.join(AGENTS, "*", ".env.example"))
        self.assertGreaterEqual(len(files), 7)
        for path in files:
            for line in lines(path):
                if re.match(r"(# )?[A-Z_]+=", line):
                    self.assertNotIn("#", line.removeprefix("# "), f"{path}: {line}")
                    self.assertNotIn("export", line, path)

    def test_shared_settings_are_exported(self):
        for line in lines(os.path.join(REPO, "deploy", "jarvis_env.example")):
            self.assertNotRegex(line, r"^(# )?[A-Z_]+=", "needs export")

    def test_the_guides_export_what_they_add(self):
        for path in glob.glob(os.path.join(REPO, "docs", "*.md")):
            for line in lines(path):
                if ">> ~/.jarvis_env" in line:
                    self.assertIn("export ", line, path)

    def test_every_agent_has_a_port_and_a_service(self):
        with open(os.path.join(REPO, "registry.json")) as f:
            agents = json.load(f)["agents"]
        script = "\n".join(lines(os.path.join(REPO, "deploy", "pi_deploy.sh")))
        for a in agents:
            port = re.search(r":(\d+)/", a["endpoint"]).group(1)
            self.assertIn(f"[{a['id']}]={port}", script, "the installer and registry.json must agree")


if __name__ == "__main__":
    unittest.main()
