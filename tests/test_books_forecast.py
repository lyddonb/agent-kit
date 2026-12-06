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


class BooksCase(unittest.TestCase):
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


class ForecastTest(BooksCase):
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


TIER1 = [{"run_id": f"2026-01-{n:02d}-tier1-{n}", "sealed_date": f"2026-01-{n:02d}", "tier": "1",
          "actual_usd": f"{n * 10}.00"} for n in range(1, 11)]
CAP = "api_equivalent_cap:\n  usd: {usd}\n  status: proposed\n  proposed_on: 2026-02-01\n  basis: Invented.\n"


class RangesTest(BooksCase):
    def setUp(self):
        super().setUp()
        in_window = [{**r, "sealed_date": f"2026-02-{int(r['sealed_date'][-2:]) + 10}"} if i < 4 else r
                     for i, r in enumerate(TIER1)]
        self.set_runs(*in_window)

    def set_runs(self, *tier1):
        (self.dir / books.RUNS).write_text(FIXTURE_RUNS + runs(*tier1).split("\n", 1)[1])

    def set_cap(self, usd):
        path = self.dir / "budgets.yaml"
        path.write_text(path.read_text() + CAP.format(usd=usd))

    def test_same_seed_gives_the_same_figures(self):
        self.assertEqual(self.data("--ranges"), self.data("--ranges", "--seed", "0"))
        self.assertEqual(self.data("--ranges", "--seed", "7"), self.data("--ranges", "--seed", "7"))

    def test_p50_is_not_above_p90(self):
        for seed in ("0", "1", "2"):
            g = self.tier(self.data("--ranges", "--seed", seed), 1)["range"]
            self.assertLessEqual(books.Decimal(g["p50"]), books.Decimal(g["p90"]), seed)

    def test_a_whole_number_of_runs_of_one_price_has_no_spread(self):
        self.set_runs(*[{**r, "actual_usd": "10.00"} for r in TIER1])
        g = self.tier(self.data("--ranges", "--runs", "1=3"), 1)["range"]
        self.assertEqual((g["p50"], g["p90"]), ("130.00", "130.00"), "3 a week is 13 runs a month at $10 each")

    def test_a_fraction_of_a_run_is_drawn_as_a_chance_of_one_more(self):
        self.set_runs(*[{**r, "actual_usd": "10.00"} for r in TIER1])
        g = self.tier(self.data("--ranges", "--runs", "1=1.2"), 1)["range"]
        self.assertEqual((g["p50"], g["p90"]), ("50.00", "60.00"), "5.2 runs a month draws 6 runs a fifth of the time")

    def test_draws_sum_exact_amounts_and_round_once(self):
        self.set_runs(*[{**r, "actual_usd": "0.005"} for r in TIER1])
        g = self.tier(self.data("--ranges", "--runs", "1=3"), 1)["range"]
        self.assertEqual((g["p50"], g["p90"]), ("0.07", "0.07"), "13 runs of $0.005 are $0.065, rounded once")

    def test_per_run_p90_is_the_nearest_rank(self):
        g = self.tier(self.data("--ranges"), 1)["range"]
        self.assertEqual((g["per_run_p90"], g["per_run_p90_rank"]), ("90.00", 9))
        _, text = forecast(self.dir, "--ranges")
        self.assertIn("one run's P90 $90.00 (9th of 10 runs)", text)

    def test_runs_flag_moves_the_range(self):
        base = self.tier(self.data("--ranges"), 1)["range"]
        more = self.tier(self.data("--ranges", "--runs", "1=2"), 1)["range"]
        self.assertGreater(books.Decimal(more["p50"]), books.Decimal(base["p90"]))

    def test_tier_under_ten_runs_keeps_its_point_figure(self):
        data = self.data("--ranges")
        self.assertIsNone(self.tier(data, 3)["range"])
        self.assertEqual(self.tier(data, 3)["monthly"], "130.00")
        _, text = forecast(self.dir, "--ranges")
        self.assertIn("tier 3: no range, 4 runs priced of the 10 needed; point figure $130.00 a month", text)
        self.assertIn("tier 2: no range, 1 run priced of the 10 needed", text)
        self.assertRegex(text, r"tier 1: P50 \$[0-9.]+, P90 \$[0-9.]+ per month \(10,000 draws, seed 0\)")

    def test_chance_over_the_cap(self):
        point = books.Decimal(self.data("--ranges")["api_equivalent"]["ranges"]["point_added_usd"])
        self.assertEqual(point, books.Decimal("130.00") + books.Decimal("27.08"), "tiers 3 and 2 add their point figures")
        for usd, want in (("1", "100.0"), ("100000", "0.0")):
            with self.subTest(usd=usd):
                self.setUp()
                self.set_cap(usd)
                cap = self.data("--ranges")["api_equivalent"]["ranges"]["cap"]
                self.assertEqual((cap["usd"], cap["status"], cap["chance_over_pct"]),
                                 (books._m(books.Decimal(usd)), "proposed", want))
        self.setUp()
        g = self.tier(self.data("--ranges"), 1)["range"]
        self.set_cap(books.Decimal(g["p50"]) + point)
        pct = books.Decimal(self.data("--ranges")["api_equivalent"]["ranges"]["cap"]["chance_over_pct"])
        self.assertTrue(40 <= pct <= 50, f"a cap at P50 plus the point figures is passed at most half the time, got {pct}")
        _, text = forecast(self.dir, "--ranges")
        self.assertIn(f"chance over the ${books._m(books.Decimal(g['p50']) + point)} API-equivalent cap (proposed): {pct}%", text)

    def test_tiers_are_drawn_independently(self):
        coin = [{**r, "actual_usd": "0.00" if i % 2 else "100.00"} for i, r in enumerate(TIER1)]
        tier2 = [{**r, "run_id": r["run_id"].replace("tier1", "tier2"), "tier": "2"} for r in coin]
        (self.dir / books.RUNS).write_text(runs(*coin, *tier2))
        self.set_cap(1300)
        cap = self.data("--ranges", "--runs", "1=3", "--runs", "2=3")["api_equivalent"]["ranges"]["cap"]
        pct = books.Decimal(cap["chance_over_pct"])
        self.assertTrue(39 <= pct <= 46, "26 independent $0-or-$100 runs pass $1,300 about 42% of the time;"
                                         f" draws paired between tiers would pass it 50% of the time, got {pct}")

    def test_no_cap_gives_no_chance_figure(self):
        self.assertIsNone(self.data("--ranges")["api_equivalent"]["ranges"]["cap"])
        _, text = forecast(self.dir, "--ranges")
        self.assertIn("chance over the cap: no api_equivalent_cap in budgets.yaml, so none computed", text)
        self.assertNotIn("%", text)

    def test_no_tier_with_a_range_gives_no_chance_figure(self):
        (self.dir / books.RUNS).write_text(FIXTURE_RUNS)
        self.set_cap(100)
        self.assertIsNone(self.data("--ranges")["api_equivalent"]["ranges"]["cap"]["chance_over_pct"])

    def test_ranges_add_keys_and_change_nothing_else(self):
        plain, ranged = self.data(), self.data("--ranges")
        self.assertEqual(list(ranged["api_equivalent"]), ["tiers", "ranges"])
        self.assertEqual(list(ranged["api_equivalent"]["ranges"]),
                         ["draws", "seed", "min_runs", "point_added_usd", "cap"])
        for p, r in zip(plain["api_equivalent"]["tiers"], ranged["api_equivalent"]["tiers"]):
            self.assertEqual({k: v for k, v in r.items() if k != "range"}, p)
        self.assertEqual(plain["cash"], ranged["cash"])
        self.assertEqual(forecast(self.dir)[1], forecast(self.dir, "--ranges")[1].split("\n\nAPI-equivalent ranges")[0] + "\n")

    def test_a_rate_past_the_draw_limit_is_refused(self):
        self.assertEqual(forecast(self.dir, "--ranges", "--runs", "1=100000")[0], 2)
        self.assertEqual(forecast(self.dir, "--runs", "1=100000")[0], 0, "without --ranges the point figure still prints")

    def test_seed_needs_ranges(self):
        self.assertEqual(forecast(self.dir, "--seed", "1")[0], 2)


if __name__ == "__main__":
    unittest.main()
