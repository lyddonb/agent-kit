"""Tests for tools/affected_tests.py, which picks the test modules a change needs."""
import contextlib
import fcntl
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("affected_tests", ROOT / "tools/affected_tests.py")
affected = importlib.util.module_from_spec(spec)
spec.loader.exec_module(affected)

SOURCES = {p.stem: p.read_text() for p in (ROOT / "tests").glob("test_*.py")}
GENERATED = set((ROOT / ".generated").read_text().split())

BSTACK_PR = [
    ".changes/2026-12-10-beau-mode-affected-tests.json",
    ".changes/2026-12-10-beau-mode-affected-tests/tests.txt",
    ".claude-plugin/marketplace.json",
    "changes.yaml",
    "docs/CHANGELOG.md",
    "kit.yaml",
    "plugins/bstack/.claude-plugin/plugin.json",
    "plugins/bstack/.cursor-plugin/plugin.json",
    "plugins/bstack/plugin.json",
    "plugins/bstack/skills/beau-help/references/catalog.md",
    "plugins/bstack/skills/beau-help/references/changes.json",
    "plugins/bstack/skills/beau-mode/SKILL.md",
    "plugins/bstack/skills/beau-mode/playbooks/large-work-item.md",
]


def chosen(*paths):
    return affected.select(paths, SOURCES, GENERATED)[0]


class SelectionTest(unittest.TestCase):
    def test_a_bstack_pull_request_skips_the_quality_cfo_and_architecture_modules(self):
        picked = chosen(*BSTACK_PR)
        self.assertIsNotNone(picked, "version and changelog files must not force a full run")
        beau_mode = {"test_check_plan", "test_pr_ready", "test_review_size", "test_role", "test_second_opinion",
                     "test_sweep"}
        self.assertEqual(sorted(picked), sorted(beau_mode | set(affected.ALWAYS)),
                         "only beau-mode's tests and the repo-wide ones: no quality, CFO, architecture or local-ci")
        self.assertNotIn("test_risk_lifecycle_doc", picked, "an architecture books test runs only when that skill changes")

    def test_an_architecture_books_change_runs_its_lifecycle_doc_test(self):
        self.assertIn("test_risk_lifecycle_doc",
                      chosen("plugins/architecture/skills/arch-books/references/risk-lifecycle.md"))

    def test_a_cfo_script_change_runs_the_books_tests_and_not_the_quality_ones(self):
        picked = chosen("plugins/cfo/skills/cfo-books/scripts/books.py", "kit.yaml")
        self.assertIn("test_books", picked)
        self.assertIn("test_weekly_claude_code", picked)
        self.assertEqual([m for m in picked if m.startswith(("test_quality", "test_arch_"))], [])

    def test_a_script_another_plugin_runs_selects_that_plugins_tests_too(self):
        picked = chosen("plugins/bstack/skills/qualitydirector/scripts/quality.py")
        for module in ("test_quality", "test_leak_gate", "test_weekly_claude_code", "test_local_ci"):
            self.assertIn(module, picked)
        self.assertIn("test_arch_survey", chosen("plugins/bstack/skills/context-audit/scripts/context_audit.py"))

    def test_shared_tooling_and_unknown_paths_run_everything(self):
        for path in ("Makefile", "tools/kitgen.py", "tools/affected_tests.py", ".github/workflows/validate.yml",
                     "tests/receipt_helpers.py", "tests/fixtures/books/ledger.csv", "scripts/install.sh",
                     "plugins/bstack/skills/new-skill/scripts/new.py", "something-new.txt"):
            with self.subTest(path=path):
                self.assertIsNone(chosen("plugins/cfo/skills/cfo-books/SKILL.md", path))

    def test_a_changed_test_module_runs_with_the_modules_that_import_it(self):
        picked = chosen("tests/test_check_product.py")
        for module in ("test_check_product", "test_check_product_receipts", "test_check_product_probe_change"):
            self.assertIn(module, picked)
        self.assertNotIn("test_books", picked)


class TableTest(unittest.TestCase):
    def test_every_test_module_is_in_the_table(self):
        listed = set(affected.matching(affected.ALWAYS, SOURCES))
        for patterns in affected.TESTS_FOR.values():
            listed |= affected.matching(patterns, SOURCES)
        self.assertEqual(sorted(set(SOURCES) - listed), [],
                         "add each of these to a TESTS_FOR row in tools/affected_tests.py, under the paths it reads")

    def test_every_table_entry_names_something_that_exists(self):
        for pattern in affected.ALWAYS:
            self.assertTrue(affected.matching([pattern], SOURCES), f"ALWAYS names no module: {pattern}")
        for prefix, patterns in affected.TESTS_FOR.items():
            self.assertTrue((ROOT / prefix).exists(), f"TESTS_FOR path is gone: {prefix}")
            for pattern in patterns:
                self.assertTrue(affected.matching([pattern], SOURCES), f"{prefix} names no module: {pattern}")


PASSING = "import unittest\n{extra}class T(unittest.TestCase):\n    def test_ran(self):\n        print('ran {name}', flush=True)\n"


class TempRepo(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.write("tests/helper.py", "VALUE = 1\n")
        for name in ("test_books", "test_quality", "test_cases"):
            self.write(f"tests/{name}.py", PASSING.format(name=name, extra="import helper\n"))
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("checkout", "-q", "-b", "work")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def run_tool(self, base="main", slot=None):
        seen = self.root.parent / f"{self.root.name}.log"
        self.addCleanup(seen.unlink, missing_ok=True)
        script = ("import subprocess, sys\n"
                  "r = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', sys.argv[1]], capture_output=True, text=True, timeout=60)\n"
                  f"open({str(seen)!r}, 'w').write(r.stdout)\n"
                  "sys.exit(r.returncode)\n")
        with contextlib.redirect_stderr(io.StringIO()):
            code = affected.main(["--base", base, "--", sys.executable, "-c", script, "{tests}"], root=self.root,
                                 slot=slot or self.root.parent / f"{self.root.name}.slot")
        self.assertEqual(code, 0)
        return sorted(line.split()[1] for line in seen.read_text().splitlines() if line.startswith("ran "))


class RunTest(TempRepo):
    def test_an_uncommitted_change_runs_only_its_modules(self):
        self.write("plugins/cfo/skills/cfo-books/scripts/books.py", "x = 1\n")
        self.assertEqual(self.run_tool(), ["test_books", "test_cases"])

    def test_a_committed_change_on_a_detached_head_runs_only_its_modules(self):
        self.write("plugins/cfo/skills/cfo-books/scripts/books.py", "x = 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")
        self.git("checkout", "-q", "--detach")
        self.assertEqual(self.run_tool(), ["test_books", "test_cases"], "CI checks a pull request out detached")

    def test_main_and_an_empty_or_unknown_base_run_everything(self):
        self.write("plugins/cfo/skills/cfo-books/scripts/books.py", "x = 1\n")
        everything = ["test_books", "test_cases", "test_quality"]
        self.assertEqual(self.run_tool(base=""), everything)
        self.assertEqual(self.run_tool(base="no-such-ref"), everything)
        self.git("checkout", "-q", "main")
        self.assertEqual(self.run_tool(), everything)


class HeavySlotTest(TempRepo):
    def setUp(self):
        super().setUp()
        held_by_this_run = mock.patch.dict(os.environ)
        held_by_this_run.start()
        self.addCleanup(held_by_this_run.stop)
        os.environ.pop(affected.SLOT_ENV, None)
        self.slot = self.root.parent / f"{self.root.name}.slot"
        for path in (self.slot, self.slot.with_suffix(".ci-waiting")):
            self.addCleanup(path.unlink, missing_ok=True)
        self.holder = self.slot.open("a+")
        self.addCleanup(self.holder.close)
        fcntl.flock(self.holder, fcntl.LOCK_EX)

    def waits(self):
        """How many times the tool slept before its run; the holder lets go at the third."""
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 3:
                fcntl.flock(self.holder, fcntl.LOCK_UN)

        real = affected.heavy_slot
        affected.heavy_slot = lambda path: real(path, sleep=sleep)
        self.addCleanup(setattr, affected, "heavy_slot", real)
        return slept

    def test_a_full_run_waits_for_the_slot_and_then_runs(self):
        slept = self.waits()
        self.assertEqual(self.run_tool(base=""), ["test_books", "test_cases", "test_quality"])
        self.assertEqual(len(slept), 3, "it ran before the holder let go, or went on waiting after")
        self.assertIn(f"pid {os.getpid()}", self.slot.read_text())
        self.assertNotIn(affected.SLOT_ENV, os.environ, "the next run in this process must wait too")

    def test_a_run_of_selected_modules_does_not_wait(self):
        slept = self.waits()
        self.write("plugins/cfo/skills/cfo-books/scripts/books.py", "x = 1\n")
        self.assertEqual(self.run_tool(), ["test_books", "test_cases"])
        self.assertEqual(slept, [])

    def test_a_full_run_started_by_a_slot_holder_does_not_wait(self):
        slept = self.waits()
        os.environ[affected.SLOT_ENV] = "held"
        self.assertEqual(self.run_tool(base=""), ["test_books", "test_cases", "test_quality"])
        self.assertEqual(slept, [])

    def test_a_full_run_stands_back_while_a_ci_run_is_waiting(self):
        fcntl.flock(self.holder, fcntl.LOCK_UN)
        with self.slot.with_suffix(".ci-waiting").open("a+") as ci:
            fcntl.flock(ci, fcntl.LOCK_EX)
            slept = []

            def sleep(seconds):
                slept.append(seconds)
                if len(slept) == 2:
                    fcntl.flock(ci, fcntl.LOCK_UN)

            real = affected.heavy_slot
            affected.heavy_slot = lambda path: real(path, sleep=sleep)
            self.addCleanup(setattr, affected, "heavy_slot", real)
            self.run_tool(base="")
        self.assertEqual(len(slept), 2, "it took the free slot while a CI run was still waiting")

    def test_a_home_that_cannot_hold_the_slot_runs_without_it(self):
        blocked = self.root / "a-file"
        blocked.write_text("")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "file")
        self.assertEqual(self.run_tool(base="", slot=blocked / "sub" / "slot.lock"),
                         ["test_books", "test_cases", "test_quality"])


if __name__ == "__main__":
    unittest.main()
