"""Tests for beau-mode's review_size.py: how much review a change needs, read from a real git diff."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/beau-mode/scripts/review_size.py"


def lines(n):
    return "".join(f"line {i}\n" for i in range(n))


class ReviewSizeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("tests/test_old.py", lines(100))
        self.write("src/old.py", lines(200))
        self.commit()
        self.git("checkout", "-q", "-b", "change")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def run_script(self, *args, base="main"):
        return subprocess.run([sys.executable, str(SCRIPT), "--base", base, *args],
                              cwd=self.repo, capture_output=True, text=True)

    def review(self, files, *args):
        for path, n in files.items():
            self.write(path, lines(n))
        self.commit()
        run = self.run_script("--json", *args)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_a_small_source_change_gets_no_reviewer(self):
        out = self.review({"src/a.py": 60, "tests/test_a.py": 300})
        self.assertEqual((out["review"], out["brief"]), ("none", ""))

    def test_docs_config_records_and_new_tests_never_add_up_to_a_review(self):
        out = self.review({"docs/plan.md": 900, "config/app.yaml": 900, ".changes/x.json": 900,
                           "tests/test_a.py": 900, "docs/authentication.md": 900, "deploy/README.md": 900})
        self.assertEqual(out["review"], "none")

    def test_a_larger_source_change_gets_one_reviewer_however_large(self):
        self.assertEqual(self.review({"src/a.py": 61})["review"], "one")
        self.assertEqual(self.review({"src/a.py": 5000})["review"], "one")

    def test_agent_instructions_count_as_source(self):
        self.assertEqual(self.review({"plugins/p/skills/s/SKILL.md": 61})["review"], "one")

    def test_a_risky_path_gets_one_reviewer_early_and_the_panel_when_large(self):
        self.assertEqual(self.review({"migrations/1.sql": 11})["review"], "one")
        self.assertEqual(self.review({"migrations/1.sql": 101})["review"], "panel")

    def test_a_large_change_that_brushes_a_risky_path_is_not_a_panel(self):
        self.assertEqual(self.review({"src/a.py": 900, "hooks/h.py": 5})["review"], "one")

    def test_risk_raises_a_small_change_and_its_brief_allows_attacker_input(self):
        out = self.review({"src/a.py": 5}, "--risk", "guard")
        self.assertEqual(out["review"], "one")
        self.assertIn("attacker", out["brief"])

    def test_deleting_many_test_lines_gets_one_reviewer(self):
        self.assertEqual(self.review({"tests/test_old.py": 50})["review"], "one")

    def test_a_moved_file_counts_only_its_edits(self):
        self.git("mv", "src/old.py", "src/new.py")
        out = self.review({"src/new.py": 210})
        self.assertEqual((out["review"], out["why"][:15]), ("none", "10 source lines"))

    def test_uncommitted_edits_count_and_untracked_files_are_named(self):
        self.write("src/old.py", lines(300))
        self.write("stray.txt", "x")
        run = self.run_script()
        self.assertTrue(run.stdout.startswith("review: one (100 source lines"), run.stdout)
        self.assertIn("stray.txt", run.stderr)

    def test_nothing_to_size_or_an_unknown_base_exits_2(self):
        self.assertEqual(self.run_script().returncode, 2)
        bad = self.run_script(base="nope")
        self.assertEqual((bad.returncode, bad.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
