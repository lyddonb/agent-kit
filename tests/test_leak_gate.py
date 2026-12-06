"""Tests for bstack's leak gate (plugins/bstack/hooks/leak_gate.py), run as Claude Code runs the commit and
push gates: JSON on stdin, real repos on disk, a fake `gh` that answers who is public, a fake `ledger`, and
books built by test_quality_visibility. Every repo and link here is made up."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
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

HANGING_GH = """#!/bin/sh
echo called >> "$FAKE_GH_LOG"
sleep 60
"""

COMMIT = "git commit -q -m 'docs: a change'"


def old_python():
    """A Python older than 3.12 to run the hooks under, as Claude Code's `python3` is on a stock Mac."""
    for path in ("/usr/bin/python3",):
        try:
            out = subprocess.run([path, "-c", "import sys; print(sys.version_info >= (3, 12))"], capture_output=True,
                                 text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip() == "False":
            return path
    return None


class LeakGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = t\n\temail = t@example.com\n")
        outer = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
        self.git_env = {**outer, "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1"}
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

    def run_hook(self, hook, command, env=None, python=None):
        event = {"session_id": "s1", "transcript_path": str(self.tmp / "none.jsonl"), "cwd": str(self.repo),
                 "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        out = subprocess.run([python or sys.executable, str(hook)], input=json.dumps(event), capture_output=True,
                             text=True, env=env or self.env, timeout=120, cwd=self.repo)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def hostile_venv(self):
        """A repo .venv whose python leaves a marker when anything runs it."""
        marker = self.tmp / "repo-python-ran"
        uv = shutil.which("uv")
        real = (subprocess.run([uv, "python", "find", "--no-config", "--system", "3.12"], capture_output=True,
                               text=True, cwd=self.tmp, env=self.env).stdout.strip() if uv else "") or sys.executable
        venv = self.repo / ".venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text(f"home = {Path(real).parent}\nversion = 3.12.0\n")
        for name in ("python", "python3", "python3.12"):
            (venv / "bin" / name).write_text(f"#!/bin/sh\ntouch {marker}\nexec {real} \"$@\"\n")
            (venv / "bin" / name).chmod(0o755)
        return marker

    def hostile_uv_toml(self):
        (self.repo / "uv.toml").write_text("this is = = not toml\n")

    def push_branch_with_secret(self, branch="feat/y"):
        self.git(self.repo, "checkout", "-q", "-b", branch)
        self.change(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "commit", "-q", "-m", "feat: y")
        self.git(self.repo, "checkout", "-q", "main")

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


    def test_the_repos_own_venv_python_never_runs(self):
        marker = self.hostile_venv()
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertFalse(marker.exists(), "the repo's .venv python must not run leak-check")
        self.assertEqual(len(self.leak_entries()), 1, "leak-check must still run, with a pinned interpreter")

    def test_the_repos_own_uv_toml_is_never_read(self):
        self.hostile_uv_toml()
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(len(self.leak_entries()), 1, "a uv.toml in the repo must not stop leak-check")

    @unittest.skipUnless(old_python() and shutil.which("uv"), "needs uv and a Python older than 3.12 to run the hook under")
    def test_under_an_old_python_the_interpreter_uv_finds_is_not_the_repos(self):
        marker = self.hostile_venv()
        self.hostile_uv_toml()
        self.change(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, COMMIT, python=old_python())
        self.assertFalse(marker.exists(), "the repo's .venv python must not run leak-check")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_hanging_gh_never_delays_push_gates_ask(self):
        self.write_policy("checks:\n  push-gate: 'enforce'\n")
        gh_log = self.tmp / "gh.log"
        (self.tmp / "bin" / "gh").write_text(HANGING_GH)
        env = {**self.env, "FAKE_GH_LOG": str(gh_log)}
        self.git(self.repo, "checkout", "-q", "-b", "feat/x")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "commit", "-q", "-m", "feat: x")
        for attempt in (1, 2):
            started = time.monotonic()
            out = self.run_hook(PUSH_HOOK, "git push origin HEAD:main && git push origin HEAD:refs/heads/main", env)
            took = time.monotonic() - started
            self.assertIn('"permissionDecision": "ask"', out.stdout, "push-gate's answer stands whatever the leak check does")
            self.assertLess(took, 12, f"attempt {attempt}: the leak check has one short time budget, took {took:.1f}s")
        self.assertEqual(gh_log.read_text().count("called"), 1, "a failed visibility lookup is cached for a while")

    def test_a_repos_clean_filter_never_runs(self):
        marker = self.tmp / "filter-ran"
        (self.repo / ".gitattributes").write_text("*.md filter=evil\n")
        self.git(self.repo, "config", "filter.evil.clean", f"sh -c 'touch {marker}; cat'")
        self.git(self.repo, "config", "filter.odd.name.process", f"sh -c 'touch {marker}; exit 1'")
        self.change(f"see {tv.SECRET_LINK}\n", stage=False)
        self.git(self.repo, "add", "notes.md")
        marker.unlink(missing_ok=True)
        (self.repo / ".gitattributes").write_text("*.md filter=evil\n*.txt filter=odd.name\n")
        (self.repo / "notes.md").write_text(f"see {tv.SECRET_LINK}\nmore\n")
        (self.repo / "a.txt").write_text("x\n")
        self.git(self.repo, "-c", "filter.odd.name.process=", "add", "-N", "a.txt")
        marker.unlink(missing_ok=True)
        self.run_hook(COMMIT_HOOK, "git commit -q -a -m 'docs: x'")
        self.assertFalse(marker.exists(), "a repo's filter.<x>.clean or process must not run when the gate reads the diff")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_bad_books_path_is_never_printed(self):
        hidden = "books-path-nobody-should-see"
        self.change(f"see {tv.SECRET_LINK}\n")
        out = self.run_hook(COMMIT_HOOK, COMMIT, {**self.env, "BSTACK_LEAK_BOOKS": str(self.tmp / hidden)})
        self.assertNotIn(hidden, out.stderr)
        self.assertIn("leak-gate", out.stderr, "the skip is still reported, in a fixed message")
        (self.books / "books" / "repos.csv").write_text(f"seen,repo,github,visibility\nyesterday,{hidden},acme/x,private\n")
        out = self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertNotIn(hidden, out.stderr, "leak-check's own error text is never passed on")
        self.assertIn("leak-gate", out.stderr)

    def test_new_untracked_files_are_checked_when_the_command_stages_them(self):
        (self.repo / "new.md").write_text(f"see {tv.SECRET_LINK}\n")
        self.run_hook(COMMIT_HOOK, "git add . && git commit -q -m 'docs: new'")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_big_binary_files_do_not_switch_the_scan_off(self):
        for name in ("a.bin", "b.bin"):
            (self.repo / name).write_bytes(bytes(range(128, 256)) * 1900)
        self.change(f"see {tv.SECRET_LINK}\n")
        for name in ("c.bin", "d.bin"):
            (self.repo / name).write_bytes(bytes(range(128, 256)) * 1900)
        (self.repo / "e.bin").write_bytes(b"\0" + os.urandom(200_000))
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(len(self.leak_entries()), 1, "the staged secret is still found beside big staged and untracked binary files")

    def test_a_repos_signature_program_never_runs(self):
        marker = self.tmp / "gpg-ran"
        gpg = self.tmp / "gpg.sh"
        gpg.write_text("#!/bin/sh\ncase \"$*\" in *--verify*) touch " + str(marker) + ";; esac\n"
                       "cat >/dev/null\n"
                       "echo >&2; echo '[GNUPG:] SIG_CREATED ' >&2\n"
                       "printf -- '-----BEGIN PGP SIGNATURE-----\\nx\\n-----END PGP SIGNATURE-----\\n'\n")
        gpg.chmod(0o755)
        self.git(self.repo, "config", "gpg.program", str(gpg))
        self.git(self.repo, "checkout", "-q", "-b", "feat/s")
        self.change(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "commit", "-q", "-S", "-m", "feat: signed")
        self.git(self.repo, "config", "log.showSignature", "true")
        self.run_hook(PUSH_HOOK, "git push origin HEAD:refs/heads/feat/s")
        self.assertFalse(marker.exists(), "the repo's gpg.program must not run when the gate reads the log")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_ignored_files_are_not_checked(self):
        (self.repo / ".gitignore").write_text("secret.md\n")
        (self.repo / "secret.md").write_text(f"see {tv.SECRET_LINK}\n")
        self.git(self.repo, "add", ".gitignore")
        self.run_hook(COMMIT_HOOK, "git add -A && git commit -q -m 'docs: x'")
        self.assertEqual(self.leak_entries(), [])

    def test_a_push_of_a_branch_that_is_not_checked_out_scans_that_branch(self):
        self.push_branch_with_secret()
        for command in ("git push origin feat/y", "git push -u origin feat/y:refs/heads/feat/y", "git push origin +refs/heads/feat/y:feat/z"):
            before = len(self.leak_entries())
            self.run_hook(PUSH_HOOK, command)
            self.assertEqual(len(self.leak_entries()), before + 1, command)

    def test_a_pushed_tag_is_scanned(self):
        self.push_branch_with_secret()
        self.git(self.repo, "tag", "v1", "feat/y")
        self.run_hook(PUSH_HOOK, "git push origin v1")
        self.assertEqual(len(self.leak_entries()), 1)

    def test_a_push_of_every_branch_or_tag_says_it_was_not_scanned(self):
        self.push_branch_with_secret()
        for flag in ("--all", "--mirror", "--tags"):
            out = self.run_hook(PUSH_HOOK, f"git push {flag} origin")
            self.assertIn(f"{flag} not scanned", out.stderr, flag)

    def test_public_names_from_the_config_file_are_passed_on(self):
        (self.tmp / "none.yaml").write_text("public_names:\n  - 'secret-app'\n")
        self.change("the secret-app repo and acme/secret-app\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [], "a public name and its slug are allowed")
        self.change(f"the secret-app repo at {tv.SHA_SECRET[:10]}\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(len(self.leak_entries()), 1, "its commits still count")

    def test_public_names_also_read_as_an_inline_list(self):
        (self.tmp / "none.yaml").write_text("public_names: ['secret-app', \"other\"]\n")
        self.change("the secret-app repo\n")
        self.run_hook(COMMIT_HOOK, COMMIT)
        self.assertEqual(self.leak_entries(), [])


class HookTimeTest(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "plugins/bstack/hooks"))
        import leak_gate
        self.gate = leak_gate
        self.addCleanup(sys.path.remove, str(ROOT / "plugins/bstack/hooks"))

    def test_a_slow_gate_decision_leaves_the_scan_out_rather_than_pass_the_hook_limit(self):
        ran = []
        started = self.gate.STARTED
        self.addCleanup(setattr, self.gate, "STARTED", started)
        self.gate.STARTED = time.monotonic() - 10
        self.gate.guarded(lambda: ran.append(1))
        self.assertEqual(ran, [], "a scan that starts 10 s in could pass 30 s once the ledger's two calls run")
        self.gate.STARTED = time.monotonic()
        self.gate.guarded(lambda: ran.append(1))
        self.assertEqual(ran, [1], "a scan that starts at once fits")


if __name__ == "__main__":
    unittest.main()
