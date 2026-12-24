"""Tests for `books.py actions-fetch`, `books.py actions` and ledger/actions.csv (invented repos and figures only).

`actions-fetch` runs against a stub `gh` that answers from canned JSON by endpoint and never touches the network."""
import contextlib
import csv
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/cfo/skills/cfo-books/scripts/books.py"
BOOKS = ROOT / "tests/fixtures/books"

spec = importlib.util.spec_from_file_location("books", SCRIPT)
books = importlib.util.module_from_spec(spec)
sys.modules["books"] = books
spec.loader.exec_module(books)

W49, W50, W51, W52, W53 = (date(2026, 11, 30), date(2026, 12, 7), date(2026, 12, 14), date(2026, 12, 21), date(2026, 12, 28))
JAN4 = date(2027, 1, 4)
FETCHED = "2026-12-21"
CI = ".github/workflows/ci.yml"


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = books.main(list(argv))
    return code, out.getvalue()


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def job(day, seconds, labels=("ubuntu-latest",), hour=10, status="completed", conclusion="success", ran=True, finished=True):
    start = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
    return {"started_at": stamp(start), "completed_at": stamp(start + timedelta(seconds=seconds)) if finished else None,
            "status": status, "conclusion": conclusion, "labels": list(labels), "ran": ran}


class Fetch:
    """An `actions-fetch` file built with counts that agree; `text()` can then be cut or miscounted on purpose."""

    def __init__(self, since=W50, until=W52, fetched=FETCHED, billing=404):
        self.since, self.until, self.fetched, self.billing = since, until, fetched, billing
        self.private, self.runs = {}, []

    def repo(self, name, private=True):
        self.private[name] = private
        return self

    def run(self, repo, workflow, *jobs):
        self.runs.append((repo, workflow, jobs))
        return self

    def lines(self):
        out = [{"kind": "fetch", "owner": "octo", "since": self.since.isoformat(), "until": self.until.isoformat(),
                "fetched": self.fetched, "billing_usage_api": self.billing}]
        n = 0
        for repo, private in self.private.items():
            mine = [r for r in self.runs if r[0] == repo]
            out.append({"kind": "repo", "repo": repo, "private": private, "runs": len(mine)})
            for _, workflow, jobs in mine:
                n += 1
                out.append({"kind": "run", "repo": repo, "run": 1000 + n, "workflow": workflow, "jobs": len(jobs)})
                out.extend({"kind": "job", "repo": repo, "run": 1000 + n, **j} for j in jobs)
        out.append({"kind": "end", "repos": len(self.private), "runs": len(self.runs), "jobs": sum(len(r[2]) for r in self.runs)})
        return out

    def text(self, lines=None):
        return "".join(json.dumps(line) + "\n" for line in (self.lines() if lines is None else lines))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.dir = self.tmp / "books"
        shutil.copytree(BOOKS, self.dir)

    def actions(self, fetch, *extra, through="2027-01-20", expect=0):
        path = self.tmp / "fetch.jsonl"
        path.write_text(fetch if isinstance(fetch, str) else fetch.text())
        code, out = run("actions", str(self.dir), str(path), "--through", through, "--json", *extra)
        self.assertEqual(code, expect, out)
        return json.loads(out) if expect in (0, 1) and out.startswith("{") else out

    def book(self):
        path = self.dir / books.ACTIONS
        return path.read_text() if path.exists() else ""

    def rows(self):
        return list(csv.DictReader(io.StringIO(self.book())))

    def cell(self, workflow, **want):
        found = [r for r in self.rows() if r["workflow"] == workflow and all(r[k] == v for k, v in want.items())]
        self.assertEqual(len(found), 1, f"{workflow} {want} in {self.rows()}")
        return found[0]

    def assertClean(self):
        self.assertEqual([str(p) for p in books.run_checks(books.load(self.dir))], [])


class MinutesTest(Case):
    def test_each_job_rounds_up_to_a_whole_minute(self):
        d = W50
        fetch = Fetch().repo("octo/widget")
        cases = {"w59": (job(d, 59), 1), "w60": (job(d, 60), 1), "w61": (job(d, 61), 2), "w0": (job(d, 0), 0),
                 "wskipped": (job(d, 300, conclusion="skipped"), 0), "wnorunner": (job(d, 300, ran=False), 0),
                 "wunfinished": (job(d, 300, finished=False, status="completed"), 0), "w3600": (job(d, 3600), 60)}
        for name, (j, _) in cases.items():
            fetch.run("octo/widget", f".github/workflows/{name}.yml", j)
        fetch.run("octo/widget", CI, job(d, 120))
        self.actions(fetch)
        by_workflow = {r["workflow"]: r for r in self.rows()}
        for name, (_, minutes) in cases.items():
            with self.subTest(name):
                row = by_workflow.get(f".github/workflows/{name}.yml")
                self.assertEqual(int(row["minutes"]) if row else 0, minutes)
                if minutes == 0:
                    self.assertIsNone(row, "a group with no minutes writes no row")

    def test_every_attempt_counts_and_jobs_counts_only_jobs_with_minutes(self):
        fetch = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61), job(W50 + timedelta(days=1), 61),
                                                job(W50, 0), job(W50, 100, conclusion="skipped"))
        r = self.actions(fetch)
        row = self.cell(CI)
        self.assertEqual((row["jobs"], row["minutes"], row["gross_usd"]), ("2", "4", "0.024"))
        self.assertEqual(r["jobs_counted"], 2)

    def test_a_job_belongs_to_the_utc_day_it_started(self):
        sunday_late = job(W50 + timedelta(days=6), 7200, hour=23)
        monday_first = job(W51, 60, hour=0)
        self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, sunday_late, monday_first))
        starts = {r["period_start"]: r["minutes"] for r in self.rows()}
        self.assertEqual(starts, {"2026-12-07": "120", "2026-12-14": "1"})

    def test_timestamps_with_an_offset_are_read_as_utc(self):
        j = job(W50, 61)
        j["started_at"], j["completed_at"] = "2026-12-13T23:30:00-05:00", "2026-12-13T23:31:01-05:00"
        self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, j))
        self.assertEqual(self.cell(CI)["period_start"], "2026-12-14", "Sunday evening in New York is Monday in UTC")


class RowsTest(Case):
    def test_self_hosted_public_private_and_unpriced_rows(self):
        d = W50
        fetch = (Fetch().repo("octo/widget").repo("octo/gadget", private=False)
                 .run("octo/widget", ".github/workflows/private.yml", job(d, 420))
                 .run("octo/widget", ".github/workflows/mac.yml", job(d, 120, labels=["self-hosted", "macOS", "local-mac"]))
                 .run("octo/widget", ".github/workflows/odd.yml", job(d, 60, labels=["custom-box"]))
                 .run("octo/widget", ".github/workflows/both.yml", job(d, 60, labels=["ubuntu-latest", "macos-14"]))
                 .run("octo/widget", ".github/workflows/bare.yml", job(d, 60, labels=[]))
                 .run("octo/gadget", ".github/workflows/public.yml", job(d, 120))
                 .run("octo/gadget", ".github/workflows/arm.yml", job(d, 60, labels=["ubuntu-24.04-arm"]))
                 .run("octo/gadget", ".github/workflows/own.yml", job(d, 60, labels=["self-hosted", "gpu"])))
        r = self.actions(fetch)

        def row(name):
            return self.cell(f".github/workflows/{name}.yml")

        private = row("private")
        self.assertEqual((private["repo"], private["visibility"], private["runner"], private["jobs"], private["minutes"],
                          private["gross_usd"], private["included"]), ("octo/widget", "private", "actions_linux", "1", "7", "0.042", "yes"))
        mac = row("mac")
        self.assertEqual((mac["runner"], mac["gross_usd"], mac["included"]), ("self-hosted:local-mac+macOS", "0", "no"))
        odd = row("odd")
        self.assertEqual((odd["runner"], odd["gross_usd"], odd["included"]), ("unpriced:custom-box", "", "yes"))
        self.assertEqual(row("both")["runner"], "unpriced:macos-14+ubuntu-latest", "two SKUs among the labels are never guessed")
        self.assertEqual(row("bare")["runner"], "unpriced:")
        public = row("public")
        self.assertEqual((public["visibility"], public["gross_usd"], public["included"]), ("public", "0.012", "no"))
        self.assertEqual((row("arm")["runner"], row("arm")["gross_usd"]), ("actions_linux_arm", "0.005"))
        self.assertEqual((row("own")["runner"], row("own")["included"]), ("self-hosted:gpu", "no"))
        self.assertEqual(r["unpriced_minutes"], {"unpriced:": 1, "unpriced:custom-box": 1, "unpriced:macos-14+ubuntu-latest": 1})
        self.assertClean()

    def test_gross_is_an_exact_decimal_never_rounded_per_row(self):
        fetch = (Fetch().repo("octo/widget")
                 .run("octo/widget", CI, job(W50, 60, labels=["macos-latest"]), job(W50, 60 * 3, labels=["macos-latest"])))
        self.actions(fetch)
        row = self.cell(CI)
        self.assertEqual((row["minutes"], row["gross_usd"]), ("4", "0.248"))

    def test_book_rows_carry_the_fixed_columns_and_no_ids(self):
        self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61)))
        self.assertEqual(self.book().splitlines()[0], ",".join(books.ACTIONS_SCHEMA))
        row = self.cell(CI)
        self.assertEqual((row["period_start"], row["period_end"], row["source"], row["evidence"]),
                         ("2026-12-07", "2026-12-13", "gh-actions-jobs", "gh-actions:2026-W50:fetched-2026-12-21"))
        self.assertNotRegex(self.book(), r"\d{6,}", "no run id or job id reaches the book")

    def test_a_week_that_straddles_the_month_splits_in_two_segments_that_sum(self):
        jobs = [job(date(2026, 12, 28) + timedelta(days=i), 60 * (i + 1)) for i in range(7)]  # Dec 28 to Jan 3
        r = self.actions(Fetch(since=W53, until=JAN4).repo("octo/widget").run("octo/widget", CI, *jobs))
        rows = sorted(self.rows(), key=lambda x: x["period_start"])
        self.assertEqual([(x["period_start"], x["period_end"], x["minutes"], x["evidence"][:19]) for x in rows],
                         [("2026-12-28", "2026-12-31", "10", "gh-actions:2026-W53"), ("2027-01-01", "2027-01-03", "18", "gh-actions:2026-W53")])
        self.assertEqual(sum(int(x["minutes"]) for x in rows), 28)
        self.assertEqual(r["weeks"], ["2026-W53"])
        self.assertClean()

    def test_a_segment_with_no_minutes_still_gets_a_usage_read_row(self):
        self.actions(Fetch(since=W53, until=JAN4).repo("octo/widget").run("octo/widget", CI, job(date(2026, 12, 29), 60)))
        rows = sorted(self.rows(), key=lambda x: x["period_start"])
        self.assertEqual([(r["period_start"], r["workflow"]) for r in rows], [("2026-12-28", CI), ("2027-01-01", "usage read")])
        self.assertEqual({k: rows[1][k] for k in ("repo", "visibility", "runner", "jobs", "minutes", "gross_usd", "included")},
                         {"repo": "-", "visibility": "public", "runner": "-", "jobs": "0", "minutes": "0", "gross_usd": "0", "included": "no"})

    def test_an_empty_closed_week_writes_the_usage_read_row(self):
        r = self.actions(Fetch().repo("octo/widget"))
        self.assertEqual([(x["period_start"], x["period_end"], x["repo"], x["workflow"]) for x in self.rows()],
                         [("2026-12-07", "2026-12-13", "-", "usage read"), ("2026-12-14", "2026-12-20", "-", "usage read")])
        self.assertEqual(r["weeks"], ["2026-W50", "2026-W51"])
        self.assertClean()

    def test_jobs_outside_the_fetch_range_are_counted_but_not_booked(self):
        before = job(W50 - timedelta(days=3), 600)
        r = self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, before, job(W50, 60)))
        self.assertEqual(self.cell(CI)["minutes"], "1")
        self.assertEqual((r["jobs_counted"], r["jobs_outside_weeks"]), (1, 1))


class WeeksTest(Case):
    def test_a_rerun_adds_nothing_and_leaves_the_book_byte_identical(self):
        fetch = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61))
        first = self.actions(fetch)
        written = self.book()
        again = self.actions(fetch)
        self.assertEqual((first["rows_added"], again["rows_added"], again["weeks"], again["recorded_weeks"]),
                         (2, 0, [], ["2026-W50", "2026-W51"]))
        self.assertEqual(again["rows_skipped"], 2)
        self.assertEqual(self.book(), written)

    def test_a_late_job_never_splits_a_recorded_week(self):
        self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61)))
        written = self.book()
        late = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61), job(W50, 600), job(W51, 60, finished=False, status="in_progress"))
        r = self.actions(late)
        self.assertEqual((r["rows_added"], r["incomplete_weeks"], self.book()), (0, [], written), "a recorded week is skipped before it is tested")

    def test_an_open_week_is_not_written(self):
        fetch = Fetch(until=W52).repo("octo/widget").run("octo/widget", CI, job(W50, 61), job(W51, 61))
        for through, weeks in (("2026-12-13", []), ("2026-12-14", ["2026-W50"]), ("2026-12-20", ["2026-W50"]), ("2026-12-21", ["2026-W50", "2026-W51"])):
            with self.subTest(through):
                shutil.rmtree(self.dir)
                shutil.copytree(BOOKS, self.dir)
                r = self.actions(fetch, through=through)
                self.assertEqual(r["weeks"], weeks)
                self.assertEqual({x["period_start"] for x in self.rows()}, {w.isoformat() for w in (W50, W51)[:len(weeks)]})

    def test_a_job_still_running_makes_its_week_incomplete_and_the_others_are_written(self):
        fetch = (Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61))
                 .run("octo/widget", ".github/workflows/slow.yml", job(W51 + timedelta(days=6), 600, finished=False, status="in_progress")))
        r = self.actions(fetch, expect=1)
        self.assertEqual((r["weeks"], r["incomplete_weeks"]), (["2026-W50"], ["2026-W51"]))
        self.assertEqual({x["period_start"] for x in self.rows()}, {"2026-12-07"})
        self.assertClean()

    def test_a_queued_job_that_never_started_does_not_hold_a_week_open(self):
        queued = {"started_at": None, "completed_at": None, "status": "queued", "conclusion": None, "labels": ["ubuntu-latest"], "ran": False}
        r = self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, queued, job(W50, 61)))
        self.assertEqual(r["incomplete_weeks"], [])

    def test_a_fetch_of_weeks_already_recorded_in_part_of_the_range_adds_only_the_new_ones(self):
        self.actions(Fetch(until=W51).repo("octo/widget").run("octo/widget", CI, job(W50, 61)))
        r = self.actions(Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61), job(W51, 120)))
        self.assertEqual((r["weeks"], r["recorded_weeks"], r["rows_added"]), (["2026-W51"], ["2026-W50"], 1))


class FetchFileTest(Case):
    def refused(self, text):
        before = self.book()
        r = self.actions(text, expect=2)
        self.assertEqual(self.book(), before)
        self.assertFalse((self.dir / books.ACTIONS).exists(), "nothing is booked from a bad fetch")
        return r

    def test_a_fetch_cut_off_before_its_end_line_is_refused(self):
        f = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61))
        self.refused(f.text(f.lines()[:-1]))

    def test_counts_that_disagree_are_refused(self):
        f = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61), job(W50, 61))
        lines = f.lines()
        cases = {
            "a job line lost": [x for i, x in enumerate(lines) if i != 4],
            "end jobs": lines[:-1] + [{**lines[-1], "jobs": 9}],
            "end runs": lines[:-1] + [{**lines[-1], "runs": 0}],
            "end repos": lines[:-1] + [{**lines[-1], "repos": 2}],
            "run says more jobs": [{**x, "jobs": 3} if x["kind"] == "run" else x for x in lines],
            "repo says more runs": [{**x, "runs": 2} if x["kind"] == "repo" else x for x in lines],
            "no fetch line": lines[1:],
            "a job of an unknown run": lines[:-1] + [{**lines[3], "run": 7}, lines[-1]],
            "a run in an unlisted repo": [{**x, "repo": "octo/other"} if x["kind"] == "run" else x for x in lines],
        }
        for name, bad in cases.items():
            with self.subTest(name):
                self.refused(f.text(bad))

    def test_unreadable_lines_and_bad_headers_are_refused(self):
        f = Fetch().repo("octo/widget")
        good = f.text()
        self.refused(good + "{not json\n")
        self.refused(good.replace('"since": "2026-12-07"', '"since": "2026-12-08"'))
        self.refused(good.replace('"fetched": "2026-12-21"', '"fetched": "soon"'))
        self.refused("")
        g = Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61)).text().replace("2026-12-07T10:00:00Z", "yesterday")
        self.refused(g)

    def test_unchecked_books_are_not_written_to(self):
        (self.dir / "ledger/charges.csv").write_text("not,a,ledger\n")
        r = self.actions(Fetch().repo("octo/widget"), expect=1)
        self.assertIn("no GitHub Actions rows from unchecked books", r)

    def test_a_bad_through_date_is_a_usage_error(self):
        self.actions(Fetch().repo("octo/widget"), through="tomorrow", expect=2)

    def test_dry_run_prints_the_rows_and_writes_nothing(self):
        path = self.tmp / "fetch.jsonl"
        path.write_text(Fetch().repo("octo/widget").run("octo/widget", CI, job(W50, 61)).text())
        code, out = run("actions", str(self.dir), str(path), "--through", "2027-01-20", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("per-job timing (billing usage API: HTTP 404)", out)
        self.assertIn("Rows would add: 2", out)
        self.assertIn(",".join(books.ACTIONS_SCHEMA), out)
        self.assertIn("octo/widget,private," + CI + ",actions_linux,1,2,0.012,yes,gh-actions-jobs,gh-actions:2026-W50:fetched-2026-12-21", out)
        self.assertEqual(self.book(), "")

    def test_the_report_names_the_source_and_unpriced_labels(self):
        fetch = Fetch(billing="ok").repo("octo/widget").run("octo/widget", CI, job(W50, 120, labels=["custom-box"]))
        path = self.tmp / "fetch.jsonl"
        path.write_text(fetch.text())
        code, out = run("actions", str(self.dir), str(path), "--through", "2027-01-20", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("unpriced:custom-box: 2 min", out)
        r = self.actions(fetch)
        self.assertEqual(r["source"], "per-job timing (billing usage API: ok)")
        self.assertEqual(r["unpriced_minutes"], {"unpriced:custom-box": 2})
        self.assertEqual(r["rates_as_of"], "2026-12-20")


GOOD = {"period_start": "2026-12-14", "period_end": "2026-12-20", "repo": "octo/widget", "visibility": "private", "workflow": CI,
        "runner": "actions_linux", "jobs": "3", "minutes": "10", "gross_usd": "0.060", "included": "yes",
        "source": "gh-actions-jobs", "evidence": "gh-actions:2026-W51:fetched-2026-12-21"}


def row(**kw):
    return {**GOOD, **kw}


class CheckTest(Case):
    def write_book(self, *rows, header=",".join(books.ACTIONS_SCHEMA)):
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        if header:
            buf.write(header + "\n")
        for r in rows:
            w.writerow([r[k] for k in books.ACTIONS_SCHEMA])
        (self.dir / books.ACTIONS).write_text(buf.getvalue())

    def problems(self, base=None):
        return [str(p) for p in books.run_checks(books.load(self.dir, base))]

    def assertFlags(self, line, kind, base=None):
        found = self.problems(base)
        self.assertTrue(any(p.startswith(f"{books.ACTIONS}:{line}: ") and kind in p for p in found),
                        f"expected {books.ACTIONS}:{line}: ...{kind!r} in {found}")

    def test_books_without_an_actions_book_pass(self):
        self.assertEqual(self.problems(), [])

    def test_good_rows_pass(self):
        self.write_book(row(), row(workflow="usage read", repo="-", runner="-", visibility="public", jobs="0", minutes="0",
                                   gross_usd="0", included="no"),
                        row(workflow="odd.yml", runner="unpriced:custom-box", gross_usd=""),
                        row(period_start="2026-12-28", period_end="2026-12-31", evidence="gh-actions:2026-W53:fetched-2027-01-05"),
                        row(period_start="2027-01-01", period_end="2027-01-03", evidence="gh-actions:2026-W53:fetched-2027-01-05"))
        self.assertEqual(self.problems(), [])

    def test_field_rules(self):
        cases = [
            ({"period_start": "2026-12-1"}, "period_start is not"),
            ({"period_end": "later"}, "period_end is not"),
            ({"period_end": "2026-12-13"}, "after period_end"),
            ({"period_start": "2026-12-30", "period_end": "2027-01-01", "evidence": "gh-actions:2026-W53:fetched-2027-01-05"}, "month boundary"),
            ({"period_end": "2026-12-21"}, "ISO week boundary"),
            ({"visibility": "secret"}, "visibility"),
            ({"included": "maybe"}, "included"),
            ({"jobs": "-1"}, "jobs is not a whole number"),
            ({"minutes": "1.5"}, "minutes is not a whole number"),
            ({"gross_usd": ""}, "only an unpriced runner"),
            ({"gross_usd": "-1.00"}, "gross_usd"),
            ({"gross_usd": "lots"}, "gross_usd"),
            ({"source": ""}, "source is empty"),
            ({"evidence": "gh-actions:2026-W51"}, "evidence is not"),
            ({"evidence": "gh-actions:2026-W51:fetched-2026-13-40"}, "evidence is not"),
            ({"evidence": "gh-actions:2026-W50:fetched-2026-12-21"}, "evidence week 2026-W50 is not the week of period_start"),
        ]
        for override, kind in cases:
            with self.subTest(kind=kind, override=override):
                self.write_book(row(**override))
                self.assertFlags(2, kind)

    def test_a_period_row_booked_twice_is_flagged(self):
        self.write_book(row(), row(minutes="11"))
        self.assertFlags(3, "already booked")
        self.write_book(row(), row(workflow="other.yml"), row(runner="actions_macos"))
        self.assertEqual(self.problems(), [])

    def test_wrong_header_and_empty_file(self):
        self.write_book(header="repo,minutes")
        self.assertFlags(1, "header does not match")
        (self.dir / books.ACTIONS).write_text("")
        self.assertFlags(1, "empty file")

    def test_a_rewritten_or_removed_row_fails_against_base(self):
        self.write_book(row(), row(workflow="other.yml"))
        git = ["git", "-C", str(self.dir)]
        for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base"]):
            subprocess.run(git + cmd, check=True, capture_output=True)
        self.write_book(row(minutes="11"), row(workflow="other.yml"))
        self.assertFlags(2, "changed since HEAD", base="HEAD")
        self.write_book(row())
        self.assertFlags(3, "removed since HEAD", base="HEAD")
        self.write_book(row(), row(workflow="other.yml"), row(workflow="third.yml"))
        self.assertEqual(self.problems(base="HEAD"), [])

    def test_append_keys_actions_rows_by_period_repo_workflow_runner_not_by_evidence(self):
        rows = self.tmp / "rows.csv"
        rows.write_text(",".join(books.ACTIONS_SCHEMA) + "\n"
                        + ",".join(GOOD.values()) + "\n"
                        + ",".join({**GOOD, "workflow": "other.yml"}.values()) + "\n")
        code, out = run("append", str(self.dir), str(rows), "--book", "actions")
        self.assertEqual((code, out), (0, "added 2, skipped 0 (row already in ledger/actions.csv)\n"))
        code, out = run("append", str(self.dir), str(rows), "--book", "actions")
        self.assertEqual((code, out), (0, "added 0, skipped 2 (row already in ledger/actions.csv)\n"))
        bad = self.tmp / "bad.csv"
        bad.write_text(",".join(books.ACTIONS_SCHEMA) + "\n" + ",".join({**GOOD, "workflow": "third.yml", "minutes": "x"}.values()) + "\n")
        before = self.book()
        code, out = run("append", str(self.dir), str(bad), "--book", "actions")
        self.assertEqual(code, 1)
        self.assertIn("minutes is not a whole number", out)
        self.assertEqual(self.book(), before)

    def test_actions_included_is_checked_like_the_cap(self):
        original = (self.dir / "budgets.yaml").read_text()
        for block, ok in (("actions_included:\n  usd: 10\n  basis: Invented plan allowance.\n", True),
                          ("actions_included:\n  usd: \"12.50\"\n", True),
                          ("actions_included:\n  usd: 0\n", False), ("actions_included:\n  usd: lots\n", False),
                          ("actions_included:\n  usd: 0.001\n", False), ("actions_included: 10\n", False)):
            with self.subTest(block):
                (self.dir / "budgets.yaml").write_text(original + block)
                found = [p for p in self.problems() if p.startswith("budgets.yaml:") and "actions_included" in p]
                self.assertEqual(not found, ok, found)


def summary_books(case, *rows, usd="3"):
    CheckTest.write_book(case, *rows)
    if usd is not None:
        path = case.dir / "budgets.yaml"
        path.write_text((BOOKS / "budgets.yaml").read_text() + f"actions_included:\n  usd: {usd}\n  basis: Invented plan allowance.\n")


class SummaryTest(Case):
    ROWS = (
        row(period_start="2026-12-01", period_end="2026-12-06", minutes="100", gross_usd="0.600", evidence="gh-actions:2026-W49:fetched-2026-12-21"),
        row(period_start="2026-12-07", period_end="2026-12-13", minutes="200", gross_usd="1.200", evidence="gh-actions:2026-W50:fetched-2026-12-21"),
        row(minutes="100", gross_usd="0.700"),
        row(repo="octo/gadget", visibility="public", minutes="50", gross_usd="0.300", included="no"),
        row(workflow=".github/workflows/deploy.yml", runner="self-hosted:local-mac", minutes="40", gross_usd="0", included="no"),
        row(runner="unpriced:custom-box", minutes="30", gross_usd=""),
        row(period_start="2027-01-01", period_end="2027-01-03", minutes="9", gross_usd="0.054", evidence="gh-actions:2026-W53:fetched-2027-01-05"),
    )

    def summary(self, month="2026-12"):
        code, out = run("summary", str(self.dir), "--month", month, "--as-of", "2026-12-21", "--json")
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def test_month_figures_share_and_projection(self):
        summary_books(self, *self.ROWS)
        a = self.summary()["actions"]
        self.assertEqual((a["latest_week"], a["through"], a["covered_days"], a["partial_month"]), ("2026-W53", "2026-12-20", 20, False))
        self.assertEqual(a["minutes"], {"total": 520, "included": 430, "public": 50, "self_hosted": 40})
        self.assertEqual(a["gross"], {"total": "2.80", "included": "2.50"})
        self.assertEqual(a["unpriced_minutes"], 30)
        self.assertEqual(a["included"], {"usd": "3.00", "used": "2.50", "pct": "83.3", "projected": "3.88", "projected_pct": "129.2",
                                         "used_up": False, "on_course_to_run_out": True, "runs_out_on": "2026-12-24"})
        self.assertEqual(a["by_repo"], [{"repo": "octo/widget", "visibility": "private", "minutes": 470, "gross": "2.50"},
                                        {"repo": "octo/gadget", "visibility": "public", "minutes": 50, "gross": "0.30"}])
        self.assertEqual(a["by_workflow"], [
            {"repo": "octo/widget", "workflow": CI, "runner": "actions_linux", "minutes": 400, "gross": "2.50"},
            {"repo": "octo/gadget", "workflow": CI, "runner": "actions_linux", "minutes": 50, "gross": "0.30"},
            {"repo": "octo/widget", "workflow": ".github/workflows/deploy.yml", "runner": "self-hosted:local-mac", "minutes": 40, "gross": "0.00"},
            {"repo": "octo/widget", "workflow": CI, "runner": "unpriced:custom-box", "minutes": 30, "gross": None}])

    def test_the_other_month_has_its_own_figures_and_the_marker_row_is_left_out_of_the_lists(self):
        summary_books(self, *self.ROWS, row(period_start="2026-12-21", period_end="2026-12-27", repo="-", visibility="public", workflow="usage read",
                                            runner="-", jobs="0", minutes="0", gross_usd="0", included="no",
                                            evidence="gh-actions:2026-W52:fetched-2026-12-28"))
        a = self.summary("2027-01")["actions"]
        self.assertEqual((a["through"], a["covered_days"], a["partial_month"], a["minutes"]["total"]), ("2027-01-03", 3, False, 9))
        self.assertEqual([r["repo"] for r in a["by_repo"]], ["octo/widget"])
        december = self.summary()["actions"]
        self.assertNotIn("-", [r["repo"] for r in december["by_repo"]])
        self.assertEqual(december["through"], "2026-12-27")

    def test_a_gap_makes_the_month_partial_and_the_rate_uses_the_days_covered(self):
        summary_books(self, *(r for r in self.ROWS if r["period_start"] != "2026-12-07"))
        a = self.summary()["actions"]
        self.assertEqual((a["covered_days"], a["partial_month"]), (13, True))
        self.assertEqual(a["included"]["used"], "1.30")

    def test_used_up_and_not_on_course(self):
        summary_books(self, *self.ROWS, usd="2.5")
        i = self.summary()["actions"]["included"]
        self.assertEqual((i["used_up"], i["on_course_to_run_out"], i["runs_out_on"], i["pct"]), (True, True, None, "100.0"))
        summary_books(self, *self.ROWS, usd="100")
        i = self.summary()["actions"]["included"]
        self.assertEqual((i["used_up"], i["on_course_to_run_out"], i["runs_out_on"], i["pct"], i["projected"]), (False, False, None, "2.5", "3.88"))

    def test_runs_out_on_is_the_first_day_the_total_passes_the_allowance(self):
        summary_books(self, *self.ROWS, usd="3")
        self.assertEqual(self.summary()["actions"]["included"]["runs_out_on"], "2026-12-24")
        summary_books(self, *self.ROWS, usd="3.01")
        self.assertEqual(self.summary()["actions"]["included"]["runs_out_on"], "2026-12-25", "a part day rounds up")

    def test_nothing_used_means_no_run_out_date(self):
        summary_books(self, row(included="no", visibility="public"))
        i = self.summary()["actions"]["included"]
        self.assertEqual((i["used"], i["on_course_to_run_out"], i["runs_out_on"]), ("0.00", False, None))

    def test_null_cases(self):
        self.assertIsNone(self.summary()["actions"], "no actions book")
        summary_books(self, *self.ROWS, usd=None)
        a = self.summary()["actions"]
        self.assertIsNone(a["included"], "no actions_included in budgets.yaml")
        self.assertEqual(a["minutes"]["total"], 520)
        summary_books(self, *self.ROWS)
        empty = self.summary("2026-11")["actions"]
        self.assertEqual((empty["through"], empty["covered_days"], empty["partial_month"], empty["included"], empty["by_repo"],
                          empty["minutes"]["total"], empty["latest_week"]), (None, 0, True, None, [], 0, "2026-W53"))

    def test_text_says_plainly_where_the_month_is_heading(self):
        for usd, line in (("3", "On course to run out on 2026-12-24"), ("2.5", "Included usage is used up"), ("100", "Not on course to run out")):
            with self.subTest(usd):
                summary_books(self, *self.ROWS, usd=usd)
                code, out = run("summary", str(self.dir), "--month", "2026-12", "--as-of", "2026-12-21")
                self.assertEqual(code, 0, out)
                self.assertIn("GitHub Actions for 2026-12", out)
                self.assertIn(line, out)
                self.assertIn("octo/widget (private): 470 min, $2.50", out)
        code, out = run("summary", str(self.dir), "--month", "2026-12", "--as-of", "2026-12-21")
        shutil.rmtree(self.dir)
        shutil.copytree(BOOKS, self.dir)
        self.assertIn("GitHub Actions: no usage booked", run("summary", str(self.dir), "--month", "2026-01", "--as-of", "2026-01-06")[1])

    def test_a_brief_that_quotes_the_actions_numbers_passes_brief_check(self):
        summary_books(self, *self.ROWS)
        code, out = run("summary", str(self.dir), "--month", "2026-12", "--as-of", "2026-12-21", "--json")
        brief = self.tmp / "brief.md"
        quoted = ("GitHub Actions used 2.50 of the 3.00 included usage, 83.3%. At this pace it runs out on 2026-12-24 with 3.88 projected. "
                  "The widget CI ran 400 minutes.\n")
        brief.write_text(f"# Brief\n\n{quoted}\n## Decisions\n\nNone.\n\n```json\n{out}\n```\n")
        code, text = run("brief-check", str(brief))
        self.assertEqual(code, 0, text)
        brief.write_text(f"# Brief\n\n{quoted}It also used 9.99 more.\n\n## Decisions\n\nNone.\n\n```json\n{out}\n```\n")
        code, text = run("brief-check", str(brief))
        self.assertEqual(code, 1)
        self.assertIn("9.99 is not in the summary", text)
        self.assertEqual(text.count("is not in the summary"), 1)


def stub_gh(directory, routes):
    """A `gh` that answers `gh api ENDPOINT` from `routes` (endpoint -> body, or {"code", "err"}), and logs each call."""
    table = directory / "routes.json"
    calls = directory / "calls.log"
    table.write_text(json.dumps(routes))
    path = directory / "gh"
    path.write_text(f"#!{sys.executable}\nimport json, sys\nroutes = json.load(open({str(table)!r}))\nendpoint = sys.argv[2]\n"
                    f"open({str(calls)!r}, 'a').write(endpoint + '\\n')\nr = routes.get(endpoint)\n"
                    "if r is None:\n    sys.stderr.write('gh: no stub route (HTTP 599)\\n'); sys.exit(1)\n"
                    "sys.stdout.write(json.dumps(r.get('body'))); sys.stderr.write(r.get('err', '')); sys.exit(r.get('code', 0))\n")
    path.chmod(0o755)
    return str(path), calls


def runs_url(repo, window, page=1):
    return f"repos/{repo}/actions/runs?created={window}&per_page=100&page={page}"


def jobs_url(repo, run_id, page=1):
    return f"repos/{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100&page={page}"


def api_job(day, seconds, labels=("ubuntu-latest",), runner="GitHub Actions 1", hour=10):
    start = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
    return {"started_at": stamp(start), "completed_at": stamp(start + timedelta(seconds=seconds)), "status": "completed",
            "conclusion": "success", "labels": list(labels), "runner_name": runner, "id": 55, "run_attempt": 1}


def api_run(run_id, updated, path=CI):
    return {"id": run_id, "path": path, "updated_at": updated, "name": "CI"}


class FetchCommandTest(Case):
    SINCE, UNTIL, WINDOW = "2026-12-14", "2026-12-21", "2026-12-07..2026-12-20"

    def setUp(self):
        super().setUp()
        self.out = self.tmp / "fetch.jsonl"
        self.routes = {"users/octo/settings/billing/usage": {"code": 1, "err": "gh: Not Found (HTTP 404)\n"},
                       "user/repos?affiliation=owner&per_page=100&page=1": {"body": [
                           {"full_name": "octo/widget", "private": True}, {"full_name": "octo/gadget", "private": False}]}}

    def fetch(self, *extra, expect=0, since=None, until=None):
        gh, self.calls = stub_gh(self.tmp, self.routes)
        code, out = run("actions-fetch", "--since", since or self.SINCE, "--until", until or self.UNTIL, "--out", str(self.out),
                        "--owner", "octo", "--gh", gh, *extra)
        self.assertEqual(code, expect, out)
        return out

    def lines(self):
        return [json.loads(x) for x in self.out.read_text().splitlines()]

    def called(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def quiet_repo(self, repo):
        self.routes[runs_url(repo, self.WINDOW)] = {"body": {"total_count": 0, "workflow_runs": []}}

    def test_a_fetch_writes_repos_runs_jobs_and_an_end_line_the_actions_command_books(self):
        self.routes[runs_url("octo/widget", self.WINDOW)] = {"body": {"total_count": 3, "workflow_runs": [
            api_run(9001, "2026-12-15T11:00:00Z", CI + "@refs/heads/main"),
            api_run(9002, "2026-12-12T11:00:00Z"),
            api_run(9003, "2026-12-16T11:00:00Z", ".github/workflows/mac.yml")]}}
        self.routes[jobs_url("octo/widget", 9001)] = {"body": {"total_count": 2, "jobs": [
            api_job(date(2026, 12, 15), 61), api_job(date(2026, 12, 15), 30, runner="")]}}
        self.routes[jobs_url("octo/widget", 9003)] = {"body": {"total_count": 1, "jobs": [
            api_job(date(2026, 12, 16), 300, labels=["self-hosted", "local-mac"], runner="my-mac")]}}
        self.routes[runs_url("octo/gadget", self.WINDOW)] = {"body": {"total_count": 1, "workflow_runs": [api_run(9101, "2026-12-17T11:00:00Z")]}}
        self.routes[jobs_url("octo/gadget", 9101)] = {"body": {"total_count": 1, "jobs": [api_job(date(2026, 12, 17), 90)]}}
        out = self.fetch()
        self.assertEqual(out, "fetched 2 repos, 3 runs, 4 jobs; billing usage API: HTTP 404\n")
        lines = self.lines()
        head = lines[0]
        self.assertEqual({k: head[k] for k in ("kind", "owner", "since", "until", "billing_usage_api")},
                         {"kind": "fetch", "owner": "octo", "since": self.SINCE, "until": self.UNTIL, "billing_usage_api": 404})
        self.assertEqual(lines[-1], {"kind": "end", "repos": 2, "runs": 3, "jobs": 4})
        self.assertEqual([x["kind"] for x in lines], ["fetch", "repo", "run", "job", "repo", "run", "job", "job", "run", "job", "end"])
        self.assertEqual([(x["repo"], x["private"], x["runs"]) for x in lines if x["kind"] == "repo"], [("octo/gadget", False, 1), ("octo/widget", True, 2)])
        widget_run = next(x for x in lines if x["kind"] == "run" and x["run"] == 9001)
        self.assertEqual((widget_run["workflow"], widget_run["jobs"]), (CI, 2), "a ref after @ is dropped from the workflow path")
        ran = [x["ran"] for x in lines if x["kind"] == "job" and x["run"] == 9001]
        self.assertEqual(ran, [True, False])
        self.assertNotIn(jobs_url("octo/widget", 9002), self.called(), "a run last updated before --since is not opened")
        self.assertTrue(all(c.startswith(("users/octo/settings/billing/usage", "user/repos", "repos/")) for c in self.called()))
        self.assertEqual(head["fetched"], datetime.now(timezone.utc).date().isoformat())

        code, text = run("actions", str(self.dir), str(self.out), "--through", "2027-01-20", "--json")
        self.assertEqual(code, 0, text)
        r = json.loads(text)
        self.assertEqual((r["weeks"], r["jobs_counted"]), (["2026-W51"], 3))
        by = {(x["repo"], x["workflow"], x["runner"]): (x["minutes"], x["included"]) for x in self.rows()}
        self.assertEqual(by, {("octo/widget", CI, "actions_linux"): ("2", "yes"),
                              ("octo/widget", ".github/workflows/mac.yml", "self-hosted:local-mac"): ("5", "no"),
                              ("octo/gadget", CI, "actions_linux"): ("2", "no")})

    def test_a_billing_api_that_answers_is_recorded_as_ok_and_its_data_is_not_kept(self):
        self.routes["users/octo/settings/billing/usage"] = {"body": {"usageItems": [{"netAmount": 12.34}]}}
        for repo in ("octo/widget", "octo/gadget"):
            self.quiet_repo(repo)
        out = self.fetch()
        self.assertTrue(out.endswith("billing usage API: ok\n"))
        self.assertEqual(self.lines()[0]["billing_usage_api"], "ok")
        self.assertNotIn("12.34", self.out.read_text())

    def test_the_runs_and_jobs_lists_are_read_page_by_page(self):
        old = [api_run(8000 + i, "2026-12-01T00:00:00Z") for i in range(100)] + [api_run(9001, "2026-12-15T11:00:00Z")]
        self.routes[runs_url("octo/widget", self.WINDOW)] = {"body": {"total_count": 101, "workflow_runs": old[:100]}}
        self.routes[runs_url("octo/widget", self.WINDOW, 2)] = {"body": {"total_count": 101, "workflow_runs": old[100:]}}
        self.quiet_repo("octo/gadget")
        jobs = [api_job(date(2026, 12, 15), 60) for _ in range(101)]
        self.routes[jobs_url("octo/widget", 9001)] = {"body": {"total_count": 101, "jobs": jobs[:100]}}
        self.routes[jobs_url("octo/widget", 9001, 2)] = {"body": {"total_count": 101, "jobs": jobs[100:]}}
        self.fetch()
        self.assertEqual(self.lines()[-1], {"kind": "end", "repos": 2, "runs": 1, "jobs": 101})

    def test_the_repo_list_is_read_page_by_page(self):
        names = [{"full_name": f"octo/r{i:03d}", "private": True} for i in range(101)]
        self.routes["user/repos?affiliation=owner&per_page=100&page=1"] = {"body": names[:100]}
        self.routes["user/repos?affiliation=owner&per_page=100&page=2"] = {"body": names[100:]}
        for n in names:
            self.quiet_repo(n["full_name"])
        self.fetch()
        self.assertEqual(self.lines()[-1], {"kind": "end", "repos": 101, "runs": 0, "jobs": 0})

    def per_day(self, cap_day=None):
        self.routes[runs_url("octo/widget", self.WINDOW)] = {"body": {"total_count": 1000, "workflow_runs": [api_run(1, "2026-12-15T00:00:00Z")]}}
        for i in range(14):
            day = date(2026, 12, 7) + timedelta(days=i)
            big = day == cap_day
            runs = [] if day != date(2026, 12, 15) else [api_run(9001, "2026-12-15T11:00:00Z")]
            self.routes[runs_url("octo/widget", day.isoformat())] = {"body": {"total_count": 1000 if big else len(runs), "workflow_runs": runs}}
        self.routes[jobs_url("octo/widget", 9001)] = {"body": {"total_count": 1, "jobs": [api_job(date(2026, 12, 15), 60)]}}
        self.quiet_repo("octo/gadget")

    def test_a_repo_with_a_thousand_runs_is_read_one_day_at_a_time(self):
        self.per_day()
        self.fetch()
        self.assertEqual(self.lines()[-1], {"kind": "end", "repos": 2, "runs": 1, "jobs": 1})
        day_calls = [c for c in self.called() if c.startswith("repos/octo/widget/actions/runs?created=") and ".." not in c]
        self.assertEqual(len(day_calls), 14)

    def test_a_single_day_of_a_thousand_runs_fails_the_fetch(self):
        self.per_day(cap_day=date(2026, 12, 10))
        self.fetch(expect=2)
        self.assertFalse(self.out.exists())

    def test_a_failing_call_fails_the_whole_fetch_and_leaves_no_file(self):
        self.quiet_repo("octo/widget")
        self.routes[runs_url("octo/gadget", self.WINDOW)] = {"code": 1, "err": "gh: Not Found (HTTP 404)\n"}
        self.fetch(expect=2)
        self.assertFalse(self.out.exists())
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith(".actions-fetch")], [])

    def test_a_failing_jobs_call_fails_the_whole_fetch(self):
        self.routes[runs_url("octo/widget", self.WINDOW)] = {"body": {"total_count": 1, "workflow_runs": [api_run(9001, "2026-12-15T11:00:00Z")]}}
        self.routes[jobs_url("octo/widget", 9001)] = {"code": 1, "err": "gh: Server Error (HTTP 502)\n"}
        self.quiet_repo("octo/gadget")
        self.fetch(expect=2)
        self.assertFalse(self.out.exists())

    def test_a_fetch_that_fails_leaves_an_earlier_file_alone(self):
        self.out.write_text("earlier\n")
        self.routes["user/repos?affiliation=owner&per_page=100&page=1"] = {"code": 1, "err": "gh: Bad credentials (HTTP 401)\n"}
        self.fetch(expect=2)
        self.assertEqual(self.out.read_text(), "earlier\n")

    def test_since_and_until_must_be_mondays_and_no_call_is_made_first(self):
        self.fetch(expect=2, since="2026-12-15")
        self.fetch(expect=2, until="2026-12-20")
        self.fetch(expect=2, since="2026-12-21", until="2026-12-14")
        self.assertEqual(self.called(), [])
        self.assertFalse(self.out.exists())

    def test_a_missing_gh_is_a_usage_error(self):
        code, _ = run("actions-fetch", "--since", self.SINCE, "--out", str(self.out), "--owner", "octo", "--gh", str(self.tmp / "nope"))
        self.assertEqual(code, 2)
        self.assertFalse(self.out.exists())

    def test_until_defaults_to_this_weeks_monday(self):
        gh, calls = stub_gh(self.tmp, {})
        code, _ = run("actions-fetch", "--since", "2026-12-14", "--out", str(self.out), "--owner", "octo", "--gh", gh)
        self.assertEqual(code, 2, "the stub has no routes, so the fetch fails after the dates are read")
        self.assertEqual(calls.read_text().splitlines()[0], "users/octo/settings/billing/usage")


class RatesFileTest(unittest.TestCase):
    def test_the_rates_file_loads_and_every_label_has_a_rate(self):
        rates = books.load_actions_rates(books.ACTIONS_RATES_FILE)
        self.assertEqual(rates.as_of, "2026-12-20")
        self.assertEqual(rates.rates["actions_macos"], books.Decimal("0.062"))
        self.assertTrue(set(rates.labels.values()) <= set(rates.rates))
        self.assertEqual(rates.labels["ubuntu-latest"], "actions_linux")

    def test_a_label_with_no_rate_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "actions-rates.json"
            path.write_text(json.dumps({"as_of": "2026-12-20", "source": "x", "rates": {"a": "1"}, "labels": {"l": "b"}}))
            with self.assertRaises(books.UsageError):
                books.load_actions_rates(path)


if __name__ == "__main__":
    unittest.main()
