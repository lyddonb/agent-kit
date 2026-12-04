"""Tests for bstack's leak gate (plugins/bstack/hooks/leak_gate.py), run as Claude Code runs the commit and
push gates: JSON on stdin, real repos on disk, a fake `gh` that answers who is public, a fake `ledger`, and
books built by test_quality_visibility. Every repo and link here is made up."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_quality_visibility as tv

ROOT = Path(__file__).resolve().parent.parent
COMMIT_HOOK = ROOT / "plugins/bstack/hooks/commit_gate.py"
PUSH_HOOK = ROOT / "plugins/bstack/hooks/push_gate.py"

FAKE_LEDGER = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LEDGER_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
"""

FAKE_GH = """#!/usr/bin/env python3
import sys
slug = sys.argv[2].split("repos/", 1)[1]
print("false" if slug == "acme/open-lib" else "true")
"""

COMMIT = "git commit -q -m 'docs: a change'"


class LeakGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.com\n")
        self.git_env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1"}
        self.books = self.tmp / "books-repo"
        tv.leak_books().write(self.books)
        self.repo = self.tmp / "repo"
        self.remote = self.tmp / "remote.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(self.tmp, "clone", "-q", str(self.remote), str(self.repo))
        (self.repo / "README.md").write_text("hello\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "init")
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "remote", "set-head", "origin", "main")
        self.set_slug("acme/open-lib")
        (self.tmp / "policy.yaml").write_text("identity:\n  human: 'tester@github'\n")
        (self.tmp / "flags.yaml").write_text(f"root: '{self.tmp / 'flags'}'\nmachine: 'test-mac'\n")
        (self.tmp / "flags" / ".audit" / "runs").mkdir(parents=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("ledger", FAKE_LEDGER), ("gh", FAKE_GH)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.ledger_log = self.tmp / "ledger.log"
        self.env = {**self.git_env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "BSTACK_POLICY": str(self.tmp / "policy.yaml"), "BSTACK_FLAGS": str(self.tmp / "flags.yaml"),
                    "BSTACK_CHECKS_STATE": str(self.tmp / "state"), "FAKE_LEDGER_LOG": str(self.ledger_log),
                    "BSTACK_LEAK_BOOKS": str(self.books), "BSTACK_LEAK_CONFIG": str(self.tmp / "none.yaml")}

    def git(self, cwd, *args):
        subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=self.git_env)

    def set_slug(self, slug):
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin", f"git@github.com:/{slug}"],
                       check=True, env=self.git_env)
        self.git(self.repo, "config", "remote.origin.pushurl", str(self.remote))

    def write_policy(self, text):
        (self.tmp / "policy.yaml").write_text("identity:\n  human: 'tester@github'\n" + text)

    def change(self, text, stage=True):
        (self.repo / "notes.md").write_text(text)
        if stage:
            self.git(self.repo, "add", "-A")

    def run_hook(self, hook, command, env=None):
        event = {"session_id": "s1", "transcript_path": str(self.tmp / "none.jsonl"), "cwd": str(self.repo),
                 "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        out = subprocess.run([sys.executable, str(hook)], input=json.dumps(event), capture_output=True,
                             text=True, env=env or self.env, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def leak_entries(self):
        if not self.ledger_log.exists():
            return []
        calls = [json.loads(line) for line in self.ledger_log.read_text().splitlines()]
        entries = [json.loads(c[c.index("--data") + 1]) for c in calls if c[0] == "append"]
        return [e for e in entries if e["check"] == "leak-gate"]

    def test_a_commit_in_a_public_repo_that_carries_a_private_link_is_logged_and_allowed(self):
        self.change(f"see {tv.SECRET_LINK}\n")
        out = self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(out.stdout.strip(), "", "the leak gate never blocks")
        [entry] = self.leak_entries()
        self.assertEqual((entry["kind"], entry["outcome"], entry["repo"]), ("would-block", "observe", "repo"))
        self.assertIn("link", entry["reason"])
        self.assertNotIn("secret-app", json.dumps(entry), "the log names the kinds found, not the private text")

    def test_unstaged_edits_count_for_commit_a(self):
        self.git(self.repo, "add", "-A")
        self.change(f"see {tv.SECRET_LINK}\n", stage=False)
        self.git(self.repo, "add", "-N", "notes.md")
        self.run_hook(COMMIT_HOOK, "git commit -q -a -m 'docs: x'")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_private_string_in_the_commit_message_is_found(self):
        self.change("clean\n")
        self.run_hook(COMMIT_HOOK, f"git commit -q -m 'fix: see acme/secret-app'")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_clean_commit_logs_nothing(self):
        self.change("nothing private here\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [])

    def test_a_line_already_in_the_repo_is_not_checked_again(self):
        (self.repo / "old.md").write_text(f"{tv.SECRET_LINK}\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "old")
        (self.repo / "old.md").write_text(f"{tv.SECRET_LINK}\nand a clean line\n")
        self.git(self.repo, "add", "-A")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [], "only what the commit adds is checked")

    def test_a_private_repo_is_not_checked(self):
        self.set_slug("acme/closed-app")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [])

    def test_a_push_checks_what_the_branch_adds_over_the_default_branch(self):
        self.git(self.repo, "checkout", "-q", "-b", "feat/x")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "commit", "-q", "-m", "feat: x")
        self.run_hook(PUSH_HOOK, "git push -u origin HEAD:refs/heads/feat/x")
        [entry] = self.leak_entries()
        self.assertIn("push", entry["reason"])

    def test_a_clean_push_logs_nothing(self):
        self.git(self.repo, "checkout", "-q", "-b", "feat/x")
        self.change("fine\n")
        self.git(self.repo, "commit", "-q", "-m", "feat: x")
        self.run_hook(PUSH_HOOK, "git push -u origin HEAD:refs/heads/feat/x")
        self.assertEqual(self.leak_entries(), [])

    def test_with_no_books_it_does_nothing_and_says_so_once(self):
        env = {k: v for k, v in self.env.items() if k != "BSTACK_LEAK_BOOKS"}
        self.change(f"see {tv.SECRET_LINK}\n")
        first = self.run_hook(COMMIT_HOOK, COMMIT, env)
        second = self.run_hook(COMMIT_HOOK, COMMIT, env)
        self.assertIn("no books configured", first.stderr)
        self.assertNotIn("no books configured", second.stderr)
        self.assertEqual(self.leak_entries(), [])

    def test_the_books_path_can_come_from_the_config_file(self):
        env = {k: v for k, v in self.env.items() if k != "BSTACK_LEAK_BOOKS"}
        (self.tmp / "none.yaml").write_text(f"books: '{self.books}'\n")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT, env)
        self.assertEqual(len(self.leak_entries()), 1)

    def test_off_does_nothing(self):
        self.write_policy("checks:\n  leak-gate: 'off'\n")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [])

    def test_enforce_still_only_observes(self):
        self.write_policy("checks:\n  leak-gate: 'enforce'\n  commit-gate: 'off'\n")
        self.change(f"see {tv.SECRET_LINK}\n")
        out = self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(out.stdout.strip(), "")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_repos_own_config_runs_nothing(self):
        marker = self.tmp / "ran"
        hook = self.tmp / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        self.change(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "config", "core.fsmonitor", str(hook))
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertFalse(marker.exists(), "the repo's core.fsmonitor must not run")
        self.assertEqual(len(self.leak_entries()), 1)


if __name__ == "__main__":
    unittest.main()
