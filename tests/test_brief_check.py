"""Tests for `brief-check` in quality.py, books.py and arch.py, and for `books.py vercel --week` (invented numbers only)."""
import ast
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests/fixtures/briefs"
SCRIPTS = {
    "quality": ROOT / "plugins/bstack/skills/qualitydirector/scripts/quality.py",
    "books": ROOT / "plugins/cfo/skills/cfo-books/scripts/books.py",
    "arch": ROOT / "plugins/architecture/skills/arch-books/scripts/arch.py",
}
SHARED = ("BRIEF_NUMBER", "BRIEF_FENCE", "brief_blank", "brief_prose", "brief_numbers", "brief_summary_values",
          "brief_embedded_summary", "brief_item_count", "brief_problems", "brief_check_run")


def load(name):
    spec = importlib.util.spec_from_file_location(f"brief_check_{name}", SCRIPTS[name])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MODULES = {name: load(name) for name in SCRIPTS}


def run(name, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = MODULES[name].main(list(argv))
    return code, out.getvalue(), err.getvalue()


def check(name, fixture, *extra):
    return run(name, "brief-check", str(FIXTURES / fixture), *extra)


class BriefCheckTests(unittest.TestCase):
    def test_a_brief_whose_numbers_are_all_in_its_summary_passes(self):
        for name, fixture in (("quality", "quality-good.md"), ("books", "cfo-good.md"), ("arch", "arch-good.md")):
            code, out, _ = check(name, fixture)
            self.assertEqual(code, 0, f"{name}: {out}")
            self.assertIn("all in the summary", out)

    def test_hand_arithmetic_in_a_quality_brief_is_named_and_the_fourth_proposal_is_refused(self):
        code, out, _ = check("quality", "quality-hand-arithmetic.md")
        self.assertEqual(code, 1, "the brief doubles a p95 by hand, quotes an audit count and a share, and lists four proposals")
        for token in ("21", "3", "43%"):
            self.assertRegex(out, rf"line \d+: {token} is not in the summary", f"{token} is not in the summary and must be named")
        self.assertIn("Proposals: 4 items, at most 3 allowed", out)
        self.assertNotIn("612000 is not", out, "a number that is in the summary is never named")

    def test_the_ladder_fixture_matches_the_instruction_removed_in_7b9617f(self):
        text = (FIXTURES / "quality-hand-arithmetic.md").read_text(encoding="utf-8")
        self.assertIn("twice the larger", text, "the fixture carries the doubling the ladder told agents to compute")

    def test_a_cfo_brief_with_six_decisions_fails_only_the_cap_and_its_one_new_number(self):
        code, out, _ = check("books", "cfo-over-cap.md")
        self.assertEqual(code, 1)
        self.assertIn("Decisions: 6 items, at most 5 allowed", out)
        self.assertIn("450.00 is not in the summary", out)
        self.assertEqual(out.count("is not in the summary"), 1)

    def test_an_architecture_brief_has_no_cap_but_its_numbers_are_checked(self):
        code, out, _ = check("arch", "arch-bad-numbers.md")
        self.assertEqual(code, 1)
        self.assertIn("96 is not in the summary", out)
        self.assertIn("3 is not in the summary", out)
        self.assertNotIn("items, at most", out)

    def test_ids_dates_times_fences_and_list_numbers_are_not_numbers(self):
        text = "# Brief\n\n1. Asks Q12 about `test_case_77` on 2026-11-23 at 07:00 for `A7` (P0, p95).\n\n```\n999\n```\n[link](https://x/1234)\n"
        self.assertEqual(MODULES["quality"].brief_numbers(MODULES["quality"].brief_prose(text)), [])

    def test_a_number_in_a_code_span_is_still_a_number(self):
        found = MODULES["quality"].brief_numbers(MODULES["quality"].brief_prose("`mean_ms` `8485` ms, `timeout-minutes: 21`, 1,234 and 5, 6."))
        self.assertEqual([token for _, token, _ in found], ["8485", "21", "1,234", "5", "6"])

    def test_every_embedded_json_block_counts_as_the_summary(self):
        brief = 'Median 41200 ms, 7 skill uses.\n\n```json\n{"suite_ms": 41200}\n```\n\n```json\n{"uses": 7}\n```\n'
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "brief.md"
            path.write_text(brief, encoding="utf-8")
            self.assertEqual(run("quality", "brief-check", str(path))[0], 0)

    def test_zero_dates_month_days_ranges_week_ids_and_long_ids_are_not_numbers(self):
        text = ("Spent 0.00 and 0 of it. Renewal Nov 8 to Dec 7, billed Oct 1-31, since July 2026 in 2026-W44 "
                "(PR #25, receipt #2493-5252-1673, invoice 2930684477, \"Sept 30, 2026\").")
        self.assertEqual(MODULES["quality"].brief_numbers(MODULES["quality"].brief_prose(text)), [])

    def test_a_thousands_comma_and_trailing_zeros_still_match_the_plain_value(self):
        self.assertEqual(MODULES["quality"].brief_problems("3,000 and 90.50 and 12%", {"a": 3000, "b": "90.5", "c": -12}, "Proposals", None), [])

    def test_books_accepts_ledger_numbers_and_other_briefs_summaries_only_with_a_books_folder(self):
        with tempfile.TemporaryDirectory() as d:
            books = Path(d)
            (books / "ledger").mkdir()
            (books / "ledger/charges.csv").write_text("date,amount\n2026-11-02,17.25\n", encoding="utf-8")
            (books / "briefs").mkdir()
            (books / "briefs/2026-11-01.md").write_text('```json\n{"run_rate": 123.45}\n```\n', encoding="utf-8")
            brief = books / "briefs/2026-11-08.md"
            brief.write_text('Row 17.25; run-rate was 123.45 and is 200.\n\n```json\n{"run_rate": 200}\n```\n', encoding="utf-8")
            code, out, _ = run("books", "brief-check", str(brief))
            self.assertEqual((code, out.count("is not in the summary")), (1, 2))
            self.assertEqual(run("books", "brief-check", str(brief), "--books", str(books))[0], 0)

    def test_a_summary_file_replaces_the_embedded_one(self):
        with tempfile.TemporaryDirectory() as d:
            brief = Path(d) / "brief.md"
            brief.write_text("## Headline\n\nMedian 41200 ms.\n", encoding="utf-8")
            code, _, err = run("quality", "brief-check", str(brief))
            self.assertEqual(code, 2, "a brief that embeds no summary and names none is a setup error")
            self.assertIn("embeds no summary", err)
            code, out, _ = run("quality", "brief-check", str(brief), "--summary", str(FIXTURES / "quality-summary.json"))
            self.assertEqual(code, 0, out)

    def test_an_unreadable_brief_exits_2(self):
        code, _, err = run("arch", "brief-check", "/nonexistent/brief.md")
        self.assertEqual(code, 2)
        self.assertIn("arch.py:", err)

    def test_the_three_copies_of_the_shared_code_are_identical(self):
        def dump(path):
            nodes = {}
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                name = node.name if isinstance(node, ast.FunctionDef) else node.targets[0].id if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) else None
                if name in SHARED:
                    nodes[name] = ast.dump(node)
            return nodes
        copies = {name: dump(path) for name, path in SCRIPTS.items()}
        for name, nodes in copies.items():
            self.assertEqual(sorted(nodes), sorted(SHARED), f"{name} lacks part of the shared brief-check code")
            self.assertEqual(nodes, copies["quality"], f"{name}'s copy of the brief-check code drifted from quality.py's")


class VercelWeekTests(unittest.TestCase):
    def test_a_summer_week_starts_at_0700z(self):
        code, out, _ = run("books", "vercel", "--week", "2026-07-06")
        self.assertEqual(code, 0)
        self.assertIn("start 2026-07-06T07:00:00.000Z (UTC-07:00)", out)
        self.assertIn("end 2026-07-13T07:00:00.000Z (UTC-07:00)", out)

    def test_a_winter_week_starts_at_0800z(self):
        code, out, _ = run("books", "vercel", "--week", "2026-12-07", "--json")
        self.assertEqual(code, 0)
        week = json.loads(out)
        self.assertEqual((week["start"], week["end"], week["start_offset"], week["end_offset"]),
                         ("2026-12-07T08:00:00.000Z", "2026-12-14T08:00:00.000Z", "-08:00", "-08:00"))

    def test_the_week_that_ends_standard_time_changes_offset_inside_it(self):
        code, out, _ = run("books", "vercel", "--week", "2026-10-26", "--json")
        week = json.loads(out)
        self.assertEqual((week["week"], week["start"], week["end"], week["start_offset"], week["end_offset"]),
                         ("2026-W44", "2026-10-26T07:00:00.000Z", "2026-11-02T08:00:00.000Z", "-07:00", "-08:00"))

    def test_a_date_that_is_not_a_monday_exits_2(self):
        code, _, err = run("books", "vercel", "--week", "2026-11-03")
        self.assertEqual(code, 2)
        self.assertIn("must be a Monday", err)

    def test_vercel_without_week_still_needs_its_two_arguments(self):
        code, _, err = run("books", "vercel")
        self.assertEqual(code, 2)
        self.assertIn("BOOKS_DIR and FOCUS_JSONL", err)


if __name__ == "__main__":
    unittest.main()
