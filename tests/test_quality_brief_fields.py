"""`quality.py brief-check` holds a number to its own field, not to any value in the summary (invented numbers only)."""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("brief_fields_quality", ROOT / "plugins/bstack/skills/qualitydirector/scripts/quality.py")
quality = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = quality
spec.loader.exec_module(quality)

SUMMARY = {
    "week": "2026-W10",
    "thresholds": {"suite_median_ms": 300000},
    "slowest_tests": [{"repo": "alpha", "test_id": "t.Slow.test_a", "mean_ms": 900, "max_ms": 1500}],
    "repos": {
        "alpha": {
            "runs": 14, "red_runs": 2, "tests": 120, "over_threshold": False, "suite_ms": {"median": 41200}, "suite_ms_change": -300,
            "by_kind": {"unit": {"tests": 120, "total_ms": 5000, "caught_on_pr": None, "failed_on_main": 0}},
            "lifecycle": {"with_suite": {"outside_suite_ms": 7000, "job_ms": 9000, "runs": 13},
                          "slowest_steps": [{"step": "Install | build", "steps": 14, "median": 3000, "p95": 4000}]},
        },
        "beta": {"runs": 32, "red_runs": 0, "tests": 14, "suite_ms": {"median": 800}, "suite_ms_change": None},
    },
}
SKILLS = {"week": "2026-W09", "uses": 5, "by_skill": [{"skill": "how", "uses": 5, "tokens_per_use": 700, "token_uses": 4}]}

REPOS = "<!-- fields repos.{1}: - | runs | red_runs | tests | suite_ms.median | suite_ms_change -->"
REPOS_HEAD = "| Repo | Runs | Red runs | Tests | Median | Change |\n|---|---|---|---|---|---|"


def check(body):
    blocks = "".join(f"\n```json\n{json.dumps(s)}\n```\n" for s in (SUMMARY, SKILLS))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "brief.md"
        path.write_text(f"# Brief\n\n{body}\n\n## Proposals\n\nNone this week.\n{blocks}", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = quality.main(["brief-check", str(path)])
    return code, out.getvalue()


class Case(unittest.TestCase):
    def passes(self, body):
        code, out = check(body)
        self.assertEqual(code, 0, f"{body!r} should pass:\n{out}")

    def fails(self, body, *said):
        code, out = check(body)
        self.assertEqual(code, 1, f"{body!r} should fail:\n{out}")
        for text in said:
            self.assertIn(text, out)


class UnitTest(Case):
    def test_a_unit_no_field_has_fails_even_when_the_number_is_in_the_summary(self):
        self.fails("`ingest` stopped at its 32 MB cap.", "32 MB")

    def test_other_units_the_summary_never_uses_fail(self):
        for text in ("It took 14 seconds.", "It took 14 minutes.", "It took 2 hours.", "It is 14KB."):
            self.fails(text)

    def test_ms_and_plain_counts_pass(self):
        self.passes("alpha ran 14 times, median 41200 ms.")


class NamedFieldTest(Case):
    def test_a_number_after_a_field_name_must_be_that_fields(self):
        self.fails("alpha has `red_runs` 14.", "red_runs", "repos.alpha.runs")

    def test_the_right_value_passes_in_each_way_a_brief_writes_it(self):
        for text in ("`red_runs` 2", "`red_runs` is 2", "`thresholds.suite_median_ms`, 300000 ms", "`suite_ms.median` 41200 ms"):
            self.passes(text)

    def test_a_backticked_name_that_is_no_field_is_left_alone(self):
        self.passes("`t.Slow.test_a` 2")


class TableTest(Case):
    def test_a_correct_declared_table_passes(self):
        self.passes(f"{REPOS}\n{REPOS_HEAD}\n| alpha | 14 | 2 | 120 | 41200 ms | -300 ms |\n"
                    "| beta (private) | 32 | 0 | 14 | 800 ms | no earlier weeks |")

    def test_swapped_cells_fail(self):
        self.fails(f"{REPOS}\n{REPOS_HEAD}\n| alpha | 2 | 14 | 120 | 41200 ms | -300 ms |", "repos.alpha.runs", "repos.alpha.red_runs")

    def test_another_rows_number_fails(self):
        self.fails(f"{REPOS}\n{REPOS_HEAD}\n| alpha | 32 | 2 | 120 | 41200 ms | -300 ms |", "repos.alpha.runs")

    def test_a_number_where_the_field_is_null_fails(self):
        table = ("<!-- fields repos.{1}.by_kind.{2}: - | - | tests | total_ms | caught_on_pr | failed_on_main -->\n"
                 "| Repo | Kind | Tests | Time | Caught | Failed |\n|---|---|---|---|---|---|\n")
        self.passes(table + "| alpha | `unit` | 120 | 5000 ms | not measured | 0 |")
        self.fails(table + "| alpha | `unit` | 120 | 5000 ms | 0 | 0 |", "null")

    def test_a_cell_with_several_fields_takes_them_in_order(self):
        table = "<!-- fields repos.{1}.lifecycle.with_suite: - | outside_suite_ms job_ms runs -->\n| Repo | Outside |\n|---|---|\n"
        self.passes(table + "| alpha | 7000 ms of 9000 ms, over 13 runs |")
        self.fails(table + "| alpha | 9000 ms of 7000 ms, over 13 runs |")

    def test_a_row_is_found_in_a_list_by_its_cells(self):
        table = ("<!-- fields slowest_tests[repo={1},test_id={2}]: - | - | mean_ms | max_ms -->\n"
                 "| Repo | Test | Mean | Slowest |\n|---|---|---|---|\n")
        self.passes(table + "| alpha | `t.Slow.test_a` | 900 ms | 1500 ms |")
        self.fails(table + "| alpha | `t.Slow.test_a` | 1500 ms | 900 ms |")

    def test_a_pipe_inside_backticks_does_not_split_a_cell(self):
        table = ("<!-- fields repos.alpha.lifecycle.slowest_steps[step={1}]: - | steps | median | p95 -->\n"
                 "| Step | Ran | Median | p95 |\n|---|---|---|---|\n")
        self.passes(table + "| `Install | build` | 14 | 3000 ms | 4000 ms |")

    def test_the_skills_block_is_found_beside_the_summary(self):
        table = "<!-- fields by_skill[skill={1}]: - | uses | tokens_per_use token_uses -->\n| Skill | Uses | Tokens |\n|---|---|---|\n"
        self.passes(table + "| `how` | 5 | 700 over 4 |")
        self.fails(table + "| `how` | 4 | 700 over 5 |")

    def test_a_row_the_summary_does_not_have_fails(self):
        self.fails(f"{REPOS}\n{REPOS_HEAD}\n| gamma | 14 | 2 | 120 | 41200 ms | -300 ms |", "repos.gamma")

    def test_a_row_that_says_there_is_nothing_passes(self):
        self.passes(f"{REPOS}\n{REPOS_HEAD}\n| gamma | no test record | | | | |")

    def test_a_declaration_that_no_longer_fits_its_table_fails(self):
        self.fails(f"<!-- fields repos.{{1}}: - | runs -->\n{REPOS_HEAD}\n| alpha | 14 | 2 | 120 | 41200 ms | -300 ms |", "columns")

    def test_a_declaration_with_no_table_fails(self):
        self.fails(f"{REPOS}\n\nNo table here.", "no table")

    def test_a_column_naming_a_true_or_false_field_fails_without_a_crash(self):
        self.fails("<!-- fields repos.{1}: - | over_threshold -->\n| Repo | Over |\n|---|---|\n| alpha | 14 |", "over_threshold")

    def test_a_column_number_the_table_lacks_fails(self):
        for template in ("repos.{0}", "repos.{9}"):
            self.fails(f"<!-- fields {template}: - | runs -->\n| Repo | Runs |\n|---|---|\n| alpha | 14 |", "column")

    def test_an_empty_column_entry_fails(self):
        self.fails("<!-- fields repos.{1}: - |  -->\n| Repo | Runs |\n|---|---|\n| alpha | 14 |", "-")

    def test_a_drop_written_in_words_is_the_negative_value(self):
        self.passes("<!-- fields repos.{1}: - | suite_ms_change -->\n| Repo | Change |\n|---|---|\n| alpha | 300 ms lower |")
        self.passes("`suite_ms_change` 300 ms lower")

    def test_an_undeclared_table_is_checked_as_before(self):
        self.passes(f"{REPOS_HEAD}\n| alpha | 2 | 14 | 120 | 41200 ms | -300 ms |")


if __name__ == "__main__":
    unittest.main()
