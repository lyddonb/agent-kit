"""Tests for parallel-next's one-command report (plugins/bstack/skills/parallel-next/scripts/next.py):
its output is the three commands' output, section by section."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "plugins/bstack/skills"
NEXT = SKILLS / "parallel-next/scripts/next.py"
WAITING = SKILLS / "waiting-on-me/scripts/waiting.py"
INFLIGHT = SKILLS / "parallel-next/scripts/inflight.py"
ROADMAP = SKILLS / "parallel-next/scripts/roadmap.py"
FIXTURES = ROOT / "tests/fixtures/waiting"

FAKE_GH = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
print(json.dumps([]))
"""

ROADMAP_MD = """# Roadmap

## P0

### R1. First thing
**What:** do it.
**Done when:** it is done.
**Prioritize when:** now.
"""

SESSIONS = [{"title": "R1 work", "cwd": "WORKSPACE/alpha", "running": True,
             "last_active": "2026-12-03T10:00:00Z", "pr_state": None}]


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


def sections(text):
    parts = re.split(r"^== (\w+) ==\n", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


class NextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.ws = cls.tmp / "ws"
        for name in ("alpha", "beta"):
            shutil.copytree(FIXTURES / name, cls.ws / name)
        (cls.ws / "alpha/ROADMAP.md").write_text(ROADMAP_MD)
        for repo in cls.ws.iterdir():
            git(repo, "init", "-q", "-b", "main")
            git(repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
            git(repo, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "fixture")
            git(repo, "remote", "add", "origin", f"git@github.com:/example/{repo.name}")
            git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        bin_dir = cls.tmp / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        cls.sessions = cls.tmp / "sessions.json"
        cls.sessions.write_text(json.dumps(SESSIONS).replace("WORKSPACE", str(cls.ws)))
        cls.env = {**os.environ, "INFLIGHT_GH": str(gh), "ROADMAP_GH": str(gh), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def run_script(self, script, *args):
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=self.env)

    def test_each_section_is_that_commands_output(self):
        ws = str(self.ws)
        one = self.run_script(NEXT, ws, "--sessions", str(self.sessions))
        self.assertEqual(list(sections(one.stdout)), ["waiting", "inflight", "roadmap"])
        got = sections(one.stdout)
        want = {"waiting": self.run_script(WAITING, ws),
                "inflight": self.run_script(INFLIGHT, ws, "--sessions", str(self.sessions)),
                "roadmap": self.run_script(ROADMAP, ws)}
        for name, done in want.items():
            self.assertEqual(got[name], done.stdout, f"{name} section differs from running {name} alone")
        self.assertIn("R1", got["roadmap"], "the fixture's roadmap item must reach the report")
        self.assertEqual(one.returncode, max(d.returncode for d in want.values()))

    def test_flags_reach_their_scripts(self):
        ws = str(self.ws)
        one = self.run_script(NEXT, ws, "--no-pulls", "--github", "example/alpha")
        got = sections(one.stdout)
        self.assertEqual(got["waiting"], self.run_script(WAITING, ws, "--github", "example/alpha").stdout)
        self.assertEqual(got["roadmap"], self.run_script(ROADMAP, ws, "--no-pulls").stdout)

    def test_the_exit_code_is_the_highest(self):
        bad = self.tmp / "sessions-bad.json"
        bad.write_text(json.dumps([{"title": "x"}]))
        one = self.run_script(NEXT, str(self.ws), "--sessions", str(bad))
        self.assertEqual(one.returncode, 1)
        self.assertIn("cannot read --sessions", one.stderr)
        self.assertIn("roadmap", sections(one.stdout), "a failed section must not stop the ones after it")


if __name__ == "__main__":
    unittest.main()
