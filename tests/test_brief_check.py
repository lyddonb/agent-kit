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
SHARED = ("BRIEF_NUMBER", "BRIEF_FENCE", "BRIEF_MONTH", "BRIEF_DAY", "BRIEF_YEAR", "BRIEF_SKIP", "brief_blank", "brief_prose", "brief_numbers", "brief_summary_values",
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


def numbers(text):
    module = MODULES["quality"]
    return [token for _, token, _ in module.brief_numbers(module.brief_prose(text))]


def problems(text, summary, noun="Proposal", cap=None):
    return MODULES["quality"].brief_problems(text, summary, noun, cap)


def written(directory, name, text):
    path = Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


QUALITY_SHAPE = '{"week": "2026-11-23", "repos": {}, "cost": 41200}'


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

    def test_only_a_block_with_the_summarys_keys_counts_as_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            brief = written(d, "b.md", 'cost 999 and 41200.\n\n```json\n{"x": 999}\n```\n\n```json\n' + QUALITY_SHAPE + '\n```\n\n## Proposals\n\nNone.\n')
            code, out, _ = run("quality", "brief-check", brief)
            self.assertEqual(code, 1)
            self.assertIn("999 is not in the summary", out)
            self.assertNotIn("41200 is not", out)
            alone = written(d, "c.md", 'cost 999.\n\n```json\n{"x": 999}\n```\n\n## Proposals\n')
            self.assertEqual(run("quality", "brief-check", alone)[0], 2, "a brief with no summary-shaped block embeds no summary")

    def test_a_cfo_brief_may_quote_a_pasted_forecast(self):
        summary = '{"month": "2026-02", "cash": {"total": "12.00"}, "envelope": null}'
        forecast = ('{"month": "2026-02", "as_of": "2026-02-28", "cash": {}, "api_equivalent": {"tiers": [{"tier": 2,'
                    ' "range": {"p50": "123.45", "p90": "234.56"}}], "ranges": {"draws": 10000, "seed": 0}}}')
        line = "Cash $12.00. Tier 2: P50 $123.45, P90 $234.56 a month (10,000 draws, seed 0)."
        with tempfile.TemporaryDirectory() as d:
            both = written(d, "b.md", f"{line}\n\n## Decisions\n\nNone.\n\n```json\n{summary}\n```\n\n```json\n{forecast}\n```\n")
            code, out, _ = run("books", "brief-check", both)
            self.assertEqual(code, 0, f"the forecast block holds 123.45, 234.56 and 10,000: {out}")
            without = written(d, "c.md", f"{line}\n\n## Decisions\n\nNone.\n\n```json\n{summary}\n```\n")
            code, out, _ = run("books", "brief-check", without)
            self.assertEqual(code, 1)
            self.assertIn("123.45 is not in the summary", out, "without the forecast block its figures are not allowed")
            wrong = written(d, "d.md", f"{line} Then 345.67.\n\n## Decisions\n\nNone.\n\n```json\n{summary}\n```\n\n```json\n{forecast}\n```\n")
            code, out, _ = run("books", "brief-check", wrong)
            self.assertEqual(code, 1)
            self.assertIn("345.67 is not in the summary", out)
            alone = written(d, "e.md", f"{line}\n\n## Decisions\n\nNone.\n\n```json\n{forecast}\n```\n")
            self.assertEqual(run("books", "brief-check", alone)[0], 2, "a forecast block is not the summary")

    def test_a_unit_or_suffix_after_a_number_does_not_hide_it(self):
        self.assertEqual(numbers("cost $999k, 77ms, 5x, 12GB and $1.2k"), ["999", "77", "5", "12", "1.2"])

    def test_a_word_that_starts_like_a_month_does_not_hide_its_number(self):
        self.assertEqual(numbers("Decreased 555, Market 444, Maybe 333, Novel 222"), ["555", "444", "333", "222"])

    def test_ranges_fractions_and_ratios_check_each_side(self):
        self.assertEqual(numbers("fell 55-66%, 3/7 passed, ratio 8:9"), ["55", "66%", "3", "7", "8", "9"])

    def test_only_a_real_ordered_list_marker_is_skipped(self):
        self.assertEqual(numbers("777. Runs were slow."), ["777"])
        self.assertEqual(numbers("1. First\n2. Second\n3. Third"), [])
        self.assertEqual(numbers("1. First\n7. Seventh"), ["7"])

    def test_dates_day_first_dates_quarters_times_week_ids_and_urls_are_skipped(self):
        text = ("On 29 November 2026 and Nov 8 to Dec 7, billed Oct 1-31 in Q4 2026, 2026-11-23T07:00:00Z, 07:00, "
                "2026-W44, July 2026, 3rd May 2026, https://example.test/a/1234 (PR #25, invoice 2930684477).")
        self.assertEqual(numbers(text), [])

    def test_zero_is_checked_like_any_number(self):
        self.assertEqual(problems("Spent 0 dollars.", {"spent": 7}), ["line 1: 0 is not in the summary"])
        self.assertEqual(problems("Spent 0 dollars.", {"spent": 0}), [])

    def test_a_sign_flip_is_a_different_number_but_a_direction_word_carries_the_sign(self):
        self.assertEqual(problems("Moved -120 ms.", {"d": 120}), ["line 1: -120 is not in the summary"])
        self.assertEqual(problems("Moved 120 ms.", {"d": -120}), ["line 1: 120 is not in the summary"])
        self.assertEqual(problems("The median is 120 ms lower.", {"d": -120}), [])

    def test_version_labels_after_a_tool_name_or_v_are_skipped_but_other_decimals_are_not(self):
        self.assertEqual(numbers("The runner uses Python 3.12 and v1.4.2, with 3.5 s."), ["3.5"])

    def test_code_is_not_read(self):
        text = "Run `make 123` now.\n\n~~~\n456\n~~~\n\n  ```\n  789\n  ```\n"
        self.assertEqual(numbers(text), [])

    def test_a_thousands_comma_and_trailing_zeros_still_match_the_plain_value(self):
        self.assertEqual(problems("3,000 and 90.50 and -12%", {"a": 3000, "b": "90.5", "c": -12}), [])

    def test_a_bold_proposals_line_is_not_a_section(self):
        text = "**Proposals**\n\n- a\n- b\n- c\n- d\n"
        self.assertEqual(problems(text, {}, "Proposal", 3), ["no Proposals section found; the brief template requires one"])

    def test_proposal_headings_count_and_background_bullets_do_not(self):
        headed = "## Proposals\n\n### Proposal A\nx\n### Proposal B\nx\n### Proposal C\nx\n### Proposal D\nx\n"
        self.assertEqual(problems(headed, {}, "Proposal", 3), ["Proposals: 4 items, at most 3 allowed"])
        background = "## Proposals\n\n### Background\n\n- a\n- b\n- c\n- d\n\n1. one\n"
        self.assertEqual(problems(background, {}, "Proposal", 3), [])
        nested = "## Proposals\n\n1. one\n   - detail\n   - detail\n2. two\n"
        self.assertEqual(problems(nested, {}, "Proposal", 3), [])

    def test_every_proposals_section_counts_and_a_commented_one_does_not(self):
        two = "## Proposals\n\n1. a\n2. b\n3. c\n\n## Proposals\n\n1. d\n"
        self.assertEqual(problems(two, {}, "Proposal", 3), ["Proposals: 4 items, at most 3 allowed"])
        hidden = "## Proposals\n\n1. a\n2. b\n3. c\n<!--\n- hidden draft\n-->\n"
        self.assertEqual(problems(hidden, {}, "Proposal", 3), [])
        self.assertEqual(numbers("<!-- 999 -->visible 5"), ["5"])

    def test_books_takes_ledger_amounts_and_the_latest_earlier_summary_only(self):
        shape = '"month": "2026-11", "cash": {}, "envelope": {}'
        with tempfile.TemporaryDirectory() as d:
            written(d, "ledger/charges.csv", "charge_date,billed_cost,api_equivalent_cost,evidence\n2026-11-02,17.25,,receipt 4242\n")
            written(d, "briefs/2026-10-25.md", '```json\n{' + shape + ', "old": 55.5}\n```\n')
            written(d, "briefs/2026-11-01.md", '```json\n{' + shape + ', "run_rate": 123.45}\n```\n')
            brief = written(d, "briefs/2026-11-08.md", "## Decisions\n\nNone.\n\nRow 17.25; run-rate was 123.45, then 55.5, receipt 4242, now 200.\n\n```json\n{" + shape + ', "run_rate": 200}\n```\n')
            code, out, _ = run("books", "brief-check", brief)
            self.assertEqual((code, out.count("is not in the summary")), (1, 4))
            code, out, _ = run("books", "brief-check", brief, "--books", d)
            self.assertEqual(code, 1)
            self.assertIn("55.5 is not in the summary", out, "only the latest earlier brief's summary counts")
            self.assertIn("4242 is not in the summary", out, "only the amount columns of the ledger count")
            self.assertEqual(out.count("is not in the summary"), 2)

    def test_a_summary_file_replaces_the_embedded_one(self):
        with tempfile.TemporaryDirectory() as d:
            brief = written(d, "brief.md", "## Headline\n\nMedian 41200 ms.\n\n## Proposals\n\nNone.\n")
            code, _, err = run("quality", "brief-check", brief)
            self.assertEqual(code, 2, "a brief that embeds no summary and names none is a setup error")
            self.assertIn("embeds no summary", err)
            code, out, _ = run("quality", "brief-check", brief, "--summary", str(FIXTURES / "quality-summary.json"))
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
