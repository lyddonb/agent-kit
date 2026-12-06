"""Tests for `books.py forecast` (made-up books and runs only: no real repo, run id or amount)."""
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

AS_OF = "2026-02-28"
RUN = {"sealed_date": "2026-02-03", "source": "widget", "run_id": "2026-02-01-build", "row_type": "run",
       "tier": "3", "staffing": "", "estimate_usd": "", "estimate_tokens": "", "estimate_wall_clock": "",
       "budget_usd": "", "budget_tokens": "", "actual_usd": "30.00", "actual_tokens": "", "actual_wall_s": "",
       "spend_entries": "2", "estimated_entries": "2", "evidence": "ledger-run:widget:2026-02-01-build"}
ADJUSTMENT = {**RUN, "row_type": "adjustment", "tier": "", "spend_entries": "", "estimated_entries": "",
              "actual_usd": "5.00", "evidence": "fix"}


def runs(*rows):
    lines = [",".join(books.RUNS_SCHEMA)]
    for i, r in enumerate(rows):
        cells = {"evidence": f"ledger-run:widget:{r['run_id']}:{i}", **r}
        lines.append(",".join({**RUN, **cells}[k] for k in books.RUNS_SCHEMA))
    return "\n".join(lines) + "\n"


FIXTURE_RUNS = runs(
    {"run_id": "2026-02-20-tier3-a", "sealed_date": "2026-02-20", "actual_usd": "30.00",
     "spend_entries": "4", "estimated_entries": "1"},
    {"run_id": "2026-02-10-tier3-b", "sealed_date": "2026-02-10", "actual_usd": "50.00"},
    {"run_id": "2026-01-15-tier3-c", "sealed_date": "2026-01-15", "actual_usd": "100.00"},
    {"run_id": "2026-01-31-tier3-d", "sealed_date": "2026-01-31", "actual_usd": "70.00"},
    {"run_id": "2026-02-03-tier2-a", "sealed_date": "2026-02-03", "tier": "2", "actual_usd": "20.00",
         "spend_entries": "3", "estimated_entries": "1"},
    {**ADJUSTMENT, "run_id": "2026-02-03-tier2-a", "evidence": "fix"},
)


def forecast(directory, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = books.main(["forecast", str(directory), "--as-of", AS_OF, *argv])
    return code, out.getvalue()


def keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from keys(v)


class ForecastTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "books"
        shutil.copytree(BOOKS, self.dir)
        (self.dir / books.RUNS).write_text(FIXTURE_RUNS)

    def data(self, *argv):
        code, out = forecast(self.dir, *argv, "--json")
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def tier(self, data, n):
        return data["api_equivalent"]["tiers"][n - 1]

    def test_cash_line_equals_summary_monthly_equivalent(self):
        loaded = books.load(self.dir)
        summary = books.summarize(loaded, "2026-02", books.date.fromisoformat(AS_OF))
        data = self.data()
        self.assertEqual(data["cash"]["monthly_equivalent"], summary["monthly_equivalent"]["total"])
        self.assertEqual(data["cash"]["renewals"], summary["renewals"])
        self.assertEqual(data["month"], "2026-02")

    def test_observed_rate_counts_the_28_days_ending_as_of(self):
        t3 = self.tier(self.data(), 3)
        self.assertEqual((t3["runs_in_window"], t3["observed_per_week"]), (2, "0.5"))
        self.assertEqual(t3["median_actual"], "60.00")
        self.assertEqual(t3["runs_priced"], 4)
        self.assertEqual(t3["monthly"], "130.00")

    def test_adjusted_actual_is_priced(self):
        t2 = self.tier(self.data(), 2)
        self.assertEqual((t2["median_actual"], t2["observed_per_week"]), ("25.00", "0.25"))

    def test_runs_flag_adds_to_the_observed_rate(self):
        base, asked = self.data(), self.data("--runs", "3=2")
        t3 = self.tier(asked, 3)
        self.assertEqual((t3["observed_per_week"], t3["extra_per_week"], t3["asked_per_week"]), ("0.5", "2", "2.5"))
        self.assertEqual(t3["monthly"], "650.00")
        self.assertEqual(self.tier(asked, 2), self.tier(base, 2))
        self.assertEqual(asked["cash"], base["cash"])
        _, text = forecast(self.dir, "--runs", "3=2")
        self.assertIn("observed 0.5 a week", text)
        self.assertIn("asked 2.5 a week (observed + 2)", text)

    def test_tier_with_no_runs_is_not_priced(self):
        t1 = self.tier(self.data("--runs", "1=3"), 1)
        self.assertEqual((t1["median_actual"], t1["monthly"]), (None, None))
        _, text = forecast(self.dir)
        self.assertIn("no runs to price tier 1", text)
        self.assertNotIn("no runs to price tier 3", text)

    def test_books_without_runs_price_no_tier(self):
        (self.dir / books.RUNS).unlink()
        _, text = forecast(self.dir)
        for n in (1, 2, 3):
            self.assertIn(f"no runs to price tier {n}", text)

    def test_billed_entries_are_counted_for_the_month(self):
        cash = self.data()["cash"]
        self.assertEqual((cash["billed_entries"], cash["runs_sealed_in_month"]), (5, 3))
        self.assertEqual(self.data("--month", "2026-01")["cash"]["billed_entries"], 0)

    def test_json_keys(self):
        data = self.data()
        self.assertEqual(list(data), ["month", "as_of", "currency", "window_days", "cash", "api_equivalent"])
        self.assertEqual(list(data["cash"]),
                         ["monthly_equivalent", "renewals", "runs_sealed_in_month", "billed_entries"])
        self.assertEqual(list(data["api_equivalent"]), ["tiers"])
        self.assertEqual(list(self.tier(data, 3)),
                         ["tier", "runs_in_window", "observed_per_week", "extra_per_week", "asked_per_week",
                          "runs_priced", "median_actual", "monthly"])

    def test_nothing_adds_cash_to_api_equivalent(self):
        data = self.data("--runs", "3=2")
        for k in keys(data):
            self.assertNotIn("total", k)
            self.assertNotIn("combined", k)
        _, text = forecast(self.dir)
        self.assertIn("never added to the cash line", text)
        self.assertNotIn("total", text.lower())

    def test_bad_usage(self):
        for argv in (["--runs", "4=1"], ["--runs", "3"], ["--runs", "3=-1"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit):
                    forecast(self.dir, *argv)
        self.assertEqual(forecast(self.dir, "--runs", "3=1", "--runs", "3=2")[0], 2)
        self.assertEqual(forecast(self.dir, "--month", "2026-13")[0], 2)

    def test_unchecked_books_give_no_forecast(self):
        (self.dir / books.RUNS).write_text(runs({"run_id": "bad id"}))
        code, out = forecast(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("no forecast from unchecked books", out)


if __name__ == "__main__":
    unittest.main()
