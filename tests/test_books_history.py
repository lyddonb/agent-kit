"""Tests for `books.py history` (made-up runs only: no real repo, run id or amount)."""
import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/cfo/skills/cfo-books/scripts/books.py"
BOOKS = ROOT / "tests/fixtures/books"

spec = importlib.util.spec_from_file_location("books", SCRIPT)
books = importlib.util.module_from_spec(spec)
sys.modules["books"] = books
spec.loader.exec_module(books)

BASE = {"sealed_date": "2026-02-03", "source": "widget", "run_id": "2026-02-01-run0", "row_type": "run",
        "tier": "2", "staffing": "judgment tool/m x1; code tool/m x2; reviewers tool/m x2", "estimate_usd": "20.00",
        "estimate_tokens": "", "estimate_wall_clock": "", "budget_usd": "", "budget_tokens": "",
        "actual_usd": "20.00", "actual_tokens": "", "actual_wall_s": "", "spend_entries": "1",
        "estimated_entries": "1", "evidence": "ledger-run:widget:2026-02-01-run0"}

ROLES = "judgment,code,reviewers"
JSON_KEYS = {"tier", "roles", "scope", "fallback", "count", "enough", "median_ratio", "lowest_ratio",
             "highest_ratio", "median_actual_usd", "typical_usd", "high_usd", "runs"}


def row(n, **cells):
    run_id = f"2026-02-01-run{n}"
    return {**BASE, "run_id": run_id, "evidence": f"ledger-run:widget:{run_id}", **cells}


def adjustment(n, usd):
    return row(n, row_type="adjustment", tier="", staffing="", estimate_usd="", spend_entries="",
               estimated_entries="", actual_usd=usd, evidence=f"fix run{n}")


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "books"
        shutil.copytree(BOOKS, self.dir)

    def write(self, *rows):
        lines = [",".join(books.RUNS_SCHEMA)] + [",".join(r[k] for k in books.RUNS_SCHEMA) for r in rows]
        (self.dir / books.RUNS).write_text("\n".join(lines) + "\n")

    def history(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = books.main(["history", str(self.dir), *args])
        return code, out.getvalue()

    def data(self, *args):
        code, out = self.history("--json", *args)
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def five(self, actuals=("10.00", "20.00", "30.00", "40.00", "50.00"), **cells):
        return [row(n, actual_usd=a, **cells) for n, a in enumerate(actuals)]

    def test_summary_line_and_one_line_per_run(self):
        self.write(*self.five())
        code, out = self.history("--tier", "2")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len([ln for ln in lines if "ratio" in ln and "estimate $" in ln]), 5)
        self.assertIn("Past tier 2 runs cost 1.50 times their estimate, from 0.50 to 2.50, over 5 runs", lines)
        self.assertIn("median actual $30.00 per run", lines)

    def test_adjustments_are_applied_before_the_ratio(self):
        self.write(*self.five(), adjustment(4, "-30.00"))
        d = self.data("--tier", "2")
        last = d["runs"][-1]
        self.assertEqual((last["actual_usd"], last["ratio"]), ("20.00", "1.00"))
        self.assertEqual((d["median_ratio"], d["highest_ratio"]), ("1.00", "2.00"))

    def test_runs_without_an_estimate_or_an_actual_are_left_out(self):
        self.write(*self.five(), row(5, estimate_usd=""), row(6, actual_usd=""), row(7, estimate_usd="0.00"))
        d = self.data("--tier", "2")
        self.assertEqual(d["count"], 5)
        self.assertNotIn("2026-02-01-run5", [r["run_id"] for r in d["runs"]])

    def test_a_run_with_no_tier_belongs_to_no_tier(self):
        self.write(*self.five(), row(5, tier=""))
        for tier in ("1", "2", "3"):
            ids = [r["run_id"] for r in self.data("--tier", tier)["runs"]]
            self.assertNotIn("2026-02-01-run5", ids)

    def test_other_tiers_are_left_out(self):
        self.write(*self.five(), row(5, tier="3"))
        self.assertEqual(self.data("--tier", "2")["count"], 5)

    def test_fewer_than_five_runs_is_too_few_and_exits_zero(self):
        self.write(*self.five()[:4])
        self.assertEqual(self.history("--tier", "2"), (0, "history: 4 runs, too few to calibrate\n"))
        self.assertEqual(self.history("--tier", "3"), (0, "history: 0 runs, too few to calibrate\n"))
        d = self.data("--tier", "2")
        self.assertEqual((d["enough"], d["count"]), (False, 4))

    def test_roles_narrow_when_five_runs_match(self):
        self.write(*self.five(), row(5, actual_usd="200.00", staffing="judgment tool/m x1"))
        d = self.data("--tier", "2", "--roles", "reviewers,judgment,code")
        self.assertEqual((d["scope"], d["count"], d["fallback"]), ("roles", 5, None))
        self.assertEqual(d["highest_ratio"], "2.50")

    def test_role_order_and_repeats_do_not_matter(self):
        staffing = "reviewers tool/m x1; code tool/m x1; judgment tool/m x1; code tool/n x1"
        self.write(*self.five(staffing=staffing))
        self.assertEqual(self.data("--tier", "2", "--roles", ROLES)["scope"], "roles")

    def test_roles_fall_back_to_the_tier_and_say_why(self):
        self.write(*self.five(staffing="judgment tool/m x1"), row(5, actual_usd="20.00"))
        d = self.data("--tier", "2", "--roles", ROLES)
        self.assertEqual((d["scope"], d["count"]), ("tier", 6))
        self.assertIn("fell back to tier 2", d["fallback"])
        self.assertIn("1 runs have the role set code,judgment,reviewers", d["fallback"])
        self.assertIn("fell back to tier 2", self.history("--tier", "2", "--roles", ROLES)[1])

    def test_json_keys_and_string_formats(self):
        self.write(*self.five())
        d = self.data("--tier", "2")
        self.assertEqual(set(d), JSON_KEYS)
        self.assertEqual(set(d["runs"][0]), {"run_id", "sealed_date", "estimate_usd", "actual_usd", "ratio"})
        self.assertEqual((d["median_actual_usd"], d["median_ratio"], d["roles"]), ("30.00", "1.50", None))
        self.assertEqual(d["runs"][0]["estimate_usd"], "20.00")

    def test_output_is_the_same_whatever_order_the_rows_are_in(self):
        self.write(*self.five())
        first = self.history("--tier", "2")
        self.write(*reversed(self.five()))
        self.assertEqual(self.history("--tier", "2"), first)

    def test_books_without_runs_report_no_history(self):
        self.assertEqual(self.history("--tier", "2"), (0, "history: 0 runs, too few to calibrate\n"))

    def test_high_figure_is_typical_times_highest_ratio(self):
        self.write(*self.five())
        d = self.data("--tier", "2")
        self.assertEqual((d["typical_usd"], d["high_usd"]), ("30.00", "75.00"),
                         "default typical is the median actual, and high is it times the highest ratio 2.50")
        d = self.data("--tier", "2", "--typical", "40")
        self.assertEqual((d["typical_usd"], d["high_usd"]), ("40.00", "100.00"))
        self.assertIn("typical $30.00, high $75.00 (typical times the highest ratio 2.50)", self.history("--tier", "2")[1])
        with self.assertRaises(SystemExit) as bad:
            self.history("--tier", "2", "--typical", "-1")
        self.assertEqual(bad.exception.code, 2, "a negative typical figure is a usage error")

    def test_one_run_reads_singular(self):
        self.write(row(0))
        self.assertEqual(self.history("--tier", "2"), (0, "history: 1 run, too few to calibrate\n"))

    def test_unchecked_books_give_no_history(self):
        self.write(*self.five(), row(9, run_id="bad id"))
        code, out = self.history("--tier", "2")
        self.assertEqual(code, 1, "books that fail check must not be calibrated from")
        self.assertIn("no history from unchecked books", out)


if __name__ == "__main__":
    unittest.main()
