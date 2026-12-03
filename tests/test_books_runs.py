"""Tests for `books.py runs` and ledger/runs.csv (made-up runs only: no real repo, run id or amount).

Most tests use a stub `ledger` that records its arguments and exits with the code the test sets,
which is how `ledger verify` reports a broken chain. RealLedgerTest builds its run with the real
agent-ledger CLI, so a change to its exit codes or spend entries fails here. It needs
AGENT_LEDGER_SRC (see receipt_helpers); CI sets it."""
import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import receipt_helpers as h

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/cfo/skills/cfo-books/scripts/books.py"
BOOKS = ROOT / "tests/fixtures/books"

spec = importlib.util.spec_from_file_location("books", SCRIPT)
books = importlib.util.module_from_spec(spec)
sys.modules["books"] = books
spec.loader.exec_module(books)

CHARTER = """---
run_id: {run_id}
title: "A made-up tier 2 run"
tier: 2                      # 1 routine, 2 significant, 3 critical
budget: {{usd: 50, tokens: 8000000, wall_clock: 8h, max_parallel_agents: 4}}
estimate: {{usd: 20, tokens: 3000000, wall_clock: 4h, calls: {{rollouts: 0, reviews: 2}}}}
staffing:
  - {{role: judgment, tool: claude-code, model: opus, count: 1, why: "orchestrates"}}
  - {{role: reviewers, tool: other-agent, model: other-model, count: 2, why: "a second family"}}
---

# A made-up tier 2 run
"""


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = books.main(list(argv))
    return code, out.getvalue()


def spend(seq, **data):
    return {"seq": seq, "type": "spend", "ts": "2026-02-02T10:00:00Z", "summary": "spend", "data": data}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.dir = self.tmp / "books"
        shutil.copytree(BOOKS, self.dir)
        self.repo = self.tmp / "widget"
        (self.repo / ".audit" / "runs").mkdir(parents=True)
        (self.repo / ".audit" / "INDEX.jsonl").write_text("")
        self.stub = self.tmp / "ledger"
        self.stub.write_text('#!/bin/sh\necho "$@" >> "$0.calls"\necho "stub verify output"\nexit $(cat "$0.code")\n')
        self.stub.chmod(0o755)
        self.verify_exits(0)

    def verify_exits(self, code):
        Path(f"{self.stub}.code").write_text(str(code))

    def add_run(self, run_id, entries, sealed=True, charter=False, seal_ts="2026-02-03T09:00:00Z"):
        folder = self.repo / ".audit" / "runs" / run_id
        folder.mkdir()
        lines = [{"seq": 1, "type": "state", "ts": "2026-02-01T09:00:00Z", "summary": "start", "data": {}}] + entries
        if sealed:
            lines.append({"seq": len(lines) + 1, "type": "seal", "ts": seal_ts, "summary": "seal", "data": {}})
            with open(self.repo / ".audit" / "INDEX.jsonl", "a") as f:
                f.write(json.dumps({"run_id": run_id, "seq": 1}) + "\n")
        (folder / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
        if charter:
            (folder / "charter.md").write_text(CHARTER.format(run_id=run_id))

    def runs(self, *extra, expect=0):
        code, out = run("runs", str(self.dir), str(self.repo), "--ledger", str(self.stub), "--json", *extra)
        self.assertEqual(code, expect, out)
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return out

    def book(self):
        path = self.dir / books.RUNS
        return path.read_text() if path.exists() else None

    def booked(self):
        return {r.cells["run_id"]: r.cells for r in books.load(self.dir).run_rows}


class ImportTest(Case):
    def test_sealed_run_books_estimate_beside_actual(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=4_250_000, tokens=1_000_000, estimate=True),
                                          spend(3, usd_micros=1_005_000, tokens=200_000, wall_s=600)], charter=True)
        r = self.runs()
        self.assertEqual((r["source"], r["rows_added"], r["refused"]), ("widget", 1, []))
        row = self.booked()["2026-02-01-build"]
        self.assertEqual((row["estimate_usd"], row["actual_usd"]), ("20.00", "5.26"), "5.255 rounds half up")
        self.assertEqual((row["estimate_tokens"], row["actual_tokens"]), ("3000000", "1200000"))
        self.assertEqual((row["budget_usd"], row["budget_tokens"], row["estimate_wall_clock"]), ("50.00", "8000000", "4h"))
        self.assertEqual((row["tier"], row["actual_wall_s"], row["spend_entries"], row["estimated_entries"]),
                         ("2", "600", "2", "1"))
        self.assertEqual(row["staffing"], "judgment claude-code/opus x1; reviewers other-agent/other-model x2")
        self.assertEqual((row["sealed_date"], row["row_type"], row["evidence"]),
                         ("2026-02-03", "run", "ledger-run:widget:2026-02-01-build"))
        self.assertIn("verify --root", Path(f"{self.stub}.calls").read_text())
        code, out = run("check", str(self.dir))
        self.assertEqual(code, 0, out)

    def test_importing_twice_adds_nothing(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1_000_000)])
        self.runs()
        before = self.book()
        r = self.runs()
        self.assertEqual((r["rows_added"], r["rows_skipped"]), (0, 1))
        self.assertEqual(self.book(), before, "a rerun leaves the book byte for byte as it was")

    def test_actual_counts_only_whole_usd_micros_like_ledger_spend(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=2_000_000), spend(3, usd=2.5), spend(4, usd_micros=-1),
                                          spend(5, usd_micros=True)])
        r = self.runs()
        self.assertEqual(r["uncounted_entries"], {"2026-02-01-build": [3, 4, 5]})
        row = self.booked()["2026-02-01-build"]
        self.assertEqual((row["actual_usd"], row["spend_entries"]), ("2.00", "4"))

    def test_run_without_spend_or_estimate_is_not_booked(self):
        self.add_run("2026-02-01-quiet", [])
        r = self.runs()
        self.assertEqual((r["rows_added"], r["no_spend"]), (0, ["2026-02-01-quiet"]))
        self.assertIsNone(self.book(), "no book is created when there is nothing to book")

    def test_charter_estimate_alone_is_booked_with_an_empty_actual(self):
        self.add_run("2026-02-01-build", [], charter=True)
        self.runs()
        row = self.booked()["2026-02-01-build"]
        self.assertEqual((row["estimate_usd"], row["actual_usd"], row["spend_entries"]), ("20.00", "", "0"))

    def test_source_flag_names_the_repo(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1)])
        self.assertEqual(self.runs("--source", "gizmo")["source"], "gizmo")
        self.assertEqual(list(self.booked().values())[0]["evidence"], "ledger-run:gizmo:2026-02-01-build")

    def test_dry_run_writes_nothing(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1)])
        r = self.runs("--dry-run")
        self.assertEqual(r["rows_added"], 1)
        self.assertIsNone(self.book())


class RefusalTest(Case):
    def test_unsealed_run_is_refused_and_the_sealed_one_still_books(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1)])
        self.add_run("2026-02-02-open", [spend(2, usd_micros=1)], sealed=False)
        r = self.runs()
        self.assertEqual([x["run_id"] for x in r["refused"]], ["2026-02-02-open"])
        self.assertTrue(r["refused"][0]["reason"].startswith("not sealed"), r["refused"])
        self.assertEqual(list(self.booked()), ["2026-02-01-build"])

    def test_naming_an_unsealed_run_exits_1_with_a_message(self):
        self.add_run("2026-02-02-open", [spend(2, usd_micros=1)], sealed=False)
        out = run("runs", str(self.dir), str(self.repo), "--ledger", str(self.stub), "--run", "2026-02-02-open")[1]
        self.assertIn("refused 2026-02-02-open: not sealed", out)
        self.runs("--run", "2026-02-02-open", expect=1)
        self.assertIsNone(self.book())

    def test_a_seal_without_its_index_line_is_not_sealed(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1)])
        (self.repo / ".audit" / "INDEX.jsonl").write_text("")
        r = self.runs()
        self.assertEqual([x["run_id"] for x in r["refused"]], ["2026-02-01-build"])

    def test_failed_verify_refuses_every_run_and_writes_nothing(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=1)])
        self.verify_exits(1)
        code, out = run("runs", str(self.dir), str(self.repo), "--ledger", str(self.stub))
        self.assertEqual(code, 1, out)
        self.assertIn("refused: `ledger verify` failed on widget (exit 1)", out)
        self.assertIn("stub verify output", out, "the verify output is shown so the human sees what broke")
        self.assertIsNone(self.book())

    def test_missing_ledger_cli_is_a_usage_error(self):
        code, _ = run("runs", str(self.dir), str(self.repo), "--ledger", str(self.tmp / "no-such-ledger"))
        self.assertEqual(code, 2)

    def test_a_run_id_that_is_a_path_is_refused(self):
        r = self.runs("--run", "../../books", expect=1)
        self.assertIn("not an agent-ledger run id", r["refused"][0]["reason"])


GOOD_RUN = {"sealed_date": "2026-02-03", "source": "widget", "run_id": "2026-02-01-build", "row_type": "run",
            "tier": "2", "staffing": "", "estimate_usd": "20.00", "estimate_tokens": "3000000",
            "estimate_wall_clock": "4h", "budget_usd": "50.00", "budget_tokens": "8000000", "actual_usd": "30.00",
            "actual_tokens": "2000000", "actual_wall_s": "", "spend_entries": "2", "estimated_entries": "2",
            "evidence": "ledger-run:widget:2026-02-01-build"}


class CheckTest(Case):
    def write_book(self, *rows, header=",".join(books.RUNS_SCHEMA)):
        lines = [header] + [",".join({**GOOD_RUN, **r}[k] for k in books.RUNS_SCHEMA) for r in rows]
        (self.dir / books.RUNS).write_text("\n".join(lines) + "\n")

    def problems(self, base=None):
        return [str(p) for p in books.run_checks(books.load(self.dir, base))]

    def assertFlags(self, line, kind, base=None):
        found = self.problems(base)
        self.assertTrue(any(p.startswith(f"{books.RUNS}:{line}: ") and kind in p for p in found),
                        f"expected {books.RUNS}:{line}: ...{kind!r} in {found}")

    def test_books_without_a_runs_book_pass(self):
        self.assertEqual(self.problems(), [])

    def test_good_rows_and_an_adjustment_pass(self):
        self.write_book({}, {"row_type": "adjustment", "tier": "", "estimate_usd": "", "estimate_tokens": "",
                             "estimate_wall_clock": "", "budget_usd": "", "budget_tokens": "", "spend_entries": "",
                             "estimated_entries": "", "actual_usd": "-10.00", "actual_tokens": "-500",
                             "evidence": "seq 9 is a running total"})
        self.assertEqual(self.problems(), [])

    def test_wrong_header(self):
        self.write_book(header="run_id,actual_usd")
        self.assertFlags(1, "header does not match")

    def test_run_booked_twice(self):
        self.write_book({}, {"evidence": "other"})
        self.assertFlags(3, "already booked")

    def test_field_rules(self):
        for line, (override, kind) in enumerate([
                ({"sealed_date": "2026-2-3"}, "sealed_date"),
                ({"run_id": "build"}, "run_id"),
                ({"source": "a b"}, "source"),
                ({"tier": "4"}, "tier"),
                ({"actual_usd": "-1.00"}, "actual_usd"),
                ({"actual_tokens": "1.5"}, "actual_tokens"),
                ({"estimated_entries": "3"}, "more than spend_entries"),
                ({"row_type": "refund"}, "row_type"),
                ({"evidence": ""}, "evidence is empty")], start=2):
            with self.subTest(kind=kind):
                self.write_book({**override})
                self.assertFlags(2, kind)

    def test_adjustment_rules(self):
        adj = {"row_type": "adjustment", "run_id": "2026-02-09-other", "tier": "", "estimate_usd": "",
               "estimate_tokens": "", "estimate_wall_clock": "", "budget_usd": "", "budget_tokens": "",
               "spend_entries": "", "estimated_entries": "", "evidence": "fix"}
        self.write_book({}, adj)
        self.assertFlags(3, "has no run row above it")
        self.write_book({}, {**adj, "run_id": GOOD_RUN["run_id"], "tier": "2"})
        self.assertFlags(3, "empty tier")
        self.write_book({}, {**adj, "run_id": GOOD_RUN["run_id"], "actual_usd": ""})
        self.assertFlags(3, "needs actual_usd")

    def test_rewritten_row_fails_against_base(self):
        self.write_book({})
        git = ["git", "-C", str(self.dir)]
        for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                                    "commit", "-qm", "base"]):
            subprocess.run(git + cmd, check=True, capture_output=True)
        self.write_book({"actual_usd": "10.00"})
        self.assertFlags(2, "changed since HEAD", base="HEAD")

    def test_append_adds_an_adjustment_through_the_same_check(self):
        self.write_book({})
        rows = self.tmp / "adj.csv"
        rows.write_text("sealed_date,source,run_id,row_type,actual_usd,evidence\n"
                        "2026-02-10,widget,2026-02-01-build,adjustment,-12.50,seq 9 is a running total\n")
        code, out = run("append", str(self.dir), str(rows), "--book", "runs")
        self.assertEqual((code, out), (0, "added 1, skipped 0 (evidence already in ledger/runs.csv)\n"))
        bad = self.tmp / "bad.csv"
        bad.write_text("sealed_date,source,run_id,row_type,actual_usd,evidence\n"
                       "2026-02-10,widget,2026-02-09-other,adjustment,-1,orphan\n")
        before = self.book()
        code, out = run("append", str(self.dir), str(bad), "--book", "runs")
        self.assertEqual(code, 1, out)
        self.assertIn("refused, ledger unchanged", out)
        self.assertEqual(self.book(), before)


class SummaryTest(Case):
    def test_runs_sealed_in_the_month_with_adjustments_applied(self):
        self.add_run("2026-02-01-build", [spend(2, usd_micros=30_000_000, tokens=2_000_000)], charter=True)
        self.add_run("2026-02-20-later", [spend(2, usd_micros=1_000_000)], seal_ts="2026-03-01T01:00:00Z")
        self.runs()
        rows = self.tmp / "adj.csv"
        rows.write_text("sealed_date,source,run_id,row_type,actual_usd,actual_tokens,evidence\n"
                        "2026-02-10,widget,2026-02-01-build,adjustment,-12.50,-500000,seq 2 double counts\n")
        self.assertEqual(run("append", str(self.dir), str(rows), "--book", "runs")[0], 0)
        code, out = run("summary", str(self.dir), "--month", "2026-02", "--as-of", "2026-02-28", "--json")
        self.assertEqual(code, 0, out)
        s = json.loads(out)["runs"]
        self.assertEqual((s["count"], s["actual_total"]), (1, "17.50"))
        self.assertEqual(s["compared"], {"runs": 1, "estimate": "20.00", "actual": "17.50"})
        row = s["rows"][0]
        self.assertEqual((row["run_id"], row["estimate_usd"], row["actual_usd"], row["actual_tokens"], row["adjustments"]),
                         ("2026-02-01-build", "20.00", "17.50", 1_500_000, 1))
        self.assertEqual(json.loads(out)["api_equivalent"]["total"], "0.00", "run spend never joins the other totals")
        text = run("summary", str(self.dir), "--month", "2026-02", "--as-of", "2026-02-28")[1]
        self.assertIn("widget 2026-02-01-build: estimate $20.00, actual $17.50", text)

    def test_month_without_runs(self):
        code, out = run("summary", str(self.dir), "--month", "2026-02", "--as-of", "2026-02-28", "--json")
        self.assertEqual(json.loads(out)["runs"], {"count": 0, "actual_total": "0.00",
                                                   "compared": {"runs": 0, "estimate": "0.00", "actual": "0.00"},
                                                   "rows": []})


@unittest.skipUnless(h.real_ledger_available(), "needs agent-ledger 1.1.0 (set AGENT_LEDGER_SRC to its src folder)")
class RealLedgerTest(unittest.TestCase):
    RUN_ID = "2026-02-01-build"

    def setUp(self):
        self.tmp = h.tmpdir(self)
        self.dir = self.tmp / "books"
        shutil.copytree(BOOKS, self.dir)
        self.repo = h.new_repo(self.tmp, {"README.md": "a made-up repo\n"})
        self.bin = h.real_ledger_bin(self.tmp)
        self.ledger("charter", "new", "build", "--title", "A made-up run", "--tier", "2", "--date", "2026-02-01")
        charter = self.repo / ".audit/runs" / self.RUN_ID / "charter.md"
        text = charter.read_text()
        for key, value in (("budget", "{usd: 50, tokens: 8000000, wall_clock: 8h, max_parallel_agents: 4}"),
                           ("estimate", "{usd: 20, tokens: 3000000, wall_clock: 4h, calls: {rollouts: 0, reviews: 2}}")):
            text, n = re.subn(rf"^{key}: .*$", f"{key}: {value}", text, count=1, flags=re.M)
            self.assertEqual(n, 1, f"the charter template has a {key} line")
        charter.write_text(text)
        self.ledger("init", "build", "--actor", h.ACTOR, "--date", "2026-02-01")
        for data in ({"usd_micros": 4_250_000, "tokens": 1_000_000, "estimate": True},
                     {"usd_micros": 1_000_000, "tokens": 200_000, "wall_s": 600}):
            self.ledger("append", "--run", self.RUN_ID, "--actor", h.ACTOR, "--type", "spend",
                        "--summary", "spend", "--why", "a made-up spend", "--data", json.dumps(data))
        self.assertIn("$5.25 used of $50.00", self.ledger("spend", self.RUN_ID).stdout)
        h.commit(self.repo, "run")
        self.ledger("seal", self.RUN_ID, "--actor", h.ACTOR)
        h.commit(self.repo, "seal")

    def ledger(self, *args, expect=0):
        done = h.run(["ledger", *args], self.repo, self.bin)
        self.assertEqual(done.returncode, expect, f"ledger {args[0]}: {done.stdout}{done.stderr}")
        return done

    def runs(self, expect=0):
        code, out = run("runs", str(self.dir), str(self.repo), "--ledger", str(self.bin / "ledger"),
                        "--source", "widget", "--json")
        self.assertEqual(code, expect, out)
        return out

    def book(self):
        return (self.dir / books.RUNS).read_bytes()

    def test_sealed_run_books_once_and_a_tampered_ledger_is_refused(self):
        r = json.loads(self.runs())
        self.assertEqual((r["rows_added"], r["refused"], r["uncounted_entries"]), (1, [], {}))
        seal = json.loads((self.repo / ".audit/runs" / self.RUN_ID / "ledger.jsonl").read_text().splitlines()[-1])
        row = {c["run_id"]: c for c in (x.cells for x in books.load(self.dir).run_rows)}[self.RUN_ID]
        self.assertEqual((row["estimate_usd"], row["actual_usd"], row["actual_tokens"], row["actual_wall_s"]),
                         ("20.00", "5.25", "1200000", "600"), "the actual is the sum of the two spend entries")
        self.assertEqual((row["spend_entries"], row["estimated_entries"], row["sealed_date"]),
                         ("2", "1", seal["ts"][:10]))
        before = self.book()

        r = json.loads(self.runs())
        self.assertEqual((r["rows_added"], r["rows_skipped"]), (0, 1))
        self.assertEqual(self.book(), before, "a second import adds nothing")

        path = self.repo / ".audit/runs" / self.RUN_ID / "ledger.jsonl"
        path.write_text(path.read_text().replace('"usd_micros":1000000', '"usd_micros":100', 1))
        self.ledger("verify", expect=1)
        self.assertIn("refused: `ledger verify` failed on widget (exit 1)", self.runs(expect=1))
        self.assertEqual(self.book(), before, "a refused import leaves the book byte for byte as it was")


if __name__ == "__main__":
    unittest.main()
