"""Tests for bstack's push gate hook (plugins/bstack/hooks/push_gate.py), run as Claude Code runs it:
JSON on stdin, a real remote and worktree on disk, and a fake `ledger` on PATH."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "plugins/bstack/hooks/push_gate.py"

FAKE_LEDGER = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LEDGER_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
"""

INCIDENT_2026_11_29 = """cd {worktree} && git add AGENTS.md && git commit -q -F - --trailer 'Verified: verify-work' <<'EOF'
docs(agents): rank from roadmap.py's output instead of grepping roadmaps

Merge after agent-kit's R51 pull request: git push origin main would be wrong.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
EOF
git push -q -u origin docs/r51-roadmap-reader 2>&1 | tail -2; git log --oneline -1 | cat"""


class PushGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.com\n")
        self.git_env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1"}
        self.remote = self.tmp / "remote.git"
        self.clone = self.tmp / "clone"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(self.tmp, "clone", "-q", str(self.remote), str(self.clone))
        self.git(self.clone, "commit", "-q", "--allow-empty", "-m", "init")
        self.git(self.clone, "push", "-q", "origin", "main")
        self.git(self.clone, "remote", "set-head", "origin", "main")
        self.policy = self.tmp / "policy.yaml"
        self.flags_root = self.tmp / "flags"
        (self.flags_root / ".audit" / "runs").mkdir(parents=True)
        (self.tmp / "flags.yaml").write_text(f"root: '{self.flags_root}'\nmachine: 'test-mac'\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "ledger").write_text(FAKE_LEDGER)
        (bin_dir / "ledger").chmod(0o755)
        self.ledger_log = self.tmp / "ledger.log"
        self.env = {**self.git_env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "BSTACK_POLICY": str(self.policy), "BSTACK_FLAGS": str(self.tmp / "flags.yaml"),
                    "BSTACK_LEAK_CONFIG": str(self.tmp / "no-leak.yaml"), "BSTACK_CHECKS_STATE": str(self.tmp / "state"), "FAKE_LEDGER_LOG": str(self.ledger_log)}
        self.set_policy("enforce")

    def git(self, cwd, *args):
        subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=self.git_env)

    def worktree(self, branch, push_default="tracking", track=True):
        self.git(self.clone, "config", "push.default", push_default)
        path = self.tmp / branch.replace("/", "-")
        self.git(self.clone, "worktree", "add", "-q", *([] if track else ["--no-track"]),
                 "-b", branch, str(path), "origin/main")
        self.git(path, "commit", "-q", "--allow-empty", "-m", "work")
        return path

    def set_policy(self, mode):
        lines = ["version: 1", "identity:", "  human: 'tester@github'", "approvers: {}"]
        if mode:
            lines += ["checks:", f"  push-gate: '{mode}'"]
        self.policy.write_text("\n".join(lines) + "\n")

    def run_hook(self, command, cwd, tool="Bash"):
        transcript = self.tmp / "t.jsonl"
        transcript.write_text("")
        event = {"session_id": "sess-1", "transcript_path": str(transcript), "cwd": str(cwd),
                 "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}
        out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True,
                             text=True, env=self.env, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout) if out.stdout.strip() else None

    def logged(self):
        if not self.ledger_log.exists():
            return []
        calls = [json.loads(line) for line in self.ledger_log.read_text().splitlines()]
        return [json.loads(c[c.index("--data") + 1]) for c in calls if c[0] == "append"]

    def assert_asks(self, out, branch="main"):
        self.assertIsNotNone(out, "a push that lands on the default branch goes to the human")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "ask")
        self.assertIn(f"updates {branch} on origin", hso["permissionDecisionReason"])

    def assert_lands_on_main(self, cwd, command):
        before = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "main"], capture_output=True,
                                text=True, env=self.git_env).stdout
        subprocess.run(["bash", "-c", command], cwd=cwd, capture_output=True, env=self.git_env)
        after = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "main"], capture_output=True,
                               text=True, env=self.git_env).stdout
        self.assertNotEqual(before, after, f"the reproduction must really reach main: {command}")

    def test_the_2026_11_29_push_is_stopped(self):
        wt = self.worktree("docs/r51-roadmap-reader")
        (wt / "AGENTS.md").write_text("x\n")
        command = INCIDENT_2026_11_29.format(worktree=wt)
        self.assert_asks(self.run_hook(command, self.tmp / "elsewhere"))
        self.assert_lands_on_main(self.tmp, command)

    def test_every_shape_that_follows_a_main_upstream_is_stopped(self):
        wt = self.worktree("docs/x")
        for command in ("git push", "git push origin", "git push origin docs/x", "git push -u origin docs/x",
                        "git push origin refs/heads/docs/x", "git push --force-with-lease origin +docs/x"):
            with self.subTest(command):
                self.assert_asks(self.run_hook(command, wt))

    def test_the_prompt_names_a_branch_of_its_own(self):
        wt = self.worktree("docs/x")
        self.assertIn("HEAD:refs/heads/docs/x`", self.run_hook("git push", wt)["hookSpecificOutput"]
                      ["permissionDecisionReason"])
        self.git(self.clone, "config", "push.default", "simple")
        reason = self.run_hook("git push origin main", self.clone)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("HEAD:refs/heads/<branch>`", reason, "from main itself, the prompt can't name main as the fix")

    def test_explicit_pushes_to_main_are_stopped(self):
        wt = self.worktree("docs/x", push_default="simple", track=False)
        for command in ("git push origin HEAD:main", "git push origin HEAD:refs/heads/main",
                        f"git -C {self.clone} push origin main", "git push origin :main",
                        "FOO=1 git -c push.default=tracking push origin docs/x:main", "git push --all origin"):
            with self.subTest(command):
                self.assert_asks(self.run_hook(command, wt))

    def test_a_tracking_worktree_pushed_to_its_own_name_is_quiet(self):
        wt = self.worktree("docs/x")
        for command in ("git push -u origin HEAD", "git push origin HEAD",
                        "git push -u origin HEAD:refs/heads/docs/x", "git push origin docs/x:docs/x",
                        "git push origin refs/heads/docs/x:refs/heads/docs/x"):
            with self.subTest(command):
                self.assertIsNone(self.run_hook(command, wt))

    def test_branch_pushes_are_quiet_without_tracking(self):
        for push_default, track in (("simple", True), ("simple", False), ("tracking", False)):
            wt = self.worktree(f"docs/{push_default}-{track}", push_default=push_default, track=track)
            for command in (f"git push -u origin docs/{push_default}-{track}", "git push -u origin HEAD"):
                with self.subTest(f"{push_default} track={track}: {command}"):
                    self.assertIsNone(self.run_hook(command, wt))

    def test_bare_push_under_simple_is_left_to_git(self):
        wt = self.worktree("docs/x", push_default="simple")
        self.assertIsNone(self.run_hook("git push", wt), "simple refuses this push itself")

    def test_push_text_that_is_not_a_push_is_quiet(self):
        wt = self.worktree("docs/x")
        for command in ('git commit -m "git push origin main"', "echo git push origin main",
                        "git push --dry-run origin docs/x", "git log origin/main..HEAD",
                        "cat <<'EOF'\ngit push origin main\nEOF"):
            with self.subTest(command):
                self.assertIsNone(self.run_hook(command, wt))
        self.assertIsNone(self.run_hook("git push origin HEAD:main", wt, tool="Write"))

    def test_observe_logs_one_would_block_and_allows_the_push(self):
        self.set_policy("observe")
        wt = self.worktree("docs/x")
        self.assertIsNone(self.run_hook("git push -u origin docs/x", wt), "observe never stops a push")
        [entry] = self.logged()
        self.assertEqual((entry["kind"], entry["check"], entry["outcome"]), ("would-block", "push-gate", "observe"))
        self.assertIn("updates main on origin", entry["reason"])

    def test_a_policy_without_the_check_observes(self):
        self.set_policy(None)
        wt = self.worktree("docs/x")
        self.assertIsNone(self.run_hook("git push", wt))
        self.assertEqual([e["outcome"] for e in self.logged()], ["observe"])

    def test_off_does_nothing(self):
        self.set_policy("off")
        wt = self.worktree("docs/x")
        self.assertIsNone(self.run_hook("git push", wt))
        self.assertEqual(self.logged(), [])

    def test_the_remotes_default_branch_is_read_from_origin_head(self):
        self.git(self.clone, "push", "-q", "origin", "main:trunk")
        self.git(self.clone, "remote", "set-head", "origin", "trunk")
        wt = self.worktree("docs/x", push_default="simple", track=False)
        self.assert_asks(self.run_hook("git push origin HEAD:trunk", wt), branch="trunk")
        self.assertIsNone(self.run_hook("git push origin HEAD:main", wt), "main is not this remote's default")


if __name__ == "__main__":
    unittest.main()
