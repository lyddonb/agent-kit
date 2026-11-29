"""Tests for beau-mode's pr_ready.py: a ready-to-merge verdict read from `gh pr view`.

A fake `gh` first on PATH prints a fixture, so the script runs exactly as the Opening a PR
playbook runs it, without the network. The fixtures in tests/fixtures/pr_ready are recorded
`gh pr view --json` output: pending.json is agent-kit PR 151 while `validate` was running,
merged.json is agent-kit PR 165 after merge, no-checks.json is an open CLEAN pull request with no
CI. No recorded open pull request was CLEAN with checks, so the green case is built from
merged.json's recorded checks.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/beau-mode/scripts/pr_ready.py"
FIXTURES = ROOT / "tests/fixtures/pr_ready"

FAKE_GH = f'''#!{sys.executable}
import os, sys
with open(os.environ["FAKE_GH_ARGV"], "w") as f:
    f.write("\\n".join(sys.argv[1:]))
code = int(os.environ.get("FAKE_GH_EXIT", "0"))
if code:
    sys.stderr.write("GraphQL: Could not resolve to a PullRequest with the number of 9999.\\n")
    sys.exit(code)
sys.stdout.write(open(os.environ["FAKE_GH_OUT"]).read())
'''


def recorded(name):
    return json.loads((FIXTURES / name).read_text())


def clean():
    pr = recorded("merged.json")
    pr.update(state="OPEN", mergeable="MERGEABLE", mergeStateStatus="CLEAN")
    return pr


class PrReadyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        gh = self.tmp / "bin/gh"
        gh.parent.mkdir()
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.env = dict(os.environ, PATH=f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
                        FAKE_GH_OUT=str(self.tmp / "out.json"), FAKE_GH_ARGV=str(self.tmp / "argv"))

    def run_with(self, payload, *args, gh_exit=0):
        out = payload if isinstance(payload, str) else json.dumps(payload)
        (self.tmp / "out.json").write_text(out)
        env = dict(self.env, FAKE_GH_EXIT=str(gh_exit))
        return subprocess.run([sys.executable, str(SCRIPT), *(args or ("151",))],
                              capture_output=True, text=True, env=env)

    def test_pending_check_exits_1_and_names_it(self):
        r = self.run_with(recorded("pending.json"))
        self.assertEqual(r.returncode, 1, f"a pending check must not read as ready: {r.stdout}{r.stderr}")
        self.assertIn("NOT ready to merge", r.stdout)
        self.assertIn("pending: validate (IN_PROGRESS)", r.stdout, "the pending check is named with its status")
        self.assertIn("merge state: BLOCKED", r.stdout, "every blocker is listed, not only the first")
        self.assertIn("passed: change-record", r.stdout)

    def test_clean_pull_request_exits_0(self):
        r = self.run_with(clean())
        self.assertEqual(r.returncode, 0, f"open, not draft, CLEAN, all green is ready: {r.stdout}{r.stderr}")
        self.assertIn("is ready to merge", r.stdout)
        self.assertIn("2 checks green: change-record (SUCCESS), validate (SUCCESS)", r.stdout)
        self.assertRegex(r.stdout, r"Read from GitHub at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
                         "the line a reply quotes says when it was read")

    def test_runs_gh_pr_view_with_the_fields_and_repo(self):
        self.run_with(clean(), "42", "--repo", "lyddonb/agent-kit")
        argv = (self.tmp / "argv").read_text().split("\n")
        self.assertEqual(argv[:3], ["pr", "view", "42"])
        fields = set(argv[argv.index("--json") + 1].split(","))
        self.assertLessEqual({"isDraft", "mergeStateStatus", "statusCheckRollup", "state"}, fields)
        self.assertEqual(argv[argv.index("--repo") + 1], "lyddonb/agent-kit")

    def test_draft_is_not_ready(self):
        pr = clean()
        pr["isDraft"] = True
        r = self.run_with(pr)
        self.assertEqual(r.returncode, 1)
        self.assertIn("draft: yes", r.stdout)

    def test_merged_pull_request_is_not_ready(self):
        r = self.run_with(recorded("merged.json"))
        self.assertEqual(r.returncode, 1, "a merged pull request has nothing left to merge")
        self.assertIn("state: MERGED (not open)", r.stdout)
        self.assertNotIn("merge state", r.stdout, "a closed pull request's merge state is noise")

    def test_unknown_merge_state_says_run_again(self):
        pr = clean()
        pr["mergeStateStatus"] = "UNKNOWN"
        r = self.run_with(pr)
        self.assertEqual(r.returncode, 1, "GitHub not having computed it yet is not CLEAN")
        self.assertIn("merge state: UNKNOWN (GitHub hasn't computed it yet; run this again", r.stdout)

    def test_no_checks_is_not_ready(self):
        r = self.run_with(recorded("no-checks.json"))
        self.assertEqual(r.returncode, 1, "right after a push no checks have registered; that is not green")
        self.assertIn("checks: none reported", r.stdout)

    def test_conflict_is_not_ready_even_with_green_checks(self):
        pr = clean()
        pr.update(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        r = self.run_with(pr)
        self.assertEqual(r.returncode, 1)
        self.assertIn("merge state: DIRTY (conflicts with the base branch; mergeable: CONFLICTING)", r.stdout)

    def test_red_check_run_is_named(self):
        pr = clean()
        pr["statusCheckRollup"][1].update(conclusion="FAILURE")
        r = self.run_with(pr)
        self.assertEqual(r.returncode, 1)
        self.assertIn("failed: validate (FAILURE)", r.stdout)

    def test_skipped_and_neutral_check_runs_are_green(self):
        pr = clean()
        pr["statusCheckRollup"][0].update(conclusion="SKIPPED")
        pr["statusCheckRollup"][1].update(conclusion="NEUTRAL")
        r = self.run_with(pr)
        self.assertEqual(r.returncode, 0, f"GitHub lets these merge: {r.stdout}")

    def test_status_contexts_are_judged_by_state(self):
        for state, code, line in [("PENDING", 1, "pending: local-ci (PENDING)"),
                                  ("ERROR", 1, "failed: local-ci (ERROR)"),
                                  ("SUCCESS", 0, "local-ci (SUCCESS)")]:
            with self.subTest(state=state):
                pr = clean()
                pr["statusCheckRollup"].append({"__typename": "StatusContext", "context": "local-ci",
                                                "state": state, "targetUrl": "", "startedAt": "2026-11-28T00:00:00Z"})
                r = self.run_with(pr)
                self.assertEqual(r.returncode, code, r.stdout)
                self.assertIn(line, r.stdout)

    def test_unrecognized_values_fail_closed(self):
        for change in [{"__typename": "CheckSuite"}, {"conclusion": "STALE_NEW_VALUE"}]:
            with self.subTest(change=change):
                pr = clean()
                pr["statusCheckRollup"][0].update(change)
                r = self.run_with(pr)
                self.assertEqual(r.returncode, 1, f"an unknown value must not read as green: {r.stdout}")
                self.assertIn("failed: change-record", r.stdout)

    def test_gh_failure_exits_2_not_a_verdict(self):
        r = self.run_with("", "9999", gh_exit=1)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "", "no verdict line when gh failed")
        self.assertIn("Could not resolve to a PullRequest", r.stderr)

    def test_unreadable_gh_output_exits_2(self):
        for out in ["not json", "[]"]:
            with self.subTest(out=out):
                r = self.run_with(out)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
